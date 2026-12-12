import json
import tempfile
import unittest
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

from helpers import (
    FakeClient,
    jpeg_response,
    listing_html,
    make_camera,
    make_jpeg,
    make_settings,
)

from yuuyake.collector.backfill import backfill
from yuuyake.collector.health import make_server
from yuuyake.collector.service import Collector, _next_tick
from yuuyake.collector.stats import storage_report
from yuuyake.collector.status import Status
from yuuyake.collector.store import FrameStore
from yuuyake.collector.windows import WindowPlanner, windows_for
from yuuyake.settings import load_settings
from yuuyake.sources.jma_volcam import image_url
from yuuyake.timeutil import JST, to_jst_stamp

DAY = date(2026, 12, 12)


def _stamps(start, end, seconds="00"):
    """start..end（UTC）之间每个偶数分钟的 JST 文件名时间戳。"""
    t = start.astimezone(JST).replace(second=0, microsecond=0)
    if t < start:
        t += timedelta(minutes=1)
    if t.minute % 2:
        t += timedelta(minutes=1)
    out = []
    while t <= end:
        out.append(to_jst_stamp(t)[:12] + seconds)
        t += timedelta(minutes=2)
    return out


class TempDataMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self.settings = make_settings(self.data)
        self.cam = make_camera()
        self.store = FrameStore(self.data)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()


class WindowsTest(TempDataMixin, unittest.TestCase):
    def test_two_windows_around_events(self):
        ws = windows_for(self.cam, DAY, self.settings)
        self.assertEqual([w.event for w in ws], ["sunrise", "sunset"])
        sr, ss = ws
        self.assertEqual((sr.event_utc - sr.start_utc), timedelta(minutes=20))
        self.assertEqual((sr.end_utc - sr.event_utc), timedelta(minutes=15))
        self.assertEqual((ss.event_utc - ss.start_utc), timedelta(minutes=20))
        self.assertEqual((ss.end_utc - ss.event_utc), timedelta(minutes=15))
        self.assertEqual(ss.poll_end_utc - ss.end_utc, timedelta(minutes=15))
        self.assertIn(sr.expected_frames(2), (17, 18))  # 35 分钟窗口，取决于起点是否落在偶数分钟
        # 富士山麓 12 月日落约 16:32 JST
        self.assertEqual(ss.event_utc.astimezone(JST).strftime("%H"), "16")

    def test_planner_active_and_next(self):
        planner = WindowPlanner([self.cam], self.settings)
        ss = windows_for(self.cam, DAY, self.settings)[1]
        self.assertEqual(len(planner.active(ss.event_utc)), 1)
        self.assertEqual(len(planner.active(ss.poll_end_utc + timedelta(minutes=1))), 0)
        noon = ss.event_utc.replace(hour=3)  # 12:00 JST
        self.assertEqual(planner.next_start(noon), ss.start_utc)

    def test_expected_minutes_even_and_inside(self):
        w = windows_for(self.cam, DAY, self.settings)[1]
        mins = w.frame_minutes(2)
        self.assertTrue(all(int(m[-2:]) % 2 == 0 for m in mins))
        self.assertEqual(len(mins), w.expected_frames(2))
        self.assertTrue(w.contains(solar_ts(mins[0] + "00")) and w.contains(solar_ts(mins[-1] + "00")))

    def test_next_tick(self):
        t = windows_for(self.cam, DAY, self.settings)[1].event_utc.replace(second=30)
        nxt = _next_tick(t, 60, 20)
        self.assertEqual(nxt.second, 20)
        self.assertGreater(nxt, t)
        self.assertLessEqual((nxt - t).total_seconds(), 60)


