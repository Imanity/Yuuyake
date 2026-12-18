"""相机档案：每台相机固定的视野性质，一次性让 Claude 看几张白天的帧判断，评估和训练按它挑相机。

天空占画面多少、是不是对着火口的长焦、能不能看到远处地平线、画质，这些每台相机基本不变，
不必每次标注都问（问了也前后矛盾，见 docs/research/evaluation-2026-12-18.md）。每台相机取
不同日期的 3 帧（各取窗口里太阳最高的一帧，优先选标签认为能看清的事件），一次调用，
结果追加到 ``labels/vlm/profiles.jsonl``（永久保留，同一相机以最后一条为准）。

相机转动、变焦或换机后用 ``--redo`` 重做。``eligibility`` 把档案换算成「参与准确度统计」与否；
网页上手动设置的「参与统计」优先于档案。
"""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path

from yuuyake.catalog import Camera
from yuuyake.collector.store import FrameStore
from yuuyake.labeling.vlm import BLOCKING_ISSUES, ClaudeCode, LabelConfig, LabelError, LabelStore, UsageLimited
from yuuyake.timeutil import JST, iso_utc, parse_iso_utc, utcnow

log = logging.getLogger(__name__)

PROFILE_VERSION = "camera-profile-v1"
PROFILE_FRAMES = 3
MIN_SUN_ELEV_DEG = 0.0  # 只用太阳在地平线以上、天还亮的帧

# 参与准确度统计的门槛（只看档案；网页上的手动开关优先）
MIN_SKY_PCT = 20

PROFILE_SCHEMA = {
    "type": "object",
    "properties": {
        "sky_pct": {"type": "integer"},
        "horizon_visible": {"type": "boolean"},
        "view": {"type": "string", "enum": ["wide", "normal", "telephoto"]},
        "image_quality": {"type": "string", "enum": ["good", "fair", "poor"]},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "notes": {"type": "string"},
    },
    "required": ["sky_pct", "horizon_visible", "view", "image_quality", "confidence", "notes"],
    "additionalProperties": False,
}

PROFILE_PROMPT = """You describe the fixed view of a webcam for a sunrise/sunset glow (朝焼け/夕焼け) forecasting project.

Each request shows a few daylight frames from one fixed Japan Meteorological Agency volcano-monitoring camera, taken on different days. Describe the camera itself: what part of the scene it always shows. Ignore the weather of the day (clouds, fog, rain), the on-screen caption, and the time of day. If the frames disagree because the camera moved or zoomed, describe the most recent frame and say so in notes.

Fields:
- sky_pct: percent (0-100) of the image area that is sky on a clear day. Cloud-covered sky counts as sky; terrain, snow, steam, buildings, equipment and the caption bar do not.
- horizon_visible: true if some part of the view shows distant sky down to near the horizon (not walled off by a nearby slope or crater rim), where low-sun light would color the clouds.
- view: wide - a landscape with a broad sweep of sky; normal - a mountain or volcano with a fair band of sky above it; telephoto - a close-up of a crater, vent, slope or rock face that fills most of the frame, leaving little or no sky.
- image_quality: good - sharp, clean colors; fair - some blur, haze, compression or low resolution, but cloud colors can still be judged; poor - too blurry, dirty or low resolution to judge cloud colors.
- confidence: how sure you are.
- notes: one short sentence, in English, on what the camera shows."""


def eligibility(rec: dict | None) -> dict:
    """档案 → {eligible, reasons}。没有档案、或档案的置信度是 low 时不下结论（eligible 为 None，照常参与）。

    置信度 low 多半是抽到的帧都在雾里或全黑，Claude 其实没看清这台相机，不能据此排除。
    """
    if not rec or not rec.get("profile") or rec["profile"].get("confidence") == "low":
        return {"eligible": None, "reasons": []}
    p = rec["profile"]
    reasons = []
    if isinstance(p.get("sky_pct"), int) and p["sky_pct"] < MIN_SKY_PCT:
        reasons.append("little_sky")
    if p.get("view") == "telephoto":
        reasons.append("telephoto")
    if p.get("image_quality") == "poor":
        reasons.append("poor_quality")
    return {"eligible": not reasons, "reasons": reasons}


