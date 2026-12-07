"""Unit tests for the pure geometry registry."""

import unittest

from pointwise.geometry import (
    build_turn_phases,
    rasterize_phase,
    validate_grid_size,
    GeometryError,
)


class GeometryTests(unittest.TestCase):
    BAR = [(0, 0), (0, 1), (0, 2)]

    def test_grid_limits(self):
        self.assertEqual((8, 8), validate_grid_size(8, 8))
        self.assertEqual((1, 1), validate_grid_size(1, 1))
        for bad in [(0, 8), (9, 8), (8, 0), (8, 9), ("8", 8)]:
            with self.assertRaises(GeometryError):
                validate_grid_size(*bad)

    def test_turn_endpoints_are_grid_aligned(self):
        phases = build_turn_phases(self.BAR, (4, 1), 0, +1, 4, 8, 8)
        self.assertEqual(5, len(phases))
        self.assertEqual(
            ((4, 1), (4, 2), (4, 3)), phases[0].covered
        )
        # CW 90 maps the eastward bar to a southward bar on column 1.
        self.assertEqual(
            ((4, 1), (5, 1), (6, 1)), phases[-1].covered
        )

    def test_intermediate_phase_reaches_visible_block(self):
        phases = build_turn_phases(self.BAR, (4, 1), 0, +1, 4, 8, 8)
        at45 = phases[2]
        self.assertAlmostEqual(45.0, at45.angle_deg)
        for cell in [(5, 2), (5, 3), (6, 2), (6, 3)]:
            self.assertIn(cell, at45.covered)

    def test_ccw_endpoint(self):
        phases = build_turn_phases(self.BAR, (4, 3), 0, -1, 1, 8, 8)
        # CCW 90 maps east bar to northward bar.
        self.assertEqual(((2, 3), (3, 3), (4, 3)), phases[-1].covered)

    def test_rasterize_detects_outside_map(self):
        covered, _, outside = rasterize_phase(self.BAR, (0, 0), 0.0, 8, 8)
        self.assertIn((0, 0), covered)
        self.assertEqual((), outside)
        covered, _, outside = rasterize_phase(self.BAR, (0, 0), 90.0, 8, 8)
        # The bar swings to rows 0..2 on column 0; still inside.
        self.assertEqual((), outside)


if __name__ == "__main__":
    unittest.main()
