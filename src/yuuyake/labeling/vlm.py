"""视觉大模型弱标签：每个「相机 × 日期 × 日出/日落」事件取几帧，让 Claude 按标注手册打 0–4 级。

流程（Message Batches API，半价、异步，通常 1 小时内完成，最长 24 小时）：
1. ``submit``：挑出窗口已结束、还没有标签、原图还在（未过 30 天保留期）的事件，建一个批次；
2. ``collect``：批次结束后取回结果，逐行追加到 ``labels/vlm/<YYYYMMDD>.jsonl``（永久保留）。

每条标签都记录模型、提示词版本、所用帧和用量，换模型或改提示词后可以并存比较。
``anthropic`` SDK 只在真正调用 API 时导入（可选依赖 ``label``），测试和采集器都不需要它。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import tomllib
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from yuuyake.catalog import Camera
from yuuyake.collector.store import FrameStore
from yuuyake.settings import REPO_ROOT
from yuuyake.timeutil import JST, iso_utc, parse_iso_utc, utcnow

log = logging.getLogger(__name__)

PROMPT_VERSION = "glow-rubric-v1"
IMAGE_TOKENS_PER_FRAME = 640 * 360 // 750  # Claude 图像 token ≈ 宽×高/750

# 2026-11 的公开价格（美元 / 百万 token），批处理再打 5 折；以官方价格页为准
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}

ISSUES = [
    "night_or_infrared",
    "fog_or_cloud_at_camera",
    "drops_or_snow_on_lens",
    "overexposed_or_sun_glare",
    "too_dark",
    "little_or_no_sky",
    "camera_moved_or_zoomed",
    "other",
]
CLOUD_TYPES = [
    "none",
    "high_cirrus",
    "mid_altocumulus_altostratus",
    "low_stratocumulus",
    "cumulus",
    "cumulonimbus",
    "fog_or_low_stratus",
]

LABEL_SCHEMA = {
    "type": "object",
    "properties": {
        "usable": {"type": "boolean"},
        "issues": {"type": "array", "items": {"type": "string", "enum": ISSUES}},
        "sky_visible": {"type": "string", "enum": ["none", "small", "half", "most"]},
        "sun_side_visible": {"type": "boolean"},
        "grade": {"type": "integer", "enum": [0, 1, 2, 3, 4]},
        "per_frame_grade": {"type": "array", "items": {"type": "integer", "enum": [0, 1, 2, 3, 4]}},
        "peak_frame": {"type": "integer"},
        "colored_cloud_share": {"type": "string", "enum": ["0", "<10%", "10-30%", "30-60%", ">60%"]},
        "cloud_types": {"type": "array", "items": {"type": "string", "enum": CLOUD_TYPES}},
        "terrain_alpenglow": {"type": "boolean"},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "notes": {"type": "string"},
    },
    "required": [
        "usable",
        "issues",
        "sky_visible",
        "sun_side_visible",
        "grade",
        "per_frame_grade",
        "peak_frame",
        "colored_cloud_share",
        "cloud_types",
        "terrain_alpenglow",
        "confidence",
        "notes",
    ],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You label webcam frames for a sunrise/sunset glow (Japanese: 朝焼け/夕焼け, "fire clouds") forecasting project.

Each request shows a few frames, in time order, from one fixed Japan Meteorological Agency volcano-monitoring camera during one sunrise or sunset. The images are 640x360 with an on-screen caption (station name and time) that you should ignore. Your labels are used as ground truth to calibrate a forecast model, so be consistent and literal.

What counts as glow: clouds lit from below by the low sun, turning yellow-orange, orange, red, pink or magenta. Judge the clouds themselves, across all frames, and grade the best moment (the peak).

Not glow:
- a smooth orange or yellow band along the horizon with no clouds (that is clear-sky twilight);
- the sun disk itself, lens flare, or glare;
- warm color added uniformly by the camera's white balance (look at whether the clouds contrast with the surrounding sky);
- red light on snow or on the mountain (alpenglow on terrain): set terrain_alpenglow, but do not count it in the grade.

Grade (peak over the frames, judged over the part of the sky the camera shows):
0 - none: no colored clouds. Clear sky, gray overcast, or clouds that stay gray or white.
1 - weak: faint tint on a few clouds or a small patch; easy to miss.
2 - moderate: clearly colored clouds over a modest part of the visible sky (roughly 10-30%), or larger areas with only pale color.
3 - strong: vivid orange, red or pink over a large part of the clouds (roughly 30-60% of the visible sky).
4 - spectacular: intense red, magenta or deep orange over most of the visible cloudy sky (over 60%).

Other fields:
- usable: false if the frames cannot support a judgment at all (night or infrared monochrome image, camera inside fog or cloud, lens covered by drops or snow, almost no sky in view). When usable is false, grade 0 and list the issues.
- issues: everything that degrades the frames, even when still usable.
- sky_visible: how much of the image is sky.
- sun_side_visible: whether the view includes the part of the sky toward the sun's azimuth (the request gives the camera bearing and the sun azimuth).
- per_frame_grade: one grade per frame in the order shown, using the same scale.
- peak_frame: index (0-based) of the frame with the strongest glow; -1 if grade is 0.
- colored_cloud_share: share of the visible sky covered by colored clouds at the peak.
- cloud_types: cloud types you can see in any frame.
- confidence: how sure you are of the grade.
- notes: one short sentence, in English, on what decided the grade."""


