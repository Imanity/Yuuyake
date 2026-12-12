"""一次「预报发布」：选定各模式可用的运行 → 沿太阳方向取点 → 取云量 → 基线打分 → 存档。

存档是永久的（见 DESIGN「保留策略」）：``derived/forecast/<JST 日期>/<发布时刻 UTC>.json.gz``。
每条记录以 ``(camera_id, event_date, event)`` 关联采集索引的 windows 表和以后的标签。
实时发布和补算（``kind = live / backfill``）用同一套选运行规则，见 models.run_for。
"""

from __future__ import annotations

import gzip
import json
import logging
import math
import os
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from yuuyake import solar
from yuuyake.catalog import Camera
from yuuyake.collector.windows import windows_for
from yuuyake.forecast import baseline
from yuuyake.forecast.geometry import grid_key, sun_path
from yuuyake.forecast.models import MODELS, run_for
from yuuyake.forecast.openmeteo import OpenMeteo, OpenMeteoError
from yuuyake.settings import REPO_ROOT, Settings
from yuuyake.timeutil import JST, iso_utc, jst_date, utcnow

log = logging.getLogger(__name__)

SCHEMA = 1
ATTRIBUTION = "Weather data by Open-Meteo.com (CC BY 4.0)"
VAR_KEYS = {"cloud_cover_low": "low", "cloud_cover_mid": "mid", "cloud_cover_high": "high", "cloud_cover": "total"}


def attribution(models) -> str:
    return f"{ATTRIBUTION}; " + ", ".join(MODELS[m].source for m in models)


@dataclass(frozen=True)
class ForecastConfig:
    models: tuple[str, ...] = ("jma_msm", "ecmwf_ifs")
    distances_km: tuple[float, ...] = (0, 25, 50, 100, 200, 300)
    horizon_h: float = 24.0
    chunk: int = 100


def load_forecast_config(path: Path | None = None, env: dict | None = None) -> ForecastConfig:
    env = os.environ if env is None else env
    path = Path(path or env.get("YUUYAKE_FORECAST_CONFIG") or REPO_ROOT / "config" / "forecast.toml")
    doc = tomllib.loads(path.read_text(encoding="utf-8")).get("forecast", {}) if path.exists() else {}
    base = ForecastConfig()
    models = tuple(doc.get("models", base.models))
    unknown = [m for m in models if m not in MODELS]
    if unknown:
        raise ValueError(f"unknown models in {path}: {unknown}")
    dists = tuple(float(d) for d in doc.get("distances_km", base.distances_km))
    if not dists or dists[0] != 0:
        raise ValueError("distances_km must start with 0 (the observer)")
    return ForecastConfig(models, dists, float(doc.get("horizon_h", base.horizon_h)), int(doc.get("chunk", base.chunk)))


@dataclass
class Target:
    camera: Camera
    event: str
    event_date: str
    event_utc: datetime
    sun_az_deg: float
    points: list[tuple[float, float]]
    slots: dict[str, list[int]] = field(default_factory=dict)  # 模式 → 每个距离对应的去重点下标


def plan_targets(cameras: list[Camera], settings: Settings, issue_utc: datetime, horizon_h: float, distances) -> list[Target]:
    """发布时刻之后 horizon_h 小时内的所有日出、日落事件。"""
    end = issue_utc + timedelta(hours=horizon_h)
    day0 = jst_date(issue_utc)
    out = []
    for cam in cameras:
        for k in (-1, 0, 1, 2):
            for w in windows_for(cam, day0 + timedelta(days=k), settings):
                if issue_utc < w.event_utc <= end:
                    az = solar.position(w.event_utc, cam.lat, cam.lon).azimuth_deg
                    out.append(
                        Target(
                            cam,
                            w.event,
                            w.event_date.isoformat(),
                            w.event_utc,
                            az,
                            sun_path(cam.lat, cam.lon, az, list(distances)),
                        )
                    )
    out.sort(key=lambda t: (t.event_utc, t.camera.code))
    return out


def _dedupe(targets: list[Target], model: str) -> list[tuple[float, float]]:
    res = MODELS[model].grid_deg
    index: dict[tuple[int, int], int] = {}
    points: list[tuple[float, float]] = []
    for t in targets:
        slots = []
        for lat, lon in t.points:
            key = grid_key(lat, lon, res)
            if key not in index:
                index[key] = len(points)
                points.append((lat, lon))
            slots.append(index[key])
        t.slots[model] = slots
    return points


