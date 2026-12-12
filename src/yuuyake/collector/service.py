"""常驻采集：每分钟一轮，只处理此刻在日出 / 日落轮询窗口内的相机。

一轮的流程（每台活跃相机一个任务，线程池并发，全局限速）：
1. 取相机页，解析最近约 1 小时的帧列表；
2. 挑出拍摄时刻在采集窗口内、索引里还没有的帧；
3. 逐帧下载、校验（JPEG 完整、不是占位图），计算太阳位置，落盘并写索引。

上游每 2 分钟出一帧，所以每分钟轮询意味着每帧最迟约 1 分钟被发现；
列表覆盖最近 1 小时，短暂重启或网络抖动不会丢帧，更长的中断由 backfill 补。

保留策略也在这里执行：启动时和每个 JST 日期第一轮之后，删除超出 ``raw_days`` 的原图日期目录。
"""

from __future__ import annotations

import logging
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

from yuuyake import solar
from yuuyake.catalog import Camera, load_catalog, select
from yuuyake.collector.health import start_health_server
from yuuyake.collector.status import Status
from yuuyake.collector.store import FrameStore
from yuuyake.collector.windows import CaptureWindow, WindowPlanner
from yuuyake.httpclient import HttpClient, HttpError
from yuuyake.jpeg import InvalidImage, jpeg_size
from yuuyake.settings import Settings
from yuuyake.sources import jma_volcam
from yuuyake.timeutil import JST, iso_utc, jst_date, utcnow

log = logging.getLogger(__name__)

MAX_FRAME_ATTEMPTS = 3


@dataclass
class CycleResult:
    started_utc: str
    duration_s: float = 0.0
    active_windows: int = 0
    listings_ok: int = 0
    listings_failed: int = 0
    frames_new: int = 0
    frames_invalid: int = 0
    bytes_new: int = 0
    paused_reason: str | None = None
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class FetchOutcome:
    saved: bool = False
    invalid: str | None = None
    nbytes: int = 0


def fetch_frame(
    client: HttpClient,
    store: FrameStore,
    camera: Camera,
    window: CaptureWindow,
    stamp: str,
    ts_utc: datetime,
    url: str,
    via: str,
) -> FetchOutcome:
    """下载并保存一帧。占位图 / 损坏图返回 invalid，不抛异常；网络失败抛 HttpError。"""
    resp = client.get(url)
    if resp.status != 200:
        return FetchOutcome(invalid=f"HTTP {resp.status}")
    if resp.content_type not in ("image/jpeg", "image/jpg"):
        return FetchOutcome(invalid=f"{resp.content_type or 'unknown'} ({len(resp.body)} bytes)")
    try:
        width, height = jpeg_size(resp.body)
    except InvalidImage as exc:
        return FetchOutcome(invalid=str(exc))
    sun = solar.position(ts_utc, camera.lat, camera.lon)
    rec = store.save_frame(
        source=camera.source,
        code=camera.code,
        camera_id=camera.id,
        stamp=stamp,
        ts_utc=ts_utc,
        window=window,
        sun_elev_deg=sun.elevation_deg,
        sun_az_deg=sun.azimuth_deg,
        data=resp.body,
        width=width,
        height=height,
        url=url,
        via=via,
    )
    return FetchOutcome(saved=rec is not None, nbytes=len(resp.body) if rec else 0)


