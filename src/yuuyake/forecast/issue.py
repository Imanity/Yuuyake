"""一次「推测发布」：选定各模式可用的运行 → 按三种方法的需要取点 → 取数 → 打分 → 存档。

存档是永久的（见 DESIGN「保留策略」）：``derived/forecast/<JST 日期>/<发布时刻 UTC>.json.gz``。
每条记录以 ``(camera_id, event_date, event)`` 关联采集索引的 windows 表和以后的标签。
实时发布和补算（``kind = live / backfill``）用同一套选运行规则，见 models.run_for。

取数（每个气象模型三组，三种方法共用，按坐标计费）：
- near：观测点附近（≤ near_km）的分层云量、湿度、降水、能见度、边界层高度，模式原生格点；
- levels：截面上近处几列的气压层云量和 500 hPa 温度、高度（sunsetglow 式用）；
- far：远处的点（本站基线的 100–300 km、Skyglow 式的上游三圈、sunsetglow 式的远处各列）按 far_grid_deg 格点就近取，
  有分层云量和气压层云量；
另外按观测点取一次 CAMS 气溶胶（Skyglow 式和 sunsetglow 式用）。

重做（``redo``）：方法改版后重算旧的发布，发布时刻不变，写成 ``<发布时刻>.redo.json.gz``，原存档保留。
只重算本站基线时直接用存档里的输入，不调用 Open-Meteo。同一个发布时刻有多份存档时，读者按 ``best_per_issue`` 取一份。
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
from yuuyake.forecast import baseline, skyglow, sunsetglow
from yuuyake.forecast.geometry import destination, grid_key
from yuuyake.forecast.methods import METHODS, versions
from yuuyake.forecast.models import FAMILIES, MODELS, ModelSpec, run_for
from yuuyake.forecast.openmeteo import OpenMeteo, OpenMeteoError, call_weight
from yuuyake.settings import REPO_ROOT, Settings
from yuuyake.timeutil import JST, iso_utc, jst_date, utcnow

log = logging.getLogger(__name__)

SCHEMA = 2
ATTRIBUTION = "Weather data by Open-Meteo.com (CC BY 4.0)"
LAYER_KEYS = {"cloud_cover_low": "low", "cloud_cover_mid": "mid", "cloud_cover_high": "high", "cloud_cover": "total"}
NEAR_VARS = (
    "cloud_cover",
    "cloud_cover_low",
    "cloud_cover_mid",
    "cloud_cover_high",
    "relative_humidity_2m",
    "precipitation",
    "visibility",
    "boundary_layer_height",
)
FEEDS = ("near", "levels", "far")
SUNSETGLOW_SHIFT_MIN = 15  # sunsetglow 的云场取日落后（日出前）15 分钟
REDO_SUFFIX = ".redo.json.gz"


def attribution(models) -> str:
    sources = []
    for fam in models:
        f = FAMILIES[fam]
        for m in (f.near, f.levels_model):
            if MODELS[m].source not in sources:
                sources.append(MODELS[m].source)
    return f"{ATTRIBUTION}; " + ", ".join(sources) + ", CAMS (aerosol)"


@dataclass(frozen=True)
class ForecastConfig:
    models: tuple[str, ...] = ("ecmwf_ifs",)
    methods: tuple[str, ...] = ("yuuyake", "skyglow", "sunsetglow")
    distances_km: tuple[float, ...] = (0, 25, 50, 100, 200, 300)
    section_km: tuple[float, ...] = (-300, -200, -150, -100, -50, 0, 50, 100, 150, 200, 300, 400, 500, 600, 700)
    near_km: float = 50.0
    far_grid_deg: float = 0.5
    aod_grid_deg: float = 0.4
    horizon_h: float = 24.0
    chunk: int = 100
    daily_budget: float = 9000.0


def load_forecast_config(path: Path | None = None, env: dict | None = None) -> ForecastConfig:
    env = os.environ if env is None else env
    path = Path(path or env.get("YUUYAKE_FORECAST_CONFIG") or REPO_ROOT / "config" / "forecast.toml")
    doc = tomllib.loads(path.read_text(encoding="utf-8")).get("forecast", {}) if path.exists() else {}
    base = ForecastConfig()
    models = tuple(doc.get("models", base.models))
    unknown = [m for m in models if m not in FAMILIES]
    if unknown:
        raise ValueError(f"unknown models in {path}: {unknown}")
    methods = tuple(doc.get("methods", base.methods))
    unknown = [m for m in methods if m not in METHODS]
    if unknown:
        raise ValueError(f"unknown methods in {path}: {unknown}")
    dists = tuple(float(d) for d in doc.get("distances_km", base.distances_km))
    if not dists or dists[0] != 0:
        raise ValueError("distances_km must start with 0 (the observer)")
    section = tuple(float(x) for x in doc.get("section_km", base.section_km))
    if 0 not in section or list(section) != sorted(section):
        raise ValueError("section_km must be sorted and contain 0 (the observer)")
    return ForecastConfig(
        models,
        methods,
        dists,
        section,
        float(doc.get("near_km", base.near_km)),
        float(doc.get("far_grid_deg", base.far_grid_deg)),
        float(doc.get("aod_grid_deg", base.aod_grid_deg)),
        float(doc.get("horizon_h", base.horizon_h)),
        int(doc.get("chunk", base.chunk)),
        float(doc.get("daily_budget", base.daily_budget)),
    )


@dataclass
class Target:
    camera: Camera
    event: str
    event_date: str
    event_utc: datetime
    sun_az_deg: float
    refs: dict[str, dict[str, list]] = field(default_factory=dict)  # 模式 → {"path"/"section"/"rings": [(组, 下标)…]}
    aod_ref: int | None = None


def plan_targets(cameras: list[Camera], settings: Settings, issue_utc: datetime, horizon_h: float) -> list[Target]:
    """发布时刻之后 horizon_h 小时内的所有日出、日落事件。"""
    end = issue_utc + timedelta(hours=horizon_h)
    day0 = jst_date(issue_utc)
    out = []
    for cam in cameras:
        for k in (-1, 0, 1, 2):
            for w in windows_for(cam, day0 + timedelta(days=k), settings):
                if issue_utc < w.event_utc <= end:
                    az = solar.position(w.event_utc, cam.lat, cam.lon).azimuth_deg
                    out.append(Target(cam, w.event, w.event_date.isoformat(), w.event_utc, az))
    out.sort(key=lambda t: (t.event_utc, t.camera.code))
    return out


class PointSet:
    """按格子去重的取点集合。snap=True 时请求格子中心（远处的点），否则请求第一个落进格子的点（近处，与 v0 一致）。

    给了 spec 时，模式范围以外的点不请求，add 返回 None（当缺测处理）。
    """

    def __init__(self, res_deg: float, snap: bool = False, spec: ModelSpec | None = None):
        self.res = res_deg
        self.snap = snap
        self.spec = spec
        self.index: dict[tuple[int, int], int | None] = {}
        self.points: list[tuple[float, float]] = []
        self.outside = 0

    def add(self, lat: float, lon: float) -> int | None:
        key = grid_key(lat, lon, self.res)
        if key not in self.index:
            if self.snap:
                lat, lon = round(key[0] * self.res, 4), round(key[1] * self.res, 4)
            if self.spec is not None and not self.spec.covers(lat, lon):
                self.index[key] = None
                self.outside += 1
            else:
                self.index[key] = len(self.points)
                self.points.append((lat, lon))
        return self.index[key]

    def __len__(self) -> int:
        return len(self.points)


def _offset(cam: Camera, az: float, x: float) -> tuple[float, float]:
    """沿方位 az 走 x km；x 为负时朝反方向。"""
    return destination(cam.lat, cam.lon, az if x >= 0 else (az + 180) % 360, abs(x))


def level_vars(levels, *, far: bool) -> tuple[str, ...]:
    if far:  # 远处不取 1000 hPa（贴地的雾不影响远处的光路），换成分层云量
        return ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high") + tuple(f"cloud_cover_{p}hPa" for p in levels if p != 1000)
    return tuple(f"cloud_cover_{p}hPa" for p in levels) + ("temperature_500hPa", "geopotential_height_500hPa")


@dataclass
class Plan:
    targets: list[Target]
    feeds: dict[str, dict[str, PointSet]]  # 模式 → 组 → 点
    aod: PointSet

    def calls(self, cfg: ForecastConfig) -> dict[str, float]:
        out = {}
        for fam, feeds in self.feeds.items():
            f = FAMILIES[fam]
            weights = {
                "near": call_weight(len(NEAR_VARS)),
                "levels": call_weight(len(level_vars(f.levels, far=False))),
                "far": call_weight(len(level_vars(f.levels, far=True))),
            }
            out[fam] = round(sum(len(ps) * weights[k] for k, ps in feeds.items()), 1)
        if len(self.aod):
            out["aod"] = float(len(self.aod))
        return out


def plan(cameras: list[Camera], settings: Settings, cfg: ForecastConfig, issue_utc: datetime) -> Plan:
    targets = plan_targets(cameras, settings, issue_utc, cfg.horizon_h)
    feeds: dict[str, dict[str, PointSet]] = {}
    for fam in cfg.models:
        f = FAMILIES[fam]
        near, levels = MODELS[f.near], MODELS[f.levels_model]
        feeds[fam] = {
            "near": PointSet(near.grid_deg, spec=near),
            "levels": PointSet(levels.grid_deg, spec=levels),
            "far": PointSet(cfg.far_grid_deg, snap=True, spec=levels),
        }
    aod = PointSet(cfg.aod_grid_deg, snap=True)
    want = set(cfg.methods)
    for t in targets:
        cam, az = t.camera, t.sun_az_deg
        if want & {"skyglow", "sunsetglow"}:
            t.aod_ref = aod.add(cam.lat, cam.lon)
        rings = [(d, a) for d, a in skyglow.ring_geometry() if skyglow.upstream_weight(az, a, d) > 0] if "skyglow" in want else []
        for fam, ps in feeds.items():
            refs: dict[str, list] = {"path": [], "section": [], "rings": []}
            for d in cfg.distances_km if want & {"yuuyake", "skyglow"} else ():
                lat, lon = _offset(cam, az, d)
                feed = "near" if d <= cfg.near_km else "far"
                refs["path"].append((feed, ps[feed].add(lat, lon)))
            for x in cfg.section_km if "sunsetglow" in want else ():
                lat, lon = _offset(cam, az, x)
                feed = "levels" if abs(x) <= cfg.near_km else "far"
                refs["section"].append((feed, ps[feed].add(lat, lon)))
            for d, a in rings:
                lat, lon = destination(cam.lat, cam.lon, a, d)
                refs["rings"].append((d, a, "far", ps["far"].add(lat, lon)))
            t.refs[fam] = refs
    return Plan(targets, feeds, aod)


def estimate_calls(cameras: list[Camera], settings: Settings, cfg: ForecastConfig, issue_utc: datetime) -> dict:
    p = plan(cameras, settings, cfg, issue_utc)
    by = p.calls(cfg)
    return {"events": len(p.targets), "calls_by_model": by, "calls": round(sum(by.values()), 1)}


def _fetch(api: OpenMeteo, model: str, points, variables, issue_utc: datetime, last_utc: datetime) -> tuple[object | None, dict]:
    spec = MODELS[model]
    meta = {"model": model, "points": len(points), "calls": 0.0, "run_utc": None, "error": None}
    if not points:
        return None, meta
    for back in (0, 1):
        run = run_for(spec, issue_utc, back)
        hours = math.ceil((last_utc - run).total_seconds() / 3600) + 2
        if hours > spec.max_lead_h:
            meta["error"] = f"needs {hours} h > max lead {spec.max_lead_h} h"
            break
        try:
            data = api.single_run(model, run, points, hours, variables)
        except OpenMeteoError as exc:
            log.warning("forecast: %s run %s unavailable (%s)", model, iso_utc(run), exc)
            meta["error"] = str(exc)
            continue
        meta.update(run_utc=iso_utc(run), calls=data.calls, error=None, fallback=back)
        return data, meta
    return None, meta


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
    p = plan(cameras, settings, cfg, issue_utc)
    targets = p.targets
    last = max((t.event_utc for t in targets), default=issue_utc) + timedelta(minutes=SUNSETGLOW_SHIFT_MIN + 5)
    first = min((t.event_utc for t in targets), default=issue_utc) - timedelta(minutes=SUNSETGLOW_SHIFT_MIN + 5)

    runs: dict[str, dict[str, object]] = {}
    models_meta: dict[str, dict] = {}
    for fam in cfg.models:
        f = FAMILIES[fam]
        variables = {"near": NEAR_VARS, "levels": level_vars(f.levels, far=False), "far": level_vars(f.levels, far=True)}
        model_of = {"near": f.near, "levels": f.levels_model, "far": f.levels_model}
        runs[fam] = {}
        feeds_meta = {}
        for feed in FEEDS:
            data, meta = _fetch(api, model_of[feed], p.feeds[fam][feed].points, variables[feed], issue_utc, last)
            meta["outside"] = p.feeds[fam][feed].outside
            if data is not None:
                runs[fam][feed] = data
            feeds_meta[feed] = meta
        models_meta[fam] = {
            "feeds": feeds_meta,
            "calls": round(sum(m["calls"] for m in feeds_meta.values()), 1),
            "run_utc": feeds_meta["near"]["run_utc"],
            "error": feeds_meta["near"]["error"],
        }

    aod_data, aod_meta = None, {"points": len(p.aod), "calls": 0.0, "error": None}
    if len(p.aod):
        try:
            aod_data = api.air_quality(p.aod.points, first - timedelta(hours=1), last + timedelta(hours=1))
            aod_meta["calls"] = aod_data.calls
        except OpenMeteoError as exc:
            log.warning("forecast: aerosol unavailable (%s)", exc)
            aod_meta["error"] = str(exc)

    events = []
    for t in targets:
        aod = aod_data.at("aerosol_optical_depth", t.aod_ref, t.event_utc) if aod_data is not None and t.aod_ref is not None else None
        inputs, guesses = {}, {m: {} for m in cfg.methods}
        for fam in cfg.models:
            data = runs.get(fam, {})
            refs = t.refs[fam]
            if refs["path"] and "near" in data:
                row = {key: [_r(_value(data, ref, var, t.event_utc)) for ref in refs["path"]] for var, key in LAYER_KEYS.items()}
                inputs[fam] = row
                if "yuuyake" in guesses:
                    s = baseline.score_path(list(cfg.distances_km), row["low"], row["mid"], row["high"], row["total"])
                    guesses["yuuyake"][fam] = _baseline_guess(s)
                if "skyglow" in guesses:
                    guesses["skyglow"][fam] = _skyglow(t, data, refs, aod)
            if "sunsetglow" in guesses and refs["section"] and "levels" in data:
                guesses["sunsetglow"][fam] = _sunsetglow(t, data, refs, FAMILIES[fam].levels, cfg.section_km, aod)
        events.append(
            {
                "camera_id": t.camera.id,
                "code": t.camera.code,
                "event": t.event,
                "event_date": t.event_date,
                "event_utc": iso_utc(t.event_utc),
                "sun_az_deg": round(t.sun_az_deg, 1),
                "lead_h": round((t.event_utc - issue_utc).total_seconds() / 3600, 2),
                "aod": None if aod is None else round(aod, 3),
                "inputs": inputs,
                "guesses": guesses,
            }
        )
    return {
        "schema": SCHEMA,
        "methods": {m: METHODS[m][1] for m in cfg.methods},
        "kind": "live" if abs((now - issue_utc).total_seconds()) < 3600 else "backfill",
        "issued_utc": iso_utc(issue_utc),
        "created_utc": iso_utc(now),
        "distances_km": list(cfg.distances_km),
        "section_km": list(cfg.section_km),
        "far_grid_deg": cfg.far_grid_deg,
        "models": models_meta,
        "aod": aod_meta,
        "calls": round(sum(m["calls"] for m in models_meta.values()) + aod_meta["calls"], 1),
        "attribution": attribution(cfg.models),
        "events": events,
    }


def _value(data: dict, ref: tuple, var: str, when: datetime) -> float | None:
    feed, i = ref[-2], ref[-1]
    run = data.get(feed)
    if i is None or run is None or var not in run.values:  # 模式范围外，或这一组没取到
        return None
    return run.at(var, i, when)


def _skyglow(t: Target, data: dict, refs: dict, aod: float | None) -> dict:
    center = refs["path"][0]
    w = {
        "cc_low": _value(data, center, "cloud_cover_low", t.event_utc),
        "cc_mid": _value(data, center, "cloud_cover_mid", t.event_utc),
        "cc_high": _value(data, center, "cloud_cover_high", t.event_utc),
        "rh": _value(data, center, "relative_humidity_2m", t.event_utc),
        "precip": _value(data, center, "precipitation", t.event_utc),
        "vis": _value(data, center, "visibility", t.event_utc),
        "blh": _value(data, center, "boundary_layer_height", t.event_utc),
        "aod": aod,
        "aod_up": aod,
    }
    for key in ("low", "mid", "high"):
        var = f"cloud_cover_{key}"
        samples = [(0.0, skyglow.CENTER_AZIMUTH, w[f"cc_{key}"])]
        samples += [(d, a, _value(data, ref, var, t.event_utc)) for d, a, *ref in refs["rings"]]
        w[f"cc_{key}_up"] = skyglow.upstream_mean(t.sun_az_deg, samples)
    elev = solar.position(t.event_utc, t.camera.lat, t.camera.lon).elevation_deg
    return skyglow.assess(w, elev)


def _sunsetglow(t: Target, data: dict, refs: dict, levels, section_km, aod: float | None) -> dict:
    sign = 1 if t.event == "sunset" else -1
    when = t.event_utc + timedelta(minutes=sign * SUNSETGLOW_SHIFT_MIN)
    obs = refs["section"][list(section_km).index(0.0)]
    t500 = _value(data, obs, "temperature_500hPa", when)
    z500 = _value(data, obs, "geopotential_height_500hPa", when)
    cols = [sunsetglow.column({p: _value(data, ref, f"cloud_cover_{p}hPa", when) for p in levels}, t500, z500) for ref in refs["section"]]
    if not any(cols):
        return {"value": None, "grade": None}
    # 模式范围以外（例如 MSM 东边界外）的列为空：沿用最近一列有数据的
    filled = list(cols)
    for i, c in enumerate(cols):
        if not c:
            j = min((j for j, cc in enumerate(cols) if cc), key=lambda j: abs(section_km[j] - section_km[i]))
            filled[i] = cols[j]
    elev = {
        m: solar.position(t.event_utc + timedelta(minutes=sign * m), t.camera.lat, t.camera.lon).elevation_deg
        for m in sunsetglow.OFFSETS
    }
    return sunsetglow.forecast(list(section_km), filled, aod, elev)


def _baseline_guess(s: baseline.Score) -> dict:
    d = s.as_dict()
    return {"value": d.pop("glow"), **d}


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 1)


# ---- 重做：方法改版后重算旧的发布 ---------------------------------------------------


def rescore_baseline(doc: dict, *, now: datetime | None = None) -> dict:
    """只用存档里的输入重算本站基线（不调用 Open-Meteo），得到 schema 2 的存档；存档里已有的其他方法原样保留。"""
    now = now or utcnow()
    dists = doc["distances_km"]
    events = []
    for ev in doc["events"]:
        guesses = {"yuuyake": {}} | {m: v for m, v in (ev.get("guesses") or {}).items() if m != "yuuyake"}
        for fam, row in (ev.get("inputs") or {}).items():
            s = baseline.score_path(dists, row["low"], row["mid"], row["high"], row["total"])
            guesses["yuuyake"][fam] = _baseline_guess(s)
        events.append({k: v for k, v in ev.items() if k not in ("scores", "ensemble", "guesses")} | {"guesses": guesses})
    models = {}
    for fam, meta in (doc.get("models") or {}).items():
        models[fam] = meta if "feeds" in meta else {"feeds": {"near": meta}, "calls": meta.get("calls", 0.0), "run_utc": meta.get("run_utc"), "error": meta.get("error")}
    return {
        **{k: v for k, v in doc.items() if k not in ("method", "events", "models")},
        "schema": SCHEMA,
        "methods": versions(doc) | {"yuuyake": baseline.VERSION},
        "kind": doc.get("kind"),
        "created_utc": iso_utc(now),
        "models": models,
        "calls": 0.0,
        "redo_of": origin(doc),
        "events": events,
    }


def origin(doc: dict) -> dict:
    """重做的来源：一直指向最初的存档，重做过的再重做也不变。"""
    return doc.get("redo_of") or {"created_utc": doc.get("created_utc"), "kind": doc.get("kind"), "methods": versions(doc)}


def archive_rank(doc: dict) -> tuple:
    """同一发布时刻的多份存档里谁优先：schema 高的、方法多的、后生成的。"""
    return (doc.get("schema", 1), len(versions(doc)), doc.get("created_utc") or "")


def best_per_issue(docs: list[dict]) -> list[dict]:
    """同一个发布时刻有多份存档（原始、重做）时取一份：schema 高的、方法多的、后生成的优先。按发布时刻排序。"""
    best: dict[str, dict] = {}
    for d in docs:
        cur = best.get(d["issued_utc"])
        if cur is None or archive_rank(d) > archive_rank(cur):
            best[d["issued_utc"]] = d
    return [best[k] for k in sorted(best)]


# ---- 存档与用量 -----------------------------------------------------------------------


def archive_path(data_dir: Path, issue_utc: datetime, *, redo: bool = False) -> Path:
    issue_utc = issue_utc.astimezone(timezone.utc)
    day = jst_date(issue_utc).strftime("%Y%m%d")
    name = f"{issue_utc:%Y%m%dT%H%MZ}" + (REDO_SUFFIX if redo else ".json.gz")
    return Path(data_dir) / "derived" / "forecast" / day / name


def write_archive(data_dir: Path, doc: dict, *, redo: bool = False) -> Path:
    path = archive_path(data_dir, datetime.fromisoformat(doc["issued_utc"].replace("Z", "+00:00")), redo=redo)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)
    return path


def read_archive(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def archive_paths(data_dir: Path) -> list[Path]:
    root = Path(data_dir) / "derived" / "forecast"
    return sorted(root.glob("*/*.json.gz")) if root.exists() else []


def load_archives(data_dir: Path) -> list[dict]:
    """全部存档，同一发布时刻只留一份（见 best_per_issue）。"""
    return best_per_issue([read_archive(p) for p in archive_paths(data_dir)])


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


def usage_path(data_dir: Path) -> Path:
    return Path(data_dir) / "derived" / "forecast" / "usage.jsonl"


def record_usage(data_dir: Path, doc: dict, what: str) -> None:
    """按 UTC 日记下 Open-Meteo 用量（免费层每天 10,000 次，按 UTC 日重置）。"""
    path = usage_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"utc_day": doc["created_utc"][:10], "what": what, "issued_utc": doc["issued_utc"], "calls": doc.get("calls", 0.0), "created_utc": doc["created_utc"]}
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec) + "\n")


def spent_on(data_dir: Path, utc_day: str) -> float:
    path = usage_path(data_dir)
    if not path.exists():
        return 0.0
    total = 0.0
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("utc_day") == utc_day:
            total += rec.get("calls") or 0.0
    return total


def issue_times(day, times_jst: list[str]) -> list[datetime]:
    """某个 JST 日期上的名义发布时刻（如 01:00、13:00 JST）。"""
    out = []
    for hhmm in times_jst:
        h, m = (int(x) for x in hhmm.split(":"))
        out.append(datetime(day.year, day.month, day.day, h, m, tzinfo=JST).astimezone(timezone.utc))
    return out