class CycleTest(TempDataMixin, unittest.TestCase):
    def _routes(self, stamps, skip=()):
        routes = {}
        for i, s in enumerate(stamps):
            if s in skip:
                continue
            routes[image_url(self.cam.image_dir, s)] = jpeg_response("", make_jpeg(fill=i % 250))
        return routes

    def test_cycle_saves_window_frames_once(self):
        ss = windows_for(self.cam, DAY, self.settings)[1]
        now = ss.event_utc - timedelta(minutes=10)
        listed = _stamps(now - timedelta(minutes=58), now)  # 列表覆盖最近 1 小时
        in_window = [s for s in listed if ss.start_utc <= solar_ts(s) <= ss.end_utc]
        missing = in_window[3]
        routes = self._routes(listed, skip={missing})
        routes[self.cam.page_url] = lambda url: _html(url, listing_html(self.cam.image_dir, listed))
        client = FakeClient(routes)
        status = Status(self.settings)
        col = Collector(self.settings, [self.cam], client, self.store, status)
        try:
            r1 = col.run_cycle(now)
            self.assertEqual(r1.active_windows, 1)
            self.assertEqual(r1.listings_ok, 1)
            self.assertEqual(r1.frames_new, len(in_window) - 1)
            self.assertEqual(r1.frames_invalid, 1)  # 占位图不入库
            for s in in_window:
                path = self.data / FrameStore.relative_path("jma_volcam", self.cam.code, s)
                self.assertEqual(path.exists(), s != missing, s)
            r2 = col.run_cycle(now + timedelta(minutes=1))
            self.assertEqual(r2.frames_new, 0)
            with self.assertLogs("yuuyake.collector.service", "WARNING") as logs:
                col.run_cycle(now + timedelta(minutes=2))  # 第 3 次仍是占位图，记警告
            self.assertIn("invalid after 3 attempts", logs.output[0])
            calls_before = len(client.calls)
            col.run_cycle(now + timedelta(minutes=3))  # 第 4 轮不再重试那张占位图
            self.assertEqual(len(client.calls) - calls_before, 1)
        finally:
            col.close()
        rows = self.store.query("SELECT event, via, width, height, minutes_from_event FROM frames ORDER BY ts_utc")
        self.assertEqual(len(rows), len(in_window) - 1)
        self.assertTrue(all(r[0] == "sunset" and r[1] == "live" and r[2:4] == (640, 360) for r in rows))
        self.assertTrue(all(-20.0 <= r[4] <= 15.0 for r in rows))
        self.assertEqual(self.store.query("SELECT COUNT(*) FROM windows")[0][0], 1)

    def test_listing_failure_reported(self):
        ss = windows_for(self.cam, DAY, self.settings)[1]
        status = Status(self.settings)
        col = Collector(self.settings, [self.cam], FakeClient(), self.store, status)
        try:
            r = col.run_cycle(ss.event_utc)
        finally:
            col.close()
        self.assertEqual((r.listings_ok, r.listings_failed), (0, 1))
        self.assertIn("HTTP 404", r.errors[0])

    def test_identical_frames_flagged(self):
        ss = windows_for(self.cam, DAY, self.settings)[1]
        listed = _stamps(ss.event_utc - timedelta(minutes=4), ss.event_utc)
        same = make_jpeg(fill=7)
        routes = {image_url(self.cam.image_dir, s): jpeg_response("", same) for s in listed}
        routes[self.cam.page_url] = lambda url: _html(url, listing_html(self.cam.image_dir, listed))
        col = Collector(self.settings, [self.cam], FakeClient(routes), self.store, Status(self.settings))
        try:
            col.run_cycle(ss.event_utc)
        finally:
            col.close()
        flags = [r[0] for r in self.store.query("SELECT same_as_prev FROM frames ORDER BY ts_utc")]
        self.assertEqual(flags[0], 0)
        self.assertTrue(all(f == 1 for f in flags[1:]))

    def test_disk_guard_pauses(self):
        settings = make_settings(self.data, min_free_gb=1e9)
        status = Status(settings)
        col = Collector(settings, [self.cam], FakeClient(), self.store, status)
        try:
            r = col.run_cycle(windows_for(self.cam, DAY, settings)[1].event_utc)
        finally:
            col.close()
        self.assertIsNotNone(r.paused_reason)
        self.assertEqual(r.active_windows, 0)
        ok, body = status.health()
        self.assertFalse(ok)