class Collector:
    def __init__(self, settings: Settings, cameras: list[Camera], client: HttpClient, store: FrameStore, status: Status):
        self.settings = settings
        self.cameras = cameras
        self.client = client
        self.store = store
        self.status = status
        self.planner = WindowPlanner(cameras, settings)
        self._executor = ThreadPoolExecutor(max_workers=settings.workers, thread_name_prefix="fetch")
        self._windows_seen: set[tuple[str, str, str]] = set()
        self._attempts: dict[tuple[str, str], int] = {}
        self._dir_warned: set[str] = set()
        status.cameras = len(cameras)

    def close(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=True)

    def run_cycle(self, now: datetime | None = None) -> CycleResult:
        now = now or utcnow()
        result = CycleResult(started_utc=iso_utc(now))
        t0 = utcnow()
        self.status.check_disk()
        self.status.next_window_utc = self.planner.next_start(now)
        if self.status.paused_reason:
            result.paused_reason = self.status.paused_reason
            self.status.record_cycle(result.as_dict())
            return result
        active = self.planner.active(now)
        result.active_windows = len(active)
        for cam, w in active:
            if w.key not in self._windows_seen:
                self.store.record_window(w, w.expected_frames(cam.frame_step_min))
                self._windows_seen.add(w.key)
        futures = [self._executor.submit(self._collect_camera, cam, w) for cam, w in active]
        for fut in futures:
            ok, new, invalid, nbytes, error = fut.result()
            if ok:
                result.listings_ok += 1
            else:
                result.listings_failed += 1
            result.frames_new += new
            result.frames_invalid += invalid
            result.bytes_new += nbytes
            if error:
                result.errors.append(error)
        if len(self._attempts) > 5000:
            self._attempts.clear()
        result.duration_s = round((utcnow() - t0).total_seconds(), 2)
        self.status.record_cycle(result.as_dict())
        return result

    def _collect_camera(self, cam: Camera, w: CaptureWindow) -> tuple[bool, int, int, int, str | None]:
        """返回 (列表是否取到, 新帧数, 无效帧数, 新增字节, 错误信息)。"""
        try:
            resp = self.client.get(cam.page_url)
        except HttpError as exc:
            msg = f"{cam.code} listing: {exc}"
            self.status.record_error(cam.id, msg)
            return False, 0, 0, 0, msg
        if resp.status != 200:
            msg = f"{cam.code} listing: HTTP {resp.status}"
            self.status.record_error(cam.id, msg)
            return False, 0, 0, 0, msg
        frames = jma_volcam.parse_listing(resp.text(), cam.page_url)
        if not frames:
            msg = f"{cam.code} listing: no frames"
            self.status.record_error(cam.id, msg)
            return False, 0, 0, 0, msg
        if frames[-1].image_dir != cam.image_dir and cam.code not in self._dir_warned:
            self._dir_warned.add(cam.code)
            log.warning("%s image dir changed: catalog %s, page %s (using page)", cam.code, cam.image_dir, frames[-1].image_dir)
        known = self.store.known_stamps(cam.id, w.start_utc, w.end_utc)
        new = invalid = nbytes = 0
        error = None
        for fr in frames:
            ts = fr.ts_utc
            if not w.contains(ts) or fr.stamp in known:
                continue
            key = (cam.id, fr.stamp)
            if self._attempts.get(key, 0) >= MAX_FRAME_ATTEMPTS:
                continue
            try:
                out = fetch_frame(self.client, self.store, cam, w, fr.stamp, ts, fr.url, "live")
            except HttpError as exc:
                error = f"{cam.code} {fr.stamp}: {exc}"
                self.status.record_error(cam.id, error)
                continue
            if out.invalid:
                self._attempts[key] = self._attempts.get(key, 0) + 1
                invalid += 1
                if self._attempts[key] == MAX_FRAME_ATTEMPTS:
                    log.warning("%s %s invalid after %d attempts: %s", cam.code, fr.stamp, MAX_FRAME_ATTEMPTS, out.invalid)
                continue
            if out.saved:
                new += 1
                nbytes += out.nbytes
                self.status.record_frame(cam.id, fr.stamp)
        return True, new, invalid, nbytes, error


