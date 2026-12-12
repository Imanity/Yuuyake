"""日光路径采样：从观测点沿太阳方位角取若干距离上的点。

日落时照亮头顶云层的阳光，是从太阳方向贴着地平线射过来的。云高 h 处被照亮时，
光线的切点在约 sqrt(2·R·h) 之外（h = 6 km 时约 280 km），沿途 100–300 km 处的低云会把光挡住。
所以在太阳方向上取 0–300 km 的一串点：近处看「有没有云当画布」，远处看「光路是否被低云挡住」。
"""

from __future__ import annotations

import math

EARTH_RADIUS_KM = 6371.0


def destination(lat: float, lon: float, azimuth_deg: float, distance_km: float) -> tuple[float, float]:
    """从 (lat, lon) 沿方位角走 distance_km 后的位置（大圆）。"""
    if distance_km == 0:
        return lat, lon
    p1, l1, a = math.radians(lat), math.radians(lon), math.radians(azimuth_deg)
    dr = distance_km / EARTH_RADIUS_KM
    p2 = math.asin(math.sin(p1) * math.cos(dr) + math.cos(p1) * math.sin(dr) * math.cos(a))
    l2 = l1 + math.atan2(math.sin(a) * math.sin(dr) * math.cos(p1), math.cos(dr) - math.sin(p1) * math.sin(p2))
    return round(math.degrees(p2), 4), round((math.degrees(l2) + 540) % 360 - 180, 4)


def sun_path(lat: float, lon: float, azimuth_deg: float, distances_km: list[float]) -> list[tuple[float, float]]:
    return [destination(lat, lon, azimuth_deg, d) for d in distances_km]


def grid_key(lat: float, lon: float, res_deg: float) -> tuple[int, int]:
    """把点归到边长 res_deg 的格子，用来给同一模式格点上的重复请求去重。"""
    return round(lat / res_deg), round(lon / res_deg)


def ray_height_km(distance_km: float, cloud_height_km: float) -> float:
    """照亮距离 0 处、高 cloud_height_km 云层的掠射光线，在太阳方向 distance_km 处离地多高。

    只在切点以内有意义（之外光线又向上抬升）。用于解释为什么远处只看低云。
    """
    tangent = math.sqrt(2 * EARTH_RADIUS_KM * cloud_height_km)
    return max(0.0, tangent - distance_km) ** 2 / (2 * EARTH_RADIUS_KM)
