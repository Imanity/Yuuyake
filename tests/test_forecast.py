import io
import json
import math
import tempfile
import unittest
import urllib.parse
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from helpers import ROOT, make_camera, make_settings

from yuuyake.forecast import baseline, methods, skyglow, sunsetglow
from yuuyake.forecast.geometry import destination, grid_key, ray_height_km, sun_path
from yuuyake.forecast.issue import (
    ForecastConfig,
    PointSet,
    archive_path,
    best_per_issue,
    estimate_calls,
    issue_forecast,
    issue_times,
    latest_archive,
    load_archives,
    load_forecast_config,
    plan_targets,
    read_archive,
    record_usage,
    rescore_baseline,
    spent_on,
    write_archive,
)
from yuuyake.forecast.models import FAMILIES, MODELS, run_for
from yuuyake.forecast.openmeteo import Budget, OpenMeteo, OpenMeteoError, call_weight
from yuuyake.httpclient import HttpStats, Response

UTC = timezone.utc


DEFAULTS = {
    "cloud_cover_low": 10,
    "cloud_cover_mid": 60,
    "cloud_cover_high": 30,
    "cloud_cover": 70,
    "relative_humidity_2m": 70,
    "precipitation": 0,
    "visibility": 30000,
    "boundary_layer_height": 800,
    "temperature_500hPa": -20,
    "geopotential_height_500hPa": 5600,
    "aerosol_optical_depth": 0.1,
    # 气压层云量：600 hPa（中云）和 300 hPa（卷云）有云，其余晴
    "cloud_cover_600hPa": 60,
    "cloud_cover_300hPa": 30,
}


class FakeOpenMeteo:
    """仿 Single Runs API 和 Air Quality API：按查询参数生成逐时序列；可让某个模式的某次运行「不可用」。

    没给值的变量：气压层云量为 0，其他为 None（模式没有这个变量，例如 MSM 的能见度）。
    """

    def __init__(self, values=None, unavailable=(), remaining=600.0, status=None):
        self.values = {**DEFAULTS, **(values or {})}
        self.unavailable = set(unavailable)
        self.remaining = remaining
        self.status = status  # (状态码, 原因)：让所有请求都失败
        self.requests: list[dict] = []
        self.stats = HttpStats()

    def get(self, url, *, method="GET"):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
        q["_host"] = urllib.parse.urlsplit(url).hostname
        self.requests.append(q)
        lats = q["latitude"].split(",")
        h = Message()
        h["X-RateLimit-Cost"] = str(float(len(lats)) * max(1.0, len(q["hourly"].split(",")) / 10))
        self.remaining -= len(lats)
        h["X-RateLimit-Remaining"] = str(self.remaining)
        h["X-RateLimit-Reset"] = "0"
        if self.status:
            return Response(url, self.status[0], h, json.dumps({"error": True, "reason": self.status[1]}).encode())
        if q["_host"].startswith("air-quality"):
            start = datetime.fromisoformat(q["start_date"]).replace(tzinfo=UTC)
            n = ((datetime.fromisoformat(q["end_date"]).replace(tzinfo=UTC) - start).days + 1) * 24
            run = start
        else:
            outside = q["models"] == "jma_msm" and any(
                not (22.4 <= float(a) <= 47.6 and 120 <= float(b) <= 150) for a, b in zip(lats, q["longitude"].split(","), strict=True)
            )  # 和真的一样：只要有一个点在 MSM 范围外，整个请求报错
            if (q["models"], q["run"]) in self.unavailable or outside:
                body = {"error": True, "reason": "No data is available for this location"}
                return Response(url, 400, h, json.dumps(body).encode())
            run = datetime.fromisoformat(q["run"]).replace(tzinfo=UTC)
            n = int(q["forecast_hours"])
        times = [(run + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(n)]
        docs = []
        for _ in lats:
            hourly = {"time": times}
            for var in q["hourly"].split(","):
                v = self.values.get(var, 0 if var.endswith("hPa") and var.startswith("cloud_cover_") else None)
                hourly[var] = [v(i) if callable(v) else v for i in range(n)]
            docs.append({"latitude": 0, "longitude": 0, "hourly": hourly})
        body = docs if len(docs) > 1 else docs[0]
        return Response(url, 200, h, json.dumps(body).encode())


class GeometryTest(unittest.TestCase):
    def test_destination_distance_and_direction(self):
        lat, lon = destination(35.0, 139.0, 270.0, 100.0)
        self.assertAlmostEqual(lat, 35.0, delta=0.02)
        self.assertAlmostEqual(lon, 139.0 - 100 / (111.32 * 0.8192), delta=0.02)  # 纬度 35° 处 1° 经度约 91 km
        self.assertEqual(destination(35.0, 139.0, 90, 0), (35.0, 139.0))
        self.assertGreater(destination(35.0, 139.0, 0, 50)[0], 35.4)

    def test_sun_path_and_grid(self):
        pts = sun_path(35.0, 139.0, 240.0, [0, 50, 100])
        self.assertEqual(len(pts), 3)
        self.assertEqual(grid_key(35.01, 139.02, 0.05), grid_key(35.0, 139.0, 0.05))

    def test_ray_height_explains_far_points(self):
        # 6 km 高的云被照亮时，光线在 100 km 处约 2.4 km 高、在 200 km 处不到 0.5 km：远处只有低云能挡光
        self.assertAlmostEqual(ray_height_km(100, 6.0), 2.4, delta=0.2)
        self.assertLess(ray_height_km(200, 6.0), 0.5)


class RunSelectionTest(unittest.TestCase):
    def test_run_for_respects_lag_and_cycle(self):
        msm, ecmwf = MODELS["jma_msm"], MODELS["ecmwf_ifs"]
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)  # 01:00 JST
        self.assertEqual(run_for(msm, t), datetime(2026, 12, 12, 12, tzinfo=UTC))  # 16 - 4 = 12
        self.assertEqual(run_for(msm, t, back=1), datetime(2026, 12, 12, 9, tzinfo=UTC))
        self.assertEqual(run_for(ecmwf, t), datetime(2026, 12, 12, 6, tzinfo=UTC))  # 16 - 7 = 9 → 06
        early = datetime(2026, 12, 13, 2, 0, tzinfo=UTC)
        self.assertEqual(run_for(ecmwf, early), datetime(2026, 12, 12, 18, tzinfo=UTC))  # 跨日

    def test_issue_times_are_jst(self):
        a, b = issue_times(date(2026, 12, 13), ["01:00", "13:00"])
        self.assertEqual(a, datetime(2026, 12, 12, 16, 0, tzinfo=UTC))
        self.assertEqual(b, datetime(2026, 12, 13, 4, 0, tzinfo=UTC))


