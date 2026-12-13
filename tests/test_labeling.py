import base64
import json
import tempfile
import unittest
from datetime import date, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from helpers import ROOT, make_camera, make_jpeg, make_settings

from yuuyake.collector.store import FrameStore
from yuuyake.collector.windows import windows_for
from yuuyake.labeling import vlm
from yuuyake.timeutil import parse_jst_stamp

UTC = timezone.utc


def stream(label=None, *, utilization=0.1, status="allowed", result=None):
    """模拟 claude -p --output-format stream-json 的输出。"""
    lines = [
        {"type": "system", "subtype": "init", "model": "claude-haiku-5-5", "tools": ["StructuredOutput"]},
        {"type": "assistant", "message": {"content": []}},
        {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": status,
                "rateLimitType": "five_hour",
                "unifiedWindows": {"five_hour": {"utilization": utilization}, "seven_day": {"utilization": utilization / 2}},
            },
        },
    ]
    if result is None:
        result = {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": json.dumps(label),
            "structured_output": label,
            "total_cost_usd": 0.0012,
            "usage": {"input_tokens": 2500, "output_tokens": 400, "cache_read_input_tokens": 0},
            "modelUsage": {"claude-haiku-5-5": {}},
        }
    lines.append(result)
    return "\n".join(json.dumps(x) for x in lines) + "\n"


class FakeRun:
    """替代 subprocess.run：记录参数，按顺序返回预设的输出。"""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        out = self.outputs.pop(0) if len(self.outputs) > 1 else self.outputs[0]
        if isinstance(out, BaseException):
            raise out
        return SimpleNamespace(stdout=out, stderr="", returncode=0)


LABEL = {
    "usable": True,
    "issues": [],
    "sky_visible": "half",
    "sun_side_visible": True,
    "grade": 3,
    "per_frame_grade": [0, 1, 3, 3, 2, 1],
    "peak_frame": 2,
    "colored_cloud_share": "30-60%",
    "cloud_types": ["mid_altocumulus_altostratus"],
    "terrain_alpenglow": False,
    "confidence": "medium",
    "notes": "Altocumulus lit orange over the western half.",
}


class LabelingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.settings = make_settings(self.data)
        self.store = FrameStore(self.data)
        self.cam = make_camera()
        self.day = date(2026, 12, 12)
        self.window = windows_for(self.cam, self.day, self.settings)[1]  # 日落
        self.store.record_window(self.window, self.window.expected_frames(2))
        self.cfg = vlm.LabelConfig()
        self.after = self.window.end_utc + timedelta(minutes=30)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def _frames(self, n, frozen=()):
        stamps = self.window.frame_minutes(2)[:n]
        for i, minute in enumerate(stamps):
            stamp = minute + "01"
            data = make_jpeg(fill=0x55 if i in frozen else 0x10 + i)
            if i in frozen:  # 与上一帧字节相同 → same_as_prev
                data = make_jpeg(fill=0x10 + i - 1)
            self.store.save_frame(
                source="jma_volcam",
                code=self.cam.code,
                camera_id=self.cam.id,
                stamp=stamp,
                ts_utc=parse_jst_stamp(stamp),
                window=self.window,
                sun_elev_deg=1.0,
                sun_az_deg=240.0,
                data=data,
                width=640,
                height=360,
                url="u",
                via="live",
            )

    def test_pick_evenly(self):
        self.assertEqual(vlm.pick_evenly(list(range(18)), 6), [0, 3, 7, 10, 14, 17])
        self.assertEqual(vlm.pick_evenly([1, 2], 6), [1, 2])

    def test_candidates_skip_open_windows_frozen_and_purged(self):
        self._frames(10, frozen={4})
        during = self.window.end_utc - timedelta(minutes=5)
        cands, skipped = vlm.candidate_events(self.store, [self.cam], "2026-12-12", self.cfg, during)
        self.assertEqual((cands, skipped["window_open"]), ([], 1))
        cands, _ = vlm.candidate_events(self.store, [self.cam], "2026-12-12", self.cfg, self.after)
        self.assertEqual(len(cands), 1)
        self.assertEqual(len(cands[0].frames), 6)
        self.store.purge_raw(1, date(2026, 12, 14))  # 原图删除后不再是候选
        cands, skipped = vlm.candidate_events(self.store, [self.cam], "2026-12-12", self.cfg, self.after)
        self.assertEqual((cands, skipped["too_few_frames"]), ([], 1))

    def _runner(self, *outputs):
        fake = FakeRun(*outputs)
        return vlm.ClaudeCode(self.cfg, self.data / "state" / "label-cwd", run=fake), fake

    def test_claude_invocation(self):
        self._frames(8)
        runner, fake = self._runner(stream(LABEL))
        labels = vlm.LabelStore(self.data)
        out = vlm.run_labels(runner, self.store, labels, [self.cam], ["2026-12-12"], self.cfg, now=self.after)
        self.assertEqual((out["labeled"], out["failed"], out["stopped"]), (1, 0, None))
        argv, kw = fake.calls[0]
        self.assertEqual(argv[:2], ["claude", "-p"])
        for flag in ("--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--model") + 1], "claude-haiku-5-5")
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(json.loads(argv[argv.index("--json-schema") + 1]), vlm.LABEL_SCHEMA)
        self.assertEqual(argv[argv.index("--system-prompt") + 1], vlm.SYSTEM_PROMPT)
        self.assertEqual(kw["cwd"], self.data / "state" / "label-cwd")
        self.assertEqual(kw["env"]["DISABLE_AUTOUPDATER"], "1")
        msg = json.loads(kw["input"])
        self.assertEqual(msg["type"], "user")
        content = msg["message"]["content"]
        images = [b for b in content if b["type"] == "image"]
        self.assertEqual(len(images), 6)
        self.assertEqual(base64.standard_b64decode(images[0]["source"]["data"])[:2], b"\xff\xd8")
        self.assertIn("sunset", content[0]["text"])

        rec = labels.records("2026-12-12")[0]
        self.assertEqual(rec["label"]["grade"], 3)
        self.assertEqual(
            (rec["backend"], rec["model_used"], rec["prompt_version"]), ("claude-code", "claude-haiku-5-5", vlm.PROMPT_VERSION)
        )
        self.assertEqual(len(rec["frames"]), 6)
        self.assertNotIn("warning", rec)
        run = labels.runs()[0]
        self.assertEqual((run["labeled"], run["model"], run["tokens"]["output"]), (1, "claude-haiku-5-5", 400))
        self.assertEqual(run["utilization_last"]["five_hour"], 0.1)
        again = vlm.run_labels(runner, self.store, labels, [self.cam], ["2026-12-12"], self.cfg, now=self.after)
        self.assertEqual((again["todo"], len(fake.calls)), (0, 1))  # 已有标签不再调用
        other = vlm.LabelConfig(model="claude-sonnet-5-5")
        self.assertEqual(
            vlm.run_labels(runner, self.store, labels, [self.cam], ["2026-12-12"], other, now=self.after, dry_run=True)["todo"], 1
        )

    def test_parse_errors_and_limits(self):
        with self.assertRaises(vlm.UsageLimited):
            vlm.parse_stream(stream(LABEL, status="rejected"))
        limited = {"type": "result", "subtype": "success", "is_error": True, "result": "Claude AI usage limit reached|1797124200"}
        with self.assertRaises(vlm.UsageLimited):
            vlm.parse_stream(stream(result=limited))
        broken = {"type": "result", "subtype": "error_max_turns", "is_error": True, "result": None}
        with self.assertRaises(vlm.LabelError):
            vlm.parse_stream(stream(result=broken))
        with self.assertRaises(vlm.LabelError):
            vlm.parse_stream("not json\n", 1, "boom")
        reply = vlm.parse_stream(stream(LABEL, utilization=0.5))
        self.assertEqual(reply.utilization, {"five_hour": 0.5, "seven_day": 0.25})
        self.assertEqual(reply.usage["input_tokens"], 2500)

    def test_stops_on_high_utilization(self):
        self._frames(6)
        other = windows_for(self.cam, self.day, self.settings)[0]  # 日出
        self.store.record_window(other, other.expected_frames(2))
        for minute in other.frame_minutes(2)[:6]:
            stamp = minute + "01"
            self.store.save_frame(
                source="jma_volcam",
                code=self.cam.code,
                camera_id=self.cam.id,
                stamp=stamp,
                ts_utc=parse_jst_stamp(stamp),
                window=other,
                sun_elev_deg=1.0,
                sun_az_deg=120.0,
                data=make_jpeg(fill=int(minute[-2:]) + 1),
                width=640,
                height=360,
                url="u",
                via="live",
            )
        runner, fake = self._runner(stream(LABEL, utilization=0.85))
        out = vlm.run_labels(runner, self.store, vlm.LabelStore(self.data), [self.cam], ["2026-12-12"], self.cfg, now=self.after)
        self.assertEqual((out["todo"], out["labeled"], len(fake.calls)), (2, 1, 1))
        self.assertIn("utilization", out["stopped"])

    def test_failures_are_retried_later_and_stop_the_run(self):
        self._frames(6)
        runner, fake = self._runner(stream(result={"type": "result", "subtype": "error_during_execution", "is_error": True}))
        cfg = vlm.LabelConfig(max_consecutive_failures=1)
        labels = vlm.LabelStore(self.data)
        with self.assertLogs("yuuyake.labeling.vlm", "WARNING"):
            out = vlm.run_labels(runner, self.store, labels, [self.cam], ["2026-12-12"], cfg, now=self.after)
        self.assertEqual((out["failed"], out["labeled"]), (1, 0))
        self.assertIn("consecutive failures", out["stopped"])
        self.assertEqual(labels.records("2026-12-12"), [])  # 失败不落盘，下一轮重试
        runner2, _ = self._runner(FileNotFoundError("claude"))
        with self.assertLogs("yuuyake.labeling.vlm", "WARNING"):
            out = vlm.run_labels(runner2, self.store, labels, [self.cam], ["2026-12-12"], cfg, now=self.after)
        self.assertEqual(out["failed"], 1)

    def test_recent_days_and_config(self):
        from datetime import datetime

        now = datetime(2026, 12, 12, 15, 30, tzinfo=UTC)  # 12/13 00:30 JST
        self.assertEqual(vlm.recent_days(now, 3), ["2026-12-11", "2026-12-12", "2026-12-13"])
        cfg = vlm.load_label_config(ROOT / "config" / "labeling.toml", env={})
        self.assertEqual((cfg.model, cfg.frames_per_event, cfg.lookback_days), ("claude-haiku-5-5", 6, 3))
        cfg = vlm.load_label_config(ROOT / "config" / "labeling.toml", env={"YUUYAKE_LABEL_MODEL": "claude-sonnet-5-5"})
        self.assertEqual(cfg.model, "claude-sonnet-5-5")


if __name__ == "__main__":
    unittest.main()
