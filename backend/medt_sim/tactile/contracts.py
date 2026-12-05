"""Phase 4A contracts (SIMULATOR-SPECIFIC, EXPERIMENTAL). Hardened in Phase 4A.1.

Configuration integrity (C-03):
  * every configuration model is frozen, rejects unknown fields and non-finite numbers, and holds only immutable
    data: tuples and ``FrozenMap`` (an immutable, key-sorted mapping copied at validation), so neither the model nor
    the objects passed to its constructor can change it afterwards;
  * ``model_copy(update=...)`` re-validates (it never bypasses the validators);
  * ``config_id()`` is the SEMANTIC identity: sha256 of canonical JSON (sorted keys, no NaN/inf, ordered sequences kept
    in order) of the configuration EXCLUDING ``revision``. Dictionary insertion order never changes it; any change of
    a semantic parameter does. ``revision`` is a separate, human-managed counter recorded next to the id.
Layout integrity (C-02): ``check_layout`` is the single canonical check (supported grid, exact cardinality, canonical
  row-major patch identity and order) used at every public boundary.
Wire-state integrity (C-01): within one experimental mapping every wire state has exactly one command meaning;
  ``command_for_wire_state`` recovers it.
Result integrity (Phase 4A.2): a TactileFrameResult embeds immutable snapshots of the classifier, normalisation,
  experimental mapping and legacy mapping that produced it. Validation recomputes every patch from its raw values
  (normalised values, category, experimental command, legacy state) and requires the stored fields and every
  identity/name/label to equal what those snapshots derive. A deserialized or copied result therefore cannot carry a
  command that differs from the canonical command for its wire state under its mapping, nor a stale identity.
"""
from __future__ import annotations

import hashlib
import json
import math
import numbers
import weakref
from collections.abc import Mapping
from typing import Annotated, Any, ClassVar, Iterator, Literal, Optional

from pydantic import (AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer, StrictBool,
                      field_validator, model_validator)

from ..comms import v1

MotionSource = Literal["motion_raw_px", "motion_raw_px_per_s", "motion_comp_px"]
MOTION_UNITS: dict[str, str] = {
    "motion_raw_px": "px per processed-frame pair (mean DIS |flow|)",
    "motion_raw_px_per_s": "px/s (motion_raw_px / flow interval dt_s)",
    "motion_comp_px": "px per processed-frame pair, residual |flow| after global-motion compensation",
}
EDGE_UNIT = "fraction (Canny edge pixels / valid pixels)"
SUPPORTED_GRIDS: dict[tuple[int, int], str] = {(4, 4): "4x4", (6, 4): "6x4"}  # (rows, cols) -> grid_mode
LEGACY_STATES = tuple(v1.LEGACY_VALID_STATES)  # 0, 1, 2, 4, 5, 6, 8, 9, 10 (no off; 0 = 25 % at 1 Hz)


# ------------------------------------------------------------------------------------------------- immutability
class FrozenMap(Mapping):
    """Immutable, key-sorted mapping (a private copy of the validated input). No item or attribute assignment."""
    __slots__ = ("_d",)

    def __init__(self, data: Mapping):
        object.__setattr__(self, "_d", dict(sorted(dict(data).items())))

    def __setattr__(self, name, value):
        raise TypeError("FrozenMap is immutable")

    def __getitem__(self, k):
        return self._d[k]

    def __iter__(self) -> Iterator:
        return iter(self._d)

    def __len__(self) -> int:
        return len(self._d)

    def __hash__(self):
        return hash(tuple(self._d.items()))

    def __repr__(self):
        return f"FrozenMap({self._d!r})"


def _frozen(v: Any) -> FrozenMap:
    return FrozenMap(v)


def _plain(m: Mapping) -> dict:
    return dict(m)


def Frozen(value_type):  # noqa: N802  (type factory)
    return Annotated[dict[str, value_type], AfterValidator(_frozen), PlainSerializer(_plain)]