@dataclass(frozen=True)
class LabelConfig:
    model: str = "claude-opus-5-5"
    effort: str = "medium"
    frames_per_event: int = 6
    min_frames: int = 3
    max_tokens: int = 8000


def load_label_config(path: Path | None = None, env: dict | None = None) -> LabelConfig:
    env = os.environ if env is None else env
    path = Path(path or env.get("YUUYAKE_LABEL_CONFIG") or REPO_ROOT / "config" / "labeling.toml")
    doc = tomllib.loads(path.read_text(encoding="utf-8")).get("vlm", {}) if path.exists() else {}
    base = LabelConfig()
    return LabelConfig(
        model=env.get("YUUYAKE_LABEL_MODEL") or doc.get("model", base.model),
        effort=doc.get("effort", base.effort),
        frames_per_event=int(doc.get("frames_per_event", base.frames_per_event)),
        min_frames=int(doc.get("min_frames", base.min_frames)),
        max_tokens=int(doc.get("max_tokens", base.max_tokens)),
    )


@dataclass
class EventFrames:
    camera: Camera
    event_date: str
    event: str
    event_utc: datetime
    frames: list[dict]  # ts_utc, minutes_from_event, sun_elev_deg, sun_az_deg, path

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.camera.id, self.event_date, self.event)

    @property
    def custom_id(self) -> str:
        return custom_id_for(self.key)


def custom_id_for(key: tuple[str, str, str]) -> str:
    cid = f"{key[0]}-{key[1].replace('-', '')}-{key[2]}"
    return re.sub(r"[^A-Za-z0-9_-]", "_", cid)[:64]


