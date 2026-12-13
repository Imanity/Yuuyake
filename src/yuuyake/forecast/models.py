"""数值模式的元数据，以及「某个发布时刻能用上哪一次运行」的规则。

实时发布和事后补算都按同一条规则选运行：发布时刻减去发布延迟，向下取到该模式的起报周期。
这样补算出来的历史预报只用到了当时真能拿到的数据，回测才诚实。
延迟按 2026-12-13 Open-Meteo 元数据实测的「起报 → 可取」时间取保守值。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass(frozen=True)
class ModelSpec:
    name: str  # Open-Meteo 的 models 参数
    cycle_h: int  # 起报间隔
    lag_h: float  # 起报到可取的保守延迟
    grid_deg: float  # 去重用的格距（约等于模式分辨率）
    max_lead_h: int  # 预报时效上限（取各起报时次中较短的）
    source: str  # 署名里的模式名
    note: str = ""
    # 区域模式的范围（南、北、西、东，度）。请求里只要有一个点在范围外，Open-Meteo 就让整个请求报错，所以范围外的点不请求
    bounds: tuple[float, float, float, float] | None = None

    def covers(self, lat: float, lon: float) -> bool:
        if self.bounds is None:
            return True
        s, n, w, e = self.bounds
        return s <= lat <= n and w <= lon <= e


# MSM 的计算范围是北纬 22.4–47.6°、东经 120–150°，四边各留一点余量
MSM_BOUNDS = (22.5, 47.5, 120.1, 149.9)

MODELS: dict[str, ModelSpec] = {
    # 实测起报 15 UTC → 18:30 可取
    "jma_msm": ModelSpec(
        "jma_msm", 3, 4.0, 0.05, 39, "JMA MSM", "气象厅 MSM 5 km，云量为模式原生的上 / 中 / 下层", bounds=MSM_BOUNDS
    ),
    # 实测起报 12 UTC → 18:28 可取
    "ecmwf_ifs": ModelSpec("ecmwf_ifs", 6, 7.0, 0.1, 90, "ECMWF IFS", "ECMWF IFS HRES 9 km"),
    # 实测起报 00 UTC → 08:16 可取。9 km 版在 Single Runs 里没有气压层，气压层云量（Open-Meteo 按湿度反推）从这里取
    "ecmwf_ifs025": ModelSpec("ecmwf_ifs025", 6, 9.0, 0.25, 90, "ECMWF IFS 0.25°", "ECMWF 开放数据 0.25°，有气压层"),
}
# GFS、ICON 在日本的分辨率较粗，2026-12-13 决定不用；需要时在这里补上元数据再写进 config/forecast.toml。


@dataclass(frozen=True)
class Family:
    """页面和存档里的一个「气象模型」：近处分层云量用原生模式，气压层和远处格点可以换成另一个同源模式。"""

    key: str
    near: str  # 近处（观测点附近）的分层云量、湿度、降水、能见度
    levels_model: str  # 气压层云量，以及远处格点上的分层云量
    levels: tuple[int, ...]  # 用到的气压层（hPa），2026-12-13 实测 Single Runs 里有值的层
    name: str


FAMILIES: dict[str, Family] = {
    # MSM 的气压层云量只有这 8 层（800、900、950、975 和 250 以上为空）
    "jma_msm": Family("jma_msm", "jma_msm", "jma_msm", (1000, 925, 850, 700, 600, 500, 400, 300), "气象厅 MSM"),
    "ecmwf_ifs": Family("ecmwf_ifs", "ecmwf_ifs", "ecmwf_ifs025", (1000, 925, 850, 700, 600, 500, 400, 300, 250, 200), "ECMWF"),
}


def run_for(spec: ModelSpec, issue_utc: datetime, back: int = 0) -> datetime:
    """发布时刻可用的最新一次运行的起报时刻；back=1 表示再往前一个周期（最新一次取不到时退回）。"""
    usable = issue_utc.astimezone(timezone.utc) - timedelta(hours=spec.lag_h)
    hour = (usable.hour // spec.cycle_h) * spec.cycle_h
    run = usable.replace(hour=hour, minute=0, second=0, microsecond=0)
    return run - timedelta(hours=spec.cycle_h * back)
