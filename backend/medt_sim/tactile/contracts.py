"""Phase 4A contracts (SIMULATOR-SPECIFIC, EXPERIMENTAL). All models are frozen and reject unknown fields.

Configuration identity: ``config_id()`` is a stable hash of the canonical JSON of a configuration, recorded in every
result so that equal inputs + equal configuration are provably the same run.
"""
from __future__ import annotations

import hashlib
import math
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..comms import v1

MotionSource = Literal["motion_raw_px", "motion_raw_px_per_s", "motion_comp_px"]
MOTION_UNITS: dict[str, str] = {
    "motion_raw_px": "px per processed-frame pair (mean DIS |flow|)",
    "motion_raw_px_per_s": "px/s (motion_raw_px / flow interval dt_s)",
    "motion_comp_px": "px per processed-frame pair, residual |flow| after global-motion compensation",
}
EDGE_UNIT = "fraction (Canny edge pixels / valid pixels)"


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    def config_id(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:16]


def _finite(*xs: float) -> bool:
    return all(isinstance(x, (int, float)) and math.isfinite(x) for x in xs)


def _ascending(name: str, t: tuple[float, ...]) -> None:
    if not _finite(*t):
        raise ValueError(f"{name} must be finite")
    if any(b <= a for a, b in zip(t, t[1:])):
        raise ValueError(f"{name} must be strictly ascending")


# ------------------------------------------------------------------------------------------------- normalisation
class FeatureRange(_M):
    """Linear map of a raw value in ``[lo, hi]`` (raw units) to ``[0, 1]``. With ``clip`` False, values outside the
    range map outside [0, 1] (kept, not discarded)."""
    lo: float
    hi: float
    clip: bool = True

    @model_validator(mode="after")
    def _check(self):
        if not _finite(self.lo, self.hi) or self.hi <= self.lo:
            raise ValueError("FeatureRange requires finite lo < hi")
        return self


class NormalizationConfig(_M):
    edge: FeatureRange = FeatureRange(lo=0.0, hi=0.3)
    motion_source: MotionSource = "motion_raw_px"
    motion: FeatureRange = FeatureRange(lo=0.0, hi=20.0)


# ------------------------------------------------------------------------------------------------- classification
Strategy = Literal["edge_only", "motion_only", "combined_weighted", "combined_table"]


class ClassifierConfig(_M):
    """Thresholds are in NORMALISED units. A value equal to a threshold belongs to the higher level:
    level = number of thresholds t with value >= t."""
    revision: int = Field(0, ge=0)
    strategy: Strategy
    edge_thresholds: tuple[float, ...] = (1 / 3, 2 / 3)
    motion_thresholds: tuple[float, ...] = (1 / 3, 2 / 3)
    edge_weight: float = Field(0.5, ge=0)
    motion_weight: float = Field(0.5, ge=0)
    score_thresholds: tuple[float, ...] = (1 / 3, 2 / 3)
    level_categories: tuple[str, ...] = ()  # edge_only / motion_only / combined_weighted: level -> category
    table: tuple[tuple[str, ...], ...] = ()  # combined_table: table[edge_level][motion_level] -> category

    @model_validator(mode="after")
    def _check(self):
        for n in ("edge_thresholds", "motion_thresholds", "score_thresholds"):
            _ascending(n, getattr(self, n))
        if not _finite(self.edge_weight, self.motion_weight):
            raise ValueError("weights must be finite")
        need = {"edge_only": len(self.edge_thresholds) + 1, "motion_only": len(self.motion_thresholds) + 1,
                "combined_weighted": len(self.score_thresholds) + 1}
        if self.strategy in need:
            if len(self.level_categories) != need[self.strategy]:
                raise ValueError(f"{self.strategy} needs {need[self.strategy]} level_categories")
            if any(not c for c in self.level_categories):
                raise ValueError("category names must be non-empty")
        if self.strategy == "combined_weighted" and self.edge_weight + self.motion_weight <= 0:
            raise ValueError("combined_weighted needs a positive total weight")
        if self.strategy == "combined_table":
            rows, cols = len(self.edge_thresholds) + 1, len(self.motion_thresholds) + 1
            if len(self.table) != rows or any(len(r) != cols for r in self.table):
                raise ValueError(f"combined_table needs a {rows}x{cols} table (edge levels x motion levels)")
            if any(not c for r in self.table for c in r):
                raise ValueError("category names must be non-empty")
        return self

    def categories(self) -> set[str]:
        return set(self.level_categories) | {c for r in self.table for c in r}


