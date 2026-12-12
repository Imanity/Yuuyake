"""太阳位置与日出日落（NOAA 太阳计算器算法，纯标准库）。

精度：太阳赤纬、均时差的误差在 1 角分以内，日出日落时刻误差约 1 分钟（日本纬度），
用于确定采集窗口和给每帧标注太阳高度已经足够。

约定：
- ``position`` 返回几何高度角（不含大气折射），日落后为负值，便于描述暮光阶段；
- 日出日落采用天文常用定义：太阳中心位于几何地平线下 0.833°（含折射与视半径）；
- 不考虑观测者海拔和地形遮挡。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from yuuyake.timeutil import JST, UTC

SUNRISE_ZENITH_DEG = 90.833


@dataclass(frozen=True)
class SunPosition:
    elevation_deg: float  # 几何高度角，不含折射
    azimuth_deg: float  # 自正北顺时针


def _julian_day(dt: datetime) -> float:
    dt = dt.astimezone(UTC)
    return dt.timestamp() / 86400.0 + 2440587.5


def _sun_params(jd: float) -> tuple[float, float]:
    """返回 (赤纬°, 均时差 分钟)。"""
    jc = (jd - 2451545.0) / 36525.0
    l0 = (280.46646 + jc * (36000.76983 + jc * 0.0003032)) % 360.0
    m = 357.52911 + jc * (35999.05029 - 0.0001537 * jc)
    e = 0.016708634 - jc * (0.000042037 + 0.0000001267 * jc)
    mr = math.radians(m)
    c = (
        math.sin(mr) * (1.914602 - jc * (0.004817 + 0.000014 * jc))
        + math.sin(2 * mr) * (0.019993 - 0.000101 * jc)
        + math.sin(3 * mr) * 0.000289
    )
    true_long = l0 + c
    omega = math.radians(125.04 - 1934.136 * jc)
    app_long = true_long - 0.00569 - 0.00478 * math.sin(omega)
    mean_obliq = 23.0 + (26.0 + (21.448 - jc * (46.815 + jc * (0.00059 - jc * 0.001813))) / 60.0) / 60.0
    obliq = mean_obliq + 0.00256 * math.cos(omega)
    decl = math.degrees(math.asin(math.sin(math.radians(obliq)) * math.sin(math.radians(app_long))))
    y = math.tan(math.radians(obliq / 2.0)) ** 2
    l0r = math.radians(l0)
    eq_time = 4.0 * math.degrees(
        y * math.sin(2 * l0r)
        - 2 * e * math.sin(mr)
        + 4 * e * y * math.sin(mr) * math.cos(2 * l0r)
        - 0.5 * y * y * math.sin(4 * l0r)
        - 1.25 * e * e * math.sin(2 * mr)
    )
    return decl, eq_time


def position(dt: datetime, lat: float, lon: float) -> SunPosition:
    """给定 UTC 时刻和经纬度（东经为正）的太阳几何高度角和方位角。"""
    if dt.tzinfo is None:
        raise ValueError("dt must be timezone-aware")
    decl, eq_time = _sun_params(_julian_day(dt))
    utc = dt.astimezone(UTC)
    minutes = utc.hour * 60 + utc.minute + utc.second / 60.0 + utc.microsecond / 6e7
    true_solar = (minutes + eq_time + 4.0 * lon) % 1440.0
    hour_angle = true_solar / 4.0 - 180.0
    lat_r, decl_r, ha_r = math.radians(lat), math.radians(decl), math.radians(hour_angle)
    cos_zen = math.sin(lat_r) * math.sin(decl_r) + math.cos(lat_r) * math.cos(decl_r) * math.cos(ha_r)
    zenith = math.degrees(math.acos(max(-1.0, min(1.0, cos_zen))))
    azimuth = (
        math.degrees(
            math.atan2(
                math.sin(ha_r),
                math.cos(ha_r) * math.sin(lat_r) - math.tan(decl_r) * math.cos(lat_r),
            )
        )
        + 180.0
    ) % 360.0
    return SunPosition(elevation_deg=90.0 - zenith, azimuth_deg=azimuth)


def _event_utc(day: date, lat: float, lon: float, rising: bool, zenith_deg: float) -> datetime | None:
    """当地（JST）日期 ``day`` 的日出 / 日落时刻（UTC）。极昼极夜返回 None。"""
    # 以 JST 正午为初值，迭代两次让赤纬和均时差取在事件时刻附近。
    guess = datetime(day.year, day.month, day.day, 12, tzinfo=JST).astimezone(UTC)
    midnight_utc = datetime(guess.year, guess.month, guess.day, tzinfo=timezone.utc)
    for _ in range(3):
        decl, eq_time = _sun_params(_julian_day(guess))
        lat_r, decl_r = math.radians(lat), math.radians(decl)
        cos_ha = math.cos(math.radians(zenith_deg)) / (math.cos(lat_r) * math.cos(decl_r)) - math.tan(lat_r) * math.tan(decl_r)
        if not -1.0 <= cos_ha <= 1.0:
            return None
        ha = math.degrees(math.acos(cos_ha))
        noon_min = 720.0 - 4.0 * lon - eq_time  # 太阳正午，UTC 当日分钟数
        event_min = noon_min - 4.0 * ha if rising else noon_min + 4.0 * ha
        guess = midnight_utc + timedelta(minutes=event_min)
    return guess


def sunrise_utc(day: date, lat: float, lon: float, zenith_deg: float = SUNRISE_ZENITH_DEG) -> datetime | None:
    return _event_utc(day, lat, lon, True, zenith_deg)


def sunset_utc(day: date, lat: float, lon: float, zenith_deg: float = SUNRISE_ZENITH_DEG) -> datetime | None:
    return _event_utc(day, lat, lon, False, zenith_deg)
