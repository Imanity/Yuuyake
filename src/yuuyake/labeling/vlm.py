"""视觉大模型弱标签：每个「相机 × 日期 × 日出/日落」事件取几帧，让 Claude 按标注手册打 0–4 级。

调用方式：VM 上已登录的 Claude Code（``claude -p``，用项目负责人的 Claude 订阅），不用 API key，
本模块也不读取它的凭据。每个事件一次调用：

- 系统提示词换成本模块的标注手册，不加载任何工具、MCP、设置文件和 CLAUDE.md；
- 帧以图像块经 stdin（stream-json）传入；
- ``--json-schema`` 约束输出，结果在 ``structured_output``。

订阅额度和项目负责人自己的使用共用：每次调用后读回 5 小时和 7 天窗口的占用比例，超过
``max_utilization`` 就停下，剩下的留给下一轮。原图 30 天后删除，所以每轮回看最近几天，补上漏标的。

标签逐行追加到 ``labels/vlm/<YYYYMMDD>.jsonl``（永久保留），记录模型、提示词版本、所用帧和用量，
换模型或改提示词后新旧标签可以并存比较。已经有标签（任何提示词版本）的事件默认不重标，
要用新手册重标旧事件时显式加 ``relabel``。

手册 v2（glow-rubric-v2，2026-12-18）：
- 「能不能用」只问这次的画面能不能看出霞（雾里、镜头有水滴、夜间、几乎没有天空都不能），
  天空占比、视野宽窄这类每台相机固定的性质改由相机档案（``labeling.profile``）给出；
- 去掉 ``other``，问题只能从列表里选；
- 加上染色云占比、颜色强度、云量三个数值，等级以外还能做细的比较、核对气象模型的云量；
- 写入前用 ``normalize_label`` 做一致性校验：挡住画面的问题一律不可用，等级等于逐帧最大值，
  改动记在 ``fixes``，解决不了的矛盾记在 ``warnings``。

v2.1（2026-12-18）：字段不变，只改「相机在雾里」和「有霾」的措辞。v2 试标时 Haiku 把相机泡在云里、
整幅灰色看不到地形的画面记成「有霾、可用」（雾的比例从 v1 的 17% 掉到 4%），改为按能不能看到
远处的山脊、地平线或云底来区分：看不到就是相机在雾里，近处清楚、只是远处发白才是霾。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import subprocess
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from yuuyake.catalog import Camera
from yuuyake.collector.store import FrameStore
from yuuyake.settings import REPO_ROOT
from yuuyake.timeutil import JST, iso_utc, parse_iso_utc, utcnow

log = logging.getLogger(__name__)

PROMPT_VERSION = "glow-rubric-v2.1"

ISSUES = [
    "night_or_infrared",
    "fog_or_cloud_at_camera",
    "drops_or_snow_on_lens",
    "little_or_no_sky",
    "too_dark",
    "overexposed_or_sun_glare",
    "haze_or_poor_visibility",
    "blurry_or_low_quality",
    "camera_moved_or_zoomed",
]
# 有这些问题时看不出霞：一律不可用（不是 0 级）
BLOCKING_ISSUES = frozenset({"night_or_infrared", "fog_or_cloud_at_camera", "drops_or_snow_on_lens", "little_or_no_sky"})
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
        "grade": {"type": "integer", "enum": [0, 1, 2, 3, 4]},
        "per_frame_grade": {"type": "array", "items": {"type": "integer", "enum": [0, 1, 2, 3, 4]}},
        "peak_frame": {"type": "integer"},
        "colored_cloud_pct": {"type": "integer"},
        "color_intensity": {"type": "integer", "enum": [0, 1, 2, 3]},
        "cloud_cover_pct": {"type": "integer"},
        "cloud_types": {"type": "array", "items": {"type": "string", "enum": CLOUD_TYPES}},
        "terrain_alpenglow": {"type": "boolean"},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "notes": {"type": "string"},
    },
    "required": [
        "usable",
        "issues",
        "grade",
        "per_frame_grade",
        "peak_frame",
        "colored_cloud_pct",
        "color_intensity",
        "cloud_cover_pct",
        "cloud_types",
        "terrain_alpenglow",
        "confidence",
        "notes",
    ],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You label webcam frames for a sunrise/sunset glow (Japanese: 朝焼け/夕焼け, "fire clouds") forecasting project.

Each request shows a few frames, in time order, from one fixed Japan Meteorological Agency volcano-monitoring camera during one sunrise or sunset. The images have an on-screen caption (station name and time) that you should ignore. Your labels are used as ground truth to calibrate a forecast model, so be consistent, literal and conservative: when unsure between two grades, choose the lower one.

What counts as glow: clouds lit from below by the low sun, turning orange, red, pink or magenta. Judge the clouds themselves, across all frames, and grade the best moment (the peak).

Not glow:
- a smooth orange or yellow band along the horizon with no clouds (that is clear-sky twilight);
- the sun disk itself, lens flare, glare, or sunlit haze around the sun;
- golden, yellow or white bright edges on clouds near the sun while the clouds themselves stay gray or white (that is at most grade 1);
- pale warm daylight on everything, or warm color added uniformly by the camera's white balance (check whether the clouds contrast with the surrounding sky);
- pink or orange light on snow, the mountain, mist or steam (alpenglow on terrain): set terrain_alpenglow, but do not count it in the grade.

Grade (peak over the frames, judged over the part of the sky the camera shows):
0 - none: no colored clouds. Clear sky, gray overcast, or clouds that stay gray or white.
1 - weak: faint tint on a few clouds, golden cloud edges, or a small patch; easy to miss.
2 - moderate: clouds clearly orange, red or pink (not just golden) over a modest part of the visible sky (roughly 10-30%), or larger areas with pale color.
3 - strong: vivid orange, red or pink over a large part of the clouds (roughly 30-60% of the visible sky).
4 - spectacular: intense red, magenta or deep orange over most of the visible cloudy sky (over 60%).

usable: could glow be seen in these frames if it happened? Set usable false when any of these hides the sky for the whole event: night_or_infrared (monochrome or night image), fog_or_cloud_at_camera (the camera itself is inside fog or cloud, see below), drops_or_snow_on_lens (drops, snow or frost blur most of the view), little_or_no_sky (the image shows almost no sky, e.g. a crater close-up). If at least one frame shows enough sky clearly, the event is usable; list the problems of the other frames as issues anyway. When usable is false, set grade 0, all per_frame_grade 0, peak_frame -1, colored_cloud_pct 0 and color_intensity 0.

Fog at the camera, haze, or overcast? These cameras sit on volcano slopes and summits and are often inside cloud. If a frame is an almost featureless white or gray field, or you cannot see beyond the nearest rocks, slope or plants (no ridge line, horizon, distant terrain or cloud base), the camera is inside fog or cloud: that is fog_or_cloud_at_camera, not haze and not overcast. Haze means the nearby terrain is sharp and only distant ridges, the horizon or the sky look milky. Gray overcast means a cloud layer is seen above clearly visible terrain or horizon.

issues: every problem you see, even when the event is still usable. Use only these values:
- night_or_infrared, fog_or_cloud_at_camera, drops_or_snow_on_lens, little_or_no_sky: as above; list them only when they hide the sky for the whole event, otherwise describe the partial problem with the values below;
- too_dark: some frames too dark to judge colors;
- overexposed_or_sun_glare: washed-out sky or strong glare;
- haze_or_poor_visibility: nearby terrain is clear, but distant ridges, the horizon or the sky look milky or low in contrast, or fog patches lie below or in the distance; not for a featureless view (fog at the camera) and not for plain overcast;
- blurry_or_low_quality: out of focus, heavy compression, smears or low resolution;
- camera_moved_or_zoomed: the view changes between frames.
Plain overcast or clear sky is not an issue: leave issues empty.

Other fields:
- per_frame_grade: one grade per frame in the order shown, using the same scale; grade must equal the highest of them.
- peak_frame: index (0-based) of the frame with the strongest glow; -1 if grade is 0.
- colored_cloud_pct: at the peak frame, percent (0-100) of the visible sky covered by glowing clouds; 0 when grade is 0.
- color_intensity: at the peak frame, the strongest cloud color: 0 none, 1 pale or golden tint, 2 clear orange, red or pink, 3 vivid or deep red, magenta or orange.
- cloud_cover_pct: percent (0-100) of the visible sky covered by any cloud, in the middle frame (fog at the camera does not count; if the event is not usable, give your best guess or 0).
- cloud_types: cloud types you can see in any frame.
- confidence: how sure you are of the grade.
- notes: one short sentence, in English, on what decided the grade."""


