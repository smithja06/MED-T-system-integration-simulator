"""EXAMPLE presets for tests and demonstrations (SIMULATOR-SPECIFIC).

NONE of these is a MED-T team-approved configuration. Thresholds, categories, wire states, intensities and patterns
are placeholders chosen to exercise the components; the final nine-state / five-level semantics are unresolved.
"""
from .contracts import (ClassifierConfig, ExperimentalMapping, FeatureRange, LegacyMapping, MappingEntry,
                        NormalizationConfig, PatternSpec)

EXAMPLE_NORMALIZATION = NormalizationConfig(edge=FeatureRange(lo=0.0, hi=0.3), motion_source="motion_raw_px",
                                            motion=FeatureRange(lo=0.0, hi=20.0))

EXAMPLE_EDGE_ONLY = ClassifierConfig(strategy="edge_only", edge_thresholds=(1 / 3, 2 / 3),
                                     level_categories=("texture_low", "texture_mid", "texture_high"))
EXAMPLE_MOTION_ONLY = ClassifierConfig(strategy="motion_only", motion_thresholds=(1 / 3, 2 / 3),
                                       level_categories=("motion_low", "motion_mid", "motion_high"))
EXAMPLE_COMBINED_WEIGHTED = ClassifierConfig(strategy="combined_weighted", edge_weight=0.3, motion_weight=0.7,
                                             score_thresholds=(0.2, 0.4, 0.6, 0.8),
                                             level_categories=("s0", "s1", "s2", "s3", "s4"))
# nine categories: (edge level, motion level) in a 3x3 table
EXAMPLE_COMBINED_TABLE = ClassifierConfig(
    strategy="combined_table", edge_thresholds=(1 / 3, 2 / 3), motion_thresholds=(1 / 3, 2 / 3),
    table=tuple(tuple(f"e{e}_m{m}" for m in range(3)) for e in range(3)))

_PATTERNS = {"steady": PatternSpec(kind="continuous"), "pulse_slow": PatternSpec(kind="pulse", on_ms=200, off_ms=200),
             "pulse_fast": PatternSpec(kind="pulse", on_ms=60, off_ms=60)}

# Nine experimental states (wire 0..8). Motion level -> intensity, edge level -> pattern. Off is NOT one of the five
# intensity levels here; low-low maps to an explicit off command (wire 15).
EXAMPLE_NINE_STATE_MAPPING = ExperimentalMapping(
    name="example_nine_state_off_separate",
    intensity_duty=(0.2, 0.4, 0.6, 0.8, 1.0),
    off_is_intensity_level=False,
    patterns=_PATTERNS,
    entries={**{f"e{e}_m{m}": MappingEntry(wire_state=e * 3 + m, intensity_level=(0, 2, 4)[m],
                                           pattern=("steady", "pulse_slow", "pulse_fast")[e])
                for e in range(3) for m in range(3) if (e, m) != (0, 0)},
             "e0_m0": MappingEntry(wire_state=15, off=True)},
    unavailable=MappingEntry(wire_state=15, off=True),
)

# Five levels where level 0 IS off (the alternative reading of "five intensity levels").
EXAMPLE_FIVE_LEVEL_OFF_INCLUDED = ExperimentalMapping(
    name="example_five_level_off_included",
    intensity_duty=(0.0, 0.25, 0.5, 0.75, 1.0),
    off_is_intensity_level=True,
    patterns={"steady": PatternSpec(kind="continuous")},
    entries={"s0": MappingEntry(wire_state=0, off=True, intensity_level=0),
             **{f"s{i}": MappingEntry(wire_state=i, intensity_level=i, pattern="steady") for i in range(1, 5)}},
)

# Legacy 16-patch firmware: 3x3 table -> the nine valid legacy states ((brightness<<2)|depth). No off exists.
EXAMPLE_LEGACY_TABLE = LegacyMapping(
    name="example_legacy_table",
    entries={f"e{e}_m{m}": (e << 2) | m for e in range(3) for m in range(3)},
)
