"""Shared preprocessing (simulator-specific).

Differences from the reference scripts (see docs/provenance.md):
* DIS.py stretches every frame to 720x960 regardless of aspect ratio. The
  simulator default (``preserve_aspect``) scales to ``process_width`` and
  derives the height from the source aspect ratio, so there is no padding
  and no cropping: the valid region is the whole processed image.
  ``reference_stretch`` reproduces the DIS.py behaviour.
* The main edge pipeline mirrors frames (cv2.flip(frame, 1)). The simulator
  never mirrors: features are always computed on the canonical unmirrored
  image (CV-01). Mirroring is a presentation option in the UI only.
* The reference scripts convert to grayscale at different points (edge
  pipeline: full resolution; DIS.py: after resizing). The simulator resizes
  first, then converts once, and shares the grayscale frame between the
  edge-density and DIS extractors.
"""
from __future__ import annotations

from dataclasses import dataclass

import time
from typing import Optional

import cv2
import numpy as np

from ..contracts import Bounds, PreprocessingConfig

_ROTATIONS = {
    90: cv2.ROTATE_90_CLOCKWISE,
    180: cv2.ROTATE_180,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}


@dataclass
class Preprocessed:
    bgr: np.ndarray  # processed-resolution colour image (for previews)
    gray: np.ndarray  # processed-resolution uint8 grayscale, shared by extractors
    source_width: int
    source_height: int
    valid_region: Bounds


def processed_size(cfg: PreprocessingConfig, src_w: int, src_h: int) -> tuple[int, int]:
    """Processed (width, height) for a source of src_w x src_h after rotation."""
    if cfg.rotation_deg in (90, 270):
        src_w, src_h = src_h, src_w
    if cfg.resize_mode == "reference_stretch":
        return cfg.process_width, cfg.process_height
    w = cfg.process_width
    h = max(1, int(round(w * src_h / src_w)))
    return w, h


def preprocess(image_bgr: np.ndarray, cfg: PreprocessingConfig, timings: Optional[dict] = None) -> Preprocessed:
    """``timings`` (Phase 5A, optional): receives ``resize`` (rotation + resize) and ``grayscale`` durations in ms
    (time.perf_counter_ns). Instrumentation only; the processing is unchanged."""
    if image_bgr is None or image_bgr.ndim != 3 or image_bgr.shape[2] != 3:
        raise ValueError("expected an HxWx3 BGR image")
    src_h, src_w = image_bgr.shape[:2]
    img = image_bgr
    t0 = time.perf_counter_ns() if timings is not None else 0
    if cfg.rotation_deg:
        img = cv2.rotate(img, _ROTATIONS[cfg.rotation_deg])
    w, h = processed_size(cfg, src_w, src_h)
    if (img.shape[1], img.shape[0]) != (w, h):
        if cfg.resize_mode == "reference_stretch":
            img = cv2.resize(img, (w, h))  # cv2 default INTER_LINEAR, exactly as DIS.py line 390
        else:
            # simulator choice: area averaging when downscaling (less aliasing for Canny/DIS)
            interp = cv2.INTER_AREA if w < img.shape[1] else cv2.INTER_LINEAR
            img = cv2.resize(img, (w, h), interpolation=interp)
    t1 = time.perf_counter_ns() if timings is not None else 0
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if timings is not None:
        timings["resize"] = (t1 - t0) / 1e6
        timings["grayscale"] = (time.perf_counter_ns() - t1) / 1e6
    return Preprocessed(
        bgr=img,
        gray=gray,
        source_width=src_w,
        source_height=src_h,
        valid_region=Bounds(x0=0, y0=0, x1=w, y1=h),
    )