def normalize_label(label: dict, n_frames: int) -> tuple[dict, list[str], list[str]]:
    """一致性校验。返回（改好的标签, 改了什么, 解决不了的矛盾）。

    只按确定的规则改：挡住画面的问题 → 不可用；不可用 → 等级等清零；等级 = 逐帧最大值；
    峰值帧跟着等级走；百分比夹到 0–100。等级和染色云占比对不上这类只记下来，不替模型改判断。
    """
    lab = dict(label)
    fixes: list[str] = []
    warnings: list[str] = []
    for k in ("colored_cloud_pct", "cloud_cover_pct"):
        v = lab.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and not 0 <= v <= 100:
            lab[k] = min(100, max(0, v))
            fixes.append(f"{k} {v} clamped")
    blocking = sorted(set(lab.get("issues") or []) & BLOCKING_ISSUES)
    if blocking and lab.get("usable"):
        lab["usable"] = False
        fixes.append("usable -> false (" + ", ".join(blocking) + ")")
    if not lab.get("usable"):
        cleared = {"grade": 0, "peak_frame": -1, "colored_cloud_pct": 0, "color_intensity": 0}
        changed = [k for k, v in cleared.items() if lab.get(k) != v]
        if any(lab.get("per_frame_grade") or []):
            changed.append("per_frame_grade")
        lab.update(cleared)
        lab["per_frame_grade"] = [0] * len(lab.get("per_frame_grade") or [])
        if changed:
            fixes.append("unusable: cleared " + ", ".join(changed))
        return lab, fixes, warnings
    per = lab.get("per_frame_grade") or []
    if len(per) == n_frames and per:
        top = max(per)
        if lab.get("grade") != top:
            fixes.append(f"grade {lab.get('grade')} -> {top} (max of per_frame_grade)")
            lab["grade"] = top
        peak = lab.get("peak_frame")
        if top == 0 and peak != -1:
            lab["peak_frame"] = -1
            fixes.append(f"peak_frame {peak} -> -1")
        elif top > 0 and not (isinstance(peak, int) and 0 <= peak < len(per) and per[peak] == top):
            lab["peak_frame"] = per.index(top)
            fixes.append(f"peak_frame {peak} -> {lab['peak_frame']}")
    else:
        warnings.append(f"per_frame_grade has {len(per)} items for {n_frames} frames")
    grade, pct, inten = lab.get("grade"), lab.get("colored_cloud_pct"), lab.get("color_intensity")
    if grade == 0 and (pct or inten):
        warnings.append(f"grade 0 with colored_cloud_pct {pct}, color_intensity {inten}")
    if isinstance(grade, int) and grade >= 1 and (not pct or not inten):
        warnings.append(f"grade {grade} with colored_cloud_pct {pct}, color_intensity {inten}")
    return lab, fixes, warnings


