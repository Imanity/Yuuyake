"""帧存储：原图按「源/日期/相机」落盘，元数据写入 SQLite 索引。

数据目录布局（``YUUYAKE_DATA_DIR``，见 docs/DESIGN.md「数据布局」）::

    raw/<source>/<YYYYMMDD>/<code>/<YYYYMMDDHHMMSS>.jpg   原图，文件名沿用上游 JST 时间戳
    index/frames.sqlite                                   帧与窗口索引（WAL）
    state/status.json                                     采集器最近一次状态快照

原图只写一次（先写临时文件再原子改名），之后不修改；后续阶段的派生数据放在 ``derived/``，
标注放在 ``labels/``，都以 ``(camera_id, ts_utc)`` 关联本索引。
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from yuuyake.timeutil import iso_utc, utcnow

SCHEMA_VERSION = 1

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
        self._conn.execute(
            "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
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
                "INSERT OR IGNORE INTO frames VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        """只读查询（统计、导出用）。"""
        with self._lock:
            return self._conn.execute(sql, params).fetchall()
