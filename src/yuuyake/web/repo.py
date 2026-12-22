"""网页的数据层：只读地汇总索引、推测存档和标签，按事件 ``(camera_id, event_date, event)`` 对齐。

- 索引用只读连接（``mode=ro``），不会和采集器的写入冲突；
- 推测存档和标签按文件修改时间增量缓存：新文件才解析，解压过的存档只留页面上要用的「方法.模型」的指数和等级；
  同一发布时刻有原始和重做两份存档时只用一份（与 forecast evaluate 同一口径）；
  推测页要的分项（画布、缝隙……）只从最新一次发布里现读；
- 「实况」以人工打分优先，没有时用 Claude 打分；``usable`` 为假（看不清）时没有实况。
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from yuuyake.catalog import Camera
from yuuyake.forecast.evaluate import LEADS, auc, spearman
from yuuyake.forecast.issue import archive_rank, issue_times, read_archive
from yuuyake.forecast.methods import METHODS as METHOD_REGISTRY
from yuuyake.forecast.methods import flat, versions
from yuuyake.labeling import profile as camprofile
from yuuyake.settings import Settings
from yuuyake.timeutil import JST, iso_utc, parse_iso_utc, utcnow

EVENTS = ("sunrise", "sunset")
ISSUE_TIMES_JST = ["01:00", "13:00"]
MIN_SAMPLES = 30  # 少于这么多个事件时，准确度只给「样本不足」提示
# 页面上的气象模型。2026-12-22 起只有 ECMWF；更早的存档里还有 MSM，页面不显示（forecast evaluate 仍会列出）
MODEL_COLUMNS = (("ecmwf_ifs", "ECMWF"),)
DEFAULT_COMBO = "yuuyake.ecmwf_ifs"  # 页面默认显示的「方法.模型」
NAIVE_COMBO = "naive.ecmwf_ifs"
CALIBRATED = "calibrated"  # 以后的标定模型，目前是占位
# 推测页每种方法显示的分项（指数之外）
EXTRA_FIELDS = {
    "yuuyake": ("canvas", "gaps", "path_clear", "view"),
    "skyglow": ("prob", "canvas", "light", "horizon", "purity"),
    "sunsetglow": ("duration_min", "peak_min", "hue"),
}


def combos() -> list[dict]:
    """准确度表的行：三种方法 × 页面上的气象模型，加只看云量的对照和标定模型占位。只有一个模型时名字里不带模型名。"""
    out = []
    for m, (name, _, _) in METHOD_REGISTRY.items():
        for model, model_name in MODEL_COLUMNS:
            out.append({"key": f"{m}.{model}", "method": m, "model": model, "name": f"{name} · {model_name}" if len(MODEL_COLUMNS) > 1 else name})
    out.append({"key": NAIVE_COMBO, "method": "naive", "model": NAIVE_COMBO.split(".")[1], "name": "只看云量（对照）"})
    out.append({"key": CALIBRATED, "method": "calibrated", "model": None, "name": "标定模型", "placeholder": True})
    return out


def methods_meta() -> dict:
    """给前端的方法和气象模型清单（名字、版本、默认组合）。"""
    return {
        "methods": [{"key": k, "name": name, "version": ver} for k, (name, ver, _) in METHOD_REGISTRY.items()],
        "models": [{"key": k, "name": n} for k, n in MODEL_COLUMNS],
        "naive": {"key": NAIVE_COMBO, "name": "只看云量（对照）"},
        "calibrated": {"key": CALIBRATED, "name": "标定模型", "placeholder": True},
        "default": DEFAULT_COMBO,
    }


SHOWN = frozenset(c["key"] for c in combos())  # 页面上用到的「方法.模型」
RAW_PATH = re.compile(r"^raw/[a-z0-9_]+/\d{8}/[0-9A-Za-z_-]+/\d{14}\.jpg$")  # raw/<源>/<JST 日期>/<相机>/<时刻>.jpg


def _key(rec: dict) -> tuple[str, str, str]:
    return (rec["camera_id"], rec["event_date"], rec["event"])


def _jst_day(ts: str) -> str:
    return parse_iso_utc(ts).astimezone(JST).date().isoformat()


# 事件详情里给前端的 Claude 标签字段（v1、v2 手册的都列上，有哪个给哪个）
LABEL_FIELDS = (
    "usable", "grade", "per_frame_grade", "peak_frame", "confidence", "issues", "notes", "terrain_alpenglow",
    "colored_cloud_share", "sun_side_visible",  # v1
    "colored_cloud_pct", "color_intensity", "cloud_cover_pct",  # v2
)


class _FileCache:
    """按 (路径, 修改时间) 缓存解析结果；文件变了才重读。"""

    def __init__(self, parse):
        self.parse = parse
        self.items: dict[Path, tuple[float, object]] = {}
        self.version = 0

    def refresh(self, paths: list[Path]) -> bool:
        changed = False
        seen = set()
        for p in paths:
            seen.add(p)
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            cur = self.items.get(p)
            if cur is None or cur[0] != mtime:
                try:
                    self.items[p] = (mtime, self.parse(p))
                except (OSError, ValueError):
                    continue
                changed = True
        for p in list(self.items):
            if p not in seen:
                del self.items[p]
                changed = True
        if changed:
            self.version += 1
        return changed

    def values(self):
        return [v for _, v in self.items.values()]


def _compact_archive(path: Path) -> dict:
    doc = read_archive(path)
    events = []
    for ev in doc.get("events", []):
        events.append(
            {
                "camera_id": ev["camera_id"],
                "event_date": ev["event_date"],
                "event": ev["event"],
                "event_utc": ev["event_utc"],
                "lead_h": ev["lead_h"],
                "values": {k: (v.get("value"), v.get("grade")) for k, v in flat(ev).items() if k in SHOWN},
            }
        )
    models = {}
    for m, meta in (doc.get("models") or {}).items():
        near = (meta.get("feeds") or {}).get("near") or meta
        models[m] = {"run_utc": meta.get("run_utc"), "error": meta.get("error"), "fallback": near.get("fallback")}
    calls = doc.get("calls")
    if calls is None:  # schema 1
        calls = sum((meta.get("calls") or 0) for meta in (doc.get("models") or {}).values())
    return {
        "path": path,
        "issued_utc": doc["issued_utc"],
        "created_utc": doc.get("created_utc"),
        "kind": doc.get("kind"),
        "versions": versions(doc),
        "rank": archive_rank(doc),
        "models": models,
        "calls": calls,
        "attribution": doc.get("attribution"),
        "events": events,
    }


def _extras(path: Path) -> dict[tuple, dict]:
    """一份存档里每个事件、每个「方法.模型」的分项（推测页用）。"""
    out = {}
    for ev in read_archive(path).get("events", []):
        extras = {}
        for k, v in flat(ev).items():
            if k not in SHOWN:
                continue
            fields = EXTRA_FIELDS.get(k.split(".")[0], ())
            e = {x: v.get(x) for x in fields if v.get(x) is not None}
            if e:
                extras[k] = e
        out[_key(ev)] = extras
    return out


def _read_jsonl(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def method_values(ev: dict) -> dict[str, dict]:
    """一次推测里各「方法.模型」的指数和等级（指数刻度各方法不同，只用来排序；等级都是 0–4）。"""
    out = {k: {"value": v, "grade": g} for k, (v, g) in ev["values"].items()}
    out[CALIBRATED] = {"value": None, "grade": None, "placeholder": True}
    return out


def pick_lead(guesses: list[dict], lead: str) -> dict | None:
    """该提前量区间里离事件最近的一次推测（与 forecast evaluate 同一口径）。"""
    lo, hi = LEADS[lead]
    best = None
    for g in guesses:
        if lo <= g["lead_h"] < hi and (best is None or g["lead_h"] < best["lead_h"]):
            best = g
    return best


class Repo:
    def __init__(self, settings: Settings, cameras: list[Camera], *, clock=utcnow, label_model: str | None = None):
        self.settings = settings
        self.data_dir = Path(settings.data_dir)
        self.cameras = {c.id: c for c in cameras}
        self.clock = clock
        self.label_model = label_model
        self._lock = threading.Lock()
        self._archives = _FileCache(_compact_archive)
        self._vlm = _FileCache(_read_jsonl)
        self._human = _FileCache(_read_jsonl)
        self._profiles = _FileCache(_read_jsonl)
        self._built = (-1, -1, -1, -1)
        self._docs: list[dict] = []
        self._extras: tuple[Path | None, float, dict] = (None, 0.0, {})
        self._guesses: dict[tuple, list[dict]] = {}
        self._claude: dict[tuple, dict] = {}
        self._claude_all: list[dict] = []
        self._humans: dict[tuple, dict] = {}
        self._flags: dict[str, dict] = {}
        self._profile: dict[str, dict] = {}
        self._board_cache: tuple[float, dict] | None = None

    # ---- 底层读取 -------------------------------------------------------------

    def db(self) -> sqlite3.Connection | None:
        path = self.data_dir / "index" / "frames.sqlite"
        if not path.exists():
            return None
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10, check_same_thread=False)
        return conn

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        conn = self.db()
        if conn is None:
            return []
        try:
            return conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []
        finally:
            conn.close()

    def refresh(self) -> None:
        with self._lock:
            fc = self.data_dir / "derived" / "forecast"
            self._archives.refresh(sorted(fc.glob("*/*.json.gz")) if fc.exists() else [])
            vlm = self.data_dir / "labels" / "vlm"
            self._vlm.refresh(sorted(vlm.glob("[0-9]*.jsonl")) if vlm.exists() else [])
            human = self.data_dir / "labels" / "human"
            self._human.refresh(sorted(human.glob("*.jsonl")) if human.exists() else [])
            prof = vlm / "profiles.jsonl"
            self._profiles.refresh([prof] if prof.exists() else [])
            built = (self._archives.version, self._vlm.version, self._human.version, self._profiles.version)
            if built == self._built:
                return
            self._built = built
            self._board_cache = None
            best: dict[str, dict] = {}
            for doc in self._archives.values():
                cur = best.get(doc["issued_utc"])
                if cur is None or doc["rank"] > cur["rank"]:
                    best[doc["issued_utc"]] = doc
            self._docs = [best[k] for k in sorted(best)]
            guesses: dict[tuple, list[dict]] = defaultdict(list)
            for doc in self._docs:
                for ev in doc["events"]:
                    guesses[_key(ev)].append({"issued_utc": doc["issued_utc"], "kind": doc["kind"], **ev})
            self._guesses = dict(guesses)
            claude, claude_all = {}, []
            for recs in self._vlm.values():
                for r in recs:
                    if not r.get("label"):
                        continue
                    claude_all.append(r)
                    k = _key(r)
                    cur = claude.get(k)
                    preferred = self.label_model is None or r.get("model") == self.label_model
                    if cur is None or preferred or cur.get("model") != self.label_model:
                        claude[k] = r
            self._claude, self._claude_all = claude, claude_all
            humans, flags = {}, {}
            for recs in self._human.values():
                for r in recs:
                    if "camera_id" in r and "event_date" in r:
                        humans[_key(r)] = r
                    elif "camera_id" in r and "include" in r:
                        flags[r["camera_id"]] = r
            self._humans, self._flags = humans, flags
            self._profile = {r["camera_id"]: r for recs in self._profiles.values() for r in recs if r.get("profile")}

    def include(self, camera_id: str) -> bool:
        """是否参与准确度统计：网页上的手动开关优先，其次相机档案。"""
        return camprofile.included(camera_id, self._profile, self._flags)

    # ---- 单个事件的「实况」与推测 --------------------------------------------

    def truth(self, key: tuple) -> dict:
        """实况：人工优先，其次 Claude。返回 {grade, source, usable}。"""
        h = self._humans.get(key)
        if h is not None:
            return {"grade": h.get("grade") if h.get("usable", True) else None, "source": "human", "usable": bool(h.get("usable", True))}
        c = self._claude.get(key)
        if c is not None:
            lab = c["label"]
            usable = bool(lab.get("usable"))
            return {"grade": lab.get("grade") if usable else None, "source": "claude", "usable": usable}
        return {"grade": None, "source": None, "usable": None}

    def guess_summary(self, key: tuple) -> dict:
        """前一天 / 当天两个提前量各取一次推测，给出各方法的等级和误差。"""
        guesses = self._guesses.get(key, [])
        truth = self.truth(key)["grade"]
        out = {}
        for lead in LEADS:
            g = pick_lead(guesses, lead)
            if g is None:
                out[lead] = None
                continue
            methods = method_values(g)
            for m in methods.values():
                gr = m.get("grade")
                m["error"] = None if gr is None or truth is None else gr - truth
            out[lead] = {"issued_utc": g["issued_utc"], "lead_h": g["lead_h"], "kind": g["kind"], "methods": methods}
        return out

    def _camera_brief(self, cam: Camera) -> dict:
        return {
            "id": cam.id,
            "code": cam.code,
            "name": cam.name,
            "volcano": cam.volcano_name,
            "lat": cam.lat,
            "lon": cam.lon,
            "facing": cam.facing,
            "bearing_deg": round(cam.bearing_deg) if cam.bearing_deg is not None else None,
            "facing_confidence": cam.check_confidence,
            "page_url": cam.page_url,
            "include": self.include(cam.id),
            "include_manual": cam.id in self._flags,
            "profile": self._profile_brief(cam.id),
        }

    def _profile_brief(self, camera_id: str) -> dict | None:
        rec = self._profile.get(camera_id)
        if not rec:
            return None
        p = rec["profile"]
        if p.get("confidence") == "low":  # 抽到的帧没看清，猜测值不展示
            return {"unsure": True, "notes": p.get("notes"), **camprofile.eligibility(rec)}
        return {
            **{k: p.get(k) for k in ("sky_pct", "view", "horizon_visible", "image_quality", "notes")},
            **camprofile.eligibility(rec),
        }

    @staticmethod
    def raw_url(path: str | None) -> str | None:
        return f"/{path}" if path and RAW_PATH.match(path) else None

    # ---- 接口 -----------------------------------------------------------------

    def cameras_payload(self) -> dict:
        self.refresh()
        latest = {
            cid: (ts, path)
            for cid, ts, path in self.query(
                "SELECT camera_id, MAX(ts_utc), path FROM frames WHERE purged_utc IS NULL GROUP BY camera_id"
            )
        }
        per_cam: dict[str, list] = defaultdict(list)
        for k in set(self._claude) | set(self._humans):
            per_cam[k[0]].append(k)
        errs_by_cam = self._abs_errors_by_camera()
        out = []
        for cam in sorted(self.cameras.values(), key=lambda c: (-c.lat, c.lon)):
            keys = sorted(per_cam.get(cam.id, []), key=lambda k: (k[1], k[2]))
            truths = [self.truth(k) for k in keys]
            errs = errs_by_cam.get(cam.id, [])
            ts, path = latest.get(cam.id, (None, None))
            out.append(
                {
                    **self._camera_brief(cam),
                    "labeled": len(keys),
                    "usable_rate": round(sum(1 for t in truths if t["usable"]) / len(truths), 2) if truths else None,
                    "last_grade": next((t["grade"] for t in reversed(truths) if t["grade"] is not None), None),
                    "mae": round(sum(errs) / len(errs), 2) if errs else None,
                    "latest_frame": {"ts_utc": ts, "url": self.raw_url(path)} if ts else None,
                }
            )
        return {"cameras": out}

    def guess_payload(self) -> dict:
        self.refresh()
        now = self.clock()
        nxt = self._next_issue(now)
        if not self._docs:
            return {"issued_utc": None, "groups": [], "next_issue_utc": iso_utc(nxt), "methods": methods_meta()}
        doc = self._docs[-1]
        extras = self._latest_extras(doc["path"])
        groups: dict[tuple, list] = defaultdict(list)
        for ev in doc["events"]:
            if ev["camera_id"] not in self.cameras:
                continue
            key = _key(ev)
            groups[(ev["event_date"], ev["event"])].append(
                {
                    "camera_id": ev["camera_id"],
                    "event_utc": ev["event_utc"],
                    "lead_h": ev["lead_h"],
                    "values": ev["values"],
                    "extras": extras.get(key, {}),
                    "truth": self.truth(key),
                }
            )
        out = []
        for (day, event), items in sorted(groups.items(), key=lambda kv: min(i["event_utc"] for i in kv[1])):
            first = min(i["event_utc"] for i in items)
            last = max(i["event_utc"] for i in items)
            items.sort(key=lambda i: -((i["values"].get(DEFAULT_COMBO) or (None,))[0] or 0))
            out.append(
                {
                    "event_date": day,
                    "event": event,
                    "first_utc": first,
                    "last_utc": last,
                    "upcoming": parse_iso_utc(last) > now,
                    "events": items,
                }
            )
        return {
            "issued_utc": doc["issued_utc"],
            "kind": doc["kind"],
            "versions": doc["versions"],
            "models": doc["models"],
            "attribution": doc["attribution"],
            "next_issue_utc": iso_utc(nxt),
            "methods": methods_meta(),
            "groups": out,
        }

    def _latest_extras(self, path: Path) -> dict:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return {}
        cur_path, cur_mtime, cur = self._extras
        if cur_path != path or cur_mtime != mtime:
            try:
                cur = _extras(path)
            except (OSError, ValueError):
                cur = {}
            self._extras = (path, mtime, cur)
        return cur

    def _next_issue(self, now: datetime) -> datetime:
        d = now.astimezone(JST).date()
        for day in (d, d + timedelta(days=1)):
            for t in issue_times(day, ISSUE_TIMES_JST):
                if t > now:
                    return t
        return now

    def dates_payload(self) -> dict:
        """有数据的日期，按日出 / 日落分别计数（画面、打分、推测）。"""
        self.refresh()
        days: dict[str, dict] = defaultdict(lambda: {e: {"frames": 0, "labeled": 0, "guessed": 0} for e in EVENTS})
        for day, event, n in self.query(
            "SELECT event_date, event, COUNT(*) FROM frames WHERE purged_utc IS NULL GROUP BY event_date, event"
        ):
            if event in EVENTS:
                days[day][event]["frames"] = n
        for k in set(self._claude) | set(self._humans):
            days[k[1]][k[2]]["labeled"] += 1
        for k in self._guesses:
            days[k[1]][k[2]]["guessed"] += 1
        return {"dates": [{"date": d, **v} for d, v in sorted(days.items(), reverse=True)]}

    def review_payload(self, day: str, event: str) -> dict:
        self.refresh()
        frames = {
            cid: (n, kept)
            for cid, n, kept in self.query(
                "SELECT camera_id, COUNT(*), SUM(purged_utc IS NULL) FROM frames WHERE event_date = ? AND event = ? GROUP BY camera_id",
                (day, event),
            )
        }
        out = []
        for cam in self.cameras.values():
            key = (cam.id, day, event)
            n, kept = frames.get(cam.id, (0, 0))
            claude = self._claude.get(key)
            human = self._humans.get(key)
            out.append(
                {
                    "camera_id": cam.id,
                    "frames": n,
                    "frames_kept": kept or 0,
                    "truth": self.truth(key),
                    "claude_grade": claude["label"].get("grade") if claude else None,
                    "human_grade": human.get("grade") if human else None,
                    "guess": self.guess_summary(key),
                }
            )
        return {"date": day, "event": event, "cameras": out, "methods": methods_meta()}

    def camera_payload(self, camera_id: str) -> dict | None:
        self.refresh()
        cam = self.cameras.get(camera_id)
        if cam is None:
            return None
        rows = self.query(
            "SELECT w.event_date, w.event, w.event_utc, w.expected_frames, "
            "(SELECT COUNT(*) FROM frames f WHERE f.camera_id = w.camera_id AND f.event_date = w.event_date AND f.event = w.event), "
            "(SELECT COUNT(*) FROM frames f WHERE f.camera_id = w.camera_id AND f.event_date = w.event_date AND f.event = w.event "
            "AND f.purged_utc IS NULL) FROM windows w WHERE w.camera_id = ? ORDER BY w.event_utc DESC",
            (camera_id,),
        )
        seen = set()
        events = []
        for day, event, event_utc, expected, n, kept in rows:
            key = (camera_id, day, event)
            seen.add(key)
            events.append(self._event_brief(key, event_utc, expected, n, kept))
        # 只有打分或推测、索引里没有窗口的事件（例如采集开始前的推测）
        for key in set(self._claude) | set(self._humans) | set(self._guesses):
            if key[0] == camera_id and key not in seen:
                g = self._guesses.get(key)
                events.append(self._event_brief(key, g[0]["event_utc"] if g else None, 0, 0, 0))
        events.sort(key=lambda e: (e["date"], e["event"]), reverse=True)
        return {"camera": self._camera_brief(cam), "events": events}

    def _event_brief(self, key, event_utc, expected, n, kept) -> dict:
        claude = self._claude.get(key)
        human = self._humans.get(key)
        g = self.guess_summary(key)
        da = g.get("day-ahead") or g.get("same-day")
        return {
            "date": key[1],
            "event": key[2],
            "event_utc": event_utc,
            "frames_expected": expected,
            "frames": n,
            "frames_kept": kept or 0,
            "truth": self.truth(key),
            "claude_grade": claude["label"].get("grade") if claude else None,
            "human_grade": human.get("grade") if human else None,
            "guess_grade": da["methods"].get(DEFAULT_COMBO, {}).get("grade") if da else None,
            "error": da["methods"].get(DEFAULT_COMBO, {}).get("error") if da else None,
        }

    def event_payload(self, camera_id: str, day: str, event: str) -> dict | None:
        self.refresh()
        cam = self.cameras.get(camera_id)
        if cam is None or event not in EVENTS:
            return None
        key = (camera_id, day, event)
        win = self.query(
            "SELECT event_utc, start_utc, end_utc, expected_frames FROM windows WHERE camera_id = ? AND event_date = ? AND event = ?",
            key,
        )
        frames = [
            {
                "ts_utc": ts,
                "minutes": round(mins, 1),
                "sun_elev_deg": round(elev, 1),
                "frozen": bool(frozen),
                "url": None if purged else self.raw_url(path),
            }
            for ts, mins, elev, frozen, purged, path in self.query(
                "SELECT ts_utc, minutes_from_event, sun_elev_deg, same_as_prev, purged_utc, path FROM frames "
                "WHERE camera_id = ? AND event_date = ? AND event = ? ORDER BY ts_utc",
                key,
            )
        ]
        claude = self._claude.get(key)
        claude_out = None
        if claude:
            claude_out = {
                "model": claude.get("model_used") or claude.get("model"),
                "prompt_version": claude.get("prompt_version"),
                "created_utc": claude.get("created_utc"),
                "frames": [f["ts_utc"] for f in claude.get("frames", [])],
                **{k: claude["label"].get(k) for k in LABEL_FIELDS if k in claude["label"]},
                "fixes": claude.get("fixes") or [],
                "warnings": claude.get("warnings") or [],
            }
        human = self._humans.get(key)
        guesses = [
            {"issued_utc": g["issued_utc"], "lead_h": g["lead_h"], "kind": g["kind"], "methods": method_values(g)}
            for g in self._guesses.get(key, [])
        ]
        return {
            "camera": self._camera_brief(cam),
            "date": day,
            "event": event,
            "window": dict(zip(("event_utc", "start_utc", "end_utc", "expected_frames"), win[0], strict=True)) if win else None,
            "frames": frames,
            "retention_days": self.settings.raw_retention_days,
            "claude": claude_out,
            "human": {k: human.get(k) for k in ("grade", "usable", "notes", "created_utc")} if human else None,
            "truth": self.truth(key),
            "guess": self.guess_summary(key),
            "guesses": guesses,
            "methods": methods_meta(),
        }

    # ---- 看板 -----------------------------------------------------------------

    def board_payload(self) -> dict:
        self.refresh()
        now = self.clock()
        if self._board_cache and (now.timestamp() - self._board_cache[0]) < 60:
            return self._board_cache[1]
        out = {
            "generated_utc": iso_utc(now),
            "accuracy": {lead: self._accuracy(lead) for lead in LEADS},
            "quota": self._quota(now),
            "health": self._health(now),
            "cameras": self._camera_quality(),
            "agreement": self._agreement(),
            "methods": self._methods(),
            "method_meta": methods_meta(),
            "min_samples": MIN_SAMPLES,
        }
        self._board_cache = (now.timestamp(), out)
        return out

    def _accuracy(self, lead: str) -> dict:
        rows: dict[str, list[tuple]] = defaultdict(list)  # method -> [(grade, glow, truth)]
        for key in self._guesses:
            if not self.include(key[0]):
                continue
            truth = self.truth(key)["grade"]
            if truth is None:
                continue
            g = pick_lead(self._guesses[key], lead)
            if g is None:
                continue
            for m, v in method_values(g).items():
                if v.get("grade") is not None:
                    rows[m].append((v["grade"], v.get("value"), truth))
        methods = []
        for c in combos():
            r = rows.get(c["key"], [])
            entry = {**c, "n": len(r), "placeholder": c.get("placeholder", False)}
            if r:
                pos = [x for x in r if x[2] >= 2]
                said = [x for x in r if x[0] >= 2]
                glows = [x[1] for x in r if x[1] is not None]
                entry.update(
                    mae=round(sum(abs(x[0] - x[2]) for x in r) / len(r), 2),
                    bias=round(sum(x[0] - x[2] for x in r) / len(r), 2),
                    hit_rate=round(sum(1 for x in pos if x[0] >= 2) / len(pos), 2) if pos else None,
                    false_alarm=round(sum(1 for x in said if x[2] < 2) / len(said), 2) if said else None,
                    n_good=len(pos),
                    auc=auc(glows, [x[2] >= 2 for x in r if x[1] is not None]) if len(glows) == len(r) else None,
                    spearman=spearman([x[1] for x in r if x[1] is not None], [x[2] for x in r if x[1] is not None]),
                )
            methods.append(entry)
        n = max((len(v) for v in rows.values()), default=0)
        return {"lead": lead, "n": n, "enough": n >= MIN_SAMPLES, "methods": methods, "default": DEFAULT_COMBO}

    def _quota(self, now: datetime) -> dict:
        days: dict[str, dict] = defaultdict(lambda: {"events": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd_equiv": 0.0, "runs": []})
        for r in self._claude_all:
            if not r.get("created_utc"):
                continue
            d = days[_jst_day(r["created_utc"])]
            u = r.get("usage") or {}
            d["events"] += 1
            d["tokens_in"] += u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
            d["tokens_out"] += u.get("output_tokens", 0)
            d["cost_usd_equiv"] += r.get("cost_usd_equiv") or 0.0
        runs_path = self.data_dir / "labels" / "vlm" / "runs.jsonl"
        runs = _read_jsonl(runs_path) if runs_path.exists() else []
        for run in runs:
            days[_jst_day(run["started_utc"])]["runs"].append(
                {k: run.get(k) for k in ("started_utc", "finished_utc", "labeled", "failed", "stopped", "utilization_first", "utilization_last")}
            )
        since = (now.astimezone(JST).date() - timedelta(days=29)).isoformat()
        series = []
        for day, d in sorted(days.items()):
            if day < since:
                continue
            d["cost_usd_equiv"] = round(d["cost_usd_equiv"], 4)
            last = d["runs"][-1] if d["runs"] else None
            seven = None
            if last and last.get("utilization_first") and last.get("utilization_last"):
                a, b = last["utilization_first"].get("seven_day"), last["utilization_last"].get("seven_day")
                if a is not None and b is not None:
                    seven = round(max(0.0, b - a), 3)
            series.append({"date": day, **d, "seven_day_delta": seven})
        latest = runs[-1] if runs else None
        from yuuyake.labeling.vlm import load_label_config

        cfg = load_label_config()
        return {
            "model": cfg.model,
            "max_utilization": cfg.max_utilization,
            "days": series,
            "latest_run": latest,
        }

    def _health(self, now: datetime) -> dict:
        today = now.astimezone(JST).date()
        since = (today - timedelta(days=29)).isoformat()
        exp = dict(self.query("SELECT event_date, SUM(expected_frames) FROM windows WHERE event_date >= ? GROUP BY event_date", (since,)))
        got = dict(self.query("SELECT event_date, COUNT(*) FROM frames WHERE event_date >= ? GROUP BY event_date", (since,)))
        eligible = dict(
            self.query(
                "SELECT event_date, COUNT(*) FROM (SELECT event_date, camera_id, event FROM frames WHERE event_date >= ? "
                "AND same_as_prev = 0 GROUP BY event_date, camera_id, event HAVING COUNT(*) >= 3) GROUP BY event_date",
                (since,),
            )
        )
        labeled = Counter(k[1] for k in self._claude)
        human = Counter(k[1] for k in self._humans)
        guessed = Counter(k[1] for k in self._guesses)
        days = []
        for i in range(30):
            d = (today - timedelta(days=29 - i)).isoformat()
            if d not in exp and d not in got and not labeled.get(d) and not guessed.get(d):
                continue
            days.append(
                {
                    "date": d,
                    "frames_expected": exp.get(d, 0),
                    "frames": got.get(d, 0),
                    "events_eligible": eligible.get(d, 0),
                    "events_labeled": labeled.get(d, 0),
                    "events_human": human.get(d, 0),
                    "events_guessed": guessed.get(d, 0),
                }
            )
        oldest = self.query("SELECT MIN(event_date) FROM frames WHERE purged_utc IS NULL")
        oldest_day = oldest[0][0] if oldest and oldest[0][0] else None
        purge = None
        if oldest_day:
            delete_on = date.fromisoformat(oldest_day) + timedelta(days=self.settings.raw_retention_days)
            purge = {"oldest_date": oldest_day, "delete_on": delete_on.isoformat(), "days_left": (delete_on - today).days}
        status = None
        status_path = self.data_dir / "state" / "status.json"
        if status_path.exists():
            try:
                s = json.loads(status_path.read_text(encoding="utf-8"))
                status = {
                    "ok": (s.get("health") or {}).get("ok"),
                    "problems": (s.get("health") or {}).get("problems", []),
                    "heartbeat_utc": (s.get("health") or {}).get("heartbeat_utc"),
                    "next_window_utc": s.get("next_window_utc"),
                }
            except (OSError, ValueError):
                status = None
        issues = [
            {"issued_utc": d["issued_utc"], "kind": d["kind"], "calls": d["calls"], "events": len(d["events"]), "redo": d["path"].name.endswith(".redo.json.gz")}
            for d in self._docs[-10:]
        ]
        return {"days": days, "purge": purge, "collector": status, "issues": issues}

    def _camera_quality(self) -> list[dict]:
        frozen = {
            cid: (n, f)
            for cid, n, f in self.query("SELECT camera_id, COUNT(*), SUM(same_as_prev) FROM frames GROUP BY camera_id")
        }
        by_cam: dict[str, list] = defaultdict(list)
        for k, r in self._claude.items():
            by_cam[k[0]].append(r["label"])
        errs_by_cam = self._abs_errors_by_camera()
        out = []
        for cam in self.cameras.values():
            labs = by_cam.get(cam.id, [])
            issues = Counter(i for lab in labs for i in (lab.get("issues") or []) if i != "other")
            errs = errs_by_cam.get(cam.id, [])
            n, f = frozen.get(cam.id, (0, 0))
            out.append(
                {
                    **self._camera_brief(cam),
                    "labeled": len(labs),
                    "usable_rate": round(sum(1 for lab in labs if lab.get("usable")) / len(labs), 2) if labs else None,
                    "top_issues": [i for i, _ in issues.most_common(3)],
                    "frozen_rate": round((f or 0) / n, 2) if n else None,
                    "mae": round(sum(errs) / len(errs), 2) if errs else None,
                    "flag_note": self._flags.get(cam.id, {}).get("note"),
                }
            )
        return out

    def _abs_errors_by_camera(self) -> dict[str, list[int]]:
        """前一天推测（本站基线）与实况的绝对误差，按相机分组。只看有实况的事件。"""
        out: dict[str, list[int]] = defaultdict(list)
        for k in set(self._claude) | set(self._humans):
            g = self.guess_summary(k).get("day-ahead")
            e = g and g["methods"].get(DEFAULT_COMBO, {}).get("error")
            if e is not None:
                out[k[0]].append(abs(e))
        return out

    def _agreement(self) -> dict:
        matrix = [[0] * 5 for _ in range(5)]
        pairs, disagree = 0, []
        exact = within1 = 0
        for k, h in self._humans.items():
            c = self._claude.get(k)
            if not c or not h.get("usable", True) or h.get("grade") is None:
                continue
            lab = c["label"]
            if not lab.get("usable") or lab.get("grade") is None:
                continue
            hg, cg = int(h["grade"]), int(lab["grade"])
            matrix[hg][cg] += 1
            pairs += 1
            exact += hg == cg
            within1 += abs(hg - cg) <= 1
            if abs(hg - cg) >= 2:
                disagree.append({"camera_id": k[0], "date": k[1], "event": k[2], "human": hg, "claude": cg})
        return {
            "pairs": pairs,
            "exact": round(exact / pairs, 2) if pairs else None,
            "within1": round(within1 / pairs, 2) if pairs else None,
            "matrix": matrix,
            "disagreements": sorted(disagree, key=lambda d: (d["date"], d["camera_id"]), reverse=True)[:20],
        }

    def _methods(self) -> list[dict]:
        """各方法各版本覆盖的发布（重做过的发布按重做后的版本算）。"""
        seen: dict[tuple, dict] = {}
        for d in self._docs:
            for m, ver in d["versions"].items():
                name = METHOD_REGISTRY[m][0] if m in METHOD_REGISTRY else m
                e = seen.setdefault((m, ver), {"key": m, "name": name, "method": ver, "first_utc": d["issued_utc"], "issues": 0})
                e["last_utc"] = d["issued_utc"]
                e["issues"] += 1
        return sorted(seen.values(), key=lambda e: (list(METHOD_REGISTRY).index(e["key"]) if e["key"] in METHOD_REGISTRY else 9, e["first_utc"]))

    # ---- 写入（需登录，由 app 层检查） ----------------------------------------

    def add_human_label(self, camera_id: str, day: str, event: str, grade: int | None, usable: bool, notes: str) -> dict:
        rec = {
            "camera_id": camera_id,
            "event_date": day,
            "event": event,
            "labeler": "human",
            "annotator": "owner",
            "grade": grade if usable else None,
            "usable": usable,
            "notes": notes,
            "created_utc": iso_utc(self.clock()),
        }
        root = self.data_dir / "labels" / "human"
        root.mkdir(parents=True, exist_ok=True)
        with (root / f"{day.replace('-', '')}.jsonl").open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def set_camera_flag(self, camera_id: str, include: bool, note: str) -> dict:
        rec = {"camera_id": camera_id, "include": include, "note": note, "created_utc": iso_utc(self.clock())}
        root = self.data_dir / "labels" / "human"
        root.mkdir(parents=True, exist_ok=True)
        with (root / "cameras.jsonl").open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec
