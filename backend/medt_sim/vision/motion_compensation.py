"""Optional, EXPERIMENTAL global-motion compensation.

Estimation: production-derived ``estimate_global_camera_flow`` from
DIS_SubtractRotation.py (ORB + ratio-test matching + RANSAC homography),
reproduced in ``reference/global_motion_ref.py``.

Simulator additions (not upstream behaviour):
* plausibility checks (inlier ratio, maximum predicted global shift);
* on any failure the compensated output is reported as UNAVAILABLE (None)
  with an explicit status. Upstream silently substitutes raw DIS flow
  (DIS_SubtractRotation.py lines 524-527); the simulator keeps raw flow
  separately, so downstream code can decide.

Limitations: a homography models pure camera rotation or a planar scene.
Translation with depth variation (parallax), a dominant foreground object,
low texture and wide-angle distortion all break the model; residual flow
is not a reliable "independently moving object" detector.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np

from ..contracts import CompensationConfig, CompensationInfo
from .reference import global_motion_ref as ref


@dataclass
class CompensationResult:
    info: CompensationInfo
    residual: Optional[np.ndarray]  # HxWx2 or None


class HomographyCompensator:
    def __init__(self, cfg: CompensationConfig):
        self.cfg = cfg
        self._orb = ref.make_orb(cfg.orb_features)
        self._matcher = ref.make_matcher()

    def compensate(self, prev_gray: np.ndarray, gray: np.ndarray, flow: np.ndarray) -> CompensationResult:
        cfg = self.cfg
        global_flow, good, inliers = ref.estimate_global_camera_flow(
            prev_gray, gray, orb=self._orb, matcher=self._matcher,
            minimum_good_matches=cfg.min_good_matches,
            ransac_reprojection_threshold=cfg.ransac_threshold_px,
        )
        base = dict(mode="homography_orb", good_matches=good, inliers=inliers)
        if global_flow is None:
            status = "insufficient_features" if good < cfg.min_good_matches else "estimation_failed"
            return CompensationResult(CompensationInfo(status=status, **base), None)
        ratio = inliers / good if good else 0.0
        mag = np.hypot(global_flow[:, :, 0], global_flow[:, :, 1])
        max_shift = float(np.nanmax(mag)) if np.isfinite(mag).any() else float("inf")
        base.update(inlier_ratio=round(ratio, 4), max_global_shift_px=round(max_shift, 3) if np.isfinite(max_shift) else None)
        if ratio < cfg.min_inlier_ratio or not np.isfinite(max_shift) or max_shift > cfg.max_global_shift_px:
            return CompensationResult(CompensationInfo(status="implausible", **base), None)
        residual = flow - global_flow
        return CompensationResult(CompensationInfo(status="ok", **base), residual)