class OpenMeteoClientTest(unittest.TestCase):
    def test_chunks_and_counts_calls(self):
        fake = FakeOpenMeteo()
        api = OpenMeteo(fake, chunk=2)
        run = datetime(2026, 12, 12, 12, tzinfo=UTC)
        data = api.single_run("jma_msm", run, [(35, 139), (35.1, 139), (35.2, 139)], 30)
        self.assertEqual(len(fake.requests), 2)
        self.assertEqual(data.calls, 3.0)
        self.assertEqual(fake.requests[0]["run"], "2026-12-12T12:00")
        self.assertEqual(fake.requests[0]["forecast_hours"], "30")
        self.assertEqual(len(data.values["cloud_cover_low"]), 3)

    def test_interpolates_between_hours(self):
        fake = FakeOpenMeteo(values={"cloud_cover_low": lambda i: i * 10.0})
        data = OpenMeteo(fake).single_run("jma_msm", datetime(2026, 12, 12, 0, tzinfo=UTC), [(35, 139)], 10, ("cloud_cover_low",))
        when = datetime(2026, 12, 12, 3, 30, tzinfo=UTC)
        self.assertAlmostEqual(data.at("cloud_cover_low", 0, when), 35.0)
        self.assertIsNone(data.at("cloud_cover_low", 0, datetime(2026, 12, 12, 9, 30, tzinfo=UTC)))  # 超出序列

    def test_call_weight_and_air_quality(self):
        self.assertEqual((call_weight(8), call_weight(10), call_weight(15)), (1.0, 1.0, 1.5))
        fake = FakeOpenMeteo()
        start = datetime(2026, 12, 12, 6, tzinfo=UTC)
        data = OpenMeteo(fake).air_quality([(35, 139), (33, 131)], start, start + timedelta(hours=30))
        self.assertEqual(fake.requests[0]["_host"], "air-quality-api.open-meteo.com")
        self.assertEqual((fake.requests[0]["start_date"], fake.requests[0]["end_date"]), ("2026-12-12", "2026-12-13"))
        self.assertEqual(data.calls, 2.0)
        self.assertAlmostEqual(data.at("aerosol_optical_depth", 1, start + timedelta(minutes=30)), 0.1)

    def test_hourly_or_daily_limit_fails_fast(self):
        fake = FakeOpenMeteo(status=(429, "Hourly API request limit exceeded. Please try again in the next hour."))
        slept = []
        api = OpenMeteo(fake, budget=Budget(sleep=slept.append))
        with self.assertRaises(OpenMeteoError):
            api.single_run("jma_msm", datetime(2026, 12, 12, 12, tzinfo=UTC), [(35, 139)], 5)
        self.assertEqual((len(fake.requests), slept), (1, []))  # 不重试、不等

    def test_error_and_budget_sleep(self):
        run = datetime(2026, 12, 12, 12, tzinfo=UTC)
        fake = FakeOpenMeteo(unavailable={("jma_msm", "2026-12-12T12:00")})
        with self.assertRaises(OpenMeteoError):
            OpenMeteo(fake).single_run("jma_msm", run, [(35, 139)], 5)
        slept = []
        budget = Budget(remaining=3.0, reset_at=0.0, sleep=slept.append)
        budget.before(10)
        self.assertEqual(len(slept), 1)