class BackfillTest(TempDataMixin, unittest.TestCase):
    def test_fills_missing_with_camera_seconds(self):
        cam = make_camera(frame_seconds=("01",))
        ss = windows_for(cam, DAY, self.settings)[1]
        stamps = _stamps(ss.start_utc, ss.end_utc, seconds="01")
        routes = {image_url(cam.image_dir, s): jpeg_response("", make_jpeg(fill=i % 250)) for i, s in enumerate(stamps)}
        client = FakeClient(routes)
        now = ss.poll_end_utc + timedelta(hours=1)
        summary = backfill(self.settings, [cam], client, self.store, [DAY], events=["sunset"], now=now)
        self.assertEqual(summary["frames_saved"], len(stamps))
        self.assertEqual(summary["frames_missing"], 0)
        # 再跑一次：窗口已完整，不发请求
        n = len(client.calls)
        summary2 = backfill(self.settings, [cam], client, self.store, [DAY], events=["sunset"], now=now)
        self.assertEqual(summary2["windows_complete"], 1)
        self.assertEqual(len(client.calls), n)
        via = {r[0] for r in self.store.query("SELECT via FROM frames")}
        self.assertEqual(via, {"backfill"})

    def test_gives_up_on_dead_camera(self):
        cam = make_camera(frame_seconds=("00",))
        ss = windows_for(cam, DAY, self.settings)[1]
        client = FakeClient()
        summary = backfill(
            self.settings, [cam], client, self.store, [DAY], events=["sunset"], now=ss.poll_end_utc + timedelta(hours=1)
        )
        self.assertEqual(summary["windows_gave_up"], 1)
        self.assertEqual(summary["frames_saved"], 0)
        self.assertLessEqual(len(client.calls), 5 * 2)  # max_misses × 候选秒位（00、01）

    def test_skips_live_and_expired_windows(self):
        ss = windows_for(self.cam, DAY, self.settings)[1]
        client = FakeClient()
        s1 = backfill(self.settings, [self.cam], client, self.store, [DAY], events=["sunset"], now=ss.event_utc)
        self.assertEqual(s1["windows_skipped_live"], 1)
        s2 = backfill(self.settings, [self.cam], client, self.store, [DAY], now=ss.event_utc + timedelta(days=9))
        self.assertEqual(s2["windows_expired"], 2)
        self.assertEqual(client.calls, [])


class HealthAndStatsTest(TempDataMixin, unittest.TestCase):
    def test_health_endpoint(self):
        status = Status(self.settings)
        status.heartbeat()
        status.check_disk()
        server = make_server(status, "127.0.0.1", 0)
        import threading

        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue(json.loads(resp.read())["ok"])
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=5) as resp:
                self.assertEqual(json.loads(resp.read())["service"], "yuuyake-collector")
            status.paused_reason = "disk"
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5)
            self.assertEqual(ctx.exception.code, 503)
            ctx.exception.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_upstream_failures_turn_health_red(self):
        status = Status(self.settings)
        status.heartbeat()
        for _ in range(5):
            status.record_cycle({"active_windows": 3, "listings_ok": 0, "listings_failed": 3})
        ok, body = status.health()
        self.assertFalse(ok)
        self.assertIn("上游", body["problems"][0])

    def test_storage_report_projection(self):
        report = storage_report(self.store, self.settings, [self.cam])
        self.assertEqual(report["frames"], 0)
        proj = report["projection"]
        self.assertTrue(34 <= proj["expected_frames_per_day"] <= 36)
        self.assertEqual(proj["raw_retention_days"], 30)
        # 稳态原图 = 每天实得帧 × 30 天 × 每帧占用
        expected = proj["frames_per_day_at_availability"] * 30 * proj["bytes_per_frame_on_disk"] / 1e9
        self.assertAlmostEqual(proj["raw_steady_state_gb"], expected, places=2)