def apply_retention(settings: Settings, store: FrameStore, status: Status, now: datetime) -> None:
    """删除过期原图；失败只记日志，不影响采集。"""
    if settings.raw_retention_days <= 0:
        return
    try:
        result = store.purge_raw(settings.raw_retention_days, jst_date(now))
    except OSError as exc:
        log.error("retention failed: %s", exc)
        status.record_error(None, f"retention failed: {exc}")
        return
    status.last_purge = {"time_utc": iso_utc(now), **result.as_dict()}
    if result.dirs or result.rows_marked:
        log.info(
            "retention: removed %d day dirs (%d files, %.1f MB) before %s, marked %d index rows",
            len(result.dirs),
            result.files,
            result.bytes / 1e6,
            result.cutoff_date,
            result.rows_marked,
        )


def _next_tick(now: datetime, interval_s: int, offset_s: int) -> datetime:
    base = now.replace(second=0, microsecond=0) + timedelta(seconds=offset_s)
    while base <= now:
        base += timedelta(seconds=interval_s)
    return base


def run_service(settings: Settings) -> int:
    cameras = select(
        load_catalog(settings.catalog_path(jma_volcam.SOURCE), settings.overrides_path(jma_volcam.SOURCE)),
        include=settings.include,
        exclude=settings.exclude,
    )
    if not cameras:
        log.error("no cameras selected; check config/cameras and [cameras] in config")
        return 2
    client = HttpClient(settings.user_agent, max_rps=settings.max_rps, timeout_s=settings.timeout_s)
    store = FrameStore(settings.data_dir)
    status = Status(settings, client.stats)
    server = start_health_server(status, settings.health_host, settings.health_port)
    collector = Collector(settings, cameras, client, store, status)
    stop = threading.Event()

    def _stop(signum, _frame):
        log.info("signal %d received, stopping after current cycle", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info(
        "collector started: %d cameras, data dir %s, sunrise -%d/+%d min, sunset -%d/+%d min, poll %ds, keep raw %d days",
        len(cameras),
        settings.data_dir,
        settings.sunrise.before_min,
        settings.sunrise.after_min,
        settings.sunset.before_min,
        settings.sunset.after_min,
        settings.poll_interval_s,
        settings.raw_retention_days,
    )
    status_file = settings.data_dir / "state" / "status.json"
    last_idle_log: datetime | None = None
    purged_for = None  # 已执行保留策略的 JST 日期
    try:
        while not stop.is_set():
            now = utcnow()
            try:
                res = collector.run_cycle(now)
            except Exception as exc:  # noqa: BLE001 — 单轮异常不应杀死常驻进程
                log.exception("cycle failed")
                status.record_error(None, f"cycle failed: {exc!r}")
                res = None
            if purged_for != jst_date(now):
                apply_retention(settings, store, status, now)
                purged_for = jst_date(now)
            status.heartbeat()
            try:
                status.write_file(status_file)
            except OSError as exc:
                log.warning("cannot write %s: %s", status_file, exc)
            if res is not None:
                if res.paused_reason:
                    log.error("paused: %s", res.paused_reason)
                elif res.active_windows:
                    level = logging.WARNING if res.listings_failed else logging.INFO
                    log.log(
                        level,
                        "cycle: active=%d listings=%d/%d new=%d (%.0f KB) invalid=%d %.1fs",
                        res.active_windows,
                        res.listings_ok,
                        res.active_windows,
                        res.frames_new,
                        res.bytes_new / 1024,
                        res.frames_invalid,
                        res.duration_s,
                    )
                    last_idle_log = None
                elif last_idle_log is None or (now - last_idle_log) >= timedelta(hours=1):
                    nxt = status.next_window_utc
                    log.info("idle; next window starts %s JST", nxt.astimezone(JST).strftime("%m-%d %H:%M") if nxt else "?")
                    last_idle_log = now
            wait = (_next_tick(utcnow(), settings.poll_interval_s, settings.poll_offset_s) - utcnow()).total_seconds()
            stop.wait(max(0.0, wait))
    finally:
        collector.close()
        server.shutdown()
        store.close()
        log.info("collector stopped")
    return 0