class ProfileStore:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "labels" / "vlm" / "profiles.jsonl"

    def records(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def latest(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self.records():
            if r.get("profile"):
                out[r["camera_id"]] = r
        return out

    def add(self, rec: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def load_human_flags(data_dir: Path) -> dict[str, dict]:
    """网页上手动设置的「参与统计」开关（labels/human/cameras.jsonl，同一相机以最后一条为准）。"""
    path = Path(data_dir) / "labels" / "human" / "cameras.jsonl"
    out: dict[str, dict] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if "camera_id" in r and "include" in r:
                    out[r["camera_id"]] = r
    return out


def included(camera_id: str, profiles: dict[str, dict], flags: dict[str, dict]) -> bool:
    """是否参与准确度统计：手动开关优先，其次档案，都没有时参与。"""
    if camera_id in flags:
        return bool(flags[camera_id]["include"])
    return eligibility(profiles.get(camera_id))["eligible"] is not False


def _good_label_keys(labels: LabelStore, days: set[str], camera_id: str) -> tuple[set, set]:
    """按每个事件最后写入的标签分成能看清 / 看不清（重标后旧版的「能看清」不再算数）。"""
    latest: dict[tuple, dict] = {}
    for day in days:
        for r in labels.records(day):
            if r.get("camera_id") == camera_id and r.get("label"):
                latest[(r["event_date"], r["event"])] = r["label"]
    good, bad = set(), set()
    for key, lab in latest.items():
        if lab.get("usable") and not set(lab.get("issues") or []) & BLOCKING_ISSUES:
            good.add(key)
        else:
            bad.add(key)
    return good, bad


def profile_frames(store: FrameStore, labels: LabelStore, cam: Camera, k: int = PROFILE_FRAMES) -> list[dict]:
    """不同日期的 k 帧：每个事件取太阳最高的一帧；标签认为能看清的事件优先，其次没有标签的，再次新的。"""
    rows = store.query(
        "SELECT event_date, event, ts_utc, sun_elev_deg, sun_az_deg, path, width, height FROM frames "
        "WHERE camera_id = ? AND purged_utc IS NULL AND same_as_prev = 0 AND sun_elev_deg >= ? ORDER BY ts_utc",
        (cam.id, MIN_SUN_ELEV_DEG),
    )
    best: dict[tuple, dict] = {}
    for row in rows:
        f = dict(zip(("event_date", "event", "ts_utc", "sun_elev_deg", "sun_az_deg", "path", "width", "height"), row, strict=True))
        key = (f["event_date"], f["event"])
        if key not in best or f["sun_elev_deg"] > best[key]["sun_elev_deg"]:
            best[key] = f
    good, bad = _good_label_keys(labels, {k_[0] for k_ in best}, cam.id)
    order = sorted(best, key=lambda key: key[0], reverse=True)  # 新的在前
    order.sort(key=lambda key: 0 if key in good else 2 if key in bad else 1)  # 稳定排序：同一优先级里保持新的在前
    out, days = [], set()
    for key in order:
        if key[0] in days:
            continue
        days.add(key[0])
        out.append(best[key])
        if len(out) == k:
            break
    return sorted(out, key=lambda f: f["ts_utc"])


def profile_content(cam: Camera, frames: list[dict], data_dir: Path) -> list[dict]:
    bearing = f"{cam.bearing_deg:.0f}°" if cam.bearing_deg is not None else "unknown"
    dist = f"{cam.distance_km:.1f} km" if cam.distance_km is not None else "unknown"
    content: list[dict] = [
        {
            "type": "text",
            "text": (
                f"Camera: {cam.name} (JMA volcano camera {cam.code}), monitoring {cam.volcano_name or 'a volcano'}.\n"
                f"Bearing toward the monitored volcano: {bearing}; distance to it: {dist}.\n"
                f"{len(frames)} daylight frames from different days follow."
            ),
        }
    ]
    for i, f in enumerate(frames):
        t = parse_iso_utc(f["ts_utc"]).astimezone(JST)
        content.append({"type": "text", "text": f"Frame {i}: {t:%Y-%m-%d %H:%M} JST, {f['width']}x{f['height']}"})
        data = (Path(data_dir) / f["path"]).read_bytes()
        content.append(
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.standard_b64encode(data).decode("ascii")},
            }
        )
    content.append({"type": "text", "text": "Describe this camera's fixed view."})
    return content


def normalize_profile(p: dict) -> tuple[dict, list[str]]:
    out, fixes = dict(p), []
    v = out.get("sky_pct")
    if isinstance(v, int) and not isinstance(v, bool) and not 0 <= v <= 100:
        out["sky_pct"] = min(100, max(0, v))
        fixes.append(f"sky_pct {v} clamped")
    return out, fixes


def profile_runner(cfg: LabelConfig, cwd: Path, run=None) -> ClaudeCode:
    kw = {} if run is None else {"run": run}
    return ClaudeCode(cfg, cwd, system_prompt=PROFILE_PROMPT, schema=PROFILE_SCHEMA, **kw)


def run_profiles(
    runner: ClaudeCode,
    store: FrameStore,
    labels: LabelStore,
    profiles: ProfileStore,
    cameras: list[Camera],
    cfg: LabelConfig,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    redo: bool = False,
) -> dict:
    """给还没有档案（当前版本）的相机建档案。返回统计；``stopped`` 说明为什么提前停下。"""
    have = {cid for cid, r in profiles.latest().items() if r.get("prompt_version") == PROFILE_VERSION}
    todo, no_frames = [], []
    for cam in cameras:
        if cam.id in have and not redo:
            continue
        frames = profile_frames(store, labels, cam)
        if not frames:
            no_frames.append(cam.id)
            continue
        todo.append((cam, frames))
    out = {"model": cfg.model, "todo": len(todo), "no_frames": no_frames, "profiled": 0, "failed": 0, "stopped": None, "utilization": {}}
    if dry_run:
        return out
    streak = 0
    for cam, frames in todo[: limit if limit is not None else len(todo)]:
        try:
            reply = runner.label(profile_content(cam, frames, store.data_dir))
        except UsageLimited as e:
            out["stopped"] = f"usage limit: {e}"
            break
        except (LabelError, OSError) as e:
            out["failed"] += 1
            streak += 1
            log.warning("profile: %s failed: %s", cam.id, e)
            if streak >= cfg.max_consecutive_failures:
                out["stopped"] = f"{streak} consecutive failures"
                break
            continue
        streak = 0
        prof, fixes = normalize_profile(reply.label)
        rec = {
            "camera_id": cam.id,
            "labeler": "vlm",
            "backend": "claude-code",
            "model": cfg.model,
            "model_used": reply.model,
            "effort": cfg.effort,
            "prompt_version": PROFILE_VERSION,
            "frames": [{k: f[k] for k in ("ts_utc", "event_date", "event", "sun_elev_deg", "path")} for f in frames],
            "resolution": [frames[-1]["width"], frames[-1]["height"]],
            "created_utc": iso_utc(utcnow()),
            "profile": prof,
            "usage": reply.usage,
            "cost_usd_equiv": reply.cost_usd,
        }
        if fixes:
            rec["fixes"] = fixes
        profiles.add(rec)
        out["profiled"] += 1
        out["utilization"] = reply.utilization
        used = [v for v in reply.utilization.values() if isinstance(v, int | float)]
        if used and max(used) >= cfg.max_utilization:
            out["stopped"] = f"subscription utilization {max(used):.2f} >= {cfg.max_utilization}"
            break
    log.info("profile: %d profiled, %d failed, %d todo (%s)", out["profiled"], out["failed"], len(todo), out["stopped"] or "done")
    return out
