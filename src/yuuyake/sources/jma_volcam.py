"""气象厅火山监视相机（監視カメラ画像）适配器。

上游约定（2026-12 实测，见 docs/research/camera-sources.md）：
- 相机页 ``volcam.php?VC=<code>`` 的脚本里有 ``file_array[i]="../camera/<dir>/<YYYYMMDDHHMMSS>.jpg"``，
  列出最近约 1 小时的帧（新→旧）；页面经 CloudFront 缓存，``max-age=600``，最多滞后 10 分钟；
- 图片 640×360 JPEG，偶数分钟一帧（每 2 分钟），秒位多为 00 / 01，文件名是 JST；
- 约一周内的历史帧仍可按 URL 直接取回；不存在的帧返回 200 + 178 字节 PNG 占位图；
- 相机位置在 ``param/geojson/camicon.geojson``，火山位置在 ``volicon.geojson``。

使用条件：公共データ利用規約（第1.0版），需注明出处，例如
「出典：気象庁ホームページ（監視カメラ画像）」。
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urljoin

from yuuyake.catalog import bearing_deg, haversine_km
from yuuyake.httpclient import HttpClient
from yuuyake.timeutil import iso_utc, parse_jst_stamp, utcnow

log = logging.getLogger(__name__)

SOURCE = "jma_volcam"
BASE = "https://www.data.jma.go.jp/vois/data/obs/volcam/"
INDEX_URL = BASE + "volcam.php"
CAMERA_ROOT = "https://www.data.jma.go.jp/vois/data/obs/camera/"
GEOJSON = BASE + "param/geojson/{}.geojson"
ATTRIBUTION = "出典：気象庁ホームページ（監視カメラ画像 https://www.data.jma.go.jp/vois/data/obs/volcam/volcam.php）"
TERMS = "公共データ利用規約（第1.0版）"
TERMS_URL = "https://www.jma.go.jp/jma/kishou/info/coment.html"

_FILE_RE = re.compile(r'file_array\[\d+\]\s*=\s*"([^"]+\.jpg)"')
_STAMP_RE = re.compile(r"/camera/([^/]+)/(\d{14})\.jpg$")
_TITLE_RE = re.compile(r"<h1>\s*監視カメラ画像（(.+?)）\s*</h1>")
_VOLNAME_RE = re.compile(r"class='v(\d+)'><a[^>]*>([^<]+)</a>")


def page_url(code: str) -> str:
    return f"{INDEX_URL}?VC={code}"


def image_url(image_dir: str, stamp: str) -> str:
    return f"{CAMERA_ROOT}{image_dir}/{stamp}.jpg"


@dataclass(frozen=True)
class ListedFrame:
    stamp: str  # JST YYYYMMDDHHMMSS，与上游文件名一致
    image_dir: str
    url: str

    @property
    def ts_utc(self) -> datetime:
        return parse_jst_stamp(self.stamp)


def parse_listing(html: str, base_url: str) -> list[ListedFrame]:
    """解析相机页中的帧列表，按时间升序返回，去重。"""
    frames: dict[str, ListedFrame] = {}
    for rel in _FILE_RE.findall(html):
        url = urljoin(base_url, rel)
        m = _STAMP_RE.search(url)
        if not m:
            continue
        frames[m.group(2)] = ListedFrame(stamp=m.group(2), image_dir=m.group(1), url=url)
    return [frames[k] for k in sorted(frames)]


def parse_title(html: str) -> str | None:
    m = _TITLE_RE.search(html)
    return m.group(1).strip() if m else None


def clean_name(html_name: str) -> str:
    """去掉名称里的 HTML（个别相机名带 <ruby> 注音，如 阿蘇山 車帰）。"""
    text = re.sub(r"<rt>.*?</rt>", "", html_name)
    return re.sub(r"<[^>]+>", "", text).strip()


def _features(client: HttpClient, name: str) -> list[dict]:
    resp = client.get(GEOJSON.format(name))
    if resp.status != 200:
        raise RuntimeError(f"{name}.geojson -> HTTP {resp.status}")
    return json.loads(resp.text())["features"]


def build_catalog(client: HttpClient, *, page_delay_s: float = 1.0) -> dict:
    """从上游重建相机目录（约 100 次请求，逐页间隔 ``page_delay_s`` 秒）。"""
    cams = _features(client, "camicon")
    volcano_pos = {f["properties"]["code"]: f["geometry"]["coordinates"] for f in _features(client, "volicon")}
    volcano_name: dict[str, str] = {}
    for f in _features(client, "volname"):
        m = _VOLNAME_RE.search(f["properties"].get("name", ""))
        if m:
            volcano_name.setdefault(m.group(1), m.group(2).strip())

    out = []
    for i, f in enumerate(sorted(cams, key=lambda f: f["properties"]["code"])):
        props = f["properties"]
        code = props["code"]
        lon, lat = f["geometry"]["coordinates"]
        vcode = code[:3]
        entry: dict = {
            "code": code,
            "name": clean_name(props.get("name", code)),
            "volcano_code": vcode,
            "volcano_name": volcano_name.get(vcode, ""),
            "lat": lat,
            "lon": lon,
            "page_url": page_url(code),
        }
        if vcode in volcano_pos:
            vlon, vlat = volcano_pos[vcode]
            entry.update(
                target_lat=vlat,
                target_lon=vlon,
                bearing_deg=round(bearing_deg(lat, lon, vlat, vlon), 1),
                distance_km=round(haversine_km(lat, lon, vlat, vlon), 2),
            )
        if i:
            time.sleep(page_delay_s)
        resp = client.get(page_url(code))
        frames = parse_listing(resp.text(), page_url(code)) if resp.status == 200 else []
        entry["has_images"] = bool(frames)
        entry["image_dir"] = frames[-1].image_dir if frames else None
        if frames:
            minutes = [int(fr.stamp[10:12]) for fr in frames]
            gaps = Counter((b - a) % 60 for a, b in zip(minutes, minutes[1:], strict=False) if (b - a) % 60)
            entry["frame_step_min"] = gaps.most_common(1)[0][0] if gaps else 2
            entry["frame_seconds"] = [s for s, _ in Counter(fr.stamp[12:] for fr in frames).most_common()]
            entry["latest_frame"] = frames[-1].stamp
        title = parse_title(resp.text()) if resp.status == 200 else None
        if title and title != entry["name"]:
            entry["page_title"] = title
        log.info("catalog %s %s: %d frames", code, entry["name"], len(frames))
        out.append(entry)

    return {
        "source": SOURCE,
        "schema": 1,
        "generated_utc": iso_utc(utcnow()),
        "provider": "気象庁",
        "attribution": ATTRIBUTION,
        "terms": TERMS,
        "terms_url": TERMS_URL,
        "cameras": out,
    }
