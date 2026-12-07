"""Pointwise community projection-rehearsal service — geometry core.

All coordinates are integer stage-grid cells ``(row, col)`` with ``row``
growing downward and ``col`` growing to the right.  A board is described by
its multi-cell shape as integer offsets ``(dr, dc)`` relative to its pivot
(the pivot sits at the centre of relative cell ``(0, 0)``).

A quarter turn is sampled into ``steps`` sub-stages; at every stage the
rotated unit squares of the cardboard are rasterised against the stage grid
with exact polygon/rectangle clipping, so the registered coverage includes
every grid cell that has positive-area overlap with the cardboard at that
stage (including the diagonal intermediate stages that endpoint-only checks
would miss).

The module is pure standard library and has no I/O.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

MAX_GRID = 8
MIN_GRID = 1
DEFAULT_ROTATION_STEPS = 4
MAX_ROTATION_STEPS = 12
CLIP_AREA_EPS = 1e-9

# Cardinal action deltas in (dr, dc) screen coordinates (row down).
MOVE_DELTAS = {
    "up": (-1, 0),
    "down": (1, 0),
    "left": (0, -1),
    "right": (0, 1),
}
TURN_ACTIONS = {"turn_cw": +1, "turn_ccw": -1}
ACTION_TYPES = tuple(MOVE_DELTAS.keys()) + tuple(TURN_ACTIONS.keys())


class GeometryError(ValueError):
    """Raised when geometry input cannot be registered."""


def is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_grid_size(rows: object, cols: object) -> tuple[int, int]:
    if not is_int(rows) or not is_int(cols):
        raise GeometryError("rows and cols must be integers")
    if not (MIN_GRID <= rows <= MAX_GRID and MIN_GRID <= cols <= MAX_GRID):
        raise GeometryError(
            f"stage map must be within {MAX_GRID}x{MAX_GRID} cells, "
            f"got rows={rows!r}, cols={cols!r}"
        )
    return rows, cols


def validate_cell(cell: object, *, name: str = "cell") -> tuple[int, int]:
    if not isinstance(cell, (list, tuple)) or len(cell) != 2:
        raise GeometryError(f"{name} must be a [row, col] pair, got {cell!r}")
    r, c = cell
    if not is_int(r) or not is_int(c):
        raise GeometryError(f"{name} coordinates must be integers, got {cell!r}")
    return r, c


def validate_cell_set(cells: object, *, name: str = "cells") -> list[tuple[int, int]]:
    if not isinstance(cells, (list, tuple)):
        raise GeometryError(f"{name} must be an array of [row, col] pairs")
    result: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for raw in cells:
        rc = validate_cell(raw, name=name)
        if rc in seen:
            continue
        seen.add(rc)
        result.append(rc)
    return result


def assert_in_stage(cell: tuple[int, int], rows: int, cols: int, *, name: str = "cell") -> None:
    r, c = cell
    if not (0 <= r < rows and 0 <= c < cols):
        raise GeometryError(
            f"{name} {[r, c]} is outside the {rows}x{cols} stage map"
        )


def validate_board_cells(cells: object) -> list[tuple[int, int]]:
    board = validate_cell_set(cells, name="board.cells")
    if not board:
        raise GeometryError("board must contain at least one cell")
    if len(board) > MAX_GRID * MAX_GRID:
        raise GeometryError("board cannot contain more than 64 cells")
    return board


def validate_steps(steps: object) -> int:
    if steps is None:
        return DEFAULT_ROTATION_STEPS
    if not is_int(steps) or not (1 <= steps <= MAX_ROTATION_STEPS):
        raise GeometryError(
            f"rotation_steps must be an integer in 1..{MAX_ROTATION_STEPS}, got {steps!r}"
        )
    return steps


def rotate_offset(dr: float, dc: float, angle_deg: float) -> tuple[float, float]:
    """Rotate a board-local offset by a clockwise-visual angle.

    Coordinate frame: ``dr`` is the row axis pointing down, ``dc`` the column
    axis pointing right.  At +90 degrees clockwise visual rotation the east
    vector ``(dr=0, dc=1)`` maps to south ``(dr=+1, dc=0)``.
    """
    theta = math.radians(angle_deg)
    cos_a = math.cos(theta)
    sin_a = math.sin(theta)
    new_dr = dr * cos_a + dc * sin_a
    new_dc = -dr * sin_a + dc * cos_a
    return new_dr, new_dc


def _square_corners(dr: float, dc: float) -> list[tuple[float, float]]:
    """Four corners of the unit square centred at (dr, dc), in (row, col)."""
    return [
        (dr - 0.5, dc - 0.5),
        (dr - 0.5, dc + 0.5),
        (dr + 0.5, dc + 0.5),
        (dr + 0.5, dc - 0.5),
    ]


def _rotate_polygon(
    corners: Sequence[tuple[float, float]], angle_deg: float
) -> list[tuple[float, float]]:
    return [rotate_offset(r, c, angle_deg) for r, c in corners]


def _clip_polygon_rect(
    polygon: Sequence[tuple[float, float]],
    r_min: float,
    r_max: float,
    c_min: float,
    c_max: float,
) -> list[tuple[float, float]]:
    """Sutherland-Hodgman clip of a convex polygon against an axis rect."""

    def clip_edge(
        poly: Sequence[tuple[float, float]],
        inside: callable,
        intersect: callable,
    ) -> list[tuple[float, float]]:
        if not poly:
            return []
        out: list[tuple[float, float]] = []
        prev = poly[-1]
        prev_in = inside(prev)
        for cur in poly:
            cur_in = inside(cur)
            if cur_in:
                if not prev_in:
                    out.append(intersect(prev, cur))
                out.append(cur)
            elif prev_in:
                out.append(intersect(prev, cur))
            prev = cur
            prev_in = cur_in
        return out

    def intersect_vertical(
        a: tuple[float, float], b: tuple[float, float], boundary: float, axis: int
    ) -> tuple[float, float]:
        # axis 0 -> row coordinate fixed; axis 1 -> col coordinate fixed.
        ar, ac = a
        br, bc = b
        if axis == 0:
            t = (boundary - ar) / (br - ar) if br != ar else 0.0
            return (boundary, ac + t * (bc - ac))
        t = (boundary - ac) / (bc - ac) if bc != ac else 0.0
        return (ar + t * (br - ar), boundary)

    poly = list(polygon)
    # row >= r_min
    poly = clip_edge(
        poly,
        lambda p: p[0] >= r_min - 1e-12,
        lambda a, b: intersect_vertical(a, b, r_min, 0),
    )
    # row <= r_max
    poly = clip_edge(
        poly,
        lambda p: p[0] <= r_max + 1e-12,
        lambda a, b: intersect_vertical(a, b, r_max, 0),
    )
    # col >= c_min
    poly = clip_edge(
        poly,
        lambda p: p[1] >= c_min - 1e-12,
        lambda a, b: intersect_vertical(a, b, c_min, 1),
    )
    # col <= c_max
    poly = clip_edge(
        poly,
        lambda p: p[1] <= c_max + 1e-12,
        lambda a, b: intersect_vertical(a, b, c_max, 1),
    )
    return poly


def _polygon_area(poly: Sequence[tuple[float, float]]) -> float:
    if len(poly) < 3:
        return 0.0
    total = 0.0
    for i, (r1, c1) in enumerate(poly):
        r2, c2 = poly[(i + 1) % len(poly)]
        total += r1 * c2 - r2 * c1
    return abs(total) / 2.0


@dataclass(frozen=True)
class PhaseCoverage:
    index: int
    t: float
    angle_deg: float
    pivot: tuple[int, int]
    covered: tuple[tuple[int, int], ...]
    relative: tuple[tuple[int, int], ...]
    outside: tuple[tuple[int, int], ...]

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "t": round(self.t, 4),
            "angle_deg": round(self.angle_deg, 6),
            "pivot": list(self.pivot),
            "covered_cells": [list(c) for c in self.covered],
            "relative_cells": [list(c) for c in self.relative],
            "outside_stage_cells": [list(c) for c in self.outside],
        }


def rasterize_phase(
    board_cells: Sequence[tuple[int, int]],
    pivot: tuple[int, int],
    angle_deg: float,
    rows: int | None = None,
    cols: int | None = None,
) -> tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]]:
    """Return ``(absolute covered cells, relative cells, outside-map cells)``.

    Coverage is the set of grid cells with positive-area intersection with
    any rotated board cell square after placing the pivot at ``pivot``.
    """
    pr, pc = pivot
    covered_set: set[tuple[int, int]] = set()
    for dr, dc in board_cells:
        rotated = _rotate_polygon(_square_corners(float(dr), float(dc)), angle_deg)
        placed = [(pr + r, pc + c) for r, c in rotated]
        row_vals = [p[0] for p in placed]
        col_vals = [p[1] for p in placed]
        r_lo = math.floor(min(row_vals)) - 1
        r_hi = math.ceil(max(row_vals)) + 1
        c_lo = math.floor(min(col_vals)) - 1
        c_hi = math.ceil(max(col_vals)) + 1
        for r in range(r_lo, r_hi + 1):
            for c in range(c_lo, c_hi + 1):
                clipped = _clip_polygon_rect(
                    placed, r - 0.5, r + 0.5, c - 0.5, c + 0.5
                )
                if _polygon_area(clipped) > CLIP_AREA_EPS:
                    covered_set.add((r, c))

    covered = tuple(sorted(covered_set))
    relative = tuple(sorted((r - pr, c - pc) for r, c in covered))
    if rows is not None and cols is not None:
        outside = tuple(sorted(c for c in covered if not (0 <= c[0] < rows and 0 <= c[1] < cols)))
    else:
        outside = ()
    return covered, relative, outside


def build_turn_phases(
    board_cells: Sequence[tuple[int, int]],
    pivot: tuple[int, int],
    from_orientation: int,
    direction: int,
    steps: int,
    rows: int,
    cols: int,
) -> list[PhaseCoverage]:
    """Sample a quarter-turn action into ``steps + 1`` registered stages."""
    steps = validate_steps(steps)
    if direction not in (1, -1):
        raise GeometryError("turn direction must be +1 (cw) or -1 (ccw)")
    phases: list[PhaseCoverage] = []
    for i in range(steps + 1):
        t = i / steps
        angle = (from_orientation + direction * t) * 90.0
        covered, relative, outside = rasterize_phase(
            board_cells, pivot, angle, rows, cols
        )
        phases.append(
            PhaseCoverage(
                index=i,
                t=t,
                angle_deg=angle,
                pivot=pivot,
                covered=covered,
                relative=relative,
                outside=outside,
            )
        )
    return phases


def build_move_phases(
    board_cells: Sequence[tuple[int, int]],
    pivot_start: tuple[int, int],
    orientation: int,
    delta: tuple[int, int],
    rows: int,
    cols: int,
    samples: int = 2,
) -> list[PhaseCoverage]:
    """Sample a cardinal translation.

    Endpoints are always registered; with ``samples=2`` the mid-shift stage
    is registered as well so a translating board's partial overlaps are
    visible to the protection check.
    """
    dr_delta, dc_delta = delta
    phase_ts = [0.0, 0.5, 1.0] if samples >= 2 else [0.0, 1.0]
    angle = orientation * 90.0
    phases: list[PhaseCoverage] = []
    for i, t in enumerate(phase_ts):
        cont_pivot = (
            pivot_start[0] + dr_delta * t,
            pivot_start[1] + dc_delta * t,
        )
        if t == 0.5:
            # Half-shift stage: the pivot is between grid anchors; rasterise
            # the translated polygons at the continuous position.
            covered, relative, outside = _rasterize_at_continuous_pivot(
                board_cells, cont_pivot, angle, rows, cols
            )
            display_pivot = (
                int(math.floor(cont_pivot[0] + 0.5)),
                int(math.floor(cont_pivot[1] + 0.5)),
            )
        else:
            pivot = (int(round(cont_pivot[0])), int(round(cont_pivot[1])))
            covered, relative, outside = rasterize_phase(
                board_cells, pivot, angle, rows, cols
            )
            display_pivot = pivot
        phases.append(
            PhaseCoverage(
                index=i,
                t=t,
                angle_deg=angle,
                pivot=display_pivot,
                covered=covered,
                relative=relative,
                outside=outside,
            )
        )
    return phases


def _rasterize_at_continuous_pivot(
    board_cells: Sequence[tuple[int, int]],
    pivot: tuple[float, float],
    angle_deg: float,
    rows: int,
    cols: int,
) -> tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]]:
    """Rasterize with a non-integer pivot (half-shift translation stage)."""
    pr, pc = pivot
    covered_set: set[tuple[int, int]] = set()
    for dr, dc in board_cells:
        rotated = _rotate_polygon(_square_corners(float(dr), float(dc)), angle_deg)
        placed = [(pr + r, pc + c) for r, c in rotated]
        row_vals = [p[0] for p in placed]
        col_vals = [p[1] for p in placed]
        for r in range(math.floor(min(row_vals)) - 1, math.ceil(max(row_vals)) + 2):
            for c in range(math.floor(min(col_vals)) - 1, math.ceil(max(col_vals)) + 2):
                clipped = _clip_polygon_rect(placed, r - 0.5, r + 0.5, c - 0.5, c + 0.5)
                if _polygon_area(clipped) > CLIP_AREA_EPS:
                    covered_set.add((r, c))
    covered = tuple(sorted(covered_set))
    # Relative offsets for a half-stage are reported against the nearest grid
    # anchor (halves round up); absolute covered cells are the authoritative
    # geometry and are computed at the continuous pivot.
    rounded_pivot = (int(math.floor(pr + 0.5)), int(math.floor(pc + 0.5)))
    relative = tuple(sorted((r - rounded_pivot[0], c - rounded_pivot[1]) for r, c in covered))
    outside = tuple(sorted(c for c in covered if not (0 <= c[0] < rows and 0 <= c[1] < cols)))
    return covered, relative, outside


def apply_action_pose(
    pose: dict, action_type: str
) -> tuple[tuple[int, int], int, tuple[int, int]]:
    """Compute ``(to_pivot, to_orientation, delta)`` for an action."""
    pivot = validate_cell(pose.get("pivot"), name="pose.pivot")
    orientation = pose.get("orientation", 0)
    if not is_int(orientation) or not (0 <= orientation <= 3):
        raise GeometryError("pose.orientation must be an integer in 0..3")
    if action_type in MOVE_DELTAS:
        dr, dc = MOVE_DELTAS[action_type]
        return (pivot[0] + dr, pivot[1] + dc), orientation, (dr, dc)
    if action_type in TURN_ACTIONS:
        direction = TURN_ACTIONS[action_type]
        return pivot, (orientation + direction) % 4, (0, 0)
    raise GeometryError(f"unknown action type {action_type!r}")
