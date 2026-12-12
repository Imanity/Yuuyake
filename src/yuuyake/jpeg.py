"""JPEG 快速校验：只读文件头取宽高，并检查是否截断。纯标准库，不解码像素。

气象厅对不存在的帧返回 HTTP 200 + 178 字节的 PNG 占位图，所以不能只看状态码。
"""

from __future__ import annotations

import struct

# 带尺寸信息的 SOF 段（排除 DHT=C4、JPG=C8、DAC=CC）
_SOF_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
MIN_JPEG_BYTES = 1024


class InvalidImage(ValueError):
    pass


def jpeg_size(data: bytes) -> tuple[int, int]:
    """返回 (宽, 高)；不是完整 JPEG 时抛 InvalidImage。"""
    if len(data) < MIN_JPEG_BYTES:
        raise InvalidImage(f"too small ({len(data)} bytes), likely a placeholder")
    if data[:2] != b"\xff\xd8":
        raise InvalidImage("not a JPEG (missing SOI)")
    if data.rstrip(b"\x00")[-2:] != b"\xff\xd9":
        raise InvalidImage("truncated JPEG (missing EOI)")
    i = 2
    n = len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            raise InvalidImage(f"bad marker at {i}")
        marker = data[i + 1]
        if marker == 0xFF:  # 填充字节
            i += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        (seg_len,) = struct.unpack(">H", data[i + 2 : i + 4])
        if marker in _SOF_MARKERS:
            if i + 9 > n:
                break
            height, width = struct.unpack(">HH", data[i + 5 : i + 9])
            if width == 0 or height == 0:
                raise InvalidImage("zero dimension")
            return width, height
        if marker == 0xDA:  # 扫描开始仍没有 SOF
            break
        i += 2 + seg_len
    raise InvalidImage("no SOF segment")