class BaselineTest(unittest.TestCase):
    D = [0, 25, 50, 100, 200, 300]

    def score(self, low, mid, high, total=None):
        n = len(self.D)
        return baseline.score_path(self.D, [low] * n, [mid] * n, [high] * n, [total if total is not None else 50] * n)

    def test_clear_sky_and_overcast_low_are_poor(self):
        self.assertEqual(self.score(0, 0, 0).grade, 0)  # 没有画布
        self.assertEqual(self.score(100, 50, 50).grade, 0)  # 低云满天：挡光又挡视线

    def test_canvas_with_clear_path_is_good(self):
        near = [40, 40, 40, 0, 0, 0]
        good = baseline.score_path(self.D, [0] * 6, near, near, [50] * 6)
        self.assertEqual(good.grade, 4)
        for low, mid, high in ((90, 0, 0), (0, 90, 0), (0, 0, 90)):  # 远处哪一层云多都会挡光
            far = baseline.score_path(self.D, [0, 0, 0] + [low] * 3, near[:3] + [mid] * 3, near[:3] + [high] * 3, [50] * 6)
            self.assertLess(far.glow, good.glow)

    def test_a_little_cloud_is_enough_and_low_cloud_counts(self):
        """v2：附近有 15% 的云就算够；低云也算画布，但头顶的低云同时挡视线。"""
        some = baseline.score_path(self.D, [0] * 6, [15, 15, 15, 0, 0, 0], [0] * 6, [15] * 6)
        more = baseline.score_path(self.D, [0] * 6, [60, 60, 60, 0, 0, 0], [0] * 6, [60] * 6)
        self.assertAlmostEqual(some.glow, 1.0)
        self.assertAlmostEqual(more.glow, some.glow)
        low = baseline.score_path(self.D, [20, 20, 20, 0, 0, 0], [0] * 6, [0] * 6, [20] * 6)
        self.assertAlmostEqual(low.glow, 0.8)

    def test_v2_worked_example(self):
        """手算一例，参数或算式变了就会不一致。"""
        s = baseline.score_path(self.D, [10, 10, 10, 20, 20, 60], [0] * 6, [0, 0, 0, 40, 40, 40], [95, 95, 95, None, None, None])
        blocks = [1 - 0.9 * 0.8, 1 - 0.9 * 0.8, 1 - 0.7 * 0.8]
        path = 1 - (0.5 * max(blocks) + 0.5 * sum(blocks) / 3)
        self.assertAlmostEqual(s.path_clear, path)
        self.assertAlmostEqual(s.glow, (0.10 / 0.15) * (1 - 0.65 * (0.10 / 0.15)) * path * 0.9)
        self.assertEqual([baseline.grade_of(x) for x in (0.09, 0.1, 0.5, 0.75, 0.9)], [0, 1, 2, 3, 4])

    def test_missing_values_give_none(self):
        s = baseline.score_path(self.D, [None] * 6, [40] * 6, [40] * 6, [50] * 6)
        self.assertIsNone(s.glow)

    def test_overcast_mid_high_is_poor(self):
        """2026-12-13 的情形：中高云满天、一直延伸到太阳方向 300 km 以外。v0 打成 3–4 级，v1 起应该很低。"""
        n = len(self.D)
        overcast = baseline.score_path(self.D, [5] * n, [95] * n, [95] * n, [100, 100, 100, None, None, None])
        self.assertLessEqual(overcast.grade, 1)
        self.assertAlmostEqual(overcast.gaps, baseline.OVERCAST[1])
        broken = baseline.score_path(self.D, [5] * n, [50, 50, 50, 10, 10, 10], [40] * n, [60, 60, 60, None, None, None])
        self.assertGreaterEqual(broken.grade, 2)
        edge = baseline.score_path(self.D, [5] * n, [95, 95, 95, 0, 0, 0], [95, 95, 95, 0, 0, 0], [100, 100, 100, None, None, None])
        self.assertGreater(edge.glow, 10 * overcast.glow)  # 头顶满天云、天边开缝

    def test_far_block_weights_layers(self):
        self.assertEqual(baseline.far_block(0, 0, 0), 0.0)
        self.assertGreater(baseline.far_block(0, 0.8, 0), baseline.far_block(0.8, 0, 0))
        self.assertGreater(baseline.far_block(0, 0.8, 0), baseline.far_block(0, 0, 0.8))
        self.assertAlmostEqual(baseline.far_block(1, 1, 1), 1.0)