@dataclass(frozen=True)
class LabelConfig:
    model: str = "claude-haiku-5-5"
    effort: str = "medium"
    frames_per_event: int = 6
    min_frames: int = 3
    claude_bin: str = "claude"
    timeout_s: int = 300
    lookback_days: int = 3
    max_events: int = 400
    max_utilization: float = 0.8
    max_consecutive_failures: int = 3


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
        claude_bin=env.get("YUUYAKE_CLAUDE_BIN") or doc.get("claude_bin", base.claude_bin),
        timeout_s=int(doc.get("timeout_s", base.timeout_s)),
        lookback_days=int(doc.get("lookback_days", base.lookback_days)),
        max_events=int(doc.get("max_events", base.max_events)),
        max_utilization=float(doc.get("max_utilization", base.max_utilization)),
        max_consecutive_failures=int(doc.get("max_consecutive_failures", base.max_consecutive_failures)),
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


def event_content(ev: EventFrames, data_dir: Path) -> list[dict]:
    """一个事件的用户消息：相机与事件说明、逐帧时刻和太阳高度、图像（base64 JPEG）。"""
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
    return content


class LabelError(RuntimeError):
    pass


class UsageLimited(LabelError):
    """订阅额度用完或被限流：本轮停下，留给下一轮。"""


@dataclass
class Reply:
    label: dict
    model: str | None = None
    usage: dict = field(default_factory=dict)
    cost_usd: float | None = None  # Claude Code 按标价折算的等值金额；订阅不另外计费
    utilization: dict = field(default_factory=dict)  # {"five_hour": 0.43, "seven_day": 0.39}


