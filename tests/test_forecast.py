import json
import tempfile
import unittest
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from email.message import Message
from pathlib import Path

from helpers import ROOT, make_camera, make_settings

from yuuyake.forecast import baseline
from yuuyake.forecast.geometry import destination, grid_key, ray_height_km, sun_path
from yuuyake.forecast.issue import (
    ForecastConfig,
    archive_path,
    issue_forecast,
    issue_times,
    latest_archive,
    load_forecast_config,
    plan_targets,
    read_archive,
    write_archive,
)
from yuuyake.forecast.models import MODELS, run_for
from yuuyake.forecast.openmeteo import Budget, OpenMeteo, OpenMeteoError
from yuuyake.httpclient import HttpStats, Response

UTC = timezone.utc


class FakeOpenMeteo:
    """仿 Single Runs API：按查询参数生成逐时序列；可让某个模式的某次运行「不可用」。"""

    def __init__(self, values=None, unavailable=(), remaining=600.0):
        self.values = values or {"cloud_cover_low": 10, "cloud_cover_mid": 60, "cloud_cover_high": 30, "cloud_cover": 70}
        self.unavailable = set(unavailable)
        self.remaining = remaining
        self.requests: list[dict] = []
        self.stats = HttpStats()

    def get(self, url, *, method="GET"):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
        self.requests.append(q)
        lats = q["latitude"].split(",")
        h = Message()
        h["X-RateLimit-Cost"] = str(float(len(lats)))
        self.remaining -= len(lats)
        h["X-RateLimit-Remaining"] = str(self.remaining)
        h["X-RateLimit-Reset"] = "0"
        if (q["models"], q["run"]) in self.unavailable:
            body = {"error": True, "reason": "No data is available for this location"}
            return Response(url, 400, h, json.dumps(body).encode())
        run = datetime.fromisoformat(q["run"]).replace(tzinfo=UTC)
        n = int(q["forecast_hours"])
        times = [(run + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(n)]
        docs = []
        for _ in lats:
            hourly = {"time": times}
            for var in q["hourly"].split(","):
                v = self.values[var]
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

    def test_mid_high_canvas_with_clear_path_is_good(self):
        good = self.score(0, 40, 40)
        self.assertGreaterEqual(good.grade, 3)
        blocked = baseline.score_path(self.D, [0, 0, 0, 90, 90, 90], [40] * 6, [40] * 6, [50] * 6)
        self.assertLess(blocked.glow, good.glow)  # 远处的低云挡住光路

    def test_missing_values_give_none(self):
        s = baseline.score_path(self.D, [None] * 6, [40] * 6, [40] * 6, [50] * 6)
        self.assertIsNone(s.glow)

    def test_ensemble(self):
        e = baseline.ensemble({"a": self.score(0, 40, 40), "b": self.score(100, 0, 0), "c": baseline.Score(None, None)})
        self.assertEqual(e["n_models"], 2)
        self.assertEqual(e["p_grade_ge2"], 0.5)
        self.assertIsNone(baseline.ensemble({})["glow"])


class IssueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.settings = make_settings(self.data)
        self.cam = make_camera()
        self.cfg = ForecastConfig(models=("jma_msm", "ecmwf_ifs"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_plan_targets_next_24h(self):
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)  # 12/13 01:00 JST → 当天日出、日落
        targets = plan_targets([self.cam], self.settings, t, 24, self.cfg.distances_km)
        self.assertEqual([x.event for x in targets], ["sunrise", "sunset"])
        self.assertEqual({x.event_date for x in targets}, {"2026-12-13"})
        self.assertTrue(90 < targets[0].sun_az_deg < 130 and 230 < targets[1].sun_az_deg < 270)

    def test_issue_and_archive(self):
        fake = FakeOpenMeteo()
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)
        doc = issue_forecast([self.cam], self.settings, self.cfg, OpenMeteo(fake), t, now=t + timedelta(minutes=3))
        self.assertEqual(doc["kind"], "live")
        self.assertEqual(len(doc["events"]), 2)
        self.assertEqual(doc["models"]["jma_msm"]["run_utc"], "2026-12-12T12:00:00Z")
        ev = doc["events"][0]
        self.assertEqual(ev["inputs"]["jma_msm"]["low"], [10.0] * 6)
        self.assertEqual(ev["ensemble"]["n_models"], 2)
        self.assertGreaterEqual(ev["ensemble"]["grade"], 2)
        path = write_archive(self.data, doc)
        self.assertEqual(path, archive_path(self.data, t))
        self.assertTrue(path.name.endswith("20261212T1600Z.json.gz") and path.parent.name == "20261213")
        self.assertEqual(read_archive(path)["events"][1]["event"], "sunset")
        self.assertEqual(latest_archive(self.data), path)

    def test_falls_back_to_previous_run_and_marks_backfill(self):
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)
        fake = FakeOpenMeteo(unavailable={("jma_msm", "2026-12-12T12:00")})
        with self.assertLogs("yuuyake.forecast.issue", "WARNING"):
            doc = issue_forecast([self.cam], self.settings, self.cfg, OpenMeteo(fake), t, now=t + timedelta(days=2))
        self.assertEqual(doc["kind"], "backfill")
        self.assertEqual(doc["models"]["jma_msm"]["run_utc"], "2026-12-12T09:00:00Z")
        self.assertEqual(doc["models"]["jma_msm"]["fallback"], 1)

    def test_all_runs_unavailable_keeps_event_without_scores(self):
        t = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)
        cfg = ForecastConfig(models=("jma_msm",))
        fake = FakeOpenMeteo(unavailable={("jma_msm", "2026-12-12T12:00"), ("jma_msm", "2026-12-12T09:00")})
        with self.assertLogs("yuuyake.forecast.issue", "WARNING"):
            doc = issue_forecast([self.cam], self.settings, cfg, OpenMeteo(fake), t, now=t)
        self.assertTrue(doc["models"]["jma_msm"]["error"])
        self.assertIsNone(doc["events"][0]["ensemble"]["glow"])

    def test_repo_config_loads(self):
        cfg = load_forecast_config(ROOT / "config" / "forecast.toml", env={})
        self.assertEqual(cfg.distances_km[0], 0)
        self.assertTrue(set(cfg.models) <= set(MODELS))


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
            cfg = ForecastConfig(models=("jma_msm",))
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
            self.assertIn("v0:ensemble", same_day["methods"])
            self.assertEqual(evaluate(data, "day-ahead")["events_matched"], 0)


if __name__ == "__main__":
    unittest.main()
