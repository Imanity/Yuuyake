"""数据量统计与硬盘占用估算。

原图按保留策略只留 ``raw_days`` 天，所以原图占用是一个稳定值；索引行永久保留，每年线性增长。
帧大小优先用索引里的实测值，没有数据时用 2026-12 抽样的默认值。
"""

from __future__ import annotations

from datetime import date, timedelta

from yuuyake.catalog import Camera
from yuuyake.collector.store import FrameStore
from yuuyake.collector.windows import windows_for
from yuuyake.settings import Settings

FS_BLOCK = 4096
# 2026-12-12 抽样：日出 / 日落前 20 到后 15 分钟内，帧均值 18.5 KB，按 4 KB 块取整后 20.5 KB
DEFAULT_FRAME_BYTES_ON_DISK = 20_500
# 实测：索引每行约 560 B（含主键和事件索引）
DEFAULT_INDEX_BYTES = 560
# 同一抽样中上游实际存在的帧占应有帧的比例
DEFAULT_AVAILABILITY = 0.92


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
    (kept_frames, kept_disk) = store.query(
        "SELECT COUNT(*), COALESCE(SUM(((bytes + ?) / ?) * ?), 0) FROM frames WHERE purged_utc IS NULL",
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

    avg_disk = disk_bytes / frames if frames >= 1000 else DEFAULT_FRAME_BYTES_ON_DISK
    # 小样本时 SQLite 文件的固定开销会把每行摊得很大，样本足够多才用实测值
    avg_index = db_bytes / frames if frames >= 10000 else DEFAULT_INDEX_BYTES
    today = date.today()
    # 窗口按分钟定义，每天应有帧数几乎不随季节变化，取一年中 4 个日期平均。
    per_day = sum(expected_frames_per_day(cameras, settings, today + timedelta(days=k)) for k in (0, 91, 182, 273)) / 4
    got_per_day = per_day * DEFAULT_AVAILABILITY
    keep = settings.raw_retention_days
    return {
        "frames": frames,
        "raw_mb": round(raw_bytes / 1e6, 1),
        "disk_mb_estimated": round(disk_bytes / 1e6, 1),
        "index_mb": round(db_bytes / 1e6, 1),
        "avg_frame_kb": round(raw_bytes / frames / 1000, 1) if frames else None,
        "by_event": by_event,
        "recent_days": by_day,
        "coverage": coverage,
        "raw_on_disk_mb": round(kept_disk / 1e6, 1),
        "raw_frames_kept": kept_frames,
        "projection": {
            "cameras": len(cameras),
            "expected_frames_per_day": round(per_day),
            "frames_per_day_at_availability": round(got_per_day),
            "availability_assumed": DEFAULT_AVAILABILITY,
            "bytes_per_frame_on_disk": round(avg_disk),
            "index_bytes_per_frame": round(avg_index),
            "raw_retention_days": keep,
            "raw_per_day_mb": round(got_per_day * avg_disk / 1e6, 1),
            "raw_steady_state_gb": round(got_per_day * keep * avg_disk / 1e9, 2) if keep > 0 else None,
            "index_growth_gb_per_year": round(got_per_day * 365 * avg_index / 1e9, 2),
            "first_year_total_gb": round(
                got_per_day * ((keep if keep > 0 else 365) * avg_disk + 365 * avg_index) / 1e9, 2
            ),
            "basis": "index" if frames >= 1000 else "2026-12 sample defaults",
        },
    }