def parse_stream(stdout: str, returncode: int = 0, stderr: str = "") -> Reply:
    """解析 ``claude -p --output-format stream-json`` 的输出。"""
    result, rate = None, {}
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("type") == "result":
            result = msg
        elif msg.get("type") == "rate_limit_event":
            rate = msg.get("rate_limit_info") or {}
    windows = rate.get("unifiedWindows") or {}
    utilization = {k: w.get("utilization") for k, w in windows.items() if isinstance(w, dict)}
    if rate.get("status") == "rejected":
        raise UsageLimited(f"{rate.get('rateLimitType')} window rejected")
    if result is None:
        raise LabelError(f"no result (exit {returncode}): {(stderr or '').strip()[-300:]}")
    if result.get("is_error") or result.get("subtype") != "success":
        text = str(result.get("result") or result.get("errors") or result.get("subtype"))[:300]
        if "limit" in text.lower():
            raise UsageLimited(text)
        raise LabelError(f"claude error ({result.get('subtype')}): {text}")
    label = result.get("structured_output")
    if not isinstance(label, dict):
        raise LabelError("result has no structured_output")
    usage = result.get("usage") or {}
    return Reply(
        label=label,
        model=next(iter(result.get("modelUsage") or {}), None),
        usage={
            k: usage.get(k, 0)
            for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        },
        cost_usd=result.get("total_cost_usd"),
        utilization=utilization,
    )


class ClaudeCode:
    """一次调用标一个事件。``run`` 可替换，测试里不真正启动进程。"""

    def __init__(
        self, cfg: LabelConfig, cwd: Path, run=subprocess.run, *, system_prompt: str = SYSTEM_PROMPT, schema: dict = LABEL_SCHEMA
    ):
        self.cfg = cfg
        self.cwd = Path(cwd)
        self._run = run
        self.system_prompt = system_prompt
        self.schema = schema

    def argv(self) -> list[str]:
        return [
            self.cfg.claude_bin,
            "-p",
            "--model",
            self.cfg.model,
            "--effort",
            self.cfg.effort,
            "--system-prompt",
            self.system_prompt,
            "--json-schema",
            json.dumps(self.schema, separators=(",", ":")),
            "--tools",
            "",
            "--strict-mcp-config",
            "--setting-sources",
            "",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
        ]

    def label(self, content: list[dict]) -> Reply:
        # 空的工作目录：不会读到任何项目的 CLAUDE.md
        self.cwd.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"type": "user", "message": {"role": "user", "content": content}})
        env = {**os.environ, "DISABLE_AUTOUPDATER": "1"}
        try:
            proc = self._run(
                self.argv(),
                input=line + "\n",
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=self.cfg.timeout_s,
                cwd=self.cwd,
                env=env,
            )
        except FileNotFoundError as e:
            raise LabelError(f"claude CLI not found: {self.cfg.claude_bin}") from e
        except subprocess.TimeoutExpired as e:
            raise LabelError(f"claude timed out after {self.cfg.timeout_s}s") from e
        return parse_stream(proc.stdout, proc.returncode, proc.stderr)


