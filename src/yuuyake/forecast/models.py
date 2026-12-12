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
    note: str = ""


MODELS: dict[str, ModelSpec] = {
    # 实测起报 15 UTC → 18:30 可取
    "jma_msm": ModelSpec("jma_msm", 3, 4.0, 0.05, 39, "气象厅 MSM 5 km，云量为模式原生的上 / 中 / 下层"),
    # 实测起报 12 UTC → 18:28 可取
    "ecmwf_ifs": ModelSpec("ecmwf_ifs", 6, 7.0, 0.1, 90, "ECMWF IFS HRES 9 km"),
    # 实测起报 06 UTC → 11:28 可取（ncep_gfs013）
    "gfs_seamless": ModelSpec("gfs_seamless", 6, 6.0, 0.15, 120, "NCEP GFS 0.11–0.25°"),
    # 元数据接口未找到，按 DWD 惯例约 4 小时，取 5 小时
    "icon_seamless": ModelSpec("icon_seamless", 6, 5.0, 0.15, 120, "DWD ICON 全球 13 km"),
}


def run_for(spec: ModelSpec, issue_utc: datetime, back: int = 0) -> datetime:
    """发布时刻可用的最新一次运行的起报时刻；back=1 表示再往前一个周期（最新一次取不到时退回）。"""
    usable = issue_utc.astimezone(timezone.utc) - timedelta(hours=spec.lag_h)
    hour = (usable.hour // spec.cycle_h) * spec.cycle_h
    run = usable.replace(hour=hour, minute=0, second=0, microsecond=0)
    return run - timedelta(hours=spec.cycle_h * back)