# ------------------------------------------------------------------------------------------------- mapping
class PatternSpec(_M):
    """Vibration pattern: ``continuous``, or ``pulse`` (on for on_ms, off for off_ms, repeating from command time)."""
    kind: Literal["continuous", "pulse"]
    on_ms: int = Field(0, ge=0, le=60_000)
    off_ms: int = Field(0, ge=0, le=60_000)

    @model_validator(mode="after")
    def _check(self):
        if self.kind == "pulse" and (self.on_ms <= 0 or self.off_ms <= 0):
            raise ValueError("pulse needs on_ms > 0 and off_ms > 0")
        if self.kind == "continuous" and (self.on_ms or self.off_ms):
            raise ValueError("continuous takes no on_ms/off_ms")
        return self


class MappingEntry(_M):
    wire_state: int = Field(ge=0, le=15, description="Experimental 4-bit V1 nibble (NOT legacy semantics)")
    off: bool = False
    intensity_level: Optional[int] = Field(None, ge=0)
    pattern: Optional[str] = None


class ExperimentalMapping(_M):
    """Category -> experimental tactile command. Separate from, and incompatible with, the legacy firmware states."""
    name: str
    label: str = "EXPERIMENTAL EXAMPLE - not a team-approved mapping"
    intensity_duty: tuple[float, ...] = Field(description="Normalised drive (0..1) per intensity level")
    off_is_intensity_level: bool = Field(False, description="True: level 0 is the explicit off level (duty 0)")
    patterns: dict[str, PatternSpec]
    entries: dict[str, MappingEntry]
    unavailable: Optional[MappingEntry] = Field(None, description="Command for unavailable patches; None = no command")

    @model_validator(mode="after")
    def _check(self):
        if not self.intensity_duty or not all(_finite(d) and 0.0 <= d <= 1.0 for d in self.intensity_duty):
            raise ValueError("intensity_duty values must be within 0..1")
        if self.off_is_intensity_level and self.intensity_duty[0] != 0.0:
            raise ValueError("off_is_intensity_level requires intensity_duty[0] == 0")
        for cat, e in list(self.entries.items()) + ([("<unavailable>", self.unavailable)] if self.unavailable else []):
            if e.off:
                if e.pattern is not None or (e.intensity_level not in (None, 0 if self.off_is_intensity_level else None)):
                    raise ValueError(f"{cat}: an off entry has no pattern and no drive level")
                continue
            if e.intensity_level is None or e.intensity_level >= len(self.intensity_duty):
                raise ValueError(f"{cat}: intensity_level out of range")
            if self.off_is_intensity_level and e.intensity_level == 0:
                raise ValueError(f"{cat}: level 0 is the off level; use off=True")
            if e.pattern not in self.patterns:
                raise ValueError(f"{cat}: unknown pattern {e.pattern!r}")
        return self


class LegacyMapping(_M):
    """Category -> UNCHANGED legacy firmware state ((brightness<<2)|depth, one of the nine valid values). There is
    no off state in the legacy firmware: state 0 is 25 % intensity blinking at 1 Hz."""
    name: str
    label: str = "EXPERIMENTAL EXAMPLE - legacy 16-patch firmware states, not a team-approved mapping"
    entries: dict[str, int]
    unavailable_state: Optional[int] = Field(None, description="State sent for unavailable patches; None = refuse")

    @model_validator(mode="after")
    def _check(self):
        for cat, st in list(self.entries.items()) + ([("<unavailable>", self.unavailable_state)]
                                                    if self.unavailable_state is not None else []):
            if st not in v1.LEGACY_VALID_STATES:
                raise ValueError(f"{cat}: {st} is not a legacy firmware state {list(v1.LEGACY_VALID_STATES)}")
        return self


