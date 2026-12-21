"""Mask drawing tools (CP-7 / D-11): brush, eraser, lasso, undo.

Pure geometry on ``L`` masks — the exact operations the review app's
HTTP layer forwards, asserted pixel-by-pixel here. No network, no GUI.
"""

from __future__ import annotations

import unittest

from PIL import Image

from redraw_harness.masktools import (
    MaskHistory,
    blank,
    mask_bbox,
    polygon,
    stroke,
)


class TestStroke(unittest.TestCase):
    def test_single_click_stamps_a_dot(self):
        m = blank((64, 64))
        stroke(m, [(32, 32)], radius=6)
        self.assertEqual(m.getpixel((32, 32)), 255)      # center
        self.assertEqual(m.getpixel((35, 32)), 255)      # inside radius
        self.assertEqual(m.getpixel((50, 50)), 0)        # far away
        self.assertEqual(m.getpixel((32, 20)), 0)        # outside radius

    def test_drag_interpolates_between_points(self):
        m = blank((64, 64))
        # far-apart endpoints with a sparse capture — midpoint must be filled
        stroke(m, [(5, 32), (59, 32)], radius=4)
        self.assertEqual(m.getpixel((32, 32)), 255)      # midpoint
        self.assertEqual(m.getpixel((5, 32)), 255)
        self.assertEqual(m.getpixel((59, 32)), 255)
        self.assertEqual(m.getpixel((32, 8)), 0)

    def test_eraser_removes_approved_pixels(self):
        m = blank((64, 64))
        stroke(m, [(32, 32)], radius=12)
        self.assertEqual(mask_bbox(m), (20, 20, 45, 45))
        stroke(m, [(32, 32)], radius=16, value=0)
        self.assertIsNone(mask_bbox(m))

    def test_empty_points_is_a_noop(self):
        m = blank((8, 8))
        stroke(m, [], radius=5)
        self.assertIsNone(mask_bbox(m))

    def test_radius_is_clamped_positive(self):
        m = blank((16, 16))
        stroke(m, [(8, 8)], radius=0)   # clamped to 1, still stamps
        self.assertEqual(m.getpixel((8, 8)), 255)


class TestPolygon(unittest.TestCase):
    def test_lasso_fills_enclosed_area(self):
        m = blank((64, 64))
        polygon(m, [(10, 10), (50, 10), (50, 50), (10, 50)])
        self.assertEqual(m.getpixel((30, 30)), 255)
        self.assertEqual(m.getpixel((5, 5)), 0)
        self.assertEqual(m.getpixel((60, 60)), 0)

    def test_lasso_eraser_clears_area(self):
        m = blank((64, 64))
        stroke(m, [(32, 32)], radius=30)
        polygon(m, [(0, 0), (64, 0), (64, 64), (0, 64)], value=0)
        self.assertIsNone(mask_bbox(m))

    def test_fewer_than_three_points_rejected(self):
        m = blank((16, 16))
        with self.assertRaises(ValueError):
            polygon(m, [(1, 1), (5, 5)])


class TestHistory(unittest.TestCase):
    def test_undo_returns_previous_snapshot(self):
        m = blank((16, 16))
        h = MaskHistory()
        h.remember(m)
        stroke(m, [(8, 8)], radius=3)
        restored = h.undo()
        self.assertIsNotNone(restored)
        self.assertEqual(restored.getpixel((8, 8)), 0)
        # undo restores a copy — further edits don't leak into it
        stroke(m, [(8, 8)], radius=3)
        self.assertEqual(restored.getpixel((8, 8)), 0)

    def test_undo_without_history_returns_none(self):
        self.assertIsNone(MaskHistory().undo())

    def test_depth_is_bounded(self):
        m = blank((4, 4))
        h = MaskHistory(depth=3)
        for _ in range(6):
            h.remember(m)
        self.assertEqual(len(h), 3)

    def test_clear(self):
        h = MaskHistory()
        h.remember(blank((4, 4)))
        h.clear()
        self.assertEqual(len(h), 0)


class TestBbox(unittest.TestCase):
    def test_bbox_tracks_approved_pixels(self):
        m = blank((64, 64))
        self.assertIsNone(mask_bbox(m))
        m.putpixel((10, 20), 255)
        m.putpixel((30, 40), 128)
        self.assertEqual(mask_bbox(m), (10, 20, 31, 41))


if __name__ == "__main__":
    unittest.main()
