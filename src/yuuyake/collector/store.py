"""帧存储：原图按「源/日期/相机」落盘，元数据写入 SQLite 索引。

数据目录布局（``YUUYAKE_DATA_DIR``，见 docs/DESIGN.md「数据布局」）::

    raw/<source>/<YYYYMMDD>/<code>/<YYYYMMDDHHMMSS>.jpg   原图，文件名沿用上游 JST 时间戳
    index/frames.sqlite                                   帧与窗口索引（WAL）
    state/status.json                                     采集器最近一次状态快照

原图只写一次（先写临时文件再原子改名），之后不修改；后续阶段的派生数据放在 ``derived/``，
标注放在 ``labels/``，都以 ``(camera_id, ts_utc)`` 关联本索引。

保留策略：原图只保留最近 ``raw_days`` 个 JST 日期，过期的日期目录整目录删除，
索引里对应的行保留、并记下 ``purged_utc``；索引、派生结果和标注永久保留。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import threading
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from yuuyake.timeutil import iso_utc, utcnow

SCHEMA_VERSION = 2  # 2：frames 增加 purged_utc

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS frames (
    camera_id          TEXT NOT NULL,   -- '<source>:<code>'
    ts_utc             TEXT NOT NULL,   -- 拍摄时刻 UTC ISO 8601（由上游文件名换算）
    stamp              TEXT NOT NULL,   -- 上游文件名时间戳（JST YYYYMMDDHHMMSS）
    source             TEXT NOT NULL,
    code               TEXT NOT NULL,
    event              TEXT NOT NULL,   -- sunrise | sunset
    event_date         TEXT NOT NULL,   -- JST 日期 YYYY-MM-DD
    minutes_from_event REAL NOT NULL,   -- 相对当地日出 / 日落的分钟数，负为之前
    sun_elev_deg       REAL NOT NULL,   -- 几何太阳高度角（不含折射）
    sun_az_deg         REAL NOT NULL,
    path               TEXT NOT NULL,   -- 相对数据根目录
    bytes              INTEGER NOT NULL,
    sha256             TEXT NOT NULL,
    width              INTEGER NOT NULL,
    height             INTEGER NOT NULL,
    same_as_prev       INTEGER NOT NULL DEFAULT 0,  -- 与该相机上一帧字节完全相同（画面冻结）
    url                TEXT NOT NULL,
    fetched_utc        TEXT NOT NULL,
    via                TEXT NOT NULL,   -- live | backfill
    purged_utc         TEXT,            -- 原图按保留策略删除的时刻；NULL 表示原图还在
    PRIMARY KEY (camera_id, ts_utc)
);
CREATE INDEX IF NOT EXISTS frames_event ON frames (event_date, event, camera_id);
CREATE TABLE IF NOT EXISTS windows (
    camera_id       TEXT NOT NULL,
    event_date      TEXT NOT NULL,
    event           TEXT NOT NULL,
    event_utc       TEXT NOT NULL,
    start_utc       TEXT NOT NULL,
    end_utc         TEXT NOT NULL,
    expected_frames INTEGER NOT NULL,
    first_polled_utc TEXT NOT NULL,
    PRIMARY KEY (camera_id, event_date, event)
);
"""


_FRAME_COLUMNS = (
    "camera_id, ts_utc, stamp, source, code, event, event_date, minutes_from_event, sun_elev_deg, sun_az_deg, "
    "path, bytes, sha256, width, height, same_as_prev, url, fetched_utc, via"
)


@dataclass(frozen=True)
class PurgeResult:
    cutoff_date: str  # 早于该 JST 日期（不含）的原图被删除
    dirs: list[str]
    files: int
    bytes: int
    rows_marked: int
    dry_run: bool = False

    def as_dict(self) -> dict:
        return {
            "cutoff_date": self.cutoff_date,
            "dirs": self.dirs,
            "files": self.files,
            "mb": round(self.bytes / 1e6, 1),
            "rows_marked": self.rows_marked,
            "dry_run": self.dry_run,
        }


@dataclass(frozen=True)
class FrameRecord:
    camera_id: str
    ts_utc: str
    path: str
    bytes: int
    same_as_prev: bool


class FrameStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        (self.data_dir / "index").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "raw").mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "index" / "frames.sqlite"
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._conn.executescript(_SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """按 meta.schema_version 逐级升级；新库直接是最新结构。"""
        row = self._conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        version = int(row[0]) if row else SCHEMA_VERSION
        columns = {r[1] for r in self._conn.execute("PRAGMA table_info(frames)")}
        if version < 2 and "purged_utc" not in columns:
            self._conn.execute("ALTER TABLE frames ADD COLUMN purged_utc TEXT")
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(SCHEMA_VERSION),),
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def relative_path(source: str, code: str, stamp: str) -> str:
        return f"raw/{source}/{stamp[:8]}/{code}/{stamp}.jpg"

    def known_stamps(self, camera_id: str, start_utc: datetime, end_utc: datetime) -> set[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT stamp FROM frames WHERE camera_id = ? AND ts_utc BETWEEN ? AND ?",
                (camera_id, iso_utc(start_utc), iso_utc(end_utc)),
            ).fetchall()
        return {r[0] for r in rows}

    def record_window(self, window, expected_frames: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO windows VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    window.camera_id,
                    window.event_date.isoformat(),
                    window.event,
                    iso_utc(window.event_utc),
                    iso_utc(window.start_utc),
                    iso_utc(window.end_utc),
                    expected_frames,
                    iso_utc(utcnow()),
                ),
            )

    def save_frame(
        self,
        *,
        source: str,
        code: str,
        camera_id: str,
        stamp: str,
        ts_utc: datetime,
        window,
        sun_elev_deg: float,
        sun_az_deg: float,
        data: bytes,
        width: int,
        height: int,
        url: str,
        via: str,
    ) -> FrameRecord | None:
        """写入一帧；已存在则返回 None。"""
        rel = self.relative_path(source, code, stamp)
        path = self.data_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp")
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        digest = hashlib.sha256(data).hexdigest()
        ts = iso_utc(ts_utc)
        minutes = (ts_utc - window.event_utc).total_seconds() / 60.0
        with self._lock:
            prev = self._conn.execute(
                "SELECT sha256 FROM frames WHERE camera_id = ? AND ts_utc < ? ORDER BY ts_utc DESC LIMIT 1",
                (camera_id, ts),
            ).fetchone()
            same = bool(prev and prev[0] == digest)
            cur = self._conn.execute(
                f"INSERT OR IGNORE INTO frames ({_FRAME_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    camera_id,
                    ts,
                    stamp,
                    source,
                    code,
                    window.event,
                    window.event_date.isoformat(),
                    round(minutes, 2),
                    round(sun_elev_deg, 3),
                    round(sun_az_deg, 2),
                    rel,
                    len(data),
                    digest,
                    width,
                    height,
                    int(same),
                    url,
                    iso_utc(utcnow()),
                    via,
                ),
            )
        if cur.rowcount == 0:
            return None
        return FrameRecord(camera_id=camera_id, ts_utc=ts, path=rel, bytes=len(data), same_as_prev=same)

    def purge_raw(self, keep_days: int, today: date, *, dry_run: bool = False) -> PurgeResult:
        """删除早于「今天往前数第 keep_days 个日期」的原图日期目录，并在索引里标记。

        keep_days=30 时保留 today-29 … today 共 30 个 JST 日期。只动 ``raw/``。
        """
        cutoff = date.fromordinal(today.toordinal() - keep_days + 1)
        cutoff_dir = cutoff.strftime("%Y%m%d")
        dirs: list[str] = []
        files = nbytes = 0
        raw = self.data_dir / "raw"
        for source_dir in sorted(p for p in raw.iterdir() if p.is_dir()) if raw.exists() else []:
            for day_dir in sorted(p for p in source_dir.iterdir() if p.is_dir()):
                name = day_dir.name
                if not (len(name) == 8 and name.isdigit() and name < cutoff_dir):
                    continue
                for f in day_dir.rglob("*"):
                    if f.is_file():
                        files += 1
                        nbytes += f.stat().st_size
                dirs.append(f"{source_dir.name}/{name}")
                if not dry_run:
                    shutil.rmtree(day_dir)
        rows = 0
        with self._lock:
            if dry_run:
                rows = self._conn.execute(
                    "SELECT COUNT(*) FROM frames WHERE event_date < ? AND purged_utc IS NULL", (cutoff.isoformat(),)
                ).fetchone()[0]
            else:
                rows = self._conn.execute(
                    "UPDATE frames SET purged_utc = ? WHERE event_date < ? AND purged_utc IS NULL",
                    (iso_utc(utcnow()), cutoff.isoformat()),
                ).rowcount
        return PurgeResult(cutoff.isoformat(), dirs, files, nbytes, rows, dry_run)

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        """只读查询（统计、导出用）。"""
        with self._lock:
            return self._conn.execute(sql, params).fetchall()