def legacy_semantics(state: int) -> dict:
    """What the unchanged legacy sketch does with a state (from the sketch; never 'off')."""
    if state not in v1.LEGACY_VALID_STATES:
        raise ValueError(f"not a legacy state: {state}")
    return {"intensity_percent": {0: 25, 1: 60, 2: 100}[state & 3], "blink_hz": {0: 1, 1: 2, 2: 4}[state >> 2],
            "off": False}


class TactileCommand(_M):
    category: Optional[str]
    wire_state: int = Field(ge=0, le=15)
    off: bool
    intensity_level: Optional[int]
    duty: float = Field(ge=0.0, le=1.0, description="Commanded normalised drive (PWM fraction); 0 when off")
    pattern: Optional[str]
    pattern_spec: Optional[PatternSpec]


# ------------------------------------------------------------------------------------------------- traceability
class SourceIdentity(_M):
    """Where the features came from. Synthetic feature arrays never carry a (fabricated) camera-frame identity."""
    kind: Literal["feature_frame", "synthetic"]
    session_id: Optional[str] = None
    frame_id: Optional[int] = None
    config_revision: Optional[int] = None
    continuity_generation: Optional[int] = None
    source_frame_index: Optional[int] = None
    synthetic_label: Optional[str] = None

    @model_validator(mode="after")
    def _check(self):
        ids = (self.session_id, self.frame_id, self.config_revision)
        if self.kind == "feature_frame":
            if any(x is None for x in ids) or self.synthetic_label is not None:
                raise ValueError("feature_frame provenance needs session_id, frame_id and config_revision")
        elif any(x is not None for x in ids + (self.continuity_generation, self.source_frame_index)) \
                or not self.synthetic_label:
            raise ValueError("synthetic input carries no camera-frame identity, only a synthetic_label")
        return self


class PatchInput(_M):
    grid_rows: int = Field(description="Grid the feature was MEASURED on (6x4 and 4x4 share row-major ids)")
    grid_cols: int
    patch_id: int = Field(ge=0)
    row: int = Field(ge=0)
    col: int = Field(ge=0)
    edge_density: Optional[float]
    motion: Optional[float]
    motion_source: MotionSource
    edge_unavailable: Optional[str] = None
    motion_unavailable: Optional[str] = None


class PatchResult(_M):
    patch_id: int
    row: int
    col: int
    edge_density: Optional[float] = Field(description=f"Original value; {EDGE_UNIT}")
    motion: Optional[float] = Field(description="Original value of the selected motion feature")
    motion_source: MotionSource
    motion_unit: str
    edge_norm: Optional[float]
    motion_norm: Optional[float]
    category: Optional[str]
    valid: bool
    unavailable_reasons: tuple[str, ...]
    experimental: Optional[TactileCommand] = None
    legacy_state: Optional[int] = None


class TactileFrameResult(_M):
    source: SourceIdentity
    grid_rows: int
    grid_cols: int
    classifier_strategy: Strategy
    classifier_revision: int
    classifier_id: str
    normalization: NormalizationConfig
    normalization_id: str
    mapping_name: Optional[str]
    mapping_label: Optional[str]
    mapping_id: Optional[str]
    legacy_mapping_name: Optional[str]
    legacy_mapping_id: Optional[str]
    patches: tuple[PatchResult, ...]

    def experimental_wire_states(self) -> list[int]:
        """Experimental 4-bit states for the whole grid (raises if any patch has no command)."""
        out = []
        for p in self.patches:
            if p.experimental is None:
                raise ValueError(f"patch {p.patch_id} has no experimental command: {p.unavailable_reasons}")
            out.append(p.experimental.wire_state)
        return out

    def legacy_wire_states(self) -> list[int]:
        """States for the unchanged 16-patch legacy firmware. Only a 4x4 classification qualifies: a 6x4 grid is
        never truncated to 16 patches."""
        if (self.grid_rows, self.grid_cols) != (4, 4):
            raise ValueError("legacy firmware takes exactly the 4x4 grid; classify the 4x4 grid instead of truncating")
        out = []
        for p in self.patches:
            if p.legacy_state is None:
                raise ValueError(f"patch {p.patch_id} has no legacy state: {p.unavailable_reasons}")
            out.append(p.legacy_state)
        return out
