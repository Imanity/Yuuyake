"""数据量统计与一年硬盘占用估算（基于索引里的真实帧大小）。"""

from __future__ import annotations

from datetime import date, timedelta

from yuuyake.catalog import Camera
from yuuyake.collector.store import FrameStore
from yuuyake.collector.windows import windows_for
from yuuyake.settings import Settings

FS_BLOCK = 4096
DEFAULT_FRAME_BYTES = 15_000  # 没有数据时的假设值（2026-12 抽样中位数量级）


def expected_frames_per_day(cameras: list[Camera], settings: Settings, day: date) -> int:
    total = 0
    for cam in cameras:
        for w in windows_for(cam, day, settings):
            total += w.expected_frames(cam.frame_step_min)
    return total


def storage_report(store: FrameStore, settings: Settings, cameras: list[Camera]) -> dict:
    (frames, raw_bytes, disk_bytes) = store.query(
        "SELECT COUNT(*), COALESCE(SUM(bytes), 0), COALESCE(SUM(((bytes + ?) / ?) * ?), 0) FROM frames",
        (FS_BLOCK - 1, FS_BLOCK, FS_BLOCK),
    )[0]
    by_day = [
        {"date": d, "frames": n, "mb": round(b / 1e6, 1)}
        for d, n, b in store.query(
            "SELECT event_date, COUNT(*), SUM(bytes) FROM frames GROUP BY event_date ORDER BY event_date DESC LIMIT 14"
        )
    ]
    by_event = {
        e: {"frames": n, "avg_kb": round(b / n / 1000, 1)}
        for e, n, b in store.query("SELECT event, COUNT(*), SUM(bytes) FROM frames GROUP BY event")
    }
    coverage = [
        {
            "date": d,
            "event": e,
            "windows": n,
            "expected": exp,
            "frames": got,
            "coverage_pct": round(100.0 * got / exp, 1) if exp else None,
        }
        for d, e, n, exp, got in store.query(
            """
            SELECT w.event_date, w.event, COUNT(*), SUM(w.expected_frames),
                   SUM((SELECT COUNT(*) FROM frames f
                        WHERE f.camera_id = w.camera_id AND f.event_date = w.event_date AND f.event = w.event))
            FROM windows w GROUP BY 1, 2 ORDER BY 1 DESC, 2 LIMIT 14
            """
        )
    ]
    db_bytes = store.db_path.stat().st_size if store.db_path.exists() else 0
    for suffix in ("-wal", "-shm"):
        p = store.db_path.with_name(store.db_path.name + suffix)
        if p.exists():
            db_bytes += p.stat().st_size

    avg_disk = disk_bytes / frames if frames else (DEFAULT_FRAME_BYTES + FS_BLOCK / 2)
    # 小样本时 SQLite 文件的固定开销会把每帧摊得很大，封顶 1 KB（实测大样本约 0.3–0.5 KB/帧）
    avg_index = min(db_bytes / frames, 1000) if frames else 400
    today = date.today()
    # 窗口长度固定（按分钟），每天应有帧数几乎不随季节变化，取一年中 4 个日期平均。
    per_day = sum(expected_frames_per_day(cameras, settings, today + timedelta(days=k)) for k in (0, 91, 182, 273)) / 4
    year_bytes = per_day * 365 * (avg_disk + avg_index)
    return {
        "frames": frames,
        "raw_mb": round(raw_bytes / 1e6, 1),
        "disk_mb_estimated": round(disk_bytes / 1e6, 1),
        "index_mb": round(db_bytes / 1e6, 1),
        "avg_frame_kb": round(raw_bytes / frames / 1000, 1) if frames else None,
        "by_event": by_event,
        "recent_days": by_day,
        "coverage": coverage,
        "projection": {
            "cameras": len(cameras),
            "expected_frames_per_day": round(per_day),
            "assumed_bytes_per_frame_on_disk": round(avg_disk),
            "per_day_mb": round(per_day * (avg_disk + avg_index) / 1e6, 1),
            "per_year_gb": round(year_bytes / 1e9, 1),
            "basis": "index" if frames else f"default {DEFAULT_FRAME_BYTES} B/frame",
        },
    }