def _canonical(v):
    """Canonical JSON value for identity: -0.0 and 0.0 are the same number (signed-zero canonicalisation)."""
    if isinstance(v, float) and v == 0.0:
        return 0.0
    if isinstance(v, dict):
        return {k: _canonical(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_canonical(x) for x in v]
    return v


class _Revalidating:
    def model_copy(self, *, update: Optional[dict] = None, deep: bool = False):
        """Always produces a NEW, fully validated instance (pydantic's default copy would skip validation)."""
        data = self.model_dump()
        data.update(update or {})
        return type(self).model_validate(data)

    def revalidated(self):
        """A fully re-validated copy (defeats objects built with the unvalidated ``model_construct``)."""
        return type(self).model_validate(self.model_dump())


# Phase 4A.5/4A.6: semantic raw-type rules. ``StrictBool`` alone is NOT enough: a caller can pass ``strict=False`` to
# model_validate / model_validate_json (and model_validate_strings parses strings), which overrides pydantic's strict
# mode. The rule is therefore a BeforeValidator that sees the ORIGINAL input before any pydantic conversion and runs
# in every mode, whatever strictness the caller selects:
#   ActualBool  only the actual values True / False (Python bool, JSON true/false). 1, 0, 1.0, "yes", "true", "1",
#               "", None and every other value are refused, never converted.
#   ActualInt   only actual integers (Python int, JSON integer); booleans, floats (15.0), strings ("15") and every
#               other value are refused. Used for wire-state and intensity-level integers, which select motor
#               commands (the same rule command_for_wire_state already applied).
# model_validate_strings presents every value as a string, so it can never satisfy these rules: it is NOT a supported
# entry point for any model with such a field (every such input is rejected, never converted). Because
# ``revalidate_instances="always"`` re-validates the RAW stored value, a model_construct instance cannot carry a
# malformed value through a copy, a nested model or a motor entry point either.


def _actual_bool(v):
    if type(v) is not bool:
        raise ValueError(f"Input should be a valid boolean: an actual true/false is required (never converted), "
                         f"got {type(v).__name__}")
    return v


def _actual_int(v):
    if type(v) is bool or not isinstance(v, int):
        raise ValueError(f"Input should be a valid integer: an actual integer is required (never converted), "
                         f"got {type(v).__name__}")
    return v


ActualBool = Annotated[StrictBool, BeforeValidator(_actual_bool)]
ActualInt = Annotated[int, BeforeValidator(_actual_int)]


# Phase 5C: per-INSTANCE memo of config_id(). Profiling showed the canonical-JSON SHA-256 of the experimental mapping
# recomputed ~80 times per frame (once per patch command, per verification and per revalidated copy): 57 % of the
# classification + export time. The models are frozen and their fields deeply immutable (tuples, FrozenMap, nested
# frozen models), so an instance's identity cannot change after construction. The memo is a side table keyed by
# id() and guarded by a weak reference (never a pydantic private attribute: those take part in __eq__), and it never
# crosses instances: every revalidated copy or embedded snapshot is a new instance and computes its own identity, so
# verify_result still recomputes the identity of every embedded snapshot. Mutation through object.__setattr__ is
# outside the public contract; it is still caught at the result boundary because results embed fresh copies.
_ID_MEMO: dict[int, tuple] = {}


def _forget(k: int, ref) -> None:
    hit = _ID_MEMO.get(k)
    if hit is not None and hit[0] is ref:
        _ID_MEMO.pop(k, None)


class _M(_Revalidating, BaseModel):
    """Frozen, extra-forbidding, finite-only base for configurations and results. ``revalidate_instances`` (Phase
    4A.3): nested model INSTANCES are fully re-validated too, so an object built with ``model_construct`` can never
    enter a configuration or result through a constructor, a copy or deserialization."""
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False, revalidate_instances="always")
    _id_exclude: ClassVar[frozenset] = frozenset()

    def _memo(self) -> dict:
        """This instance's memo (see _ID_MEMO): its identity and other values derived only from its frozen fields."""
        k = id(self)
        hit = _ID_MEMO.get(k)
        if hit is not None and hit[0]() is self:
            return hit[1]
        memo: dict = {}
        _ID_MEMO[k] = (weakref.ref(self, lambda r, k=k: _forget(k, r)), memo)
        return memo

    def config_id(self) -> str:
        memo = self._memo()
        cid = memo.get("config_id")
        if cid is None:
            cid = memo["config_id"] = self._compute_config_id()
        return cid

    def _compute_config_id(self) -> str:
        data = _canonical(self.model_dump(mode="json", exclude=set(self._id_exclude)))
        text = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(text.encode()).hexdigest()[:16]


