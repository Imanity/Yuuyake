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


class FakeBatches:
    def __init__(self, reply):
        self.reply = reply
        self.created = []
        self.status = "in_progress"

    def create(self, requests):
        self.created.append(requests)
        return SimpleNamespace(id=f"msgbatch_{len(self.created)}", processing_status="in_progress")

    def retrieve(self, batch_id):
        return SimpleNamespace(id=batch_id, processing_status=self.status)

    def results(self, batch_id):
        reqs = self.created[int(batch_id.split("_")[1]) - 1]
        for r in reqs:
            text = self.reply(r) if callable(self.reply) else self.reply
            msg = SimpleNamespace(
                content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
                stop_reason="end_turn",
                usage=SimpleNamespace(input_tokens=2500, output_tokens=600, cache_read_input_tokens=0),
            )
            yield SimpleNamespace(custom_id=r["custom_id"], result=SimpleNamespace(type="succeeded", message=msg))


def fake_client(reply):
    return SimpleNamespace(messages=SimpleNamespace(batches=FakeBatches(reply)))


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
        self.cfg = vlm.LabelConfig(model="claude-opus-5-5")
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

    def test_request_shape(self):
        self._frames(8)
        ev = vlm.candidate_events(self.store, [self.cam], "2026-12-12", self.cfg, self.after)[0][0]
        req = vlm.build_request(ev, self.data, self.cfg)
        self.assertEqual(req["custom_id"], "jma_volcam_31401-20261212-sunset")
        p = req["params"]
        self.assertEqual(p["model"], "claude-opus-5-5")
        self.assertEqual(p["output_config"]["format"]["schema"], vlm.LABEL_SCHEMA)
        images = [b for b in p["messages"][0]["content"] if b["type"] == "image"]
        self.assertEqual(len(images), 6)
        self.assertEqual(base64.standard_b64decode(images[0]["source"]["data"])[:2], b"\xff\xd8")
        self.assertIn("sunset", p["messages"][0]["content"][0]["text"])
        self.assertNotIn("thinking", p)  # Opus 5.5 不接受关闭思考，用 effort 控制

    def test_submit_collect_roundtrip_and_no_resubmit(self):
        self._frames(10)
        labels = vlm.LabelStore(self.data)
        client = fake_client(json.dumps(LABEL))
        s = vlm.submit(client, self.store, labels, [self.cam], ["2026-12-12"], self.cfg, now=self.after)
        self.assertEqual((s["events"], s["batch_id"]), (1, "msgbatch_1"))
        again = vlm.submit(client, self.store, labels, [self.cam], ["2026-12-12"], self.cfg, now=self.after)
        self.assertEqual(again["events"], 0)  # 批次未完成时不重复提交

        self.assertEqual(vlm.collect(client, labels)["still_running"], 1)
        client.messages.batches.status = "ended"
        out = vlm.collect(client, labels, now=self.after)
        self.assertEqual((out["labels"], out["errors"]), (1, 0))
        rec = json.loads((self.data / "labels" / "vlm" / "20261212.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(rec["label"]["grade"], 3)
        self.assertEqual(rec["prompt_version"], vlm.PROMPT_VERSION)
        self.assertEqual(len(rec["frames"]), 6)
        self.assertEqual(vlm.collect(client, labels)["batches"], 0)  # 已取回的批次不再处理
        third = vlm.submit(client, self.store, labels, [self.cam], ["2026-12-12"], self.cfg, now=self.after)
        self.assertEqual(third["events"], 0)  # 已有标签
        other = vlm.submit(
            client,
            self.store,
            labels,
            [self.cam],
            ["2026-12-12"],
            vlm.LabelConfig(model="claude-haiku-5-5"),
            now=self.after,
            dry_run=True,
        )
        self.assertEqual(other["events"], 1)  # 换模型可以并存

    def test_bad_json_is_recorded_as_error(self):
        self._frames(6)
        labels = vlm.LabelStore(self.data)
        client = fake_client("not json")
        vlm.submit(client, self.store, labels, [self.cam], ["2026-12-12"], self.cfg, now=self.after)
        client.messages.batches.status = "ended"
        self.assertEqual(vlm.collect(client, labels)["errors"], 1)
        self.assertEqual(
            vlm.submit(client, self.store, labels, [self.cam], ["2026-12-12"], self.cfg, now=self.after, dry_run=True)["events"],
            1,
        )

    def test_estimate_and_config(self):
        est = vlm.estimate(182, vlm.LabelConfig(model="claude-haiku-5-5"))
        self.assertLess(est["usd_batch"], 0.2)
        cfg = vlm.load_label_config(ROOT / "config" / "labeling.toml", env={"YUUYAKE_LABEL_MODEL": "claude-sonnet-5-5"})
        self.assertEqual(cfg.model, "claude-sonnet-5-5")
        self.assertEqual(cfg.frames_per_event, 6)


if __name__ == "__main__":
    unittest.main()