def pick_evenly(items: list, k: int) -> list:
    if len(items) <= k:
        return list(items)
    if k == 1:
        return [items[len(items) // 2]]
    return [items[round(i * (len(items) - 1) / (k - 1))] for i in range(k)]


def candidate_events(
    store: FrameStore, cameras: list[Camera], day: str, cfg: LabelConfig, now: datetime
) -> tuple[list[EventFrames], dict]:
    """某个 JST 日期上窗口已结束、原图还在的事件，以及跳过的原因统计。"""
    by_id = {c.id: c for c in cameras}
    skipped = {"window_open": 0, "too_few_frames": 0, "unknown_camera": 0}
    out = []
    rows = store.query("SELECT camera_id, event, event_utc, end_utc FROM windows WHERE event_date = ? ORDER BY event_utc", (day,))
    for camera_id, event, event_utc, end_utc in rows:
        cam = by_id.get(camera_id)
        if cam is None:
            skipped["unknown_camera"] += 1
            continue
        if parse_iso_utc(end_utc) > now:
            skipped["window_open"] += 1
            continue
        frames = store.query(
            "SELECT ts_utc, minutes_from_event, sun_elev_deg, sun_az_deg, path FROM frames "
            "WHERE camera_id = ? AND event_date = ? AND event = ? AND purged_utc IS NULL AND same_as_prev = 0 "
            "ORDER BY ts_utc",
            (camera_id, day, event),
        )
        if len(frames) < cfg.min_frames:
            skipped["too_few_frames"] += 1
            continue
        picked = pick_evenly(frames, cfg.frames_per_event)
        out.append(
            EventFrames(
                cam,
                day,
                event,
                parse_iso_utc(event_utc),
                [
                    dict(zip(("ts_utc", "minutes_from_event", "sun_elev_deg", "sun_az_deg", "path"), f, strict=True))
                    for f in picked
                ],
            )
        )
    return out, skipped


def build_request(ev: EventFrames, data_dir: Path, cfg: LabelConfig) -> dict:
    """一个批处理请求（普通 dict，与 SDK 的 Request / MessageCreateParamsNonStreaming 结构一致）。"""
    cam = ev.camera
    sun_az = ev.frames[len(ev.frames) // 2]["sun_az_deg"]
    bearing = f"{cam.bearing_deg:.0f}°" if cam.bearing_deg is not None and cam.facing_geo else "unknown"
    facing = f"{cam.facing} ({cam.check_confidence})" if cam.facing else "unknown"
    when = ev.event_utc.astimezone(JST)
    content: list[dict] = [
        {
            "type": "text",
            "text": (
                f"Camera: {cam.name} (JMA volcano camera {cam.code}), lat {cam.lat:.3f}, lon {cam.lon:.3f}.\n"
                f"Camera bearing (toward the monitored volcano): {bearing}; facing: {facing}.\n"
                f"Event: {ev.event} on {ev.event_date} at {when:%H:%M} JST; sun azimuth about {sun_az:.0f}°.\n"
                f"{len(ev.frames)} frames follow in time order."
            ),
        }
    ]
    for i, f in enumerate(ev.frames):
        t = parse_iso_utc(f["ts_utc"]).astimezone(JST)
        rel = f["minutes_from_event"]
        side = "before" if rel < 0 else "after"
        content.append(
            {
                "type": "text",
                "text": f"Frame {i}: {t:%H:%M} JST, {abs(rel):.0f} min {side} {ev.event}, sun elevation {f['sun_elev_deg']:+.1f}°",
            }
        )
        data = (Path(data_dir) / f["path"]).read_bytes()
        content.append(
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(data).decode("ascii")},
            }
        )
    content.append({"type": "text", "text": "Label this event according to the rubric."})
    return {
        "custom_id": ev.custom_id,
        "params": {
            "model": cfg.model,
            "max_tokens": cfg.max_tokens,
            "system": [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": content}],
            "output_config": {"effort": cfg.effort, "format": {"type": "json_schema", "schema": LABEL_SCHEMA}},
        },
    }


def estimate(n_events: int, cfg: LabelConfig, out_tokens: int = 700) -> dict:
    """粗估：每帧约 300 token 图像 + 文字；输出含思考约 700 token（以试跑实测为准）。"""
    tin = n_events * (cfg.frames_per_event * (IMAGE_TOKENS_PER_FRAME + 40) + 1100)
    tout = n_events * out_tokens
    price = PRICES.get(cfg.model)
    usd = None if price is None else round((tin * price[0] + tout * price[1]) / 1e6 * 0.5, 2)
    return {"events": n_events, "input_tokens": tin, "output_tokens": tout, "model": cfg.model, "usd_batch": usd}


class LabelStore:
    """labels/vlm/ 下的永久存档：每天一个 jsonl；批次状态在 batches.jsonl。"""

    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "labels" / "vlm"
        self.root.mkdir(parents=True, exist_ok=True)
        self.batches_path = self.root / "batches.jsonl"

    def labeled_keys(self, day: str, model: str) -> set[tuple[str, str, str]]:
        path = self.root / f"{day.replace('-', '')}.jsonl"
        keys = set()
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                rec = json.loads(line)
                if rec["model"] == model and rec["prompt_version"] == PROMPT_VERSION and rec.get("label"):
                    keys.add((rec["camera_id"], rec["event_date"], rec["event"]))
        return keys

    def batches(self) -> list[dict]:
        if not self.batches_path.exists():
            return []
        latest: dict[str, dict] = {}
        for line in self.batches_path.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            latest[rec["batch_id"]] = {**latest.get(rec["batch_id"], {}), **rec}
        return list(latest.values())

    def pending_keys(self, model: str) -> set[tuple[str, str, str]]:
        keys = set()
        for b in self.batches():
            if b.get("state") == "submitted" and b.get("model") == model:
                keys.update(tuple(k) for k in b["events"].values())
        return keys

    def add_batch(self, rec: dict) -> None:
        with self.batches_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def add_label(self, rec: dict) -> None:
        path = self.root / f"{rec['event_date'].replace('-', '')}.jsonl"
        with path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def make_client():
    """真正的 API 客户端。凭据由部署方放在环境里（ANTHROPIC_API_KEY 或 ant auth login 的配置），代码不读不写。"""
    import anthropic  # 可选依赖：pip install anthropic

    return anthropic.Anthropic()


def submit(
    client,
    store: FrameStore,
    labels: LabelStore,
    cameras: list[Camera],
    days: list[str],
    cfg: LabelConfig,
    *,
    now: datetime | None = None,
    limit: int | None = None,
    dry_run: bool = False,
) -> dict:
    now = now or utcnow()
    pending = labels.pending_keys(cfg.model)
    events: list[EventFrames] = []
    skipped_total: dict[str, int] = {}
    for day in days:
        cands, skipped = candidate_events(store, cameras, day, cfg, now)
        done = labels.labeled_keys(day, cfg.model)
        for k, v in skipped.items():
            skipped_total[k] = skipped_total.get(k, 0) + v
        events += [e for e in cands if e.key not in done and e.key not in pending]
    if limit is not None:
        events = events[:limit]
    summary = {"days": days, "events": len(events), "skipped": skipped_total, "estimate": estimate(len(events), cfg)}
    if dry_run or not events:
        return summary
    requests = [build_request(e, store.data_dir, cfg) for e in events]
    batch = client.messages.batches.create(requests=requests)
    labels.add_batch(
        {
            "batch_id": batch.id,
            "state": "submitted",
            "model": cfg.model,
            "effort": cfg.effort,
            "prompt_version": PROMPT_VERSION,
            "submitted_utc": iso_utc(now),
            "events": {e.custom_id: list(e.key) for e in events},
            "frames": {e.custom_id: e.frames for e in events},
        }
    )
    log.info("label: submitted batch %s with %d events (%s)", batch.id, len(events), cfg.model)
    summary["batch_id"] = batch.id
    return summary


def collect(client, labels: LabelStore, *, now: datetime | None = None) -> dict:
    now = now or utcnow()
    out = {"batches": 0, "labels": 0, "errors": 0, "still_running": 0}
    for b in labels.batches():
        if b.get("state") != "submitted":
            continue
        status = client.messages.batches.retrieve(b["batch_id"])
        if status.processing_status != "ended":
            out["still_running"] += 1
            continue
        out["batches"] += 1
        usage_total = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0}
        for result in client.messages.batches.results(b["batch_id"]):
            key = b["events"].get(result.custom_id)
            if key is None:
                continue
            rec = {
                "camera_id": key[0],
                "event_date": key[1],
                "event": key[2],
                "labeler": "vlm",
                "model": b["model"],
                "effort": b.get("effort"),
                "prompt_version": b["prompt_version"],
                "batch_id": b["batch_id"],
                "frames": b["frames"].get(result.custom_id, []),
                "created_utc": iso_utc(now),
                "label": None,
                "error": None,
            }
            if result.result.type == "succeeded":
                msg = result.result.message
                usage = {k: getattr(msg.usage, k, 0) or 0 for k in usage_total}
                for k in usage_total:
                    usage_total[k] += usage[k]
                rec["usage"] = usage
                text = next((blk.text for blk in msg.content if blk.type == "text"), "")
                if msg.stop_reason == "refusal":
                    rec["error"] = "refusal"
                else:
                    try:
                        rec["label"] = json.loads(text)
                    except json.JSONDecodeError:
                        rec["error"] = f"invalid JSON (stop_reason={msg.stop_reason})"
                    else:
                        n = len(rec["frames"])
                        if len(rec["label"].get("per_frame_grade", [])) != n:
                            rec["warning"] = (
                                f"per_frame_grade has {len(rec['label'].get('per_frame_grade', []))} items for {n} frames"
                            )
            else:
                rec["error"] = result.result.type
            if rec["error"]:
                out["errors"] += 1
            else:
                out["labels"] += 1
            labels.add_label(rec)
        labels.add_batch({"batch_id": b["batch_id"], "state": "collected", "collected_utc": iso_utc(now), "usage": usage_total})
        log.info("label: collected batch %s", b["batch_id"])
    return out


def today_and_yesterday(now: datetime | None = None) -> list[str]:
    d = (now or utcnow()).astimezone(JST).date()
    return [(d - timedelta(days=1)).isoformat(), d.isoformat()]