class LabelStore:
    """labels/vlm/ 下的永久存档：每个事件日期一个 jsonl，每行一个事件。"""

    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "labels" / "vlm"
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, day: str) -> Path:
        return self.root / f"{day.replace('-', '')}.jsonl"

    def records(self, day: str) -> list[dict]:
        path = self.path(day)
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def labeled_keys(self, day: str, model: str, *, current_prompt_only: bool = False) -> set[tuple[str, str, str]]:
        """这个模型已经标过的事件。默认任何提示词版本都算；``current_prompt_only`` 时只算当前版本（重标用）。"""
        return {
            (r["camera_id"], r["event_date"], r["event"])
            for r in self.records(day)
            if r.get("model") == model
            and r.get("label")
            and (not current_prompt_only or r.get("prompt_version") == PROMPT_VERSION)
        }

    def add(self, rec: dict) -> None:
        with self.path(rec["event_date"]).open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    @property
    def runs_path(self) -> Path:
        return self.root / "runs.jsonl"

    def add_run(self, rec: dict) -> None:
        """每轮一行：事件数、token、订阅占用（看板的「每日 Claude 额度」用）。"""
        with self.runs_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def runs(self) -> list[dict]:
        if not self.runs_path.exists():
            return []
        return [json.loads(line) for line in self.runs_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def recent_days(now: datetime, n: int) -> list[str]:
    """最近 n 个 JST 日期，旧的在前（离删除最近的先标）。"""
    today = now.astimezone(JST).date()
    return [(today - timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]


def _record(ev: EventFrames, cfg: LabelConfig, reply: Reply) -> dict:
    label, fixes, warnings = normalize_label(reply.label, len(ev.frames))
    rec = {
        "camera_id": ev.camera.id,
        "event_date": ev.event_date,
        "event": ev.event,
        "labeler": "vlm",
        "backend": "claude-code",
        "model": cfg.model,
        "model_used": reply.model,
        "effort": cfg.effort,
        "prompt_version": PROMPT_VERSION,
        "frames": ev.frames,
        "created_utc": iso_utc(utcnow()),
        "label": label,
        "usage": reply.usage,
        "cost_usd_equiv": reply.cost_usd,
    }
    if fixes:
        rec["fixes"] = fixes
    if warnings:
        rec["warnings"] = warnings
    return rec


def run_labels(
    runner,
    store: FrameStore,
    labels: LabelStore,
    cameras: list[Camera],
    days: list[str],
    cfg: LabelConfig,
    *,
    now: datetime | None = None,
    limit: int | None = None,
    dry_run: bool = False,
    relabel: bool = False,
) -> dict:
    """给这些日期上还没有标签的事件逐个打分。返回统计；``stopped`` 说明为什么提前停下。

    ``relabel``：只有旧版手册标签的事件也重标（新标签追加在后面，旧的保留）。
    """
    now = now or utcnow()
    todo: list[EventFrames] = []
    skipped: dict[str, int] = {}
    for day in days:
        cands, sk = candidate_events(store, cameras, day, cfg, now)
        for k, v in sk.items():
            skipped[k] = skipped.get(k, 0) + v
        done = labels.labeled_keys(day, cfg.model, current_prompt_only=relabel)
        todo += [e for e in cands if e.key not in done]
    cap = cfg.max_events if limit is None else min(limit, cfg.max_events)
    out = {
        "days": days,
        "model": cfg.model,
        "todo": len(todo),
        "skipped": skipped,
        "labeled": 0,
        "failed": 0,
        "stopped": None,
        "utilization": {},
        "cost_usd_equiv": 0.0,
    }
    if dry_run:
        return out
    started = utcnow()
    first_util: dict = {}
    tokens = {"input": 0, "output": 0}
    streak = 0
    for ev in todo[:cap]:
        try:
            reply = runner.label(event_content(ev, store.data_dir))
        except UsageLimited as e:
            out["stopped"] = f"usage limit: {e}"
            log.warning("label: stopping, %s", e)
            break
        except (LabelError, OSError) as e:
            out["failed"] += 1
            streak += 1
            log.warning("label: %s failed: %s", ev.custom_id, e)
            if streak >= cfg.max_consecutive_failures:
                out["stopped"] = f"{streak} consecutive failures"
                break
            continue
        streak = 0
        labels.add(_record(ev, cfg, reply))
        first_util = first_util or reply.utilization
        u = reply.usage
        tokens["input"] += u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
        tokens["output"] += u.get("output_tokens", 0)
        out["labeled"] += 1
        out["cost_usd_equiv"] += reply.cost_usd or 0.0
        out["utilization"] = reply.utilization
        used = [v for v in reply.utilization.values() if isinstance(v, int | float)]
        if used and max(used) >= cfg.max_utilization:
            out["stopped"] = f"subscription utilization {max(used):.2f} >= {cfg.max_utilization}"
            log.info("label: pausing, %s", out["stopped"])
            break
    else:
        if len(todo) > cap:
            out["stopped"] = f"reached max_events {cap}"
    out["cost_usd_equiv"] = round(out["cost_usd_equiv"], 4)
    if out["labeled"] or out["failed"]:
        labels.add_run(
            {
                "started_utc": iso_utc(started),
                "finished_utc": iso_utc(utcnow()),
                "model": cfg.model,
                "effort": cfg.effort,
                "prompt_version": PROMPT_VERSION,
                "todo": len(todo),
                "labeled": out["labeled"],
                "failed": out["failed"],
                "stopped": out["stopped"],
                "tokens": tokens,
                "cost_usd_equiv": out["cost_usd_equiv"],
                "utilization_first": first_util,
                "utilization_last": out["utilization"],
            }
        )
    log.info("label: %d labeled, %d failed, %d todo (%s)", out["labeled"], out["failed"], len(todo), out["stopped"] or "done")
    return out
