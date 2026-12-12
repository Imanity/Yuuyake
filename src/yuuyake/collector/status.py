"""采集器运行状态：供健康检查、``/status`` 接口和 ``state/status.json`` 使用。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from collections import Counter, deque
from datetime import datetime
from pathlib import Path

from yuuyake import __version__
from yuuyake.settings import REPO_ROOT, Settings
from yuuyake.timeutil import JST, iso_utc, jst_date, utcnow

UPSTREAM_FAIL_CYCLES = 5


def _revision() -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


class Status:
    def __init__(self, settings: Settings, http_stats=None):
        self.settings = settings
        self.http_stats = http_stats
        self.started_utc = utcnow()
        self.revision = _revision()
        self._lock = threading.Lock()
        self.heartbeat_utc: datetime | None = None
        self.cycles = 0
        self.last_cycle: dict | None = None
        self._recent: deque[tuple[int, int, int]] = deque(maxlen=UPSTREAM_FAIL_CYCLES)
        self.frames_total = 0
        self.frames_by_day: Counter[str] = Counter()
        self.last_frame: dict[str, str] = {}
        self.errors: deque[dict] = deque(maxlen=30)
        self.disk_free_gb: float | None = None
        self.paused_reason: str | None = None
        self.next_window_utc: datetime | None = None
        self.last_purge: dict | None = None
        self.cameras = 0

    # ---- 写入 ----
    def heartbeat(self, now: datetime | None = None) -> None:
        with self._lock:
            self.heartbeat_utc = now or utcnow()

    def check_disk(self) -> float:
        usage = shutil.disk_usage(self.settings.data_dir)
        free = usage.free / 1e9
        with self._lock:
            self.disk_free_gb = round(free, 2)
            self.paused_reason = (
                f"磁盘剩余 {free:.1f} GB，低于下限 {self.settings.min_free_gb} GB，暂停写入"
                if free < self.settings.min_free_gb
                else None
            )
        return free

    def record_frame(self, camera_id: str, stamp: str) -> None:
        with self._lock:
            self.frames_total += 1
            self.frames_by_day[f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"] += 1
            if len(self.frames_by_day) > 14:
                for k in sorted(self.frames_by_day)[:-14]:
                    del self.frames_by_day[k]
            self.last_frame[camera_id] = stamp

    def record_error(self, camera_id: str | None, message: str) -> None:
        with self._lock:
            self.errors.append({"time_utc": iso_utc(utcnow()), "camera": camera_id, "message": message[:300]})

    def record_cycle(self, summary: dict) -> None:
        with self._lock:
            self.cycles += 1
            self.last_cycle = summary
            if summary.get("active_windows"):
                self._recent.append((summary["active_windows"], summary["listings_ok"], summary["listings_failed"]))

    # ---- 读取 ----
    def health(self, now: datetime | None = None) -> tuple[bool, dict]:
        now = now or utcnow()
        problems = []
        with self._lock:
            stall_limit = max(3 * self.settings.poll_interval_s, 180)
            if self.heartbeat_utc is None:
                if (now - self.started_utc).total_seconds() > stall_limit:
                    problems.append("采集循环未启动")
            elif (now - self.heartbeat_utc).total_seconds() > stall_limit:
                problems.append(f"采集循环停滞（上次心跳 {iso_utc(self.heartbeat_utc)}）")
            if self.paused_reason:
                problems.append(self.paused_reason)
            if len(self._recent) == UPSTREAM_FAIL_CYCLES and all(ok == 0 and bad > 0 for _, ok, bad in self._recent):
                problems.append(f"上游连续 {UPSTREAM_FAIL_CYCLES} 轮全部失败")
            body = {
                "ok": not problems,
                "problems": problems,
                "heartbeat_utc": iso_utc(self.heartbeat_utc) if self.heartbeat_utc else None,
                "frames_today": self.frames_by_day.get(jst_date(now).isoformat(), 0),
                "disk_free_gb": self.disk_free_gb,
            }
        return (not problems), body

    def snapshot(self, now: datetime | None = None) -> dict:
        now = now or utcnow()
        ok, health = self.health(now)
        with self._lock:
            return {
                "service": "yuuyake-collector",
                "version": __version__,
                "revision": self.revision,
                "pid": os.getpid(),
                "started_utc": iso_utc(self.started_utc),
                "now_jst": now.astimezone(JST).isoformat(timespec="seconds"),
                "health": health,
                "cameras": self.cameras,
                "cycles": self.cycles,
                "last_cycle": self.last_cycle,
                "next_window_utc": iso_utc(self.next_window_utc) if self.next_window_utc else None,
                "frames_total_since_start": self.frames_total,
                "frames_by_day": dict(sorted(self.frames_by_day.items())),
                "last_frame_by_camera": dict(sorted(self.last_frame.items())),
                "recent_errors": list(self.errors),
                "last_purge": self.last_purge,
                "http": self.http_stats.snapshot() if self.http_stats else None,
                "data_dir": str(self.settings.data_dir),
                "settings": {
                    "poll_interval_s": self.settings.poll_interval_s,
                    "sunrise_window_min": [-self.settings.sunrise.before_min, self.settings.sunrise.after_min],
                    "sunset_window_min": [-self.settings.sunset.before_min, self.settings.sunset.after_min],
                    "max_rps": self.settings.max_rps,
                    "raw_retention_days": self.settings.raw_retention_days,
                },
            }

    def write_file(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(self.snapshot(), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
