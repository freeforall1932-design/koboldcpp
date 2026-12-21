"""End-to-end pipeline tests with fake endpoints (no model, no network)."""

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from redraw_harness import MaskError, verify
from redraw_harness.composite import PreservationError
from redraw_harness.endpoints import FakeEndpoint, NoopEndpoint, RogueEndpoint
from redraw_harness.mask import expand, from_rectangle
from redraw_harness.pipeline import PipelineError, repair_file, repair_image


def art(size=(64, 64)) -> Image.Image:
    im = Image.new("RGBA", size)
    px = im.load()
    for y in range(size[1]):
        for x in range(size[0]):
            px[x, y] = ((x * 3 + y) % 256, (x * 13) % 256, (y * 7) % 256, 255)
    return im


def count_changed(a: Image.Image, b: Image.Image) -> int:
    apx, bpx = a.load(), b.load()
    n = 0
    for y in range(a.size[1]):
        for x in range(a.size[0]):
            if apx[x, y] != bpx[x, y]:
                n += 1
    return n


class RepairImageTests(unittest.TestCase):
    def test_fake_endpoint_edits_mask_only(self):
        base = art()
        m = from_rectangle((64, 64), (20, 20, 40, 40))
        result, report = repair_image(base, m, FakeEndpoint(), context_px=8)
        check = verify(base, result, m)
        self.assertTrue(check.ok)
        self.assertGreater(check.changed_inside, 0)
        self.assertEqual(report.endpoint, "fake-fill")
        self.assertEqual(report.approved_bbox, (20, 20, 40, 40))
        self.assertEqual(report.context_box, (12, 12, 48, 48))

    def test_noop_endpoint_changes_nothing(self):
        base = art()
        m = from_rectangle((64, 64), (10, 10, 30, 30))
        result, report = repair_image(base, m, NoopEndpoint())
        self.assertEqual(count_changed(base, result), 0)
        self.assertTrue(report.ok)

    def test_rogue_endpoint_cannot_touch_outside(self):
        """Hostile endpoint scribbles the whole crop; harness must clamp it."""
        base = art()
        m = from_rectangle((64, 64), (24, 24, 40, 40))
        result, report = repair_image(base, m, RogueEndpoint(), context_px=16)
        check = verify(base, result, m)
        self.assertTrue(check.ok)
        self.assertEqual(check.changed_outside, 0)
        self.assertTrue(report.ok)

    def test_empty_mask_rejected(self):
        base = art((16, 16))
        empty = from_rectangle((16, 16), (0, 0, 0, 0))
        with self.assertRaises(ValueError):
            repair_image(base, empty, FakeEndpoint())

    def test_wrong_size_mask_rejected(self):
        with self.assertRaises(MaskError):
            repair_image(art((16, 16)), from_rectangle((15, 15), (0, 0, 3, 3)), FakeEndpoint())

    def test_wrong_size_endpoint_output_rejected(self):
        class Tiny:
            name = "tiny"

            def generate(self, image, mask):
                return Image.new("RGBA", (3, 3), (0, 0, 0, 255))

        base = art((32, 32))
        m = from_rectangle((32, 32), (4, 4, 12, 12))
        with self.assertRaises(PipelineError):
            repair_image(base, m, Tiny())

    def test_margin_widens_editable_region_explicitly(self):
        base = art()
        m = from_rectangle((64, 64), (20, 20, 40, 40))
        # With margin 0, pixel (18, 18) is 2px outside the mask: must not change.
        result0, _ = repair_image(base, m, FakeEndpoint(), margin_px=0)
        self.assertEqual(result0.getpixel((18, 18)), base.getpixel((18, 18)))
        # With margin 3 the same pixel is inside the approved region: may change.
        result3, report3 = repair_image(base, m, FakeEndpoint(), margin_px=3)
        self.assertNotEqual(result3.getpixel((18, 18)), base.getpixel((18, 18)))
        self.assertEqual(report3.margin_px, 3)
        approved = expand(m, 3)
        self.assertTrue(verify(base, result3, approved).ok)
        # ...and pixels beyond mask+margin still untouched.
        self.assertEqual(result3.getpixel((15, 15)), base.getpixel((15, 15)))

    def test_feather_stays_inside_approved(self):
        base = art()
        m = from_rectangle((64, 64), (20, 20, 40, 40))
        result, report = repair_image(base, m, FakeEndpoint(), feather_px=3.0)
        self.assertTrue(verify(base, result, m).ok)
        self.assertEqual(report.feather_px, 3.0)
        # A deep-inside pixel is fully painted; outside is untouched.
        self.assertNotEqual(result.getpixel((30, 30)), base.getpixel((30, 30)))
        self.assertEqual(result.getpixel((10, 10)), base.getpixel((10, 10)))

    def test_inputs_not_mutated(self):
        base = art()
        m = from_rectangle((64, 64), (5, 5, 25, 25))
        before_base, before_mask = base.tobytes(), m.tobytes()
        repair_image(base, m, FakeEndpoint())
        self.assertEqual(base.tobytes(), before_base)
        self.assertEqual(m.tobytes(), before_mask)


class RepairFileTests(unittest.TestCase):
    def test_end_to_end_png_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "page.png"
            dst = Path(tmp) / "out" / "page_redrawn.png"
            mpath = Path(tmp) / "page_mask.png"
            base = art()
            base.save(src)
            from_rectangle((64, 64), (16, 16, 48, 48)).save(mpath)

            src_bytes = src.read_bytes()
            report = repair_file(src, dst, mpath, FakeEndpoint(), context_px=8)

            self.assertTrue(dst.is_file())
            self.assertEqual(src.read_bytes(), src_bytes)  # source immutable
            self.assertTrue(report.ok)
            self.assertEqual(report.source, str(src))
            self.assertEqual(report.output, str(dst))

            # Output reloads as valid PNG and still satisfies the contract.
            with Image.open(dst) as out:
                out.load()
                self.assertEqual(out.format, "PNG")
                with Image.open(src) as orig:
                    check = verify(orig, out, from_rectangle((64, 64), (16, 16, 48, 48)))
            self.assertTrue(check.ok)
            self.assertGreater(check.changed_inside, 0)

    def test_same_path_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "page.png"
            art().save(p)
            with self.assertRaises(PipelineError):
                repair_file(p, p, from_rectangle((64, 64), (0, 0, 4, 4)), FakeEndpoint())

    def test_missing_source_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                repair_file(
                    Path(tmp) / "nope.png",
                    Path(tmp) / "out.png",
                    from_rectangle((8, 8), (0, 0, 2, 2)),
                    FakeEndpoint(),
                )

    def test_jpeg_input_verified_against_decoded_pixels(self):
        """JPEG source: preservation is about decoded pixels, not file bytes."""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "page.jpg"
            dst = Path(tmp) / "page_out.png"
            art().convert("RGB").save(src, "JPEG", quality=95)
            report = repair_file(
                src, dst, from_rectangle((64, 64), (8, 8, 24, 24)), FakeEndpoint()
            )
            self.assertTrue(report.ok)
            self.assertTrue(dst.is_file())


if __name__ == "__main__":
    unittest.main()