class SkyglowTest(unittest.TestCase):
    def weather(self, **kw):
        w = {"cc_low": 0, "cc_mid": 0, "cc_high": 0, "rh": 60, "precip": 0, "vis": 30000, "blh": 800, "aod": 0.1, "aod_up": 0.1}
        w.update(kw)
        for k in ("low", "mid", "high"):
            w.setdefault(f"cc_{k}_up", w[f"cc_{k}"])
        return w

    def test_upstream_weight(self):
        self.assertAlmostEqual(skyglow.upstream_weight(240, 240, 0), 1.0)
        self.assertEqual(skyglow.upstream_weight(240, 240 + 85, 120), 0.0)  # 偏离太阳方位 80° 以外不计
        self.assertLess(skyglow.upstream_weight(240, 240, 380), skyglow.upstream_weight(240, 240, 120))
        self.assertIsNone(skyglow.upstream_mean(90, [(380.0, 270, 50.0)]))  # 权重太小
        self.assertIsNone(skyglow.upstream_mean(240, [(120.0, 240, None)]))
        self.assertAlmostEqual(skyglow.upstream_mean(240, [(120.0, 225, 40.0), (120.0, 270, 40.0)]), 40.0)
        self.assertEqual(len(skyglow.ring_geometry()), 24)

    def test_high_cloud_with_clear_horizon_beats_clear_and_overcast(self):
        elev = -1.0
        clear = skyglow.assess(self.weather(), elev)
        cirrus = skyglow.assess(self.weather(cc_high=70, cc_mid=20), elev)
        overcast = skyglow.assess(self.weather(cc_low=100, cc_mid=100, cc_high=100, rh=95, precip=1.0), elev)
        self.assertGreater(cirrus["value"], clear["value"])
        self.assertGreater(cirrus["value"], overcast["value"])
        self.assertGreater(cirrus["prob"], overcast["prob"])
        self.assertIn(cirrus["grade"], range(5))
        self.assertEqual(skyglow.TO_GRADE[skyglow.native_grade(10)], 4)
        self.assertEqual(skyglow.grade_of(None), None)

    def test_missing_cloud_gives_none_and_missing_vis_is_estimated(self):
        self.assertIsNone(skyglow.assess(self.weather(cc_low=None), -1.0)["value"])
        no_vis = skyglow.assess(self.weather(cc_high=60, vis=None, blh=None), -1.0)
        self.assertIsNotNone(no_vis["value"])
        self.assertTrue(0 < no_vis["purity"] <= 1)


class SunsetglowTest(unittest.TestCase):
    LEVELS = (1000, 925, 850, 700, 600, 500, 400, 300)
    XS = (-300, -200, -150, -100, -50, 0, 50, 100, 150, 200, 300, 400, 500, 600, 700)
    ELEV = {m: -0.18 * m for m in sunsetglow.OFFSETS}  # 日落后太阳每分钟约降 0.18°

    def cols(self, f):
        return [sunsetglow.column({p: f(x, p) for p in self.LEVELS}, -20, 5600) for x in self.XS]

    def test_column_and_cloud_physics(self):
        col = sunsetglow.column({300: 50, 850: 100, 925: None}, t500=-20, z500=5600)
        self.assertEqual([round(c, 2) for _, _, c in col], [1.0, 0.5])  # 按高度排序，缺测的层去掉
        self.assertTrue(1.3 < col[0][0] < 1.6 and 8.8 < col[1][0] < 9.6)
        self.assertEqual((sunsetglow.cloud_beta(0), sunsetglow.cloud_beta(-50)), (10.0, 1.0))
        self.assertEqual(sunsetglow.effective_extinction(0, 10), 0.0)
        self.assertAlmostEqual(sunsetglow.effective_extinction(1.0, 2.0), 2.0)
        # 半满的云块层：一半的光从缝里透过
        half = sunsetglow.effective_extinction(0.5, 10)
        self.assertAlmostEqual(math.exp(-half * sunsetglow.CLOUD_ELEMENT_KM), 0.5, places=3)
        self.assertEqual([sunsetglow.grade_of(x) for x in (0, 0.5, 1.2, 1.7, 3)], [0, 1, 2, 3, 4])

    def test_clear_and_overcast_low_do_not_glow(self):
        clear = sunsetglow.forecast(list(self.XS), self.cols(lambda x, p: 0), 0.1, self.ELEV)
        self.assertEqual((clear["value"], clear["grade"], clear["duration_min"]), (0.0, 0, 0))
        low = sunsetglow.forecast(list(self.XS), self.cols(lambda x, p: 100 if p in (925, 850) else 0), 0.1, self.ELEV)
        self.assertEqual(low["grade"], 0)

    def test_overhead_mid_cloud_with_clear_sun_side_glows(self):
        r = sunsetglow.forecast(list(self.XS), self.cols(lambda x, p: 60 if p == 500 and -100 <= x <= 150 else 0), 0.1, self.ELEV)
        self.assertGreater(r["value"], 0.3)
        self.assertGreater(r["duration_min"], 0)
        self.assertIsNotNone(r["hue"])
        # 同样的云，但太阳方向远处被厚低云挡住：几乎不亮
        blocked = sunsetglow.forecast(
            list(self.XS), self.cols(lambda x, p: 60 if p == 500 and -100 <= x <= 150 else (100 if p in (925, 850) and x >= 200 else 0)), 0.1, self.ELEV
        )
        self.assertLess(blocked["value"], r["value"])


