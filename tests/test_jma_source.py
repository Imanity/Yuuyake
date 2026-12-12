import unittest
from datetime import datetime, timezone

from helpers import listing_html

from yuuyake.sources import jma_volcam

PAGE = jma_volcam.page_url("31401")


class ListingTest(unittest.TestCase):
    def test_parse_listing_sorted_and_resolved(self):
        html = listing_html("314_82008084", ["20261212162000", "20261212161800", "20261212162200"])
        frames = jma_volcam.parse_listing(html, PAGE)
        self.assertEqual([f.stamp for f in frames], ["20261212161800", "20261212162000", "20261212162200"])
        self.assertEqual(
            frames[0].url, "https://www.data.jma.go.jp/vois/data/obs/camera/314_82008084/20261212161800.jpg"
        )
        self.assertEqual(frames[0].image_dir, "314_82008084")
        # 文件名是 JST：16:18 JST = 07:18 UTC
        self.assertEqual(frames[0].ts_utc, datetime(2026, 12, 12, 7, 18, tzinfo=timezone.utc))

    def test_parse_listing_deduplicates(self):
        html = listing_html("314_82008084", ["20261212162000"]) + listing_html("314_82008084", ["20261212162000"])
        self.assertEqual(len(jma_volcam.parse_listing(html, PAGE)), 1)

    def test_empty_page(self):
        self.assertEqual(jma_volcam.parse_listing("<html></html>", PAGE), [])

    def test_title(self):
        self.assertEqual(jma_volcam.parse_title(listing_html("x", [], title="阿蘇山 車帰")), "阿蘇山 車帰")

    def test_clean_name_strips_ruby(self):
        raw = "<span>阿蘇山 <ruby><rb>車帰</rb><rt>くるまがえり</rt></ruby></span>"
        self.assertEqual(jma_volcam.clean_name(raw), "阿蘇山 車帰")

    def test_image_url(self):
        self.assertEqual(
            jma_volcam.image_url("314_82008084", "20261212162000"),
            "https://www.data.jma.go.jp/vois/data/obs/camera/314_82008084/20261212162000.jpg",
        )


if __name__ == "__main__":
    unittest.main()
