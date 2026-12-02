"""Phase 4A normalisation, classification and mapping (SIMULATOR-SPECIFIC, EXPERIMENTAL). Pure and deterministic.

Unavailable data stays unavailable: a missing, invalid, non-finite or out-of-domain feature yields ``None`` with a
reason; it is never replaced by 0 (which would be a valid "no texture" / "no motion" measurement).
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

from ..contracts import FeatureFrame
from .contracts import (MOTION_UNITS, ClassifierConfig, ExperimentalMapping, LegacyMapping, MotionSource,
                        NormalizationConfig, PatchInput, PatchResult, SourceIdentity, TactileCommand,
                        TactileFrameResult)


# ------------------------------------------------------------------------------------------------- inputs
def inputs_from_feature_frame(frame: FeatureFrame, motion_source: MotionSource) -> tuple[SourceIdentity, list[PatchInput]]:
    """Patch inputs + provenance from a real FeatureFrame, with explicit unavailability reasons."""
    src = SourceIdentity(kind="feature_frame", session_id=frame.session_id, frame_id=frame.frame_id,
                         config_revision=frame.config_revision, continuity_generation=frame.continuity_generation,
                         source_frame_index=frame.source_frame_index)
    out = []
    for p in frame.patches:
        edge_why = None if (p.edge_valid and p.edge_density is not None) else "edge_unavailable"
        motion = getattr(p, motion_source)
        motion_why = None
        if frame.flow_interval is None:
            motion_why = f"no_flow_history: {frame.flow_reset_reason or 'no previous frame in this continuity generation'}"
        elif motion_source == "motion_comp_px" and not p.motion_comp_valid:
            motion_why = f"compensated_motion_unavailable: compensation {frame.compensation.status}"
        elif not p.motion_valid or motion is None:
            motion_why = f"{motion_source}_unavailable"
        out.append(PatchInput(grid_rows=frame.grid_rows, grid_cols=frame.grid_cols,
                              patch_id=p.patch_id, row=p.row, col=p.col,
                              edge_density=None if edge_why else p.edge_density,
                              motion=None if motion_why else motion, motion_source=motion_source,
                              edge_unavailable=edge_why, motion_unavailable=motion_why))
    return src, out


def inputs_from_arrays(rows: int, cols: int, edge: Sequence[Optional[float]], motion: Sequence[Optional[float]],
                       motion_source: MotionSource, label: str) -> tuple[SourceIdentity, list[PatchInput]]:
    """Synthetic feature arrays (row-major, patch_id = row*cols + col). No camera-frame identity is fabricated."""
    n = rows * cols
    if len(edge) != n or len(motion) != n:
        raise ValueError(f"expected {n} values for a {rows}x{cols} grid")
    src = SourceIdentity(kind="synthetic", synthetic_label=label)
    return src, [PatchInput(grid_rows=rows, grid_cols=cols, patch_id=i, row=i // cols, col=i % cols,
                            edge_density=edge[i], motion=motion[i],
                            motion_source=motion_source,
                            edge_unavailable=None if edge[i] is not None else "edge_unavailable (synthetic input)",
                            motion_unavailable=None if motion[i] is not None else "motion_unavailable (synthetic input)")
                 for i in range(n)]


def _check_grid(rows: int, cols: int, inputs: Sequence[PatchInput]) -> None:
    if (rows, cols) not in ((6, 4), (4, 4)):
        raise ValueError(f"unsupported grid {rows}x{cols}: expected 6x4 or 4x4")
    if len(inputs) != rows * cols:
        raise ValueError(f"{len(inputs)} patches for a {rows}x{cols} grid (no truncation or padding)")
    for i, p in enumerate(inputs):
        if (p.grid_rows, p.grid_cols) != (rows, cols):
            raise ValueError(f"patch {i} was measured on a {p.grid_rows}x{p.grid_cols} grid, not {rows}x{cols} "
                             "(a 6x4 grid is never truncated or reinterpreted as 4x4)")
        if (p.patch_id, p.row, p.col) != (i, i // cols, i % cols):
            raise ValueError(f"patch {i}: identity must be row-major patch_id = row*cols + col")


# ------------------------------------------------------------------------------------------------- normalisation
def _norm(value: Optional[float], rng, name: str, domain_max: Optional[float]) -> tuple[Optional[float], Optional[str]]:
    if value is None:
        return None, None
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return None, f"{name}_non_finite"
    if value < 0 or (domain_max is not None and value > domain_max):
        return None, f"{name}_out_of_domain"
    x = (value - rng.lo) / (rng.hi - rng.lo)
    return (min(1.0, max(0.0, x)) if rng.clip else x), None


def normalize(p: PatchInput, cfg: NormalizationConfig) -> tuple[Optional[float], Optional[float], list[str]]:
    if p.motion_source != cfg.motion_source:
        raise ValueError(f"input motion source {p.motion_source} != configured {cfg.motion_source}")
    reasons = [r for r in (p.edge_unavailable, p.motion_unavailable) if r]
    e, why_e = _norm(p.edge_density, cfg.edge, "edge", 1.0)
    m, why_m = _norm(p.motion, cfg.motion, "motion", None)
    reasons += [w for w in (why_e, why_m) if w]
    return e, m, reasons


# ------------------------------------------------------------------------------------------------- classification
def level(value: float, thresholds: Sequence[float]) -> int:
    """Number of thresholds t with value >= t (a value on a threshold belongs to the higher level)."""
    return sum(1 for t in thresholds if value >= t)


class Classifier:
    """Deterministic per-patch classifier over NORMALISED features."""

    def __init__(self, cfg: ClassifierConfig):
        self.cfg = cfg

    def classify(self, e: Optional[float], m: Optional[float]) -> tuple[Optional[str], Optional[str]]:
        c = self.cfg
        if c.strategy == "edge_only":
            return (None, "classifier needs edge density") if e is None else (c.level_categories[level(e, c.edge_thresholds)], None)
        if c.strategy == "motion_only":
            return (None, "classifier needs motion") if m is None else (c.level_categories[level(m, c.motion_thresholds)], None)
        if e is None or m is None:
            return None, "combined classifier needs both edge density and motion"
        if c.strategy == "combined_weighted":
            score = (c.edge_weight * e + c.motion_weight * m) / (c.edge_weight + c.motion_weight)
            return c.level_categories[level(score, c.score_thresholds)], None
        return c.table[level(e, c.edge_thresholds)][level(m, c.motion_thresholds)], None


def experimental_command(category: Optional[str], mapping: ExperimentalMapping) -> tuple[Optional[TactileCommand], Optional[str]]:
    entry = mapping.entries.get(category) if category is not None else mapping.unavailable
    if entry is None:
        return None, (f"no experimental mapping for category {category!r}" if category is not None
                      else "unavailable patch and the mapping defines no unavailable command")
    duty = 0.0 if entry.off else mapping.intensity_duty[entry.intensity_level]
    spec = mapping.patterns[entry.pattern] if entry.pattern else None
    return TactileCommand(category=category, wire_state=entry.wire_state, off=entry.off,
                          intensity_level=entry.intensity_level, duty=duty, pattern=entry.pattern, pattern_spec=spec), None


def legacy_state(category: Optional[str], mapping: LegacyMapping) -> tuple[Optional[int], Optional[str]]:
    if category is None:
        return mapping.unavailable_state, (None if mapping.unavailable_state is not None
                                           else "unavailable patch and the legacy mapping defines no state")
    st = mapping.entries.get(category)
    return st, (None if st is not None else f"no legacy mapping for category {category!r}")


# ------------------------------------------------------------------------------------------------- frame-level
def classify_inputs(source: SourceIdentity, rows: int, cols: int, inputs: Sequence[PatchInput],
                    norm: NormalizationConfig, clf: ClassifierConfig,
                    mapping: Optional[ExperimentalMapping] = None,
                    legacy: Optional[LegacyMapping] = None) -> TactileFrameResult:
    _check_grid(rows, cols, inputs)
    classifier = Classifier(clf)
    patches = []
    for p in inputs:
        e, m, reasons = normalize(p, norm)
        category, why = classifier.classify(e, m)
        if why:
            reasons.append(why)
        cmd = st = None
        if mapping is not None:
            cmd, why = experimental_command(category, mapping)
            if why:
                reasons.append(why)
        if legacy is not None:
            st, why = legacy_state(category, legacy)
            if why:
                reasons.append(why)
        patches.append(PatchResult(patch_id=p.patch_id, row=p.row, col=p.col, edge_density=p.edge_density,
                                   motion=p.motion, motion_source=p.motion_source,
                                   motion_unit=MOTION_UNITS[p.motion_source], edge_norm=e, motion_norm=m,
                                   category=category, valid=category is not None,
                                   unavailable_reasons=tuple(dict.fromkeys(reasons)), experimental=cmd,
                                   legacy_state=st))
    return TactileFrameResult(
        source=source, grid_rows=rows, grid_cols=cols, classifier_strategy=clf.strategy,
        classifier_revision=clf.revision, classifier_id=clf.config_id(), normalization=norm,
        normalization_id=norm.config_id(), mapping_name=mapping.name if mapping else None,
        mapping_label=mapping.label if mapping else None, mapping_id=mapping.config_id() if mapping else None,
        legacy_mapping_name=legacy.name if legacy else None, legacy_mapping_id=legacy.config_id() if legacy else None,
        patches=tuple(patches))


def classify_feature_frame(frame: FeatureFrame, norm: NormalizationConfig, clf: ClassifierConfig,
                           mapping: Optional[ExperimentalMapping] = None,
                           legacy: Optional[LegacyMapping] = None) -> TactileFrameResult:
    src, inputs = inputs_from_feature_frame(frame, norm.motion_source)
    return classify_inputs(src, frame.grid_rows, frame.grid_cols, inputs, norm, clf, mapping, legacy)
