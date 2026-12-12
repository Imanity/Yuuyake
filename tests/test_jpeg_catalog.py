import json
import tempfile
import unittest
from pathlib import Path

from helpers import PLACEHOLDER_PNG, ROOT, make_jpeg

from yuuyake import catalog
from yuuyake.jpeg import InvalidImage, jpeg_size


class JpegTest(unittest.TestCase):
    def test_reads_dimensions(self):
        self.assertEqual(jpeg_size(make_jpeg(640, 360)), (640, 360))

    def test_rejects_placeholder_png(self):
        with self.assertRaises(InvalidImage):
            jpeg_size(PLACEHOLDER_PNG)

    def test_rejects_truncated(self):
        with self.assertRaises(InvalidImage):
            jpeg_size(make_jpeg()[:-100])

    def test_rejects_non_jpeg(self):
        with self.assertRaises(InvalidImage):
            jpeg_size(b"GIF89a" + b"\x00" * 2000)


class GeoTest(unittest.TestCase):
    def test_bearing_cardinal(self):
        self.assertAlmostEqual(catalog.bearing_deg(35.0, 139.0, 36.0, 139.0), 0.0, delta=0.01)
        self.assertAlmostEqual(catalog.bearing_deg(35.0, 139.0, 35.0, 140.0), 90.0, delta=0.5)
        self.assertAlmostEqual(catalog.bearing_deg(35.0, 140.0, 35.0, 139.0), 270.0, delta=0.5)

    def test_facing_sectors(self):
        self.assertEqual(catalog.facing_from_bearing(287.1), "west")
        self.assertEqual(catalog.facing_from_bearing(106.0), "east")
        self.assertEqual(catalog.facing_from_bearing(10.0), "north")
        self.assertEqual(catalog.facing_from_bearing(350.0), "north")
        self.assertEqual(catalog.facing_from_bearing(180.0), "south")


class CatalogLoadTest(unittest.TestCase):
    def _write(self, tmp: Path, cams: list[dict], overrides: dict) -> tuple[Path, Path]:
        cat = tmp / "jma_volcam.json"
        ov = tmp / "jma_volcam_overrides.json"
        cat.write_text(json.dumps({"source": "jma_volcam", "cameras": cams}), encoding="utf-8")
        ov.write_text(json.dumps({"cameras": overrides}), encoding="utf-8")
        return cat, ov

    def test_overrides_and_selection(self):
        base = dict(lat=35.0, lon=139.0, page_url="u", bearing_deg=100.0, distance_km=10.0)
        cams = [
            dict(code="1", name="a", image_dir="d1", has_images=True, **base),
            dict(code="2", name="b", image_dir=None, has_images=False, **base),
            dict(code="3", name="c", image_dir="d3", has_images=True, **{**base, "distance_km": 0.5}),
            dict(code="4", name="d", image_dir="d4", has_images=True, **base),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            cat, ov = self._write(Path(tmp), cams, {"1": {"facing": "west", "confidence": "confirmed"}, "4": {"enabled": False}})
            loaded = {c.code: c for c in catalog.load_catalog(cat, ov)}
        self.assertEqual(loaded["1"].facing_geo, "east")
        self.assertEqual(loaded["1"].facing, "west")  # 人工核实优先
        self.assertIsNone(loaded["3"].facing_geo)  # 太近，方位不可靠
        self.assertEqual([c.code for c in catalog.select(list(loaded.values()))], ["1", "3"])
        self.assertEqual([c.code for c in catalog.select(list(loaded.values()), include=["3"])], ["3"])

    def test_bad_facing_rejected(self):
        cams = [dict(code="1", name="a", lat=0, lon=0, page_url="u", image_dir="d")]
        with tempfile.TemporaryDirectory() as tmp:
            cat, ov = self._write(Path(tmp), cams, {"1": {"facing": "up"}})
            with self.assertRaises(ValueError):
                catalog.load_catalog(cat, ov)

    def test_repository_catalog_is_consistent(self):
        cams = catalog.load_catalog(
            ROOT / "config" / "cameras" / "jma_volcam.json", ROOT / "config" / "cameras" / "jma_volcam_overrides.json"
        )
        self.assertGreaterEqual(len(cams), 90)
        codes = [c.code for c in cams]
        self.assertEqual(len(codes), len(set(codes)))
        for c in catalog.select(cams):
            self.assertTrue(c.image_dir.startswith(c.code[:3] + "_"), c.code)
            self.assertTrue(24 < c.lat < 46 and 122 < c.lon < 154, c.code)


if __name__ == "__main__":
    unittest.main()
