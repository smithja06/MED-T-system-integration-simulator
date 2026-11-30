"""Processed-geometry validation (CV-02, simulator-specific).

OpenCV's DIS has no documented minimum size, and the supported region is not monotonic. Measured with
OpenCV 5.1.0, ULTRAFAST: 320x16 works, 320x20..24 fail, and 32x8 works. So the simulator does not guess a
rule. It enforces explicit floors, then runs a cached DIS probe on the exact derived size and preset.

Safety: at sub-floor sizes (e.g. 320x20) DIS triggered a Windows *access violation* (an out-of-bounds memory
access, reported by faulthandler) before raising cv2.error. Unsupported sizes must therefore never reach DIS,
and the probe only runs after the floors pass. A 2026-11-29 scan (16 widths x heights 32..129) found no DIS
failure above the floors.
"""
from __future__ import annotations

import functools

import cv2
import numpy as np

from ..contracts import GRID_SHAPES, PreprocessingConfig
from .optical_flow import DIS_PRESETS
from .preprocessing import processed_size

MIN_PROCESSED_DIM = 32  # px, either axis, after resize
MIN_PATCH_DIM = 8  # px, smallest patch edge on the selected grid
MAX_PROCESSED_DIM = 1920  # px, either axis


class GeometryError(ValueError):
    pass


@functools.lru_cache(maxsize=256)
def _dis_supports(w: int, h: int, preset: str) -> bool:
    rng = np.random.default_rng(0)
    a = cv2.GaussianBlur(rng.integers(0, 256, (h, w), dtype=np.uint8), (0, 0), 1.0)
    b = np.roll(a, 1, axis=1)
    dis = cv2.DISOpticalFlow_create(DIS_PRESETS[preset])
    try:
        dis.calc(a, b, None)
        dis.calc(b, a, None)
    except cv2.error:
        return False
    return True


def validate_processed(w: int, h: int, grid_mode: str, preset: str) -> None:
    rows, cols = GRID_SHAPES[grid_mode]
    if w < MIN_PROCESSED_DIM or h < MIN_PROCESSED_DIM:
        raise GeometryError(f"processed image {w}x{h} is below the minimum {MIN_PROCESSED_DIM}px per side")
    if w > MAX_PROCESSED_DIM or h > MAX_PROCESSED_DIM:
        raise GeometryError(f"processed image {w}x{h} exceeds the maximum {MAX_PROCESSED_DIM}px per side")
    if w // cols < MIN_PATCH_DIM or h // rows < MIN_PATCH_DIM:
        raise GeometryError(f"processed image {w}x{h} gives patches smaller than {MIN_PATCH_DIM}px on the "
                            f"{grid_mode} grid")
    if not _dis_supports(w, h, preset):
        raise GeometryError(f"OpenCV DIS ({preset}) cannot process a {w}x{h} image; choose another processing "
                            "width or resize mode")


def validate_for_source(src_w: int, src_h: int, pre: PreprocessingConfig, grid_mode: str, preset: str) -> tuple[int, int]:
    """Validate the processed size that ``pre`` derives from a source of src_w x src_h. Returns (w, h)."""
    w, h = processed_size(pre, src_w, src_h)
    validate_processed(w, h, grid_mode, preset)
    return w, h
