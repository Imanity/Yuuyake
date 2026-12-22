"""网页的单点推测（web/js/glow.js、point.js）和服务器版逐项比对：同样的输入，要发出同样的请求、得到同样的指数。

浏览器版是 Python 版的移植，这个测试保证两边不会各走各的。需要 Node ≥ 20，没有时跳过。
"""

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
import urllib.parse
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path

from helpers import make_camera, make_settings

from yuuyake.forecast import methods
from yuuyake.forecast.issue import issue_forecast, load_forecast_config, plan_targets
from yuuyake.forecast.models import FAMILIES, MODELS
from yuuyake.forecast.openmeteo import OpenMeteo
from yuuyake.httpclient import HttpStats, Response

NODE = shutil.which("node")
RUNNER = Path(__file__).with_name("point_runner.mjs")

PLACES = {"东京": (35.68, 139.76), "札幌": (43.06, 141.35), "那霸": (26.21, 127.68), "富山": (36.7, 137.21), "鹿儿岛": (31.59, 130.56), "根室": (43.33, 145.58)}
# 各种天气：每组变量的取值范围。每个格点、每个小时的值不同，但由坐标和时刻决定，可以重现
WEATHER = {
    "通透有高云": {"low": (0, 10), "mid": (0, 60), "high": (30, 100), "precipitation": (0, 0), "aerosol_optical_depth": (0.03, 0.12), "relative_humidity_2m": (30, 60), "visibility": (25000, 40000)},
    "高云多": {"low": (0, 15), "mid": (0, 50), "high": (30, 100)},
    "零散": {"low": (0, 40), "mid": (0, 80), "high": (0, 80)},
    "阴天": {"low": (60, 100), "mid": (70, 100), "high": (50, 100)},
    "几乎无云": {"low": (0, 3), "mid": (0, 5), "high": (0, 20)},
}
LEVEL_GROUP = {1000: "low", 925: "low", 850: "low", 700: "mid", 600: "mid", 500: "mid", 400: "high", 300: "high", 250: "high", 200: "high"}
OTHER = {
    "relative_humidity_2m": (30, 99),
    "precipitation": (0, 0.8),
    "visibility": (3000, 40000),
    "boundary_layer_height": (100, 2500),
    "temperature_500hPa": (-40, -8),
    "geopotential_height_500hPa": (5200, 5850),
    "aerosol_optical_depth": (0.03, 0.9),
}


