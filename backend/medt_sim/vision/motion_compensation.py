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

Verified limitation (Codex COMP-01): with a stationary untextured background and a textured foreground moving
6 px right, the estimator accepted 593/601 matches and *followed the foreground*: foreground residual ~0,
background residual ~-5.9 px. A high inlier count does not mean the camera motion was estimated.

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
        finite = np.isfinite(global_flow).all(axis=2)
        valid_fraction = float(finite.mean())
        base.update(inlier_ratio=round(ratio, 4), valid_fraction=round(valid_fraction, 6))
        if valid_fraction < 1.0:
            # COMP-01: a transform that predicts non-finite displacement anywhere is rejected outright
            # (previously np.nanmax ignored NaNs and the frame was reported "ok").
            return CompensationResult(CompensationInfo(status="invalid_transform", **base), None)
        max_shift = float(np.hypot(global_flow[:, :, 0], global_flow[:, :, 1]).max())
        base.update(max_global_shift_px=round(max_shift, 3))
        if ratio < cfg.min_inlier_ratio or max_shift > cfg.max_global_shift_px:
            return CompensationResult(CompensationInfo(status="implausible", **base), None)
        residual = flow - global_flow
        return CompensationResult(CompensationInfo(status="ok", **base), residual)
