import json
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from helpers import ROOT, make_camera, make_jpeg, make_settings

from yuuyake.collector.store import FrameStore
from yuuyake.collector.windows import windows_for
from yuuyake.forecast.issue import write_archive
from yuuyake.labeling import vlm
from yuuyake.timeutil import iso_utc, parse_jst_stamp
from yuuyake.web.app import App, make_server
from yuuyake.web.auth import COOKIE, Auth, token
from yuuyake.web.repo import RAW_PATH, Repo

KEY = "aaaaaa-bbbbbb-cccccc-dddddd"
NOW = datetime(2026, 12, 13, 3, 0, tzinfo=timezone.utc)
HOST = "example.test:8082"


def scores(glow, grade, naive=0.5):
    return {"glow": glow, "grade": grade, "canvas": 0.5, "path_clear": 0.8, "view": 0.9, "naive": naive}


def guesses_v2():
    """schema 2：三种方法 × 两个气象模型（2026-12-22 以前的存档；页面只读 ECMWF）。"""
    return {
        "yuuyake": {
            "jma_msm": {"value": 0.3, "grade": 2, "canvas": 0.5, "gaps": 1.0, "path_clear": 0.8, "view": 0.9, "naive": 0.5},
            "ecmwf_ifs": {"value": 0.1, "grade": 1, "canvas": 0.4, "gaps": 0.6, "path_clear": 0.5, "view": 0.9, "naive": 0.3},
        },
        "skyglow": {
            "jma_msm": {"value": 1.3, "grade": 2, "native_grade": 3, "prob": 0.4, "canvas": 0.7, "light": 0.2, "horizon": 0.9, "purity": 0.8},
            "ecmwf_ifs": {"value": 0.5, "grade": 0, "native_grade": 1, "prob": 0.1, "canvas": 0.5, "light": 0.2, "horizon": 0.5, "purity": 0.6},
        },
        "sunsetglow": {
            "jma_msm": {"value": 1.2, "grade": 2, "duration_min": 20, "peak_min": 6, "peak_coverage": 0.4, "hue": "橙红"},
            "ecmwf_ifs": {"value": 0.2, "grade": 0, "duration_min": 4, "peak_min": 2, "peak_coverage": 0.1, "hue": "橙黄"},
        },
    }


class WebTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.settings = make_settings(self.data)
        self.fuji = make_camera()
        self.aso = make_camera(code="50302", name="阿蘇山 草千里", lat=32.88, lon=131.06, volcano_name="阿蘇山")
        store = FrameStore(self.data)
        self.day = date(2026, 12, 12)
        self.window = windows_for(self.fuji, self.day, self.settings)[1]  # 日落
        store.record_window(self.window, self.window.expected_frames(2))
        for i, minute in enumerate(self.window.frame_minutes(2)[:8]):
            stamp = minute + "00"
            store.save_frame(
                source="jma_volcam", code=self.fuji.code, camera_id=self.fuji.id, stamp=stamp, ts_utc=parse_jst_stamp(stamp),
                window=self.window, sun_elev_deg=1.0, sun_az_deg=240.0, data=make_jpeg(fill=0x10 + i), width=640, height=360,
                url="u", via="live",
            )  # fmt: skip
        store.close()
        ev_utc = iso_utc(self.window.event_utc)
        self.ev_utc = ev_utc
        # 前一天（提前 ~27 小时，旧格式 schema 1：只有本站基线 v0）和当天（提前 ~3 小时，schema 2：三种方法）各一次推测
        self.day_ahead = self.window.event_utc - timedelta(hours=27)
        write_archive(
            self.data,
            {
                "issued_utc": iso_utc(self.day_ahead),
                "created_utc": iso_utc(self.day_ahead),
                "kind": "live",
                "method": "baseline-v0",
                "models": {"jma_msm": {"run_utc": "x", "calls": 10}, "ecmwf_ifs": {"run_utc": "y", "calls": 5}},
                "attribution": "Weather data by Open-Meteo.com",
                "events": [
                    {
                        "camera_id": cam.id, "code": cam.code, "event": "sunset", "event_date": "2026-12-12", "event_utc": ev_utc,
                        "sun_az_deg": 240.0, "lead_h": 27.0,
                        "inputs": {"jma_msm": {"low": [1]}},
                        "scores": {"jma_msm": scores(0.5, 3), "ecmwf_ifs": scores(0.3, 2, naive=0.3)},
                        "ensemble": {"glow": 0.4, "grade": 2, "spread": 0.2, "p_grade_ge2": 1.0, "n_models": 2},
                    }
                    for cam in (self.fuji, self.aso)
                ],
            },
        )  # fmt: skip
        same_day = self.window.event_utc - timedelta(hours=3)
        write_archive(
            self.data,
            {
                "schema": 2,
                "methods": {"yuuyake": "baseline-v1", "skyglow": "skyglow-repro-1", "sunsetglow": "sunsetglow-repro-1"},
                "issued_utc": iso_utc(same_day),
                "created_utc": iso_utc(same_day),
                "kind": "live",
                "models": {"jma_msm": {"run_utc": "x", "calls": 50, "error": None, "feeds": {"near": {"run_utc": "x", "fallback": 0}}},
                           "ecmwf_ifs": {"run_utc": "y", "calls": 60, "error": None, "feeds": {"near": {"run_utc": "y", "fallback": 1}}}},
                "calls": 112.0,
                "attribution": "Weather data by Open-Meteo.com",
                "events": [
                    {
                        "camera_id": cam.id, "code": cam.code, "event": "sunset", "event_date": "2026-12-12", "event_utc": ev_utc,
                        "sun_az_deg": 240.0, "lead_h": 3.0, "aod": 0.1,
                        "inputs": {"jma_msm": {"low": [1]}},
                        "guesses": guesses_v2(),
                    }
                    for cam in (self.fuji, self.aso)
                ],
            },
        )  # fmt: skip
        labels = vlm.LabelStore(self.data)
        frames = [{"ts_utc": iso_utc(parse_jst_stamp(m + "00"))} for m in self.window.frame_minutes(2)[:6]]
        for cam, label in (
            (self.fuji, {"usable": True, "grade": 1, "per_frame_grade": [0, 1, 1, 0, 0, 0], "peak_frame": 1, "issues": ["other"], "confidence": "high", "notes": "faint"}),
            (self.aso, {"usable": False, "grade": 0, "per_frame_grade": [0] * 6, "peak_frame": -1, "issues": ["fog_or_cloud_at_camera"], "confidence": "high", "notes": "fog"}),
        ):  # fmt: skip
            labels.add(
                {
                    "camera_id": cam.id, "event_date": "2026-12-12", "event": "sunset", "labeler": "vlm", "model": "claude-haiku-5-5",
                    "prompt_version": vlm.PROMPT_VERSION, "frames": frames, "created_utc": "2026-12-12T14:40:00Z", "label": label,
                    "usage": {"input_tokens": 1000, "output_tokens": 200}, "cost_usd_equiv": 0.001,
                }
            )  # fmt: skip
        labels.add_run(
            {"started_utc": "2026-12-12T14:40:00Z", "finished_utc": "2026-12-12T14:45:00Z", "labeled": 2, "failed": 0, "stopped": None,
             "utilization_first": {"five_hour": 0.1, "seven_day": 0.2}, "utilization_last": {"five_hour": 0.15, "seven_day": 0.22}}
        )  # fmt: skip
        self.repo = Repo(self.settings, [self.fuji, self.aso], clock=lambda: NOW, label_model="claude-haiku-5-5")
        self.app = App(self.repo, Auth(KEY, secure=True), ROOT / "web", "rev123")

    def tearDown(self):
        self.tmp.cleanup()

    def get(self, path, **headers):
        r = self.app.handle("GET", path, {"Host": HOST, **headers})
        return r, (json.loads(r.body) if r.headers.get("Content-Type", "").startswith("application/json") else r.body)

    def post(self, path, data, cookie=None, **headers):
        h = {"Host": HOST, "Content-Type": "application/json", "Origin": f"https://{HOST}", "X-Real-IP": "1.2.3.4"}
        if cookie:
            h["Cookie"] = cookie
        h.update(headers)
        r = self.app.handle("POST", path, h, json.dumps(data).encode())
        return r, json.loads(r.body)

    def login(self):
        r, _ = self.post("/api/login", {"key": KEY})
        self.assertEqual(r.status, 200)
        return r.headers["Set-Cookie"].split(";")[0]

    # ---- 读接口 ----------------------------------------------------------------

    def test_event_payload_joins_frames_claude_and_guesses(self):
        r, ev = self.get(f"/api/event?camera={self.fuji.id}&date=2026-12-12&event=sunset")
        self.assertEqual(r.status, 200)
        self.assertEqual(len(ev["frames"]), 8)
        self.assertTrue(all(RAW_PATH.match(f["url"].lstrip("/")) for f in ev["frames"]))
        self.assertEqual(ev["claude"]["grade"], 1)
        self.assertEqual(ev["truth"], {"grade": 1, "source": "claude", "usable": True})
        da, sd = ev["guess"]["day-ahead"], ev["guess"]["same-day"]
        # 旧格式（只有本站基线）：ECMWF 2 级，实况 1 级
        self.assertEqual((da["methods"]["yuuyake.ecmwf_ifs"]["grade"], da["methods"]["yuuyake.ecmwf_ifs"]["error"]), (2, 1))
        self.assertNotIn("skyglow.ecmwf_ifs", da["methods"])
        self.assertEqual(da["methods"]["naive.ecmwf_ifs"]["grade"], 2)  # 只看 ECMWF 的云量 0.3 → 2 级
        # 新格式：三种方法
        self.assertEqual(sd["methods"]["yuuyake.ecmwf_ifs"]["error"], 0)
        self.assertEqual(sd["methods"]["skyglow.ecmwf_ifs"]["error"], -1)
        self.assertEqual((sd["methods"]["sunsetglow.ecmwf_ifs"]["value"], sd["methods"]["sunsetglow.ecmwf_ifs"]["grade"]), (0.2, 0))
        # 旧存档里的 MSM 和平均不发给前端
        self.assertEqual({k.split(".")[-1] for k in sd["methods"]}, {"ecmwf_ifs", "calibrated"})
        self.assertTrue(da["methods"]["calibrated"]["placeholder"])
        self.assertEqual(len(ev["guesses"]), 2)
        self.assertEqual(ev["methods"]["default"], "yuuyake.ecmwf_ifs")
        self.assertEqual([m["key"] for m in ev["methods"]["models"]], ["ecmwf_ifs"])
        self.assertEqual([m["key"] for m in ev["methods"]["methods"]], ["yuuyake", "skyglow", "sunsetglow"])
        # 不把云量输入发给前端
        self.assertNotIn("inputs", json.dumps(ev))

    def test_unusable_has_no_truth_and_review_lists_all_cameras(self):
        _, rv = self.get("/api/review?date=2026-12-12&event=sunset")
        by = {c["camera_id"]: c for c in rv["cameras"]}
        self.assertEqual(by[self.aso.id]["truth"], {"grade": None, "source": "claude", "usable": False})
        self.assertEqual(by[self.fuji.id]["frames"], 8)
        _, dates = self.get("/api/dates")
        self.assertEqual(dates["dates"][0]["date"], "2026-12-12")
        self.assertEqual(dates["dates"][0]["sunset"], {"frames": 8, "labeled": 2, "guessed": 2})
        _, cams = self.get("/api/cameras")
        fuji = next(c for c in cams["cameras"] if c["id"] == self.fuji.id)
        self.assertEqual((fuji["labeled"], fuji["usable_rate"], fuji["mae"]), (1, 1.0, 1.0))
        self.assertIn("methods", rv)

    def test_guess_groups_latest_issue(self):
        _, g = self.get("/api/guess")
        self.assertEqual(len(g["groups"]), 1)
        grp = g["groups"][0]
        self.assertEqual((grp["event_date"], grp["event"], grp["upcoming"]), ("2026-12-12", "sunset", False))
        self.assertEqual({e["values"]["yuuyake.ecmwf_ifs"][1] for e in grp["events"]}, {1})
        ev = grp["events"][0]
        self.assertEqual(ev["values"]["skyglow.ecmwf_ifs"], [0.5, 0])
        self.assertEqual(set(ev["values"]), {"yuuyake.ecmwf_ifs", "skyglow.ecmwf_ifs", "sunsetglow.ecmwf_ifs", "naive.ecmwf_ifs"})
        self.assertEqual(ev["extras"]["yuuyake.ecmwf_ifs"]["gaps"], 0.6)
        self.assertEqual(ev["extras"]["sunsetglow.ecmwf_ifs"]["hue"], "橙黄")
        self.assertEqual(set(ev["extras"]), {"yuuyake.ecmwf_ifs", "skyglow.ecmwf_ifs", "sunsetglow.ecmwf_ifs"})
        self.assertNotIn("native_grade", json.dumps(g))
        self.assertEqual(g["models"]["ecmwf_ifs"]["fallback"], 1)
        self.assertEqual(g["versions"]["sunsetglow"], "sunsetglow-repro-1")
        self.assertEqual(g["next_issue_utc"], "2026-12-13T04:00:00Z")  # 13:00 JST
        self.assertNotIn("inputs", json.dumps(g))

    def test_board(self):
        _, b = self.get("/api/board")
        acc = b["accuracy"]["day-ahead"]
        by = {m["key"]: m for m in acc["methods"]}
        self.assertEqual((acc["n"], acc["enough"], by["yuuyake.ecmwf_ifs"]["n"], by["yuuyake.ecmwf_ifs"]["mae"], by["yuuyake.ecmwf_ifs"]["bias"]), (1, False, 1, 1.0, 1.0))
        self.assertEqual((by["yuuyake.ecmwf_ifs"]["name"], by["skyglow.ecmwf_ifs"]["n"]), ("本站基线", 0))
        self.assertEqual(len(acc["methods"]), 3 + 2)
        self.assertTrue(by["calibrated"]["placeholder"])
        same = {m["key"]: m for m in b["accuracy"]["same-day"]["methods"]}
        self.assertEqual((same["skyglow.ecmwf_ifs"]["n"], same["skyglow.ecmwf_ifs"]["mae"]), (1, 1.0))
        self.assertEqual(b["method_meta"]["naive"]["key"], "naive.ecmwf_ifs")
        self.assertEqual(b["quota"]["days"][0]["events"], 2)
        self.assertEqual(b["quota"]["days"][0]["seven_day_delta"], 0.02)
        self.assertEqual(b["quota"]["latest_run"]["labeled"], 2)
        day = b["health"]["days"][0]
        self.assertEqual((day["date"], day["frames"], day["events_labeled"]), ("2026-12-12", 8, 2))
        self.assertEqual(b["health"]["purge"]["delete_on"], "2027-01-11")
        self.assertEqual([(m["key"], m["method"], m["issues"]) for m in b["methods"]], [
            ("yuuyake", "baseline-v0", 1), ("yuuyake", "baseline-v1", 1), ("skyglow", "skyglow-repro-1", 1), ("sunsetglow", "sunsetglow-repro-1", 1),
        ])  # fmt: skip

    def test_redo_archive_replaces_original_issue(self):
        """同一发布时刻的重做存档（.redo.json.gz）优先于原始存档，推测次数不变。"""
        redo = {
            "schema": 2,
            "methods": {"yuuyake": "baseline-v1"},
            "issued_utc": iso_utc(self.day_ahead),
            "created_utc": iso_utc(NOW),
            "kind": "live",
            "models": {},
            "calls": 0.0,
            "attribution": "Weather data by Open-Meteo.com",
            "events": [
                {"camera_id": self.fuji.id, "code": self.fuji.code, "event": "sunset", "event_date": "2026-12-12", "event_utc": self.ev_utc,
                 "sun_az_deg": 240.0, "lead_h": 27.0, "guesses": {"yuuyake": {"ecmwf_ifs": {"value": 0.05, "grade": 0}}}}
            ],
        }  # fmt: skip
        write_archive(self.data, redo, redo=True)
        _, ev = self.get(f"/api/event?camera={self.fuji.id}&date=2026-12-12&event=sunset")
        self.assertEqual(len(ev["guesses"]), 2)
        self.assertEqual(ev["guess"]["day-ahead"]["methods"]["yuuyake.ecmwf_ifs"]["grade"], 0)
        _, b = self.get("/api/board")
        self.assertTrue(b["health"]["issues"][0]["redo"])

    def test_bad_params(self):
        for path in ("/api/review?date=2026-02-30&event=sunset", "/api/review?date=2026-12-12&event=noon", "/api/event?camera=x&date=bad&event=sunset"):
            self.assertEqual(self.get(path)[0].status, 400, path)
        self.assertEqual(self.get("/api/camera?id=nope")[0].status, 404)
        self.assertEqual(self.get("/api/nope")[0].status, 404)

    # ---- 原图与静态文件 ----------------------------------------------------------

    def test_raw_images_and_traversal(self):
        _, ev = self.get(f"/api/event?camera={self.fuji.id}&date=2026-12-12&event=sunset")
        r, body = self.get(ev["frames"][0]["url"])
        self.assertEqual((r.status, r.headers["Content-Type"]), (200, "image/jpeg"))
        self.assertTrue(body.startswith(b"\xff\xd8"))
        self.assertIn("immutable", r.headers["Cache-Control"])
        for bad in ("/raw/../index/frames.sqlite", "/raw/jma_volcam/20261212/31401/../../../../index/frames.sqlite", "/index/frames.sqlite"):
            self.assertEqual(self.get(bad)[0].status, 404, bad)
        (self.data / ev["frames"][0]["url"].lstrip("/")).unlink()  # 原图删除后
        self.assertEqual(self.get(ev["frames"][0]["url"])[0].status, 404)

    def test_static_files_and_headers(self):
        r, body = self.get("/")
        self.assertEqual(r.status, 200)
        self.assertIn(b"?v=rev123", body)
        self.assertNotIn(b"{{REV}}", body)
        for k in ("Content-Security-Policy", "X-Content-Type-Options", "Referrer-Policy", "X-Frame-Options"):
            self.assertIn(k, r.headers)
        csp = r.headers["Content-Security-Policy"]
        self.assertIn("https://cyberjapandata.gsi.go.jp", csp)
        # 点地图推测由浏览器直接取数：point.js 用到的地址都要放行，此外不放行别的
        urls = re.findall(r'"(https://[^/"]+)/', (ROOT / "web/js/point.js").read_text(encoding="utf-8"))
        connect = next(d.split()[1:] for d in csp.split("; ") if d.startswith("connect-src"))
        self.assertEqual(sorted(connect), sorted(["'self'", *urls]))
        self.assertEqual(self.get("/", **{"If-None-Match": r.headers["ETag"]})[0].status, 304)
        r, _ = self.get("/js/main.js", **{"Accept-Encoding": "gzip"})
        self.assertEqual((r.status, r.headers["Content-Encoding"]), (200, "gzip"))
        for bad in ("/../src/yuuyake/cli.py", "/.git/config", "/js/../../AGENTS.md"):
            self.assertEqual(self.get(bad)[0].status, 404, bad)

    # ---- 登录 -------------------------------------------------------------------

    def test_login_cookie_and_rate_limit(self):
        r, body = self.post("/api/login", {"key": "wrong"})
        self.assertEqual((r.status, body["error"]), (401, "访问密钥不正确"))
        cookie = self.login()
        r, _ = self.post("/api/login", {"key": KEY})
        attrs = r.headers["Set-Cookie"]
        for part in ("HttpOnly", "SameSite=Lax", "Secure", "Max-Age=31536000", "Path=/"):
            self.assertIn(part, attrs)
        self.assertEqual(cookie, f"{COOKIE}={token(KEY)}")
        self.assertNotIn(KEY, attrs)
        _, meta = self.get("/api/meta", Cookie=cookie)
        self.assertTrue(meta["logged_in"])
        self.assertFalse(self.get("/api/meta", Cookie=f"{COOKIE}={token('other')}")[1]["logged_in"])
        for _ in range(5):
            self.post("/api/login", {"key": "wrong"}, **{"X-Real-IP": "9.9.9.9"})
        r, body = self.post("/api/login", {"key": KEY}, **{"X-Real-IP": "9.9.9.9"})
        self.assertEqual(r.status, 429)
        self.assertEqual(self.post("/api/login", {"key": KEY})[0].status, 200)  # 其他 IP 不受影响
        r, _ = self.post("/api/logout", {})
        self.assertIn("Max-Age=0", r.headers["Set-Cookie"])

    def test_rate_limit_window_expires(self):
        t = [0.0]
        auth = Auth(KEY, clock=lambda: t[0])
        for _ in range(5):
            auth.login("ip", "bad")
        self.assertEqual(auth.login("ip", KEY)[0], 429)
        t[0] = 601
        self.assertEqual(auth.login("ip", KEY)[0], 200)

    def test_no_key_disables_login(self):
        app = App(self.repo, Auth(None), ROOT / "web")
        r = app.handle("POST", "/api/login", {"Content-Type": "application/json", "Host": HOST}, b'{"key": ""}')
        self.assertEqual(r.status, 503)
        self.assertFalse(json.loads(app.handle("GET", "/api/meta", {}).body)["login_enabled"])

    # ---- 写接口 -----------------------------------------------------------------

    def test_human_label_overrides_claude(self):
        payload = {"camera": self.fuji.id, "date": "2026-12-12", "event": "sunset", "grade": 3, "notes": "粉色"}
        self.assertEqual(self.post("/api/label", payload)[0].status, 401)
        cookie = self.login()
        self.assertEqual(self.post("/api/label", payload, cookie, **{"Content-Type": "text/plain"})[0].status, 415)
        self.assertEqual(self.post("/api/label", payload, cookie, Origin="https://evil.test")[0].status, 403)
        self.assertEqual(self.post("/api/label", payload, cookie, Origin="https://example.test:8081")[0].status, 403)
        self.assertEqual(self.post("/api/label", {**payload, "grade": 5}, cookie)[0].status, 400)
        self.assertEqual(self.post("/api/label", {**payload, "grade": True}, cookie)[0].status, 400)
        self.assertEqual(self.post("/api/label", {**payload, "camera": "jma_volcam:0"}, cookie)[0].status, 400)
        r, body = self.post("/api/label", payload, cookie)
        self.assertEqual(r.status, 200)
        rec = json.loads((self.data / "labels" / "human" / "20261212.jsonl").read_text(encoding="utf-8"))
        self.assertEqual((rec["grade"], rec["labeler"], rec["notes"]), (3, "human", "粉色"))
        _, ev = self.get(f"/api/event?camera={self.fuji.id}&date=2026-12-12&event=sunset")
        self.assertEqual(ev["truth"], {"grade": 3, "source": "human", "usable": True})
        self.assertEqual(ev["guess"]["day-ahead"]["methods"]["yuuyake.ecmwf_ifs"]["error"], -1)
        _, b = self.get("/api/board")
        self.assertEqual((b["agreement"]["pairs"], b["agreement"]["matrix"][3][1]), (1, 1))
        self.assertEqual(b["agreement"]["disagreements"][0]["human"], 3)
        # 「看不清」也可以标
        self.post("/api/label", {**payload, "grade": None, "usable": False}, cookie)
        _, ev = self.get(f"/api/event?camera={self.fuji.id}&date=2026-12-12&event=sunset")
        self.assertEqual(ev["truth"], {"grade": None, "source": "human", "usable": False})

    def test_camera_profile_excludes_unless_flag(self):
        with (self.data / "labels" / "vlm" / "profiles.jsonl").open("w", encoding="utf-8") as f:
            f.write(json.dumps({"camera_id": self.fuji.id, "profile": {"sky_pct": 8, "view": "telephoto", "image_quality": "fair", "horizon_visible": False, "notes": "crater"}}) + "\n")
            # 置信度 low：不下结论，照常参与，网页上不展示猜测值
            f.write(json.dumps({"camera_id": self.aso.id, "profile": {"sky_pct": 0, "view": "telephoto", "image_quality": "poor", "horizon_visible": False, "confidence": "low", "notes": "all fog"}}) + "\n")
        _, b = self.get("/api/board")
        self.assertEqual(b["accuracy"]["day-ahead"]["n"], 0)
        _, cams = self.get("/api/cameras")
        fuji = next(c for c in cams["cameras"] if c["id"] == self.fuji.id)
        self.assertEqual((fuji["include"], fuji["include_manual"]), (False, False))
        self.assertEqual((fuji["profile"]["sky_pct"], fuji["profile"]["reasons"]), (8, ["little_sky", "telephoto"]))
        aso = next(c for c in cams["cameras"] if c["id"] == self.aso.id)
        self.assertEqual((aso["include"], aso["profile"]["unsure"], aso["profile"]["eligible"]), (True, True, None))
        self.assertNotIn("sky_pct", aso["profile"])
        cookie = self.login()
        self.post("/api/camera-flag", {"camera": self.fuji.id, "include": True, "note": ""}, cookie)
        self.repo._board_cache = None
        _, b = self.get("/api/board")
        self.assertEqual(b["accuracy"]["day-ahead"]["n"], 1)
        _, cams = self.get("/api/cameras")
        self.assertTrue(next(c for c in cams["cameras"] if c["id"] == self.fuji.id)["include_manual"])

    def test_event_payload_v2_label_fields(self):
        labels = vlm.LabelStore(self.data)
        label = {"usable": True, "grade": 2, "per_frame_grade": [0, 2, 1, 0, 0, 0], "peak_frame": 1, "issues": ["haze_or_poor_visibility"],
                 "colored_cloud_pct": 20, "color_intensity": 2, "cloud_cover_pct": 60, "cloud_types": [], "terrain_alpenglow": False,
                 "confidence": "medium", "notes": "pink altocumulus"}  # fmt: skip
        labels.add({"camera_id": self.fuji.id, "event_date": "2026-12-12", "event": "sunset", "model": "claude-haiku-5-5",
                    "prompt_version": "glow-rubric-v2", "frames": [], "created_utc": "2026-12-13T14:40:00Z", "label": label,
                    "fixes": ["grade 1 -> 2 (max of per_frame_grade)"]})  # fmt: skip
        _, d = self.get(f"/api/event?camera={self.fuji.id}&date=2026-12-12&event=sunset")
        c = d["claude"]
        self.assertEqual((c["grade"], c["colored_cloud_pct"], c["cloud_cover_pct"], c["prompt_version"]), (2, 20, 60, "glow-rubric-v2"))
        self.assertEqual(c["fixes"], ["grade 1 -> 2 (max of per_frame_grade)"])
        self.assertNotIn("colored_cloud_share", c)
        self.assertEqual(d["truth"]["grade"], 2)  # 重标后以后写的为准

    def test_camera_flag_excludes_from_accuracy(self):
        cookie = self.login()
        r, _ = self.post("/api/camera-flag", {"camera": self.fuji.id, "include": False, "note": "朝向不对"}, cookie)
        self.assertEqual(r.status, 200)
        self.assertEqual(self.post("/api/camera-flag", {"camera": self.fuji.id, "include": "no"}, cookie)[0].status, 400)
        self.repo._board_cache = None
        _, b = self.get("/api/board")
        self.assertEqual(b["accuracy"]["day-ahead"]["n"], 0)
        _, cams = self.get("/api/cameras")
        self.assertFalse(next(c for c in cams["cameras"] if c["id"] == self.fuji.id)["include"])

    # ---- 真实的 HTTP 往返（只在本机回环） ------------------------------------------

    def test_http_roundtrip(self):
        httpd = make_server(self.app, "127.0.0.1", 0)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            with urllib.request.urlopen(f"{base}/api/health", timeout=5) as r:
                self.assertEqual(json.loads(r.read())["ok"], True)
            req = urllib.request.Request(f"{base}/api/login", data=b'{"key":"x"}', headers={"Content-Type": "application/json"}, method="POST")
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(cm.exception.code, 401)
            cm.exception.close()
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