def estimate_calls(targets: list[Target], models) -> dict[str, int]:
    return {m: len(_dedupe(targets, m)) for m in models}


def issue_forecast(
    cameras: list[Camera],
    settings: Settings,
    cfg: ForecastConfig,
    api: OpenMeteo,
    issue_utc: datetime,
    *,
    now: datetime | None = None,
) -> dict:
    now = now or utcnow()
    issue_utc = issue_utc.astimezone(timezone.utc).replace(second=0, microsecond=0)
    targets = plan_targets(cameras, settings, issue_utc, cfg.horizon_h, cfg.distances_km)
    models_meta: dict[str, dict] = {}
    runs = {}
    for model in cfg.models:
        spec = MODELS[model]
        points = _dedupe(targets, model)
        meta = {"points": len(points), "calls": 0.0, "run_utc": None, "error": None}
        models_meta[model] = meta
        if not targets:
            continue
        last_event = max(t.event_utc for t in targets)
        for back in (0, 1):
            run = run_for(spec, issue_utc, back)
            hours = math.ceil((last_event - run).total_seconds() / 3600) + 2
            if hours > spec.max_lead_h:
                meta["error"] = f"needs {hours} h > max lead {spec.max_lead_h} h"
                break
            try:
                data = api.single_run(model, run, points, hours)
            except OpenMeteoError as exc:
                log.warning("forecast: %s run %s unavailable (%s)", model, iso_utc(run), exc)
                meta["error"] = str(exc)
                continue
            runs[model] = data
            meta.update(run_utc=iso_utc(run), calls=data.calls, error=None, fallback=back)
            break

    events = []
    for t in targets:
        inputs, scores = {}, {}
        for model, data in runs.items():
            row = {}
            for var, key in VAR_KEYS.items():
                row[key] = [_r(data.at(var, p, t.event_utc)) for p in t.slots[model]]
            inputs[model] = row
            scores[model] = baseline.score_path(list(cfg.distances_km), row["low"], row["mid"], row["high"], row["total"])
        events.append(
            {
                "camera_id": t.camera.id,
                "code": t.camera.code,
                "event": t.event,
                "event_date": t.event_date,
                "event_utc": iso_utc(t.event_utc),
                "sun_az_deg": round(t.sun_az_deg, 1),
                "lead_h": round((t.event_utc - issue_utc).total_seconds() / 3600, 2),
                "inputs": inputs,
                "scores": {m: s.as_dict() for m, s in scores.items()},
                "ensemble": baseline.ensemble(scores),
            }
        )
    return {
        "schema": SCHEMA,
        "method": baseline.VERSION,
        "kind": "live" if abs((now - issue_utc).total_seconds()) < 3600 else "backfill",
        "issued_utc": iso_utc(issue_utc),
        "created_utc": iso_utc(now),
        "distances_km": list(cfg.distances_km),
        "models": models_meta,
        "attribution": attribution(cfg.models),
        "events": events,
    }


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 1)


def archive_path(data_dir: Path, issue_utc: datetime) -> Path:
    issue_utc = issue_utc.astimezone(timezone.utc)
    day = jst_date(issue_utc).strftime("%Y%m%d")
    return Path(data_dir) / "derived" / "forecast" / day / f"{issue_utc:%Y%m%dT%H%MZ}.json.gz"


def write_archive(data_dir: Path, doc: dict) -> Path:
    path = archive_path(data_dir, datetime.fromisoformat(doc["issued_utc"].replace("Z", "+00:00")))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)
    return path


def read_archive(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def latest_archive(data_dir: Path, day=None) -> Path | None:
    root = Path(data_dir) / "derived" / "forecast"
    if not root.exists():
        return None
    days = sorted(p for p in root.iterdir() if p.is_dir() and (day is None or p.name == day.strftime("%Y%m%d")))
    for d in reversed(days):
        files = sorted(d.glob("*.json.gz"))
        if files:
            return files[-1]
    return None


def issue_times(day, times_jst: list[str]) -> list[datetime]:
    """某个 JST 日期上的名义发布时刻（如 01:00、13:00 JST）。"""
    out = []
    for hhmm in times_jst:
        h, m = (int(x) for x in hhmm.split(":"))
        out.append(datetime(day.year, day.month, day.day, h, m, tzinfo=JST).astimezone(timezone.utc))
    return out
