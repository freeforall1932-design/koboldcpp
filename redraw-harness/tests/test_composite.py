"""Unit tests for crop/composite/verify (redraw_harness.composite)."""

import unittest

from PIL import Image

from redraw_harness import composite as C
from redraw_harness import mask as M


def art(size=(32, 32)) -> Image.Image:
    """Deterministic pseudo-random RGBA artwork for byte-exact comparisons."""
    im = Image.new("RGBA", size)
    px = im.load()
    for y in range(size[1]):
        for x in range(size[0]):
            px[x, y] = (
                (x * 7 + y * 3) % 256,
                (x * 5) % 256,
                (y * 11) % 256,
                255,
            )
    return im


class CropTests(unittest.TestCase):
    def test_box_grows_with_context(self):
        base = art((50, 50))
        m = M.from_rectangle((50, 50), (10, 10, 20, 20))
        crop = C.crop_with_context(base, m, 5)
        self.assertEqual(crop.box, (5, 5, 25, 25))
        self.assertEqual(crop.image.size, (20, 20))
        self.assertEqual(crop.mask.getbbox(), (5, 5, 15, 15))  # relative

    def test_context_clips_at_edges(self):
        base = art((50, 50))
        m = M.from_rectangle((50, 50), (0, 0, 5, 5))
        crop = C.crop_with_context(base, m, 10)
        self.assertEqual(crop.box, (0, 0, 15, 15))

    def test_zero_context_returns_bbox(self):
        base = art((50, 50))
        m = M.from_rectangle((50, 50), (10, 10, 20, 20))
        self.assertEqual(C.crop_with_context(base, m, 0).box, (10, 10, 20, 20))

    def test_empty_mask_raises(self):
        base = art((10, 10))
        empty = M.from_rectangle((10, 10), (0, 0, 0, 0))
        with self.assertRaises(ValueError):
            C.crop_with_context(base, empty, 4)

    def test_wrong_size_mask_raises(self):
        base = art((10, 10))
        with self.assertRaises(M.MaskError):
            C.crop_with_context(base, M.from_rectangle((9, 9), (0, 0, 2, 2)), 0)

    def test_negative_context_raises(self):
        base = art((10, 10))
        m = M.from_rectangle((10, 10), (1, 1, 3, 3))
        with self.assertRaises(ValueError):
            C.crop_with_context(base, m, -1)


class ApplyTests(unittest.TestCase):
    def test_outside_mask_is_byte_identical(self):
        base = art()
        m = M.from_rectangle((32, 32), (8, 8, 20, 20))
        gen = Image.new("RGBA", (32, 32), (255, 0, 255, 255))
        out = C.apply(base, gen, m)
        bpx, opx, mpx = base.load(), out.load(), m.load()
        for y in range(32):
            for x in range(32):
                if mpx[x, y] == 0:
                    self.assertEqual(
                        opx[x, y], bpx[x, y], f"outside pixel ({x},{y}) changed"
                    )
                else:
                    self.assertEqual(opx[x, y], (255, 0, 255, 255))

    def test_inputs_not_mutated(self):
        base = art()
        before = base.tobytes()
        gen = Image.new("RGBA", (32, 32), (1, 2, 3, 4))
        C.apply(base, gen, M.from_rectangle((32, 32), (0, 0, 8, 8)))
        self.assertEqual(base.tobytes(), before)

    def test_size_mismatch_raises(self):
        base = art()
        m = M.from_rectangle((32, 32), (0, 0, 4, 4))
        with self.assertRaises(ValueError):
            C.apply(base, Image.new("RGBA", (16, 16)), m)


class VerifyTests(unittest.TestCase):
    def test_identical_images_pass(self):
        base = art()
        m = M.from_rectangle((32, 32), (4, 4, 12, 12))
        check = C.verify(base, base.copy(), m)
        self.assertTrue(check.ok)
        self.assertEqual(check.changed_outside, 0)
        self.assertEqual(check.changed_inside, 0)

    def test_outside_change_detected(self):
        base = art()
        m = M.from_rectangle((32, 32), (4, 4, 12, 12))
        bad = base.copy()
        bad.putpixel((30, 30), (0, 0, 0, 255))  # far outside the mask
        check = C.verify(base, bad, m)
        self.assertFalse(check.ok)
        self.assertEqual(check.changed_outside, 1)
        self.assertIsNotNone(check.outside_bbox)

    def test_inside_change_is_allowed(self):
        base = art()
        m = M.from_rectangle((32, 32), (4, 4, 12, 12))
        edited = base.copy()
        edited.putpixel((6, 6), (255, 255, 255, 255))
        check = C.verify(base, edited, m)
        self.assertTrue(check.ok)
        self.assertEqual(check.changed_inside, 1)

    def test_require_preserved_raises_on_violation(self):
        base = art()
        m = M.from_rectangle((32, 32), (4, 4, 12, 12))
        bad = base.copy()
        bad.putpixel((0, 31), (9, 9, 9, 255))
        with self.assertRaises(C.PreservationError):
            C.require_preserved(base, bad, m)

    def test_size_mismatch_raises(self):
        base = art()
        m = M.from_rectangle((32, 32), (4, 4, 12, 12))
        with self.assertRaises(ValueError):
            C.verify(base, art((16, 16)), m)


class CanonicalizeTests(unittest.TestCase):
    def test_exif_orientation_applied(self):
        im = Image.new("RGB", (10, 4), (1, 2, 3))
        exif = im.getexif()
        exif[0x0112] = 6  # orientation: rotate 90 CW on display
        out = C.canonicalize(im)
        self.assertEqual(out.size, (4, 10))
        self.assertEqual(out.mode, "RGBA")

    def test_plain_image_unaffected_size(self):
        out = C.canonicalize(Image.new("RGB", (7, 5)))
        self.assertEqual(out.size, (7, 5))
        self.assertEqual(out.mode, "RGBA")


if __name__ == "__main__":
    unittest.main()
