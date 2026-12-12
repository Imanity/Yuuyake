"""Open-Meteo 客户端：按起报时刻取某个模式的一次运行（Single Runs API），多个坐标一次请求。

计费与限额（2026-12-13 核实，见 docs/research/forecast-data-sources.md）：
- 免费层仅限非商业用途：每分钟 600、每小时 5,000、每天 10,000 次调用；
- 一次请求里每个坐标算 1 次调用（变量不超过 10 个、时长不超过 2 周时）。
  响应头 ``X-RateLimit-Cost`` / ``-Remaining`` / ``-Reset`` 给出实际计费，这里据此节流；
- 数据许可 CC BY 4.0，对外展示要注明来源（Open-Meteo.com）。
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

SINGLE_RUNS_URL = "https://single-runs-api.open-meteo.com/v1/forecast"
VARIABLES = ("cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high")


class OpenMeteoError(Exception):
    pass


@dataclass
class RunData:
    """一次运行在一组点上的逐时数据。values[var][point] 是从起报时刻开始的逐时序列（%）。"""

    model: str
    run_utc: datetime
    times: list[datetime]
    values: dict[str, list[list[float | None]]]
    calls: float = 0.0

    def at(self, var: str, point: int, when: datetime) -> float | None:
        """在逐时值之间线性插值；前后有缺测则返回 None。"""
        series = self.values[var][point]
        offset = (when - self.times[0]).total_seconds() / 3600.0
        i = int(offset // 1)
        if i < 0 or i + 1 >= len(series):
            return None
        a, b = series[i], series[i + 1]
        if a is None or b is None:
            return None
        frac = offset - i
        return a + (b - a) * frac


@dataclass
class Budget:
    """按响应头节流：剩余额度不够下一批时，睡到窗口重置。"""

    remaining: float | None = None
    reset_at: float | None = None  # unix 秒
    spent: float = 0.0
    sleep: object = field(default=time.sleep, repr=False)

    def before(self, cost: float) -> None:
        if self.remaining is not None and self.reset_at is not None and self.remaining < cost + 5:
            delay = max(0.0, self.reset_at - time.time()) + 1.0
            log.info("open-meteo: %.0f calls left in window, sleeping %.0fs", self.remaining, delay)
            self.sleep(min(delay, 75.0))
            self.remaining = None

    def after(self, headers) -> float:
        cost = _float(headers.get("X-RateLimit-Cost"))
        self.remaining = _float(headers.get("X-RateLimit-Remaining"))
        self.reset_at = _float(headers.get("X-RateLimit-Reset"))
        self.spent += cost or 0.0
        return cost or 0.0


def _float(text) -> float | None:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


class OpenMeteo:
    def __init__(self, client, *, url: str = SINGLE_RUNS_URL, chunk: int = 100, budget: Budget | None = None):
        self.client = client
        self.url = url
        self.chunk = chunk
        self.budget = budget or Budget()

    def single_run(
        self,
        model: str,
        run_utc: datetime,
        points: list[tuple[float, float]],
        hours: int,
        variables: tuple[str, ...] = VARIABLES,
    ) -> RunData:
        run_utc = run_utc.astimezone(timezone.utc)
        times = [run_utc + timedelta(hours=h) for h in range(hours)]
        values: dict[str, list[list[float | None]]] = {v: [] for v in variables}
        calls = 0.0
        for start in range(0, len(points), self.chunk):
            part = points[start : start + self.chunk]
            query = {
                "latitude": ",".join(f"{lat:.4f}" for lat, _ in part),
                "longitude": ",".join(f"{lon:.4f}" for _, lon in part),
                "hourly": ",".join(variables),
                "models": model,
                "run": run_utc.strftime("%Y-%m-%dT%H:%M"),
                "forecast_hours": str(hours),
                "timezone": "GMT",
            }
            url = f"{self.url}?{urllib.parse.urlencode(query, safe=',:')}"
            docs, cost = self._get(url, len(part))
            calls += cost
            if len(docs) != len(part):
                raise OpenMeteoError(f"{model} {run_utc:%Y-%m-%dT%HZ}: expected {len(part)} locations, got {len(docs)}")
            for doc in docs:
                hourly = doc.get("hourly") or {}
                got = [datetime.fromisoformat(t).replace(tzinfo=timezone.utc) for t in hourly.get("time", [])]
                if got[:1] != times[:1]:
                    raise OpenMeteoError(f"{model}: series starts at {got[:1]}, expected {times[0]}")
                for v in variables:
                    series = list(hourly.get(v) or [])
                    values[v].append((series + [None] * hours)[:hours])
        return RunData(model, run_utc, times, values, calls)

    def _get(self, url: str, n_points: int) -> tuple[list[dict], float]:
        for attempt in range(4):
            self.budget.before(n_points)
            resp = self.client.get(url)
            cost = self.budget.after(resp.headers)
            if resp.status == 429 and attempt < 3:
                log.warning("open-meteo: 429, waiting for the rate-limit window")
                self.budget.remaining = 0.0
                continue
            try:
                doc = json.loads(resp.text())
            except json.JSONDecodeError as exc:
                raise OpenMeteoError(f"HTTP {resp.status}: not JSON") from exc
            if resp.status >= 400 or (isinstance(doc, dict) and doc.get("error")):
                reason = doc.get("reason") if isinstance(doc, dict) else None
                raise OpenMeteoError(f"HTTP {resp.status}: {reason or 'error'}")
            return (doc if isinstance(doc, list) else [doc]), cost
        raise OpenMeteoError("rate limited after retries")
