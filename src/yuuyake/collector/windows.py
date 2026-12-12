"""采集窗口：每台相机、每个 JST 日期各有一个日出窗口和一个日落窗口。

- 采集窗口 [start, end]：只保存拍摄时刻落在其中的帧；
- 轮询窗口 [start, end + tail]：窗口结束后再轮询 ``tail_min`` 分钟，
  因为相机页经 CDN 缓存，最晚的几帧要稍后才出现在列表里。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from yuuyake import solar
from yuuyake.catalog import Camera
from yuuyake.settings import Settings
from yuuyake.timeutil import JST, jst_date

EVENTS = ("sunrise", "sunset")


@dataclass(frozen=True)
class CaptureWindow:
    camera_id: str
    event: str  # sunrise | sunset
    event_date: date  # JST
    event_utc: datetime
    start_utc: datetime
    end_utc: datetime
    poll_end_utc: datetime

    def contains(self, ts: datetime) -> bool:
        return self.start_utc <= ts <= self.end_utc

    def polling(self, now: datetime) -> bool:
        return self.start_utc <= now <= self.poll_end_utc

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.camera_id, self.event_date.isoformat(), self.event)

    def frame_minutes(self, step_min: int) -> list[str]:
        """窗口内应有帧的分钟（JST ``YYYYMMDDHHMM``）：分钟数是 ``step_min`` 的整数倍。"""
        t = self.start_utc.astimezone(JST).replace(second=0, microsecond=0)
        if t < self.start_utc:
            t += timedelta(minutes=1)
        while t.minute % step_min:
            t += timedelta(minutes=1)
        out = []
        while t <= self.end_utc:
            out.append(t.strftime("%Y%m%d%H%M"))
            t += timedelta(minutes=step_min)
        return out

    def expected_frames(self, step_min: int) -> int:
        return len(self.frame_minutes(step_min))


def windows_for(camera: Camera, day: date, settings: Settings) -> list[CaptureWindow]:
    out = []
    for event in EVENTS:
        if event == "sunrise":
            t = solar.sunrise_utc(day, camera.lat, camera.lon)
            spec = settings.sunrise
        else:
            t = solar.sunset_utc(day, camera.lat, camera.lon)
            spec = settings.sunset
        if t is None:
            continue
        t = t.replace(microsecond=0)
        start = t - timedelta(minutes=spec.before_min)
        end = t + timedelta(minutes=spec.after_min)
        out.append(
            CaptureWindow(
                camera_id=camera.id,
                event=event,
                event_date=day,
                event_utc=t,
                start_utc=start,
                end_utc=end,
                poll_end_utc=end + timedelta(minutes=settings.tail_min),
            )
        )
    return out


class WindowPlanner:
    """按日期缓存每台相机的窗口，避免每分钟重算太阳位置。"""

    def __init__(self, cameras: list[Camera], settings: Settings):
        self.cameras = cameras
        self.settings = settings
        self._cache: dict[date, dict[str, list[CaptureWindow]]] = {}

    def for_day(self, day: date) -> dict[str, list[CaptureWindow]]:
        if day not in self._cache:
            if len(self._cache) > 4:
                self._cache.clear()
            self._cache[day] = {c.id: windows_for(c, day, self.settings) for c in self.cameras}
        return self._cache[day]

    def active(self, now: datetime) -> list[tuple[Camera, CaptureWindow]]:
        """此刻处于轮询窗口内的 (相机, 窗口)。"""
        day = jst_date(now)
        by_cam = self.for_day(day)
        out = []
        for cam in self.cameras:
            for w in by_cam.get(cam.id, []):
                if w.polling(now):
                    out.append((cam, w))
        return out

    def next_start(self, now: datetime) -> datetime | None:
        """下一个尚未开始的窗口的开始时刻（今天或明天）。"""
        day = jst_date(now)
        for d in (day, day + timedelta(days=1)):
            starts = [w.start_utc for ws in self.for_day(d).values() for w in ws if w.start_utc > now]
            if starts:
                return min(starts)
        return None