class RecordingOpenMeteo:
    """仿 Open-Meteo，并把每个请求的回答记下来，好原样喂给浏览器版。"""

    def __init__(self, weather, *, missing=(), down=()):
        self.weather = weather
        self.missing = set(missing)  # 这些变量全是缺测
        self.down = set(down)  # (模式或 "aod", 起报时刻或 None)：这些请求报错
        self.replies: dict[str, dict] = {}
        self.stats = HttpStats()

    def _value(self, var, lat, lon, stamp):
        if var in self.missing:
            return None
        if var == "cloud_cover":
            return max(self._value(f"cloud_cover_{k}", lat, lon, stamp) for k in ("low", "mid", "high"))
        if var.startswith("cloud_cover_"):
            tail = var.removeprefix("cloud_cover_")
            lo, hi = WEATHER[self.weather][LEVEL_GROUP[int(tail[:-3])] if tail.endswith("hPa") else tail]
        else:
            lo, hi = WEATHER[self.weather].get(var, OTHER[var])
        h = hashlib.sha256(f"{var}|{lat}|{lon}|{stamp}".encode()).digest()
        return round(lo + (hi - lo) * int.from_bytes(h[:4], "big") / 2**32, 3)

    def get(self, url, *, method="GET"):
        parts = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(parts.query))
        aod = parts.hostname.startswith("air-quality")
        if (("aod", None) if aod else (q["models"], q["run"])) in self.down:
            status, body = 400, {"error": True, "reason": "No data is available"}
        else:
            if aod:
                start = datetime.fromisoformat(q["start_date"])
                n = ((datetime.fromisoformat(q["end_date"]) - start).days + 1) * 24
            else:
                start, n = datetime.fromisoformat(q["run"]), int(q["forecast_hours"])
            times = [(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(n)]
            docs = []
            for lat, lon in zip(q["latitude"].split(","), q["longitude"].split(","), strict=True):
                docs.append({"hourly": {"time": times} | {v: [self._value(v, lat, lon, t) for t in times] for v in q["hourly"].split(",")}})
            status, body = 200, docs if len(docs) > 1 else docs[0]
        key = f"{parts.hostname}?" + "&".join(sorted(f"{k}={v}" for k, v in q.items()))
        self.replies[key] = {"status": status, "body": body}
        return Response(url, status, Message(), json.dumps(body).encode())


def run_node(cases, area=()):
    out = subprocess.run([NODE, str(RUNNER)], input=json.dumps({"cases": cases, "area": area}).encode(), capture_output=True, timeout=120, check=False)
    if out.returncode:
        raise AssertionError(out.stderr.decode("utf-8", "replace"))
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "没有 Node，跳过浏览器版的比对")
class PointParityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_forecast_config(env={})
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.settings = make_settings(Path(cls.tmp.name))

    def server(self, name, now, weather, **kw):
        """服务器版算这个地点的下一个事件；返回 (案例, 事件记录)。"""
        lat, lon = PLACES[name]
        cam = make_camera(lat=lat, lon=lon)
        first = plan_targets([cam], self.settings, now, 24)[0]
        cfg = replace(self.cfg, horizon_h=(first.event_utc - now).total_seconds() / 3600 + 0.01)
        fake = RecordingOpenMeteo(weather, **kw)
        doc = issue_forecast([cam], self.settings, cfg, OpenMeteo(fake), now, now=now)
        self.assertEqual(len(doc["events"]), 1)
        ev = doc["events"][0]
        case = {"lat": lat, "lon": lon, "event_date": ev["event_date"], "event": ev["event"], "now": now.isoformat(), "replies": fake.replies}
        return case, ev

    def compare(self, pairs):
        out = run_node([c for c, _ in pairs])
        for (case, ev), got in zip(pairs, out["cases"], strict=True):
            with self.subTest(lat=case["lat"], event=case["event"], now=case["now"]):
                self.assertNotIn("error", got, got.get("error"))
                self.assertEqual(sorted(got["asked"]), sorted(case["replies"]))
                res = got["result"]
                self.assertEqual(datetime.fromisoformat(res["event_utc"]), datetime.fromisoformat(ev["event_utc"]))
                self.assertEqual(got["next"], {"event_date": ev["event_date"], "event": ev["event"]})
                for method, by in ev["guesses"].items():
                    want = by.get("ecmwf_ifs", {"value": None, "grade": None})
                    value, grade = res["values"][f"{method}.ecmwf_ifs"]
                    self.assertEqual(grade, want["grade"], method)
                    if want["value"] is None:
                        self.assertIsNone(value)
                        continue
                    self.assertAlmostEqual(value, want["value"], delta=0.00051, msg=method)
                    for k, v in res["extras"][f"{method}.ecmwf_ifs"].items():
                        if isinstance(want[k], float):
                            self.assertAlmostEqual(v, want[k], delta=0.00051, msg=f"{method}.{k}")
                        else:
                            self.assertEqual(v, want[k], f"{method}.{k}")
        return out

    def test_same_requests_and_results_as_server(self):
        pairs = []
        names = list(PLACES)
        for i, weather in enumerate(WEATHER):
            for j in range(2):
                # 一年里不同的日子；世界时 1 点（日本 10 点）之后先到日落，12 点（21 点）之后先到日出
                now = datetime(2026, 1 + (i * 2 + j) * 7 % 12, 5 + 7 * j, 1 if (i + j) % 2 else 12, 20, tzinfo=UTC)
                pairs.append(self.server(names[(i * 2 + j) % len(names)], now, weather))
        self.assertEqual({c["event"] for c, _ in pairs}, {"sunrise", "sunset"})
        for method in methods.METHODS:  # 案例要覆盖不同的等级，否则比对没有意义
            self.assertGreaterEqual(len({ev["guesses"][method]["ecmwf_ifs"]["grade"] for _, ev in pairs}), 2, method)
        self.compare(pairs)

    def test_missing_data_is_handled_like_the_server(self):
        now = datetime(2026, 12, 22, 1, 20, tzinfo=UTC)
        near, far = "2026-12-21T18:00", "2026-12-21T12:00"
        pairs = [
            self.server("东京", now, "高云多", missing={"visibility", "boundary_layer_height"}),
            self.server("富山", now, "高云多", down={("aod", None)}),
            self.server("东京", now, "零散", down={("ecmwf_ifs", near), ("ecmwf_ifs025", far)}),  # 最新一次运行还没有，退回上一次
            self.server("东京", now, "零散", missing={"cloud_cover_300hPa", "temperature_500hPa"}),
        ]
        out = self.compare(pairs)
        self.assertFalse(out["cases"][1]["result"]["aerosol"])
        self.assertEqual(out["cases"][2]["result"]["run_utc"], "2026-12-21T12:00:00.000Z")

    def test_errors_tell_the_visitor_what_happened(self):
        now = datetime(2026, 12, 22, 1, 20, tzinfo=UTC)
        case, _ = self.server("东京", now, "零散")

        def failing(status, reason):
            return {**case, "replies": {k: {"status": status, "body": {"error": True, "reason": reason}} for k in case["replies"]}}

        out = run_node([failing(429, "Hourly API request limit exceeded."), failing(429, "Daily API request limit exceeded."), failing(503, "x"), failing(400, "x")])
        self.assertEqual([c["error"]["kind"] for c in out["cases"]], ["limit", "limit", "network", "data"])
        self.assertIn("这一小时", out["cases"][0]["error"]["message"])
        self.assertIn("今天", out["cases"][1]["error"]["message"])

    def test_config_matches_server(self):
        out = run_node([], area=[(35.7, 139.7), (24.45, 122.95), (45.5, 141.9), (24.3, 153.98), (34.2, 129.3), (41.7, 123.4), (37.5, 127.0), (51.5, 0.0)])
        c, f = out["config"], FAMILIES["ecmwf_ifs"]
        self.assertEqual(self.cfg.models, ("ecmwf_ifs",))
        self.assertEqual((c["distances"], c["section"]), (list(self.cfg.distances_km), list(self.cfg.section_km)))
        self.assertEqual((c["nearKm"], c["farGrid"], c["aodGrid"]), (self.cfg.near_km, self.cfg.far_grid_deg, self.cfg.aod_grid_deg))
        self.assertEqual(c["levels"], list(f.levels))
        for key, model in (("near", f.near), ("far", f.levels_model)):
            m = MODELS[model]
            self.assertEqual(c[key], {"model": m.name, "cycleH": m.cycle_h, "lagH": m.lag_h, "grid": m.grid_deg})
        self.assertEqual(out["versions"], {k: v[1] for k, v in methods.METHODS.items()})
        self.assertEqual(out["area"], [True] * 5 + [False] * 3)  # 东京、与那国、稚内、南鸟岛、对马；沈阳、首尔、伦敦


if __name__ == "__main__":
    unittest.main()
