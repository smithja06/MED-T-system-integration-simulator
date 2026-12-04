"""Phase 4A normalisation, classification and mapping (SIMULATOR-SPECIFIC, EXPERIMENTAL). Pure and deterministic.

Unavailable data stays unavailable: a missing, invalid, non-finite or out-of-domain feature yields ``None`` with a
reason; it is never replaced by 0 (which would be a valid "no texture" / "no motion" measurement). Contradictory
input (a FeatureFrame whose grid fields, patch identities or availability flags disagree) is REJECTED, not repaired.
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

from ..contracts import FeatureFrame
from .contracts import (MOTION_UNITS, ClassifierConfig, ExperimentalMapping, LegacyMapping, MotionSource,
                        NormalizationConfig, PatchInput, PatchResult, SourceIdentity, TactileCommand,
                        TactileFrameResult, check_layout, grid_mode_for)


# ------------------------------------------------------------------------------------------------- inputs
def _check_frame(frame: FeatureFrame) -> None:
    """Every grid/identity/availability field of a FeatureFrame must agree (C-02, P2)."""
    rows, cols = frame.grid_rows, frame.grid_cols
    if grid_mode_for(rows, cols) != frame.grid_mode:
        raise ValueError(f"FeatureFrame grid_mode {frame.grid_mode} contradicts grid_rows/grid_cols {rows}x{cols}")
    check_layout(rows, cols, frame.patches, "FeatureFrame")
    if frame.flow_interval is not None and frame.flow_reset_reason is not None:
        raise ValueError("FeatureFrame has a flow interval and a flow reset reason at the same time")
    for p in frame.patches:
        if p.edge_valid != (p.edge_density is not None):
            raise ValueError(f"patch {p.patch_id}: edge_valid={p.edge_valid} contradicts edge_density")
        if p.motion_valid != (p.motion_raw_px is not None):
            raise ValueError(f"patch {p.patch_id}: motion_valid={p.motion_valid} contradicts motion_raw_px")
        if p.motion_comp_valid != (p.motion_comp_px is not None):
            raise ValueError(f"patch {p.patch_id}: motion_comp_valid contradicts motion_comp_px")
        if frame.flow_interval is None and (p.motion_valid or p.motion_raw_px_per_s is not None):
            raise ValueError(f"patch {p.patch_id}: motion present although the frame has no flow interval")
        if not p.motion_valid and p.motion_raw_px_per_s is not None:
            raise ValueError(f"patch {p.patch_id}: motion rate present although motion is invalid")


def inputs_from_feature_frame(frame: FeatureFrame, motion_source: MotionSource) -> tuple[SourceIdentity, list[PatchInput]]:
    """Patch inputs + provenance from a real FeatureFrame, with explicit unavailability reasons."""
    _check_frame(frame)
    src = SourceIdentity(kind="feature_frame", session_id=frame.session_id, frame_id=frame.frame_id,
                         config_revision=frame.config_revision, continuity_generation=frame.continuity_generation,
                         source_frame_index=frame.source_frame_index)
    out = []
    for p in frame.patches:
        edge_why = None if p.edge_density is not None else "edge_unavailable"
        motion = getattr(p, motion_source)
        if frame.flow_interval is None:
            motion_why = f"no_flow_history: {frame.flow_reset_reason or 'no previous frame in this continuity generation'}"
        elif motion_source == "motion_comp_px" and motion is None:
            motion_why = f"compensated_motion_unavailable: compensation {frame.compensation.status}"
        elif motion_source == "motion_raw_px_per_s" and motion is None and p.motion_valid:
            motion_why = "motion_raw_px_per_s_unavailable: flow interval dt_s <= 0"
        elif motion is None:
            motion_why = f"{motion_source}_unavailable"
        else:
            motion_why = None
        out.append(PatchInput(grid_rows=frame.grid_rows, grid_cols=frame.grid_cols,
                              patch_id=p.patch_id, row=p.row, col=p.col,
                              edge_density=None if edge_why else p.edge_density,
                              motion=None if motion_why else motion, motion_source=motion_source,
                              edge_unavailable=edge_why, motion_unavailable=motion_why))
    return src, out


def inputs_from_arrays(rows: int, cols: int, edge: Sequence[Optional[float]], motion: Sequence[Optional[float]],
                       motion_source: MotionSource, label: str) -> tuple[SourceIdentity, list[PatchInput]]:
    """Synthetic feature arrays (row-major, patch_id = row*cols + col). No camera-frame identity is fabricated."""
    grid_mode_for(rows, cols)
    n = rows * cols
    if len(edge) != n or len(motion) != n:
        raise ValueError(f"expected exactly {n} values for a {rows}x{cols} grid")
    src = SourceIdentity(kind="synthetic", synthetic_label=label)
    return src, [PatchInput(grid_rows=rows, grid_cols=cols, patch_id=i, row=i // cols, col=i % cols,
                            edge_density=edge[i], motion=motion[i], motion_source=motion_source,
                            edge_unavailable=None if edge[i] is not None else "edge_unavailable (synthetic input)",
                            motion_unavailable=None if motion[i] is not None else "motion_unavailable (synthetic input)")
                 for i in range(n)]


def _check_inputs(rows: int, cols: int, inputs: Sequence[PatchInput]) -> None:
    check_layout(rows, cols, inputs, "classification input")
    for p in inputs:
        if (p.grid_rows, p.grid_cols) != (rows, cols):
            raise ValueError(f"patch {p.patch_id} was measured on a {p.grid_rows}x{p.grid_cols} grid, not {rows}x{cols} "
                             "(a 6x4 grid is never truncated or reinterpreted as 4x4)")


# ------------------------------------------------------------------------------------------------- normalisation
def _norm(value: Optional[float], rng, name: str, domain_max: Optional[float]) -> tuple[Optional[float], Optional[str]]:
    if value is None:
        return None, None
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return None, f"{name}_non_finite"
    if value < 0 or (domain_max is not None and value > domain_max):
        return None, f"{name}_out_of_domain"
    x = (value - rng.lo) / (rng.hi - rng.lo)
    if not math.isfinite(x):
        return None, f"{name}_normalisation_overflow"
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
            if not math.isfinite(score):
                return None, "combined score overflow"
            return c.level_categories[level(score, c.score_thresholds)], None
        return c.table[level(e, c.edge_thresholds)][level(m, c.motion_thresholds)], None


def experimental_command(category: Optional[str], mapping: ExperimentalMapping) -> tuple[Optional[TactileCommand], Optional[str]]:
    if category is None:
        entry = mapping.unavailable
    else:
        entry = mapping.entries.get(category)
        if entry is None:
            entry = mapping.unmapped  # explicit, validated fallback for categories absent from the mapping
    if entry is None:
        return None, (f"no experimental mapping for category {category!r} and no unmapped fallback"
                      if category is not None else "unavailable patch and the mapping defines no unavailable command")
    wc = mapping.command_for_wire_state(entry.wire_state)  # the receiver-side meaning is the exported meaning
    return TactileCommand(category=category, wire_state=entry.wire_state, off=wc.off,
                          intensity_level=wc.intensity_level, duty=wc.duty,
                          pattern=None if entry.off else entry.pattern, pattern_spec=wc.pattern_spec), None


def legacy_state(category: Optional[str], mapping: LegacyMapping) -> tuple[Optional[int], Optional[str]]:
    if category is None:
        return None, "unclassified patch: the legacy firmware has no off state, so no legacy state is generated"
    st = mapping.entries.get(category)
    return st, (None if st is not None else f"no legacy mapping for category {category!r}")


def _finite_or_none(x: Optional[float]) -> Optional[float]:
    return x if x is not None and math.isfinite(x) else None


# ------------------------------------------------------------------------------------------------- frame-level
def verify_result(r) -> None:
    """Phase 4A.2 authority check: every stored field of a TactileFrameResult must be exactly what its embedded
    configuration snapshots derive from its raw values. Raises ValueError on any contradiction."""
    clf, norm, m, legacy = r.classifier, r.normalization, r.mapping, r.legacy_mapping
    if (r.classifier_id, r.classifier_strategy, r.classifier_revision) != (clf.config_id(), clf.strategy, clf.revision):
        raise ValueError("classifier identity/strategy/revision do not match the embedded classifier configuration")
    if r.normalization_id != norm.config_id():
        raise ValueError("normalization_id is stale: it does not identify the embedded normalization configuration")
    want = (m.config_id(), m.name, m.label) if m is not None else (None, None, None)
    if (r.mapping_id, r.mapping_name, r.mapping_label) != want:
        raise ValueError("experimental mapping identity/name/label do not match the embedded mapping (missing, "
                         "substituted or stale)")
    want = (legacy.config_id(), legacy.name) if legacy is not None else (None, None)
    if (r.legacy_mapping_id, r.legacy_mapping_name) != want:
        raise ValueError("legacy mapping identity/name do not match the embedded legacy mapping")
    classifier = Classifier(clf)
    for p in r.patches:
        if p.motion_source != norm.motion_source or p.motion_unit != MOTION_UNITS[p.motion_source]:
            raise ValueError(f"patch {p.patch_id}: motion source/unit contradict the normalization configuration")
        e, why_e = _derived_norm(p.edge_density, p.edge_unavailable, norm.edge, "edge", 1.0)
        mo, why_m = _derived_norm(p.motion, p.motion_unavailable, norm.motion, "motion", None)
        if (e, mo) != (p.edge_norm, p.motion_norm):
            raise ValueError(f"patch {p.patch_id}: normalised values do not follow from the raw values")
        category, why_c = classifier.classify(e, mo)
        if category != p.category:
            raise ValueError(f"patch {p.patch_id}: category {p.category!r} is not what the classifier derives "
                             f"({category!r})")
        expected, why_x = experimental_command(category, m) if m is not None else (None, None)
        if p.experimental != expected:
            raise ValueError(f"patch {p.patch_id}: experimental command is not the canonical command for its "
                             "wire state under the embedded mapping")
        leg, why_l = legacy_state(category, legacy) if legacy is not None else (None, None)
        if p.legacy_state != leg:
            raise ValueError(f"patch {p.patch_id}: legacy state is not what the embedded legacy mapping derives")
        # Phase 4A.3 provenance: the reason list is canonical and must be exactly what the source reasons, the raw
        # values and the configuration snapshots produce (nothing erased, invented or reordered).
        canonical = tuple(dict.fromkeys(x for x in (p.edge_unavailable, p.motion_unavailable, why_e, why_m, why_c,
                                                    why_x, why_l) if x))
        if p.unavailable_reasons != canonical:
            raise ValueError(f"patch {p.patch_id}: unavailable_reasons {list(p.unavailable_reasons)} are not the "
                             f"canonical provenance {list(canonical)}")


def _derived_norm(raw: Optional[float], source_reason: Optional[str], rng, name: str, domain_max):
    """Normalised value + derived reason from a STORED result value. A stored value is absent exactly when the
    source gave a reason, or when the raw value was non-finite (inputs are availability-coherent, so an absent
    value without a source reason can only have been NaN/inf)."""
    if raw is None:
        return None, (None if source_reason else f"{name}_non_finite")
    return _norm(raw, rng, name, domain_max)


def classify_inputs(source: SourceIdentity, rows: int, cols: int, inputs: Sequence[PatchInput],
                    norm: NormalizationConfig, clf: ClassifierConfig,
                    mapping: Optional[ExperimentalMapping] = None,
                    legacy: Optional[LegacyMapping] = None) -> TactileFrameResult:
    inputs = [PatchInput.model_validate(p.model_dump()) for p in inputs]  # defeat unvalidated model_construct copies
    _check_inputs(rows, cols, inputs)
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
        patches.append(PatchResult(patch_id=p.patch_id, row=p.row, col=p.col,
                                   edge_density=_finite_or_none(p.edge_density), motion=_finite_or_none(p.motion),
                                   motion_source=p.motion_source, motion_unit=MOTION_UNITS[p.motion_source],
                                   edge_unavailable=p.edge_unavailable, motion_unavailable=p.motion_unavailable,
                                   edge_norm=e, motion_norm=m, category=category, valid=category is not None,
                                   unavailable_reasons=tuple(dict.fromkeys(reasons)), experimental=cmd,
                                   legacy_state=st))
    return TactileFrameResult(
        source=source, grid_mode=grid_mode_for(rows, cols), grid_rows=rows, grid_cols=cols,
        classifier=clf, classifier_strategy=clf.strategy, classifier_revision=clf.revision,
        classifier_id=clf.config_id(), normalization=norm, normalization_id=norm.config_id(),
        mapping=mapping, mapping_name=mapping.name if mapping else None, mapping_label=mapping.label if mapping else None,
        mapping_id=mapping.config_id() if mapping else None, legacy_mapping=legacy,
        legacy_mapping_name=legacy.name if legacy else None, legacy_mapping_id=legacy.config_id() if legacy else None,
        patches=tuple(patches))


def classify_feature_frame(frame: FeatureFrame, norm: NormalizationConfig, clf: ClassifierConfig,
                           mapping: Optional[ExperimentalMapping] = None,
                           legacy: Optional[LegacyMapping] = None) -> TactileFrameResult:
    src, inputs = inputs_from_feature_frame(frame, norm.motion_source)
    return classify_inputs(src, frame.grid_rows, frame.grid_cols, inputs, norm, clf, mapping, legacy)
