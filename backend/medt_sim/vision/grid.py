"""Processing grid geometry (simulator-specific).

Bounds follow the reference ``patch_means`` (main edge pipeline):
``np.linspace(0, dim, n + 1, dtype=int)``, which covers every pixel of the
valid region even when the dimensions are not divisible by the grid. DIS.py
instead floor-divides and drops remainder pixels; that behaviour is available
only through ``vision.reference.dis_ref`` for compatibility tests.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..contracts import GRID_SHAPES, Bounds


@dataclass(frozen=True)
class Grid:
    rows: int
    cols: int
    ys: tuple[int, ...]  # rows + 1 boundaries
    xs: tuple[int, ...]  # cols + 1 boundaries
    x_offset: int = 0
    y_offset: int = 0

    @property
    def count(self) -> int:
        return self.rows * self.cols

    def patch_id(self, row: int, col: int) -> int:
        return row * self.cols + col

    def bounds(self, row: int, col: int) -> Bounds:
        return Bounds(
            x0=self.x_offset + self.xs[col],
            y0=self.y_offset + self.ys[row],
            x1=self.x_offset + self.xs[col + 1],
            y1=self.y_offset + self.ys[row + 1],
        )

    def slices(self, row: int, col: int) -> tuple[slice, slice]:
        y0, y1 = self.y_offset + self.ys[row], self.y_offset + self.ys[row + 1]
        x0, x1 = self.x_offset + self.xs[col], self.x_offset + self.xs[col + 1]
        return slice(y0, y1), slice(x0, x1)


def make_grid(mode: str, width: int, height: int, x_offset: int = 0, y_offset: int = 0) -> Grid:
    """Build the grid for a valid region of ``width`` x ``height`` pixels."""
    if mode not in GRID_SHAPES:
        raise ValueError(f"unknown grid mode {mode!r}")
    rows, cols = GRID_SHAPES[mode]
    if width < cols or height < rows:
        raise ValueError(f"valid region {width}x{height} is too small for a {rows}x{cols} grid")
    ys = tuple(int(v) for v in np.linspace(0, height, rows + 1, dtype=int))
    xs = tuple(int(v) for v in np.linspace(0, width, cols + 1, dtype=int))
    return Grid(rows, cols, ys, xs, x_offset, y_offset)


def patch_reduce(grid: Grid, values: np.ndarray, reducer=np.mean) -> np.ndarray:
    """Apply ``reducer`` to every patch of a 2-D map; returns (rows, cols) float64."""
    out = np.empty((grid.rows, grid.cols), dtype=np.float64)
    for r in range(grid.rows):
        for c in range(grid.cols):
            ys, xs = grid.slices(r, c)
            out[r, c] = float(reducer(values[ys, xs]))
    return out
