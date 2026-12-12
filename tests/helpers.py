"""测试工具：合成 JPEG、假 HTTP 客户端、临时配置。测试不访问网络。"""

from __future__ import annotations

import struct
import sys
from email.message import Message
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yuuyake.catalog import Camera  # noqa: E402
from yuuyake.httpclient import HttpStats, Response  # noqa: E402
from yuuyake.settings import Settings  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def make_jpeg(width: int = 640, height: int = 360, size: int = 15000, fill: int = 0x55) -> bytes:
    """只有文件头结构的最小 JPEG（够 jpeg_size 解析，不可解码）。"""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    sos = b"\xff\xda" + struct.pack(">H", 12) + b"\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00"
    head = b"\xff\xd8" + app0 + sof0 + sos
    body = bytes([fill]) * max(0, size - len(head) - 2)
    return head + body + b"\xff\xd9"


PLACEHOLDER_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 170


def _headers(content_type: str) -> Message:
    m = Message()
    m["Content-Type"] = content_type
    return m


def html_response(url: str, html: str, status: int = 200) -> Response:
    return Response(url=url, status=status, headers=_headers("text/html; charset=UTF-8"), body=html.encode("utf-8"))


def jpeg_response(url: str, data: bytes) -> Response:
    return Response(url=url, status=200, headers=_headers("image/jpeg"), body=data)


def png_response(url: str) -> Response:
    return Response(url=url, status=200, headers=_headers("image/png"), body=PLACEHOLDER_PNG)


class FakeClient:
    """按 URL 返回预设响应；未登记的图片 URL 返回占位图（模拟气象厅行为）。"""

    def __init__(self, routes: dict | None = None):
        self.routes = dict(routes or {})
        self.calls: list[str] = []
        self.stats = HttpStats()

    def get(self, url: str, *, method: str = "GET") -> Response:
        self.calls.append(url)
        self.stats.add(ok=True, nbytes=0)
        handler = self.routes.get(url)
        if callable(handler):
            return handler(url)
        if handler is not None:
            return handler
        if url.endswith(".jpg"):
            return png_response(url)
        return html_response(url, "not found", status=404)


def listing_html(image_dir: str, stamps: list[str], title: str = "富士山 萩原") -> str:
    """仿气象厅相机页结构：标题 + 脚本里的 file_array（新→旧）。"""
    lines = [f'file_array[{i}]="../camera/{image_dir}/{s}.jpg";' for i, s in enumerate(sorted(stamps, reverse=True))]
    return (
        "<html><body><div id='main'>\n"
        f"<h1>監視カメラ画像（{title}）</h1>\n"
        "<script type='text/javascript'>\nvar file_array = new Array();\n"
        + "\n".join(lines)
        + "\n</script></div></body></html>"
    )


def make_camera(**kw) -> Camera:
    base = dict(
        source="jma_volcam",
        code="31401",
        name="富士山 萩原",
        lat=35.333,
        lon=138.851,
        image_dir="314_82008084",
        page_url="https://www.data.jma.go.jp/vois/data/obs/volcam/volcam.php?VC=31401",
        volcano_name="富士山",
        bearing_deg=287.1,
        distance_km=13.0,
        frame_step_min=2,
        frame_seconds=("00",),
    )
    base.update(kw)
    return Camera(**base)


def make_settings(data_dir: Path, **kw) -> Settings:
    base = dict(data_dir=Path(data_dir), config_dir=ROOT / "config", max_rps=0, workers=2, min_free_gb=0.0)
    base.update(kw)
    return Settings(**base)