def _finite(*xs: float) -> bool:
    return all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in xs)


def _ascending(name: str, t: tuple[float, ...]) -> None:
    if not _finite(*t):
        raise ValueError(f"{name} must be finite")
    if any(b <= a for a, b in zip(t, t[1:])):
        raise ValueError(f"{name} must be strictly ascending")


def _names(kind: str, names) -> None:
    for n in names:
        if not isinstance(n, str) or not n.strip():
            raise ValueError(f"{kind} names must be non-empty strings")


# ------------------------------------------------------------------------------------------------- layout
def grid_mode_for(rows: int, cols: int) -> str:
    try:
        return SUPPORTED_GRIDS[(rows, cols)]
    except KeyError:
        raise ValueError(f"unsupported grid {rows}x{cols}: only 6x4 (24 patches) and 4x4 (16 patches)") from None


def check_layout(rows: int, cols: int, patches, what: str = "patches") -> None:
    """Canonical layout check: supported grid, exact cardinality, row-major patch_id = row*cols + col, in order.
    Never infers a grid from the number of patches."""
    grid_mode_for(rows, cols)
    n = rows * cols
    if len(patches) != n:
        raise ValueError(f"{what}: a {rows}x{cols} grid needs exactly {n} patches, got {len(patches)} "
                         "(no truncation, padding or reinterpretation)")
    ids = [p.patch_id for p in patches]
    if sorted(ids) != list(range(n)):
        dup = sorted({i for i in ids if ids.count(i) > 1})
        bad = sorted(i for i in ids if not 0 <= i < n)
        raise ValueError(f"{what}: patch ids must be exactly 0..{n - 1} (duplicates {dup}, out of range {bad})")
    for i, p in enumerate(patches):
        if p.patch_id != i:
            raise ValueError(f"{what}: patches must be in canonical order (position {i} holds patch {p.patch_id})")
        if (p.row, p.col) != (i // cols, i % cols):
            raise ValueError(f"{what}: patch {i} must be at row {i // cols}, col {i % cols} (got {p.row}, {p.col})")


# ------------------------------------------------------------------------------------------------- normalisation
class FeatureRange(_M):
    """Linear map of a raw value in ``[lo, hi]`` (raw units) to ``[0, 1]``. With ``clip`` False, values outside the
    range map outside [0, 1]."""
    lo: float
    hi: float
    clip: ActualBool = True

    @model_validator(mode="after")
    def _check(self):
        if self.hi <= self.lo:
            raise ValueError("FeatureRange requires lo < hi")
        if not math.isfinite(self.hi - self.lo):
            raise ValueError("FeatureRange span hi - lo overflows")
        return self


class NormalizationConfig(_M):
    edge: FeatureRange = FeatureRange(lo=0.0, hi=0.3)
    motion_source: MotionSource = "motion_raw_px"
    motion: FeatureRange = FeatureRange(lo=0.0, hi=20.0)


# ------------------------------------------------------------------------------------------------- classification
Strategy = Literal["edge_only", "motion_only", "combined_weighted", "combined_table"]


class ClassifierConfig(_M):
    """Thresholds are in NORMALISED units. A value equal to a threshold belongs to the higher level:
    level = number of thresholds t with value >= t. ``revision`` is not part of ``config_id()``."""
    _id_exclude: ClassVar[frozenset] = frozenset({"revision"})
    revision: int = Field(0, ge=0)
    strategy: Strategy
    edge_thresholds: tuple[float, ...] = (1 / 3, 2 / 3)
    motion_thresholds: tuple[float, ...] = (1 / 3, 2 / 3)
    edge_weight: float = Field(0.5, ge=0)
    motion_weight: float = Field(0.5, ge=0)
    score_thresholds: tuple[float, ...] = (1 / 3, 2 / 3)
    level_categories: tuple[str, ...] = ()
    table: tuple[tuple[str, ...], ...] = ()

    @model_validator(mode="after")
    def _check(self):
        for n in ("edge_thresholds", "motion_thresholds", "score_thresholds"):
            _ascending(n, getattr(self, n))
        total = self.edge_weight + self.motion_weight
        if not math.isfinite(total):
            raise ValueError("weights overflow")
        need = {"edge_only": len(self.edge_thresholds) + 1, "motion_only": len(self.motion_thresholds) + 1,
                "combined_weighted": len(self.score_thresholds) + 1}
        if self.strategy in need:
            if len(self.level_categories) != need[self.strategy]:
                raise ValueError(f"{self.strategy} needs {need[self.strategy]} level_categories")
            _names("category", self.level_categories)
        if self.strategy == "combined_weighted" and total <= 0:
            raise ValueError("combined_weighted needs a positive total weight")
        if self.strategy == "combined_table":
            rows, cols = len(self.edge_thresholds) + 1, len(self.motion_thresholds) + 1
            if len(self.table) != rows or any(len(r) != cols for r in self.table):
                raise ValueError(f"combined_table needs a {rows}x{cols} table (edge levels x motion levels)")
            _names("category", [c for r in self.table for c in r])
        return self


# ------------------------------------------------------------------------------------------------- mapping
class PatternSpec(_M):
    """Vibration pattern: ``continuous``, or ``pulse`` (on for on_ms, off for off_ms, repeating)."""
    kind: Literal["continuous", "pulse"]
    on_ms: int = Field(0, ge=0, le=60_000)
    off_ms: int = Field(0, ge=0, le=60_000)

    @field_validator("on_ms", "off_ms", mode="before")
    @classmethod
    def _whole_ms(cls, v):
        """Phase 4A.4: timing is an integer; booleans, strings and floats are refused (never coerced: True is
        not 1 ms, "60" and 60.0 are not timing values)."""
        if isinstance(v, bool) or not isinstance(v, numbers.Integral):
            raise ValueError(f"pattern timing must be an integer number of milliseconds, got {type(v).__name__}")
        return v

    @model_validator(mode="after")
    def _check(self):
        if self.kind == "pulse" and (self.on_ms <= 0 or self.off_ms <= 0):
            raise ValueError("pulse needs on_ms > 0 and off_ms > 0")
        if self.kind == "continuous" and (self.on_ms or self.off_ms):
            raise ValueError("continuous takes no on_ms/off_ms")
        return self


def _real_duty(v):
    """Phase 4A.4: a command's duty is a real number (int/float); booleans, strings and Decimals are refused, never
    coerced, exactly as ErmChannel.command refuses them (one admission rule for every motor-command entry point)."""
    if isinstance(v, bool) or not isinstance(v, numbers.Real):
        raise ValueError(f"duty must be a real number, got {type(v).__name__}")
    return v


class MappingEntry(_M):
    wire_state: ActualInt = Field(ge=0, le=15, description="Experimental 4-bit V1 nibble (NOT legacy semantics)")
    off: ActualBool = False
    intensity_level: Optional[ActualInt] = Field(None, ge=0)
    pattern: Optional[str] = Field(None, min_length=1)


class WireCommand(_M):
    """Receiver-side meaning of one experimental wire state under one mapping (identified by mapping_id)."""
    mapping_id: str
    wire_state: ActualInt = Field(ge=0, le=15)
    off: ActualBool
    intensity_level: Optional[ActualInt]
    duty: float = Field(ge=0.0, le=1.0)
    pattern_spec: Optional[PatternSpec]
    categories: tuple[str, ...] = Field(description="All categories (aliases) that export this state")

    @field_validator("duty", mode="before")
    @classmethod
    def _duty(cls, v):
        return _real_duty(v)

    @model_validator(mode="after")
    def _check(self):
        if self.off != (self.pattern_spec is None) or (self.off and self.duty != 0.0):
            raise ValueError("an off command has duty 0 and no pattern; an active command needs a pattern_spec")
        return self


class ExperimentalMapping(_M):
    """Category -> experimental tactile command. Separate from, and incompatible with, the legacy firmware states.
    Aliases (several categories on one wire state) are allowed only when their commands are equivalent."""
    name: str = Field(min_length=1)
    label: str = "EXPERIMENTAL EXAMPLE - not a team-approved mapping"
    intensity_duty: tuple[float, ...] = Field(description="Normalised drive (0..1) per intensity level")
    off_is_intensity_level: ActualBool = Field(False, description="True: level 0 is the explicit off level (duty 0)")
    patterns: Frozen(PatternSpec)
    entries: Frozen(MappingEntry)
    unavailable: Optional[MappingEntry] = Field(None, description="Command for unavailable patches; None = no command")
    unmapped: Optional[MappingEntry] = Field(None, description="Phase 4A.3: explicit command for a classified category "
                                             "that has no entry; None = no command (the batch is not actionable)")

    def _all_entries(self):
        return (list(self.entries.items()) + ([("<unavailable>", self.unavailable)] if self.unavailable else [])
                + ([("<unmapped>", self.unmapped)] if self.unmapped else []))

    def semantics(self, e: MappingEntry) -> tuple:
        """Everything that affects the motor command (names and labels excluded)."""
        if e.off:
            return ("off",)
        spec = self.patterns[e.pattern]
        return ("drive", e.intensity_level, self.intensity_duty[e.intensity_level], spec.kind, spec.on_ms, spec.off_ms)

    @model_validator(mode="after")
    def _check(self):
        if not self.intensity_duty or not all(0.0 <= d <= 1.0 for d in self.intensity_duty):
            raise ValueError("intensity_duty values must be within 0..1")
        if self.off_is_intensity_level and self.intensity_duty[0] != 0.0:
            raise ValueError("off_is_intensity_level requires intensity_duty[0] == 0")
        _names("pattern", self.patterns.keys())
        _names("category", self.entries.keys())
        for cat, e in self._all_entries():
            if e.off:
                if e.pattern is not None or (e.intensity_level not in (None, 0 if self.off_is_intensity_level else None)):
                    raise ValueError(f"{cat}: an off entry has no pattern and no drive level")
                continue
            if e.intensity_level is None or e.intensity_level >= len(self.intensity_duty):
                raise ValueError(f"{cat}: intensity_level out of range")
            if self.off_is_intensity_level and e.intensity_level == 0:
                raise ValueError(f"{cat}: level 0 is the off level; use off=True")
            if e.pattern is None or e.pattern not in self.patterns:
                raise ValueError(f"{cat}: an active entry needs a defined pattern (got {e.pattern!r})")
        seen: dict[int, tuple[str, tuple]] = {}
        for cat, e in self._all_entries():  # C-01: one meaning per wire state
            sem = self.semantics(e)
            if e.wire_state in seen and seen[e.wire_state][1] != sem:
                raise ValueError(f"wire state {e.wire_state} is ambiguous: {seen[e.wire_state][0]!r} -> "
                                 f"{seen[e.wire_state][1]} but {cat!r} -> {sem}")
            seen.setdefault(e.wire_state, (cat, sem))
        return self

    def command_for_wire_state(self, wire_state: int) -> WireCommand:
        """Deterministic receiver-side recovery of the command for ``wire_state`` under this mapping. Phase 5C: the
        validated, frozen command is memoised per mapping INSTANCE and wire state (errors are never memoised)."""
        if not isinstance(wire_state, int) or isinstance(wire_state, bool) or not 0 <= wire_state <= 15:
            raise ValueError(f"wire state must be an integer 0..15, got {wire_state!r}")
        cmds = self._memo().setdefault("commands", {})
        wc = cmds.get(wire_state)
        if wc is None:
            wc = cmds[wire_state] = self._command_for_wire_state(wire_state)
        return wc

    def _command_for_wire_state(self, wire_state: int) -> WireCommand:
        hits = [(cat, e) for cat, e in self._all_entries() if e.wire_state == wire_state]
        if not hits:
            raise ValueError(f"wire state {wire_state} is not mapped by {self.name} ({self.config_id()})")
        cat, e = hits[0]  # validated: every alias has identical semantics
        return WireCommand(mapping_id=self.config_id(), wire_state=wire_state, off=e.off,
                           intensity_level=e.intensity_level,
                           duty=0.0 if e.off else self.intensity_duty[e.intensity_level],
                           pattern_spec=None if e.off else self.patterns[e.pattern],
                           categories=tuple(sorted(c for c, _ in hits)))


class LegacyMapping(_M):
    """Category -> UNCHANGED legacy firmware state ((brightness<<2)|depth, one of the nine valid values). The legacy
    firmware has no off: state 0 is 25 % intensity blinking at 1 Hz, so an unavailable patch never gets a state."""
    name: str = Field(min_length=1)
    label: str = "EXPERIMENTAL EXAMPLE - legacy 16-patch firmware states, not a team-approved mapping"
    entries: Frozen(ActualInt)

    @model_validator(mode="after")
    def _check(self):
        _names("category", self.entries.keys())
        for cat, st in self.entries.items():
            if st not in LEGACY_STATES:
                raise ValueError(f"{cat}: {st} is not a legacy firmware state {list(LEGACY_STATES)}")
        return self


def legacy_semantics(state: int) -> dict:
    """What the unchanged legacy sketch does with a state (from the sketch; never 'off')."""
    if state not in LEGACY_STATES:
        raise ValueError(f"not a legacy state: {state}")
    return {"intensity_percent": {0: 25, 1: 60, 2: 100}[state & 3], "blink_hz": {0: 1, 1: 2, 2: 4}[state >> 2],
            "off": False}


class TactileCommand(_M):
    category: Optional[str]
    wire_state: ActualInt = Field(ge=0, le=15)
    off: ActualBool
    intensity_level: Optional[ActualInt]
    duty: float = Field(ge=0.0, le=1.0, description="Commanded normalised drive (PWM fraction); 0 when off")
    pattern: Optional[str] = Field(None, min_length=1)
    pattern_spec: Optional[PatternSpec]

    @field_validator("duty", mode="before")
    @classmethod
    def _duty(cls, v):
        return _real_duty(v)

    @model_validator(mode="after")
    def _check(self):
        if self.off:
            if self.duty != 0.0 or self.pattern is not None or self.pattern_spec is not None:
                raise ValueError("an off command has duty 0 and no pattern")
        elif self.pattern is None or self.pattern_spec is None:
            raise ValueError("an active command needs an explicit pattern and pattern_spec")
        return self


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


class PatchInput(_Revalidating, BaseModel):
    """One patch's raw input. Raw values may be invalid (NaN/inf/out of domain): normalisation reports them.
    Availability must be coherent: a value is present exactly when no unavailability reason is given."""
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")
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

    @model_validator(mode="after")
    def _check(self):
        grid_mode_for(self.grid_rows, self.grid_cols)
        n, c = self.grid_rows * self.grid_cols, self.grid_cols
        if not self.patch_id < n or (self.row, self.col) != (self.patch_id // c, self.patch_id % c):
            raise ValueError(f"patch {self.patch_id} at ({self.row}, {self.col}) is not a canonical "
                             f"{self.grid_rows}x{self.grid_cols} patch")
        for name, value, why in (("edge", self.edge_density, self.edge_unavailable),
                                 ("motion", self.motion, self.motion_unavailable)):
            if value is None and not why:
                raise ValueError(f"{name}: no value but marked available (give an unavailability reason)")
            if value is not None and why:
                raise ValueError(f"{name}: marked unavailable ({why}) but a value is present")
        return self


class PatchResult(_M):
    patch_id: int = Field(ge=0)
    row: int = Field(ge=0)
    col: int = Field(ge=0)
    edge_density: Optional[float] = Field(description=f"Original value when finite; {EDGE_UNIT}")
    motion: Optional[float] = Field(description="Original value of the selected motion feature when finite")
    motion_source: MotionSource
    motion_unit: str
    edge_unavailable: Optional[str] = Field(None, description="Source reason the edge feature was unavailable "
                                            "(validated source metadata, copied from the input)")
    motion_unavailable: Optional[str] = Field(None, description="Source reason the motion feature was unavailable")
    edge_norm: Optional[float]
    motion_norm: Optional[float]
    category: Optional[str]
    valid: ActualBool
    unavailable_reasons: tuple[str, ...] = Field(description="Canonical, recomputable list: source reasons, then "
                                                 "normalisation, classifier, mapping and legacy reasons")
    experimental: Optional[TactileCommand] = None
    legacy_state: Optional[ActualInt] = None

    @model_validator(mode="after")
    def _check(self):
        if self.valid != (self.category is not None):
            raise ValueError("valid must be True exactly when a category was assigned")
        if not self.valid and not self.unavailable_reasons:
            raise ValueError("an unclassified patch must state why")
        if self.legacy_state is not None:
            if self.legacy_state not in LEGACY_STATES:
                raise ValueError(f"legacy_state {self.legacy_state} is not a legacy firmware state {list(LEGACY_STATES)}")
            if self.category is None:
                raise ValueError("an unclassified patch has no legacy state (the legacy firmware has no off)")
        for name, why, raw in (("edge", self.edge_unavailable, self.edge_density),
                               ("motion", self.motion_unavailable, self.motion)):
            if why is not None and (not why.strip() or raw is not None):
                raise ValueError(f"{name}: a source unavailability reason requires an absent value (and text)")
        if self.edge_norm is not None and self.edge_density is None:
            raise ValueError("edge_norm without an edge value")
        if self.motion_norm is not None and self.motion is None:
            raise ValueError("motion_norm without a motion value")
        if self.experimental is not None and self.experimental.category != self.category:
            raise ValueError("experimental command category does not match the patch category")
        return self


class TactileFrameResult(_M):
    source: SourceIdentity
    grid_mode: Literal["6x4", "4x4"]
    grid_rows: int
    grid_cols: int
    classifier: ClassifierConfig = Field(description="Snapshot of the classifier that produced this result")
    classifier_strategy: Strategy
    classifier_revision: int
    classifier_id: str
    normalization: NormalizationConfig
    normalization_id: str
    mapping: Optional[ExperimentalMapping] = Field(None, description="Snapshot of the experimental mapping (authority "
                                                   "for every experimental command); None = no experimental commands")
    mapping_name: Optional[str]
    mapping_label: Optional[str]
    mapping_id: Optional[str]
    legacy_mapping: Optional[LegacyMapping] = Field(None, description="Snapshot of the legacy mapping; None = no states")
    legacy_mapping_name: Optional[str]
    legacy_mapping_id: Optional[str]
    patches: tuple[PatchResult, ...]

    @model_validator(mode="after")
    def _check(self):
        if grid_mode_for(self.grid_rows, self.grid_cols) != self.grid_mode:
            raise ValueError(f"grid_mode {self.grid_mode} contradicts {self.grid_rows}x{self.grid_cols}")
        check_layout(self.grid_rows, self.grid_cols, self.patches, "classification result")
        from .classify import verify_result  # recompute every patch from the embedded configuration snapshots
        verify_result(self)
        return self

    def experimental_wire_states(self) -> list[int]:
        """Experimental 4-bit states in canonical patch order (raises if any patch has no command). The result is
        fully re-validated first, and experimental states are exportable only with their mapping snapshot."""
        self = self.revalidated()
        if self.mapping is None:
            raise ValueError("no experimental mapping: experimental states are not exportable without mapping context")
        missing = [p for p in self.patches if p.experimental is None]
        if missing:  # the whole batch is non-actionable; EVERY offending patch is named (Phase 4A.4: at most 24)
            detail = "; ".join(f"patch {p.patch_id}: {', '.join(p.unavailable_reasons) or 'no command'}"
                               for p in missing)
            raise ValueError(f"experimental batch is not exportable: {len(missing)} of {len(self.patches)} "
                             f"patch(es) without a command ({detail})")
        for p in self.patches:
            if not 0 <= p.experimental.wire_state <= 15:
                raise ValueError(f"patch {p.patch_id}: wire state outside 4 bits")
        return [p.experimental.wire_state for p in self.patches]

    def legacy_wire_states(self) -> list[int]:
        """Exactly 16 valid legacy states for the unchanged firmware. Only a canonical 4x4 classification qualifies
        (a 6x4 grid is never truncated) and every patch must be classified (no off exists to substitute)."""
        if (self.grid_rows, self.grid_cols, self.grid_mode) != (4, 4, "4x4"):
            raise ValueError("legacy firmware takes exactly the 4x4 grid; classify the 4x4 grid instead of truncating")
        self = self.revalidated()
        if self.legacy_mapping is None:
            raise ValueError("no legacy mapping: legacy states are not exportable without mapping context")
        check_layout(4, 4, self.patches, "legacy export")
        out = []
        for p in self.patches:
            if p.legacy_state is None:
                raise ValueError(f"patch {p.patch_id} has no legacy state: {p.unavailable_reasons}")
            if p.legacy_state not in LEGACY_STATES:
                raise ValueError(f"patch {p.patch_id}: {p.legacy_state} is not a legacy firmware state")
            out.append(p.legacy_state)
        if len(out) != 16:
            raise ValueError("legacy export must contain exactly 16 states")
        return out
