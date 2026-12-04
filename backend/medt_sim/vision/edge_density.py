"""Edge-density feature extractor.

Algorithm: production-derived from MED-T ``main:EdgeDensity/all_in_one_depth_edge_pipeline.py``
(``edge_density_patch_values``: Canny -> binary edge map -> per-patch mean).
See ``reference/edge_density_ref.py`` for the reproduced original.

Simulator differences: takes the shared grayscale frame instead of BGR,
supports any grid, and divides by the number of *valid* pixels per patch
(identical to ``np.mean`` because the simulator never pads).
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Optional

import cv2
import numpy as np

from .grid import Grid


@dataclass
class EdgeResult:
    edge_map: np.ndarray  # uint8 0/255 Canny output (visualisation)
    density: np.ndarray  # (rows, cols) float64, 0..1
    valid_pixels: np.ndarray  # (rows, cols) int


class EdgeDensityExtractor:
    def __init__(self, canny_low: int = 60, canny_high: int = 150):
        if not 0 <= canny_low < canny_high:
            raise ValueError("require 0 <= canny_low < canny_high")
        self.canny_low = canny_low
        self.canny_high = canny_high

    def extract(self, gray: np.ndarray, grid: Grid, timings: Optional[dict] = None) -> EdgeResult:
        """``timings`` (Phase 5A, optional): receives ``canny`` and ``edge_aggregation`` durations in ms."""
        t0 = time.perf_counter_ns() if timings is not None else 0
        edges = cv2.Canny(gray, self.canny_low, self.canny_high)
        t1 = time.perf_counter_ns() if timings is not None else 0
        edge_bin = edges > 0
        density = np.empty((grid.rows, grid.cols), dtype=np.float64)
        valid = np.empty((grid.rows, grid.cols), dtype=np.int64)
        for r in range(grid.rows):
            for c in range(grid.cols):
                ys, xs = grid.slices(r, c)
                patch = edge_bin[ys, xs]
                n = patch.size
                if n == 0:
                    raise ValueError(f"empty patch ({r},{c})")
                valid[r, c] = n
                density[r, c] = float(np.count_nonzero(patch)) / n
        if timings is not None:
            timings["canny"] = (t1 - t0) / 1e6
            timings["edge_aggregation"] = (time.perf_counter_ns() - t1) / 1e6
        return EdgeResult(edge_map=edges, density=density, valid_pixels=valid)
