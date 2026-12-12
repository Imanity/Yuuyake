"""相机目录：从 ``config/cameras/<source>.json``（脚本生成，勿手改）加载，
再叠加 ``<source>_overrides.json``（人工维护：目视核实的朝向、启用开关、备注）。

朝向有两种来源：
- ``facing_geo``：由「相机→所监视火山」的方位角推算。火山监视相机对准火山，
  所以这个方位就是镜头大致朝向；但视场有几十度，且气象厅可能调整机位；
- ``facing_checked``：人工看日出 / 日落帧确认过的朝向，优先使用。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

FACINGS = ("north", "east", "south", "west")
# 离火山参考点太近的是火口近景相机，对准的是某个火口而不是参考点，方位角不能代表镜头朝向。
MIN_BEARING_KM = 2.0


@dataclass(frozen=True)
class Camera:
    source: str
    code: str
    name: str
    lat: float
    lon: float
    image_dir: str | None
    page_url: str
    volcano_name: str = ""
    bearing_deg: float | None = None
    distance_km: float | None = None
    has_images: bool = True
    frame_step_min: int = 2
    frame_seconds: tuple[str, ...] = ("00", "01")
    facing_checked: str | None = None
    check_confidence: str = "unverified"  # confirmed | likely | unverified
    check_note: str = ""
    enabled: bool = True

    @property
    def id(self) -> str:
        return f"{self.source}:{self.code}"

    @property
    def facing_geo(self) -> str | None:
        if self.bearing_deg is None or (self.distance_km is not None and self.distance_km < MIN_BEARING_KM):
            return None
        return facing_from_bearing(self.bearing_deg)

    @property
    def facing(self) -> str | None:
        """人工核实优先，否则用地理推算。"""
        return self.facing_checked or self.facing_geo


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """点 1 → 点 2 的初始方位角（自正北顺时针，度）。"""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def facing_from_bearing(bearing: float) -> str:
    """四象限：东 [45,135)、南 [135,225)、西 [225,315)、北其余。"""
    b = bearing % 360.0
    if 45.0 <= b < 135.0:
        return "east"
    if 135.0 <= b < 225.0:
        return "south"
    if 225.0 <= b < 315.0:
        return "west"
    return "north"


def load_catalog(catalog_path: Path, overrides_path: Path | None = None) -> list[Camera]:
    doc = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
    source = doc["source"]
    overrides: dict = {}
    if overrides_path and Path(overrides_path).exists():
        overrides = json.loads(Path(overrides_path).read_text(encoding="utf-8")).get("cameras", {})
    cameras = []
    for c in doc["cameras"]:
        o = overrides.get(c["code"], {})
        facing_checked = o.get("facing")
        if facing_checked is not None and facing_checked not in FACINGS:
            raise ValueError(f"{c['code']}: bad facing override {facing_checked!r}")
        cameras.append(
            Camera(
                source=source,
                code=c["code"],
                name=c["name"],
                lat=c["lat"],
                lon=c["lon"],
                image_dir=c.get("image_dir"),
                page_url=c["page_url"],
                volcano_name=c.get("volcano_name", ""),
                bearing_deg=c.get("bearing_deg"),
                distance_km=c.get("distance_km"),
                has_images=c.get("has_images", True),
                frame_step_min=c.get("frame_step_min") or 2,
                frame_seconds=tuple(c.get("frame_seconds") or ("00", "01")),
                facing_checked=facing_checked,
                check_confidence=o.get("confidence", "unverified"),
                check_note=o.get("note", ""),
                enabled=o.get("enabled", c.get("has_images", True)),
            )
        )
    return cameras


def select(cameras: list[Camera], include: list[str] | None = None, exclude: list[str] | None = None) -> list[Camera]:
    """按启用状态和 code 白名单 / 黑名单过滤。"""
    inc = set(include or [])
    exc = set(exclude or [])
    out = []
    for cam in cameras:
        if inc and cam.code not in inc:
            continue
        if cam.code in exc or not cam.enabled or not cam.image_dir:
            continue
        out.append(cam)
    return out
