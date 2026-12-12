"""时间约定：内部一律用带时区的 UTC datetime；日本本地时间只在边界上换算。

气象厅相机的文件名是 JST 的 ``YYYYMMDDHHMMSS``，日本全境同一时区且无夏令时，
所以用固定 +09:00 偏移即可，不依赖系统时区数据库。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

JST = timezone(timedelta(hours=9), "JST")
UTC = timezone.utc


def utcnow() -> datetime:
    return datetime.now(UTC)


def jst_date(dt: datetime) -> date:
    """UTC 时刻对应的日本日期。"""
    return dt.astimezone(JST).date()


def parse_jst_stamp(stamp: str) -> datetime:
    """``YYYYMMDDHHMMSS``（JST）→ UTC datetime。"""
    if len(stamp) != 14 or not stamp.isdigit():
        raise ValueError(f"bad JST stamp: {stamp!r}")
    return datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=JST).astimezone(UTC)


def to_jst_stamp(dt: datetime) -> str:
    return dt.astimezone(JST).strftime("%Y%m%d%H%M%S")


def iso_utc(dt: datetime) -> str:
    """UTC ISO 8601，秒精度，以 Z 结尾，可直接按字符串排序。"""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