class MethodsTest(unittest.TestCase):
    def test_schema1_normalized_and_flattened(self):
        old = {"scores": {"jma_msm": {"glow": 0.5, "grade": 3, "naive": 0.4}, "ecmwf_ifs": {"glow": 0.3, "grade": 2, "naive": 0.6}}}
        f = methods.flat(old)
        self.assertEqual(f["yuuyake.jma_msm"]["value"], 0.5)
        self.assertEqual((f["yuuyake.avg"]["value"], f["yuuyake.avg"]["grade"], f["yuuyake.avg"]["spread"]), (0.4, 1, 1))
        self.assertEqual((f["naive.avg"]["value"], f["naive.ecmwf_ifs"]["value"]), (0.5, 0.6))
        self.assertNotIn("skyglow.avg", f)
        self.assertEqual(methods.versions({"method": "baseline-v0"}), {"yuuyake": "baseline-v0"})

    def test_average_uses_method_scale(self):
        ev = {"guesses": {"sunsetglow": {"jma_msm": {"value": 1.2, "grade": 2}, "ecmwf_ifs": {"value": 0.2, "grade": 0}},
                          "skyglow": {"jma_msm": {"value": None, "grade": None}}}}  # fmt: skip
        f = methods.flat(ev)
        self.assertEqual((f["sunsetglow.avg"]["value"], f["sunsetglow.avg"]["grade"], f["sunsetglow.avg"]["spread"]), (0.7, 1, 2))
        self.assertNotIn("skyglow.avg", f)  # 只有一个模型，不给平均

    def test_single_model_has_no_average(self):
        ev = {"guesses": {m: {"ecmwf_ifs": {"value": 0.3, "grade": 2, "naive": 0.4}} for m in methods.METHODS}}
        self.assertEqual(set(methods.flat(ev)), {"yuuyake.ecmwf_ifs", "skyglow.ecmwf_ifs", "sunsetglow.ecmwf_ifs", "naive.ecmwf_ifs"})


class IssueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.settings = make_settings(self.data)
        self.cam = make_camera()
        self.cfg = ForecastConfig(models=("jma_msm", "ecmwf_ifs"))  # 线上只用 ECMWF；MSM 的取数代码留着给以后补算比较

    def tearDown(self):
        self.tmp.cleanup()

    def test_plan_targets_next_24h(self):
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)  # 12/13 01:00 JST → 当天日出、日落
        targets = plan_targets([self.cam], self.settings, t, 24)
        self.assertEqual([x.event for x in targets], ["sunrise", "sunset"])
        self.assertEqual({x.event_date for x in targets}, {"2026-12-13"})
        self.assertTrue(90 < targets[0].sun_az_deg < 130 and 230 < targets[1].sun_az_deg < 270)

    def test_point_sets_and_estimate(self):
        near = PointSet(0.05)
        self.assertEqual(near.add(35.001, 139.001), near.add(35.002, 139.002))
        self.assertEqual(near.points[0], (35.001, 139.001))  # 近处请求原坐标
        far = PointSet(0.5, snap=True)
        far.add(35.2, 139.3)
        self.assertEqual(far.points[0], (35.0, 139.5))  # 远处请求格子中心
        est = estimate_calls([self.cam], self.settings, self.cfg, datetime(2026, 12, 12, 16, 0, tzinfo=UTC))
        self.assertEqual(est["events"], 2)
        self.assertEqual(set(est["calls_by_model"]), {"jma_msm", "ecmwf_ifs", "aod"})
        only_base = estimate_calls([self.cam], self.settings, ForecastConfig(methods=("yuuyake",)), datetime(2026, 12, 12, 16, 0, tzinfo=UTC))
        self.assertLess(only_base["calls"], est["calls"])
        self.assertNotIn("aod", only_base["calls_by_model"])

    def test_issue_and_archive(self):
        fake = FakeOpenMeteo()
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)
        doc = issue_forecast([self.cam], self.settings, self.cfg, OpenMeteo(fake), t, now=t + timedelta(minutes=3))
        self.assertEqual((doc["schema"], doc["kind"], len(doc["events"])), (2, "live", 2))
        self.assertEqual(doc["methods"], {m: methods.METHODS[m][1] for m in ("yuuyake", "skyglow", "sunsetglow")})
        self.assertEqual(doc["models"]["jma_msm"]["run_utc"], "2026-12-12T12:00:00Z")
        self.assertEqual(doc["models"]["ecmwf_ifs"]["feeds"]["levels"]["model"], FAMILIES["ecmwf_ifs"].levels_model)
        self.assertGreater(doc["aod"]["points"], 0)
        models_requested = {q.get("models") for q in fake.requests}
        self.assertEqual(models_requested, {"jma_msm", "ecmwf_ifs", "ecmwf_ifs025", None})  # None：气溶胶
        ev = doc["events"][0]
        self.assertEqual(ev["inputs"]["jma_msm"]["low"], [10.0] * 6)
        self.assertEqual(ev["aod"], 0.1)
        for m in ("yuuyake", "skyglow", "sunsetglow"):
            for fam in ("jma_msm", "ecmwf_ifs"):
                self.assertIsNotNone(ev["guesses"][m][fam]["value"], (m, fam))
        row = ev["inputs"]["jma_msm"]
        want = baseline.score_path(list(self.cfg.distances_km), row["low"], row["mid"], row["high"], row["total"])
        self.assertEqual((ev["guesses"]["yuuyake"]["jma_msm"]["value"], ev["guesses"]["yuuyake"]["jma_msm"]["grade"]), (round(want.glow, 3), 1))
        self.assertIn("hue", ev["guesses"]["sunsetglow"]["jma_msm"])
        path = write_archive(self.data, doc)
        self.assertEqual(path, archive_path(self.data, t))
        self.assertTrue(path.name.endswith("20261212T1600Z.json.gz") and path.parent.name == "20261213")
        self.assertEqual(read_archive(path)["events"][1]["event"], "sunset")
        self.assertEqual(latest_archive(self.data), path)

    def test_default_config_uses_ecmwf_only(self):
        """仓库里的配置和代码默认值都只请求 ECMWF（和气溶胶），存档里没有 MSM，也没有平均。"""
        self.assertEqual(ForecastConfig().models, ("ecmwf_ifs",))
        cfg = load_forecast_config(env={})
        self.assertEqual(cfg.models, ("ecmwf_ifs",))
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)
        self.assertEqual(set(estimate_calls([self.cam], self.settings, cfg, t)["calls_by_model"]), {"ecmwf_ifs", "aod"})
        fake = FakeOpenMeteo()
        doc = issue_forecast([self.cam], self.settings, cfg, OpenMeteo(fake), t, now=t)
        self.assertEqual({q.get("models") for q in fake.requests}, {"ecmwf_ifs", "ecmwf_ifs025", None})
        self.assertEqual(set(doc["models"]), {"ecmwf_ifs"})
        self.assertNotIn("MSM", doc["attribution"])
        for ev in doc["events"]:
            f = methods.flat(ev)
            self.assertEqual(set(f), {"yuuyake.ecmwf_ifs", "skyglow.ecmwf_ifs", "sunsetglow.ecmwf_ifs", "naive.ecmwf_ifs"})
            self.assertTrue(all(v["value"] is not None for v in f.values()))

    def test_points_outside_msm_are_skipped(self):
        """知床附近的相机：日出方向 700 km 出了 MSM 范围。范围外的点不请求，当缺测处理，不能让整组请求失败。"""
        cam = make_camera(code="10101", lat=44.1, lon=145.1)
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)
        fake = FakeOpenMeteo()
        doc = issue_forecast([cam], self.settings, self.cfg, OpenMeteo(fake), t, now=t)
        far = doc["models"]["jma_msm"]["feeds"]["far"]
        self.assertGreater(far["outside"], 0)
        self.assertIsNone(far["error"])
        sunrise = doc["events"][0]
        self.assertEqual(sunrise["event"], "sunrise")
        for m in ("yuuyake", "skyglow", "sunsetglow"):
            self.assertIsNotNone(sunrise["guesses"][m]["jma_msm"]["value"], m)
        self.assertEqual(doc["models"]["ecmwf_ifs"]["feeds"]["far"]["outside"], 0)  # 全球模式不受影响

    def test_falls_back_to_previous_run_and_marks_backfill(self):
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)
        fake = FakeOpenMeteo(unavailable={("jma_msm", "2026-12-12T12:00")})
        with self.assertLogs("yuuyake.forecast.issue", "WARNING"):
            doc = issue_forecast([self.cam], self.settings, self.cfg, OpenMeteo(fake), t, now=t + timedelta(days=2))
        self.assertEqual(doc["kind"], "backfill")
        self.assertEqual(doc["models"]["jma_msm"]["run_utc"], "2026-12-12T09:00:00Z")
        self.assertEqual(doc["models"]["jma_msm"]["feeds"]["near"]["fallback"], 1)

    def test_all_runs_unavailable_keeps_event_without_scores(self):
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)
        cfg = ForecastConfig(models=("jma_msm",))
        fake = FakeOpenMeteo(unavailable={("jma_msm", "2026-12-12T12:00"), ("jma_msm", "2026-12-12T09:00")})
        with self.assertLogs("yuuyake.forecast.issue", "WARNING"):
            doc = issue_forecast([self.cam], self.settings, cfg, OpenMeteo(fake), t, now=t)
        self.assertTrue(doc["models"]["jma_msm"]["error"])
        self.assertEqual(methods.flat(doc["events"][0]), {})

    def test_rescore_and_pick_one_archive_per_issue(self):
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)
        v0 = {
            "issued_utc": "2026-12-12T16:00:00Z", "created_utc": "2026-12-12T16:01:00Z", "kind": "live", "method": "baseline-v0",
            "distances_km": [0, 25, 50, 100, 200, 300], "models": {"jma_msm": {"run_utc": "x", "calls": 5, "points": 5}},
            "events": [{"camera_id": "c", "code": "1", "event": "sunset", "event_date": "2026-12-13", "event_utc": "2026-12-13T07:30:00Z",
                        "lead_h": 15.5, "inputs": {"jma_msm": {"low": [5] * 6, "mid": [95] * 6, "high": [95] * 6, "total": [100, 100, 100, None, None, None]}},
                        "scores": {"jma_msm": {"glow": 0.7, "grade": 4}}, "ensemble": {"glow": 0.7, "grade": 4}}],
        }  # fmt: skip
        new = rescore_baseline(v0, now=t + timedelta(days=1))
        self.assertEqual((new["schema"], new["methods"], new["calls"]), (2, {"yuuyake": baseline.VERSION}, 0.0))
        self.assertEqual(new["redo_of"]["methods"], {"yuuyake": "baseline-v0"})
        self.assertEqual(rescore_baseline(new)["redo_of"], new["redo_of"])  # 再重做一次仍指向最初的存档
        self.assertEqual(new["kind"], "live")  # 重算不改变「当时是实时发布」
        self.assertLessEqual(new["events"][0]["guesses"]["yuuyake"]["jma_msm"]["grade"], 1)
        self.assertNotIn("scores", new["events"][0])
        write_archive(self.data, v0)
        path = write_archive(self.data, new, redo=True)
        self.assertTrue(path.name.endswith("20261212T1600Z.redo.json.gz"))
        docs = load_archives(self.data)
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["methods"], {"yuuyake": baseline.VERSION})
        self.assertEqual(best_per_issue([new, v0])[0], new)

    def test_redo_baseline_keeps_other_methods_and_makes_no_calls(self):
        """本站基线改版：三种方法的旧存档只重算本站基线，另外两种原样保留，不联网、不记用量。"""
        from yuuyake import cli

        row = {"low": [5] * 6, "mid": [40, 40, 40, 0, 0, 0], "high": [0] * 6, "total": [45, 45, 45, None, None, None]}
        old = {
            "schema": 2, "issued_utc": "2026-12-14T04:00:00Z", "created_utc": "2026-12-14T04:05:00Z", "kind": "live", "calls": 1800.0,
            "methods": {"yuuyake": "baseline-v1", "skyglow": skyglow.VERSION, "sunsetglow": sunsetglow.VERSION},
            "distances_km": [0, 25, 50, 100, 200, 300], "models": {"ecmwf_ifs": {"run_utc": "x", "calls": 1800, "feeds": {}}},
            "events": [{"camera_id": "c", "code": "1", "event": "sunset", "event_date": "2026-12-14", "event_utc": "2026-12-14T07:30:00Z",
                        "lead_h": 3.5, "aod": 0.1, "inputs": {"ecmwf_ifs": row},
                        "guesses": {"yuuyake": {"ecmwf_ifs": {"value": 0.123, "grade": 1}},
                                    "skyglow": {"ecmwf_ifs": {"value": 1.3, "grade": 2, "horizon": 0.7}},
                                    "sunsetglow": {"ecmwf_ifs": {"value": 0.4, "grade": 1, "hue": "深红"}}}}],
        }  # fmt: skip
        original = write_archive(self.data, old)
        before = original.read_bytes()
        args = SimpleNamespace(since="2026-12-12", until=None, methods="yuuyake", dry_run=False, forecast_config=None)
        with mock.patch.object(cli, "_forecast_api", side_effect=AssertionError("must not fetch")), redirect_stdout(io.StringIO()):
            self.assertEqual(cli.cmd_forecast_redo(args, self.settings), 0)
        self.assertEqual(original.read_bytes(), before)
        (doc,) = load_archives(self.data)
        self.assertEqual(doc["methods"], {**old["methods"], "yuuyake": baseline.VERSION})
        self.assertEqual(doc["redo_of"]["methods"], old["methods"])
        got, was = doc["events"][0]["guesses"], old["events"][0]["guesses"]
        self.assertEqual((got["skyglow"], got["sunsetglow"]), (was["skyglow"], was["sunsetglow"]))
        self.assertEqual(got["yuuyake"]["ecmwf_ifs"]["value"], round(baseline.score_path(old["distances_km"], *row.values()).glow, 3))
        self.assertEqual(spent_on(self.data, doc["created_utc"][:10]), 0.0)
        with redirect_stdout(io.StringIO()) as out:  # 再跑一次没有事可做
            cli.cmd_forecast_redo(args, self.settings)
        self.assertEqual(out.getvalue(), "")

    def test_usage_ledger(self):
        doc = {"issued_utc": "2026-12-12T16:00:00Z", "created_utc": "2026-12-12T16:01:00Z", "calls": 3500.0}
        record_usage(self.data, doc, "issue")
        record_usage(self.data, {**doc, "created_utc": "2026-12-13T04:01:00Z"}, "issue")
        self.assertEqual(spent_on(self.data, "2026-12-12"), 3500.0)
        self.assertEqual(spent_on(self.data, "2026-12-11"), 0.0)

    def test_repo_config_loads(self):
        cfg = load_forecast_config(ROOT / "config" / "forecast.toml", env={})
        self.assertEqual(cfg.distances_km[0], 0)
        self.assertTrue(set(cfg.models) <= set(FAMILIES))
        self.assertEqual(set(cfg.methods), set(methods.METHODS))
        self.assertIn(0.0, cfg.section_km)


