"""Unit tests for approved-mask handling (redraw_harness.mask)."""

import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageChops

from redraw_harness import mask as M


class RectangleTests(unittest.TestCase):
    def test_basic_rect(self):
        m = M.from_rectangle((20, 20), (2, 2, 6, 6))
        self.assertEqual(m.mode, "L")
        self.assertEqual(m.size, (20, 20))
        self.assertEqual(m.getbbox(), (2, 2, 6, 6))
        self.assertEqual(m.getpixel((2, 2)), 255)
        self.assertEqual(m.getpixel((5, 5)), 255)
        self.assertEqual(m.getpixel((6, 6)), 0)  # box is half-open

    def test_clipped_to_bounds(self):
        m = M.from_rectangle((10, 10), (-5, -5, 4, 4))
        self.assertEqual(m.getbbox(), (0, 0, 4, 4))

    def test_outside_box_yields_empty(self):
        m = M.from_rectangle((10, 10), (20, 20, 30, 30))
        self.assertIsNone(m.getbbox())


class AlphaTests(unittest.TestCase):
    def test_from_alpha_threshold(self):
        im = Image.new("RGBA", (4, 4), (10, 10, 10, 0))
        im.putpixel((1, 1), (10, 10, 10, 9))  # above default threshold 8
        im.putpixel((2, 2), (10, 10, 10, 8))  # not above
        im.putpixel((3, 3), (10, 10, 10, 255))
        m = M.from_alpha(im)
        self.assertEqual(m.getpixel((1, 1)), 255)
        self.assertEqual(m.getpixel((2, 2)), 0)
        self.assertEqual(m.getpixel((3, 3)), 255)

    def test_from_alpha_requires_rgba(self):
        with self.assertRaises(M.MaskError):
            M.from_alpha(Image.new("RGB", (2, 2)))


class LoadValidateTests(unittest.TestCase):
    def test_load_l_and_rgba(self):
        with tempfile.TemporaryDirectory() as tmp:
            lpath = Path(tmp) / "l.png"
            apath = Path(tmp) / "a.png"
            M.from_rectangle((8, 8), (1, 1, 4, 4)).save(lpath)
            Image.new("RGBA", (8, 8), (0, 0, 0, 128)).save(apath)
            self.assertEqual(M.load(lpath).getpixel((2, 2)), 255)
            self.assertEqual(M.load(apath).getpixel((2, 2)), 128)  # alpha used

    def test_load_rejects_rgb(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "rgb.png"
            Image.new("RGB", (4, 4), (255, 0, 0)).save(p)
            with self.assertRaises(M.MaskError):
                M.load(p)

    def test_validate_size_and_mode(self):
        good = M.from_rectangle((6, 6), (0, 0, 2, 2))
        M.validate(good, (6, 6))  # no raise
        with self.assertRaises(M.MaskError):
            M.validate(good, (7, 7))
        with self.assertRaises(M.MaskError):
            M.validate(Image.new("RGB", (6, 6)), (6, 6))
        with self.assertRaises(M.MaskError):
            M.validate("not-an-image", (6, 6))


class ExpandTests(unittest.TestCase):
    def test_grows_by_exact_margin(self):
        m = M.from_rectangle((20, 20), (8, 8, 12, 12))
        d = M.expand(m, 3)
        self.assertEqual(d.getbbox(), (5, 5, 15, 15))

    def test_zero_margin_is_copy(self):
        m = M.from_rectangle((10, 10), (2, 2, 5, 5))
        d = M.expand(m, 0)
        self.assertEqual(d.tobytes(), m.tobytes())
        d.putpixel((0, 0), 255)  # does not alias the input
        self.assertEqual(m.getpixel((0, 0)), 0)

    def test_negative_margin_raises(self):
        with self.assertRaises(M.MaskError):
            M.expand(M.from_rectangle((4, 4), (0, 0, 2, 2)), -1)

    def test_empty_stays_empty(self):
        m = M.from_rectangle((10, 10), (0, 0, 0, 0))
        self.assertIsNone(M.expand(m, 4).getbbox())


class FeatherTests(unittest.TestCase):
    def test_never_grows_outside_mask(self):
        m = M.from_rectangle((30, 30), (10, 10, 20, 20))
        for radius in (0.5, 2.0, 6.0):
            f = M.feather_inside(m, radius)
            # max(feathered, mask) == mask  <=>  feathered <= mask everywhere
            self.assertEqual(
                ImageChops.lighter(f, m).tobytes(),
                m.tobytes(),
                f"feather radius {radius} grew outside the mask",
            )

    def test_zero_radius_is_copy(self):
        m = M.from_rectangle((10, 10), (2, 2, 5, 5))
        self.assertEqual(M.feather_inside(m, 0).tobytes(), m.tobytes())

    def test_negative_radius_raises(self):
        with self.assertRaises(M.MaskError):
            M.feather_inside(M.from_rectangle((4, 4), (0, 0, 2, 2)), -1)

    def test_binary_collapses_intermediate(self):
        m = Image.new("L", (4, 1), 0)
        m.putpixel((0, 0), 1)
        m.putpixel((1, 0), 100)
        m.putpixel((2, 0), 255)
        b = M.binary(m)
        self.assertEqual([b.getpixel((x, 0)) for x in range(4)], [255, 255, 255, 0])


if __name__ == "__main__":
    unittest.main()
