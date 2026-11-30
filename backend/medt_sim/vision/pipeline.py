"""Feature pipeline: shared preprocessing -> independent extractors -> FeatureFrame.

Simulator-specific orchestration. Edge density and DIS are independent
extractors fed from the *same* preprocessed grayscale frame; their outputs are
synchronised by construction (one FeatureFrame per frame id). No
classification happens here.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

import numpy as np

from .. import extensions
from ..contracts import (CompensationInfo, FeatureFrame, FlowInterval, PatchFeature, SimulatorConfig, Size)
from .edge_density import EdgeDensityExtractor, EdgeResult
from .grid import make_grid
from .motion_compensation import HomographyCompensator
from .optical_flow import DisFlowExtractor, FlowResult, aggregate_flow
from .preprocessing import Preprocessed, preprocess


def _opt(v) -> Optional[float]:
    if v is None:
        return None
    v = float(v)
    return v if np.isfinite(v) else None


@dataclass
class PipelineOutput:
    features: FeatureFrame
    pre: Preprocessed
    edge: EdgeResult
    flow: Optional[FlowResult]
    residual: Optional[np.ndarray]


class FeaturePipeline:
    def __init__(self, cfg: SimulatorConfig, session_id: str):
        self.session_id = session_id
        self._pending_reset: Optional[str] = None
        self._flow: Optional[DisFlowExtractor] = None
        self.cfg: Optional[SimulatorConfig] = None
        self.apply_config(cfg)

    # -- configuration -----------------------------------------------------
    def apply_config(self, cfg: SimulatorConfig) -> None:
        old = self.cfg
        self.edge = EdgeDensityExtractor(cfg.edge.canny_low, cfg.edge.canny_high)
        if old is None or old.flow != cfg.flow or self._flow is None:
            self._flow = DisFlowExtractor(cfg.flow.preset, cfg.flow.max_frame_gap_s)
            if old is not None:
                self.reset_flow("flow_config_changed")
        elif old.preprocessing != cfg.preprocessing:
            self.reset_flow("preprocessing_changed")
        self.compensator = HomographyCompensator(cfg.compensation) if cfg.compensation.mode == "homography_orb" else None
        self.strategy = extensions.create(cfg.combined_strategy)
        self.cfg = cfg

    def reset_flow(self, reason: str) -> None:
        if self._flow is not None:
            self._flow.reset()
        self._pending_reset = reason

    # -- processing --------------------------------------------------------
    def process(self, image_bgr: np.ndarray, *, frame_id: int, source_kind: str, source_index: Optional[int],
                source_time_s: float, capture_ns: int, discontinuity: bool,
                discontinuity_reason: Optional[str] = None, clock=time.perf_counter_ns,
                epoch_ns: int = 0) -> PipelineOutput:
        cfg = self.cfg
        t_start = clock()
        stage: dict[str, float] = {}

        t = clock()
        pre = preprocess(image_bgr, cfg.preprocessing)
        stage["preprocess"] = (clock() - t) / 1e6
        vr = pre.valid_region
        grid = make_grid(cfg.grid.mode, vr.x1 - vr.x0, vr.y1 - vr.y0, vr.x0, vr.y0)

        t = clock()
        edge = self.edge.extract(pre.gray, grid)
        stage["edge_density"] = (clock() - t) / 1e6

        if discontinuity:
            self.reset_flow(discontinuity_reason or "source_discontinuity")
        flow, reason = self._flow.push(pre.gray, frame_id, source_index, source_time_s, grid)
        if flow is not None:
            stage["dis_flow"] = flow.calc_ms
            stage["flow_aggregation"] = flow.aggregate_ms
            self._pending_reset = None
            reset_reason = None
        else:
            reset_reason = self._pending_reset or reason
            self._pending_reset = None

        residual = None
        comp_mean = None
        if self.compensator is None:
            comp_info = CompensationInfo(mode="none", status="disabled", label="Disabled")
        elif flow is None:
            comp_info = CompensationInfo(mode="homography_orb", status="no_history")
        else:
            t = clock()
            res = self.compensator.compensate(flow.prev.gray, pre.gray, flow.flow)
            comp_info, residual = res.info, res.residual
            if residual is not None:
                _, comp_mean, _, _, comp_valid = aggregate_flow(residual, grid)
                comp_mean = np.where(comp_valid, comp_mean, np.nan)
            stage["motion_compensation"] = (clock() - t) / 1e6

        interval = None
        if flow is not None:
            prev = flow.prev
            gap = (source_index - prev.source_index) if (source_index is not None and prev.source_index is not None) else 1
            interval = FlowInterval(prev_frame_id=prev.frame_id, frame_gap=int(gap),
                                    dt_s=round(source_time_s - prev.source_time_s, 6))

        patches = []
        for r in range(grid.rows):
            for c in range(grid.cols):
                m_valid = bool(flow is not None and flow.valid[r, c])
                mag = _opt(flow.mean_mag[r, c]) if m_valid else None
                comp = _opt(comp_mean[r, c]) if comp_mean is not None else None
                patches.append(PatchFeature(
                    patch_id=grid.patch_id(r, c), row=r, col=c, bounds=grid.bounds(r, c),
                    valid_pixels=int(edge.valid_pixels[r, c]),
                    edge_density=_opt(edge.density[r, c]),
                    motion_raw_px=mag,
                    motion_raw_px_per_s=(mag / interval.dt_s) if (mag is not None and interval and interval.dt_s > 0) else None,
                    mean_dx_px=_opt(flow.mean_dx[r, c]) if m_valid else None,
                    mean_dy_px=_opt(flow.mean_dy[r, c]) if m_valid else None,
                    motion_comp_px=comp,
                    edge_valid=bool(np.isfinite(edge.density[r, c])),
                    motion_valid=m_valid,
                    motion_comp_valid=comp is not None,
                ))

        t_end = clock()
        stage["total"] = (t_end - t_start) / 1e6
        features = FeatureFrame(
            frame_id=frame_id, session_id=self.session_id, config_revision=cfg.revision,
            source_kind=source_kind, source_frame_index=source_index, source_time_s=round(source_time_s, 6),
            capture_ns=capture_ns - epoch_ns, processing_start_ns=t_start - epoch_ns, processing_end_ns=t_end - epoch_ns,
            source_size=Size(width=pre.source_width, height=pre.source_height),
            processed_size=Size(width=pre.gray.shape[1], height=pre.gray.shape[0]),
            valid_region=vr, grid_mode=cfg.grid.mode, grid_rows=grid.rows, grid_cols=grid.cols,
            flow_interval=interval, flow_reset_reason=reset_reason, compensation=comp_info,
            stage_ms={k: round(v, 4) for k, v in stage.items()}, patches=patches,
        )
        if self.strategy is not None:
            t = clock()
            out = self.strategy.process(extensions.StrategyInputs(
                features=features, gray=pre.gray, flow=None if flow is None else flow.flow, residual_flow=residual))
            features.combined = out
            features.stage_ms["combined_strategy"] = round((clock() - t) / 1e6, 4)
        return PipelineOutput(features, pre, edge, flow, residual)