class EvaluateTest(unittest.TestCase):
    def test_metrics(self):
        from yuuyake.forecast.evaluate import auc, spearman

        self.assertEqual(spearman([1, 2, 3, 4], [0, 1, 2, 4]), 1.0)
        self.assertEqual(spearman([4, 3, 2, 1], [0, 1, 2, 4]), -1.0)
        self.assertEqual(auc([0.9, 0.8, 0.1, 0.2], [True, True, False, False]), 1.0)
        self.assertEqual(auc([0.5, 0.5], [True, False]), 0.5)
        self.assertIsNone(auc([0.1], [True]))

    def test_matches_archives_with_labels(self):
        import json as _json

        from yuuyake.forecast.evaluate import evaluate

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            settings = make_settings(data)
            cams = [make_camera(), make_camera(code="50302", lat=32.88, lon=131.06)]
            t = datetime(2026, 12, 12, 4, 0, tzinfo=UTC)  # 12/12 13:00 JST：当天日落（同日）和次日日出
            cfg = ForecastConfig()
            doc = issue_forecast(cams, settings, cfg, OpenMeteo(FakeOpenMeteo()), t, now=t)
            write_archive(data, doc)
            (data / "labels" / "vlm").mkdir(parents=True)
            with (data / "labels" / "vlm" / "20261212.jsonl").open("w", encoding="utf-8") as f:
                for i, ev in enumerate(e for e in doc["events"] if e["event"] == "sunset"):
                    label = {"usable": True, "grade": [1, 3][i]}
                    rec = {"camera_id": ev["camera_id"], "event_date": ev["event_date"], "event": ev["event"], "model": "m", "label": label}
                    f.write(_json.dumps(rec) + "\n")
            same_day = evaluate(data, "same-day")
            self.assertEqual(same_day["events_matched"], 2)
            self.assertEqual(same_day["base_rate_grade_ge2"], 0.5)
            self.assertIn("yuuyake.ecmwf_ifs", same_day["methods"])
            self.assertNotIn("yuuyake.avg", same_day["methods"])
            self.assertIn("sunsetglow.ecmwf_ifs", same_day["methods"])
            self.assertIn("mae_grade", same_day["methods"]["skyglow.ecmwf_ifs"])
            self.assertEqual(same_day["methods"]["skyglow.ecmwf_ifs"]["mae_always_0"], 2.0)
            self.assertIn("auc_grade_ge1", same_day["methods"]["yuuyake.ecmwf_ifs"])
            self.assertEqual(evaluate(data, "day-ahead")["events_matched"], 0)
            # 相机档案判为长焦的相机不参与（--all-cameras 时参与）；手动开关优先
            with (data / "labels" / "vlm" / "profiles.jsonl").open("w", encoding="utf-8") as f:
                f.write(_json.dumps({"camera_id": cams[1].id, "profile": {"sky_pct": 5, "view": "telephoto", "image_quality": "good"}}) + "\n")
            out = evaluate(data, "same-day")
            self.assertEqual((out["events_matched"], out["events_excluded_camera"], out["cameras_excluded"]), (1, 1, [cams[1].id]))
            self.assertEqual(evaluate(data, "same-day", all_cameras=True)["events_matched"], 2)
            (data / "labels" / "human").mkdir(parents=True)
            (data / "labels" / "human" / "cameras.jsonl").write_text(_json.dumps({"camera_id": cams[1].id, "include": True}) + "\n", encoding="utf-8")
            self.assertEqual(evaluate(data, "same-day")["events_matched"], 2)
            # 同一事件后写的标签为准：重标成不可用后不再参与
            sunset0 = next(e for e in doc["events"] if e["event"] == "sunset")
            with (data / "labels" / "vlm" / "20261212.jsonl").open("a", encoding="utf-8") as f:
                rec = {"camera_id": sunset0["camera_id"], "event_date": sunset0["event_date"], "event": "sunset", "model": "m",
                       "label": {"usable": False, "grade": 0}}  # fmt: skip
                f.write(_json.dumps(rec) + "\n")
            out = evaluate(data, "same-day")
            self.assertEqual((out["events_matched"], out["events_unusable"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