class RetentionTest(TempDataMixin, unittest.TestCase):
    def _save(self, stamp):
        from yuuyake.timeutil import parse_jst_stamp

        day = date(int(stamp[:4]), int(stamp[4:6]), int(stamp[6:8]))
        w = windows_for(self.cam, day, self.settings)[1]
        self.store.save_frame(
            source="jma_volcam", code=self.cam.code, camera_id=self.cam.id, stamp=stamp, ts_utc=parse_jst_stamp(stamp),
            window=w, sun_elev_deg=0.0, sun_az_deg=240.0, data=make_jpeg(fill=int(stamp[6:8])), width=640, height=360,
            url="u", via="live",
        )

    def test_keeps_last_n_dates_and_marks_index(self):
        for d in ("20261110", "20261112", "20261113", "20261211", "20261212"):
            self._save(d + "163000")
        today = date(2026, 12, 12)
        dry = self.store.purge_raw(30, today, dry_run=True)
        self.assertEqual(dry.cutoff_date, "2026-11-13")  # 保留 11-13 … 12-12 共 30 天
        self.assertEqual(dry.dirs, ["jma_volcam/20261110", "jma_volcam/20261112"])
        self.assertEqual(dry.rows_marked, 2)
        self.assertTrue((self.data / "raw/jma_volcam/20261110").exists())  # 演练不删

        res = self.store.purge_raw(30, today)
        self.assertEqual(res.files, 2)
        self.assertFalse((self.data / "raw/jma_volcam/20261110").exists())
        self.assertTrue((self.data / "raw/jma_volcam/20261113").exists())
        rows = self.store.query("SELECT event_date, purged_utc IS NOT NULL FROM frames ORDER BY event_date")
        self.assertEqual([r[1] for r in rows], [1, 1, 0, 0, 0])  # 索引行保留，只标记
        again = self.store.purge_raw(30, today)
        self.assertEqual((again.dirs, again.rows_marked), ([], 0))
        # 已删除的帧在索引里仍算「已知」
        w = windows_for(self.cam, date(2026, 11, 10), self.settings)[1]
        self.assertEqual(self.store.known_stamps(self.cam.id, w.start_utc, w.end_utc), {"20261110163000"})

    def test_purge_only_touches_raw(self):
        (self.data / "derived" / "glowindex").mkdir(parents=True)
        keep = self.data / "derived" / "glowindex" / "20261101.json"
        keep.write_text("{}", encoding="utf-8")
        self._save("20261101163000")
        self.store.purge_raw(30, date(2026, 12, 12))
        self.assertTrue(keep.exists())

    def test_migrates_v1_index(self):
        import sqlite3

        self.store.close()
        db = self.data / "index" / "frames.sqlite"
        db.unlink()
        conn = sqlite3.connect(db)
        conn.executescript(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "INSERT INTO meta VALUES ('schema_version', '1');"
            "CREATE TABLE frames (camera_id TEXT NOT NULL, ts_utc TEXT NOT NULL, stamp TEXT NOT NULL, source TEXT NOT NULL,"
            " code TEXT NOT NULL, event TEXT NOT NULL, event_date TEXT NOT NULL, minutes_from_event REAL NOT NULL,"
            " sun_elev_deg REAL NOT NULL, sun_az_deg REAL NOT NULL, path TEXT NOT NULL, bytes INTEGER NOT NULL,"
            " sha256 TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL, same_as_prev INTEGER NOT NULL DEFAULT 0,"
            " url TEXT NOT NULL, fetched_utc TEXT NOT NULL, via TEXT NOT NULL, PRIMARY KEY (camera_id, ts_utc));"
        )
        conn.close()
        self.store = FrameStore(self.data)
        cols = {r[1] for r in self.store.query("PRAGMA table_info(frames)")}
        self.assertIn("purged_utc", cols)
        self.assertEqual(self.store.query("SELECT value FROM meta WHERE key = 'schema_version'")[0][0], "2")
        self._save("20261212163000")
        self.assertEqual(self.store.query("SELECT COUNT(*) FROM frames WHERE purged_utc IS NULL")[0][0], 1)


class SettingsTest(unittest.TestCase):
    def test_toml_and_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "c.toml"
            cfg.write_text(
                "[collector]\npoll_interval_s = 30\n[windows.sunset]\nbefore_min = 10\n[cameras]\ninclude = [31401]\n",
                encoding="utf-8",
            )
            s = load_settings(cfg, env={"YUUYAKE_DATA_DIR": tmp, "YUUYAKE_HEALTH_PORT": "9999"})
        self.assertEqual(s.poll_interval_s, 30)
        self.assertEqual((s.sunset.before_min, s.sunset.after_min), (10, 15))
        self.assertEqual(s.include, ["31401"])
        self.assertEqual(s.health_port, 9999)
        self.assertEqual(str(s.data_dir), tmp)

    def test_repository_config_loads(self):
        s = load_settings(env={})
        self.assertEqual(s.poll_interval_s, 60)
        self.assertEqual((s.sunrise.before_min, s.sunrise.after_min, s.sunset.before_min, s.sunset.after_min), (20, 15, 20, 15))
        self.assertEqual(s.raw_retention_days, 30)
        self.assertTrue(s.catalog_path("jma_volcam").exists())


def solar_ts(stamp):
    from yuuyake.timeutil import parse_jst_stamp

    return parse_jst_stamp(stamp)


def _html(url, html):
    from helpers import html_response

    return html_response(url, html)


if __name__ == "__main__":
    unittest.main()
