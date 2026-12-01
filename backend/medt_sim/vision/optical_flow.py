"""DIS dense optical-flow feature extractor.

Algorithm: production-derived from MED-T ``Full-Pipeline-LED-Array:
MedT-ESP32 test/scripts/DepthMetricTesting/DIS.py`` (DIS ULTRAFAST on
consecutive grayscale frames; per-patch mean of ``cv2.magnitude``). See
``reference/dis_ref.py`` for the reproduced original.

Simulator differences:
* Patch bounds use the linspace grid (full coverage) instead of floor division.
* The previous frame is owned by this extractor and is reset on
  discontinuities (new source, restart, loop wrap, size change, large gap).
* Non-finite flow pixels are excluded; a patch with < 50 % finite pixels is
  marked invalid.
* Also reports signed mean dx/dy and a time-normalised magnitude (px/s)
  using the *source-time* interval between the two frames.

Units: flow is displacement in processed-image pixels between the two frames
that were actually processed (which may be more than one source frame apart
when frames are dropped). It is not depth or distance.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from .grid import Grid

DIS_PRESETS = {
    "ultrafast": cv2.DISOPTICAL_FLOW_PRESET_ULTRAFAST,
    "fast": cv2.DISOPTICAL_FLOW_PRESET_FAST,
    "medium": cv2.DISOPTICAL_FLOW_PRESET_MEDIUM,
}


@dataclass
class FlowHistory:
    gray: np.ndarray
    frame_id: int
    source_index: Optional[int]
    source_time_s: float
    generation: int = 0
    capture_ns: int = 0
    time_basis: Optional[str] = None


@dataclass
class FlowResult:
    flow: np.ndarray  # HxWx2 float32
    magnitude: np.ndarray  # HxW float32
    mean_mag: np.ndarray  # (rows, cols), NaN where invalid
    mean_dx: np.ndarray
    mean_dy: np.ndarray
    valid: np.ndarray  # (rows, cols) bool
    prev: FlowHistory
    calc_ms: float = 0.0
    aggregate_ms: float = 0.0


def aggregate_flow(flow: np.ndarray, grid: Grid, min_finite_fraction: float = 0.5):
    """Per-patch mean |flow|, mean dx, mean dy over finite pixels."""
    dx = flow[:, :, 0]
    dy = flow[:, :, 1]
    mag = cv2.magnitude(dx, dy)
    finite = np.isfinite(mag)
    shape = (grid.rows, grid.cols)
    mean_mag = np.full(shape, np.nan)
    mean_dx = np.full(shape, np.nan)
    mean_dy = np.full(shape, np.nan)
    valid = np.zeros(shape, dtype=bool)
    for r in range(grid.rows):
        for c in range(grid.cols):
            ys, xs = grid.slices(r, c)
            f = finite[ys, xs]
            n = f.size
            k = int(np.count_nonzero(f))
            if n == 0 or k < min_finite_fraction * n:
                continue
            valid[r, c] = True
            mean_mag[r, c] = float(mag[ys, xs][f].mean())
            mean_dx[r, c] = float(dx[ys, xs][f].mean())
            mean_dy[r, c] = float(dy[ys, xs][f].mean())
    return mag, mean_mag, mean_dx, mean_dy, valid


class DisFlowExtractor:
    def __init__(self, preset: str = "ultrafast", max_frame_gap_s: float = 0.5):
        if preset not in DIS_PRESETS:
            raise ValueError(f"unknown DIS preset {preset!r}")
        self.preset = preset
        self.max_frame_gap_s = max_frame_gap_s
        self._dis = cv2.DISOpticalFlow_create(DIS_PRESETS[preset])  # created once, reused
        self._history: Optional[FlowHistory] = None

    @property
    def has_history(self) -> bool:
        return self._history is not None

    @property
    def history(self) -> Optional[FlowHistory]:
        return self._history

    def reset(self) -> None:
        self._history = None

    def check_continuity(self, gray: np.ndarray, source_index: Optional[int], source_time_s: float,
                         generation: int = 0, time_basis: Optional[str] = None) -> Optional[str]:
        """Return a reset reason if the stored previous frame cannot be paired with this one."""
        h = self._history
        if h is None:
            return "no_previous_frame"
        if h.generation != generation:
            return "continuity_generation_changed"
        if h.time_basis != time_basis:  # CV-03: never subtract timestamps on different bases
            return "time_basis_changed"
        if h.gray.shape != gray.shape:
            return "resolution_changed"
        if source_index is not None and h.source_index is not None and source_index <= h.source_index:
            return "non_monotonic_source_index"
        dt = source_time_s - h.source_time_s
        if dt <= 0:
            return "non_positive_interval"
        if dt > self.max_frame_gap_s:
            return "frame_gap_exceeded"
        return None

    def push(self, gray: np.ndarray, frame_id: int, source_index: Optional[int], source_time_s: float,
             grid: Grid, generation: int = 0, capture_ns: int = 0,
             time_basis: Optional[str] = None) -> tuple[Optional[FlowResult], Optional[str]]:
        """Compute flow against the previous frame (if continuous), then store this frame.

        Frames of different continuity generations are never paired (RT-02).
        """
        reason = self.check_continuity(gray, source_index, source_time_s, generation, time_basis)
        result = None
        if reason is None:
            prev = self._history
            t0 = time.perf_counter_ns()
            flow = self._dis.calc(prev.gray, gray, None)
            t1 = time.perf_counter_ns()
            mag, mean_mag, mean_dx, mean_dy, valid = aggregate_flow(flow, grid)
            t2 = time.perf_counter_ns()
            result = FlowResult(flow, mag, mean_mag, mean_dx, mean_dy, valid, prev,
                                calc_ms=(t1 - t0) / 1e6, aggregate_ms=(t2 - t1) / 1e6)
        self._history = FlowHistory(gray, frame_id, source_index, source_time_s, generation, capture_ns, time_basis)
        return result, reason


def subsample_vectors(flow: np.ndarray, spacing: int, x_offset: int = 0, y_offset: int = 0) -> list[float]:
    """Flat [x, y, dx, dy, ...] at grid points (like DIS.py draw_dense_flow_vectors sampling)."""
    h, w = flow.shape[:2]
    ys = np.arange(spacing // 2, h, spacing)
    xs = np.arange(spacing // 2, w, spacing)
    sub = flow[np.ix_(ys, xs)]  # (ny, nx, 2)
    gx, gy = np.meshgrid(xs + x_offset, ys + y_offset)
    arr = np.stack([gx, gy, sub[:, :, 0], sub[:, :, 1]], axis=-1).reshape(-1, 4)
    arr = arr[np.isfinite(arr).all(axis=1)]
    return np.round(arr, 2).ravel().tolist()
