import unittest
from datetime import date, datetime

import helpers  # noqa: F401 — 设置 sys.path

from yuuyake import solar
from yuuyake.timeutil import JST

# 参考值：astral 3.2（与国立天文台历书值同在分钟级），本模块与其差异约 15 秒。
REFERENCE = [
    # (地点, 纬度, 经度, 日期, 日出 JST, 日落 JST)
    ("東京", 35.6895, 139.6917, date(2026, 12, 13), "06:42:09", "16:28:12"),
    ("東京", 35.6895, 139.6917, date(2026, 6, 21), "04:25:51", "19:00:05"),
    ("札幌", 43.0621, 141.3544, date(2026, 6, 21), "03:55:28", "19:17:10"),
    ("那覇", 26.2124, 127.6809, date(2026, 12, 13), "07:07:49", "17:38:40"),
]


def _jst(day: date, hms: str) -> datetime:
    h, m, s = map(int, hms.split(":"))
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=JST)


class SunriseSunsetTest(unittest.TestCase):
    def test_matches_reference_within_one_minute(self):
        for name, lat, lon, day, sr, ss in REFERENCE:
            with self.subTest(name=name, day=day):
                self.assertLess(abs((solar.sunrise_utc(day, lat, lon) - _jst(day, sr)).total_seconds()), 60)
                self.assertLess(abs((solar.sunset_utc(day, lat, lon) - _jst(day, ss)).total_seconds()), 60)

    def test_event_is_on_requested_local_date(self):
        day = date(2026, 12, 13)
        self.assertEqual(solar.sunrise_utc(day, 35.68, 139.69).astimezone(JST).date(), day)
        self.assertEqual(solar.sunset_utc(day, 26.21, 127.68).astimezone(JST).date(), day)


class PositionTest(unittest.TestCase):
    def test_elevation_near_zero_at_sunset_and_azimuth_west(self):
        day = date(2026, 12, 13)
        t = solar.sunset_utc(day, 35.6895, 139.6917)
        pos = solar.position(t, 35.6895, 139.6917)
        # 日落定义为几何高度 -0.833°
        self.assertAlmostEqual(pos.elevation_deg, -0.833, delta=0.05)
        self.assertTrue(235 < pos.azimuth_deg < 250)

    def test_morning_sun_is_in_the_east(self):
        t = datetime(2026, 12, 13, 8, 0, tzinfo=JST)
        pos = solar.position(t, 35.6895, 139.6917)
        self.assertTrue(100 < pos.azimuth_deg < 140)
        self.assertGreater(pos.elevation_deg, 0)

    def test_naive_datetime_rejected(self):
        with self.assertRaises(ValueError):
            solar.position(datetime(2026, 12, 13, 8, 0), 35.0, 139.0)


if __name__ == "__main__":
    unittest.main()
