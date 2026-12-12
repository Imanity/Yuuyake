"""补采：已结束的窗口里缺了哪些帧，就按 URL 规则直接去取。

相机页只列最近 1 小时，更早的帧只能猜 URL：分钟位按每台相机的帧间隔（偶数分钟），
秒位按目录里记录的该相机常见秒位依次尝试。未命中时上游返回 200 + 占位图，同样计一次请求，
所以：
- 限速比实时采集低（``[backfill] max_rps``）；
- 同一窗口开头连续 ``max_misses`` 帧都取不到（相机停机或已超出上游保留期），就放弃该窗口；
- 上游大约只保留一周，更早的窗口直接跳过。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from yuuyake.catalog import Camera
from yuuyake.collector.service import fetch_frame
from yuuyake.collector.store import FrameStore
from yuuyake.collector.windows import windows_for
from yuuyake.httpclient import HttpClient, HttpError
from yuuyake.settings import Settings
from yuuyake.sources.jma_volcam import image_url
from yuuyake.timeutil import parse_jst_stamp, utcnow

log = logging.getLogger(__name__)

UPSTREAM_RETENTION = timedelta(days=7)


def _candidate_seconds(cam: Camera, limit: int) -> list[str]:
    out: list[str] = []
    for s in (*cam.frame_seconds, "00", "01"):
        if s not in out:
            out.append(s)
    return out[:limit]


def backfill(
    settings: Settings,
    cameras: list[Camera],
    client: HttpClient,
    store: FrameStore,
    days: list[date],
    *,
    events: list[str] | None = None,
    now: datetime | None = None,
    max_misses: int = 5,
    max_candidates: int = 3,
) -> dict:
    now = now or utcnow()
    summary = {
        "days": [d.isoformat() for d in days],
        "windows_checked": 0,
        "windows_complete": 0,
        "windows_skipped_live": 0,
        "windows_expired": 0,
        "windows_gave_up": 0,
        "frames_saved": 0,
        "frames_missing": 0,
        "errors": 0,
    }
    for day in days:
        for cam in cameras:
            for w in windows_for(cam, day, settings):
                if events and w.event not in events:
                    continue
                if w.poll_end_utc > now:
                    summary["windows_skipped_live"] += 1
                    continue
                if w.start_utc < now - UPSTREAM_RETENTION:
                    summary["windows_expired"] += 1
                    continue
                summary["windows_checked"] += 1
                minutes = w.frame_minutes(cam.frame_step_min)
                store.record_window(w, len(minutes))
                known = {s[:12] for s in store.known_stamps(cam.id, w.start_utc, w.end_utc)}
                todo = [m for m in minutes if m not in known]
                if not todo:
                    summary["windows_complete"] += 1
                    continue
                saved = _fill_window(client, store, cam, w, todo, summary, max_misses, max_candidates)
                if saved:
                    log.info("backfill %s %s %s: +%d frames (%d were missing)", cam.code, day, w.event, saved, len(todo))
    s = client.stats.snapshot()
    summary["requests"] = s["requests"]
    summary["bytes"] = s["bytes"]
    return summary


def _fill_window(client, store, cam, w, todo, summary, max_misses, max_candidates) -> int:
    seconds = _candidate_seconds(cam, max_candidates)
    hits = misses_in_row = saved = 0
    for minute in todo:
        found = False
        for sec in seconds:
            stamp = minute + sec
            ts = parse_jst_stamp(stamp)
            if not w.contains(ts):
                continue
            try:
                out = fetch_frame(client, store, cam, w, stamp, ts, image_url(cam.image_dir, stamp), "backfill")
            except HttpError as exc:
                summary["errors"] += 1
                log.warning("backfill %s %s: %s", cam.code, stamp, exc)
                break
            if out.invalid is None:
                found = True
                if out.saved:
                    saved += 1
                break
        if found:
            hits += 1
            misses_in_row = 0
        else:
            summary["frames_missing"] += 1
            misses_in_row += 1
            if hits == 0 and misses_in_row >= max_misses:
                summary["windows_gave_up"] += 1
                summary["frames_missing"] += len(todo) - todo.index(minute) - 1
                log.info("backfill %s %s %s: first %d frames all missing, giving up", cam.code, w.event_date, w.event, max_misses)
                break
    summary["frames_saved"] += saved
    return saved
