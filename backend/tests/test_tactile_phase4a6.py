"""Phase 4A.6: non-overridable semantic validation. The actual-boolean rule (six behavioural flags) and the
actual-integer rule (wire-state / intensity-level integers) hold in EVERY public validation mode, whatever strictness
the caller selects: construction, model_validate (default / strict=True / strict=False), model_validate_json (same),
model_validate_strings (not supported: always rejected), validated copies, nested models and revalidation of
model_construct instances."""
import json

import pytest
from pydantic import ValidationError

from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import (ExperimentalMapping, FeatureRange, LegacyMapping, MappingEntry,
                                        NormalizationConfig, PatchResult, PatternSpec, TactileCommand,
                                        TactileFrameResult, WireCommand)
from medt_sim.tactile.erm import CONTINUOUS, ErmArray, ErmChannel, ErmParams

pytestmark = pytest.mark.filterwarnings("ignore:Pydantic serializer warnings")
FULL = P.EXAMPLE_NINE_STATE_MAPPING
P60 = PatternSpec(kind="pulse", on_ms=60, off_ms=60)
T_RUN, T_BAD = 30_000, 73_000
BAD_BOOLS = [1, 0, 1.0, 0.0, "yes", "no", "true", "false", "1", "0", "", None, [], {}, {"value": True}, [True]]
BAD_INTS = [True, False, 15.0, 1.0, "15", "1", "", None, [], {}, [15]]
OFF_CMD = dict(category="c", wire_state=15, off=True, intensity_level=None, duty=0.0, pattern=None, pattern_spec=None)
OFF_WIRE = dict(mapping_id="m", wire_state=15, off=True, intensity_level=None, duty=0.0, pattern_spec=None,
                categories=["c"])


def _result(edge=0.0, motion=0.0):
    src, inp = inputs_from_arrays(4, 4, [edge] * 16, [motion] * 16, "motion_raw_px", "4a6")
    return classify_inputs(src, 4, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE, FULL,
                           P.EXAMPLE_LEGACY_TABLE)


RESULT = _result()  # every patch -> e0_m0 (explicit off)
PATCH = RESULT.patches[0].model_dump(mode="json")
# field -> (model, valid JSON-able base, setter of the field's value)
FIELDS = {
    "TactileCommand.off": (TactileCommand, OFF_CMD, lambda d, v: {**d, "off": v}),
    "WireCommand.off": (WireCommand, OFF_WIRE, lambda d, v: {**d, "off": v}),
    "MappingEntry.off": (MappingEntry, {"wire_state": 15, "off": True}, lambda d, v: {**d, "off": v}),
    "ExperimentalMapping.off_is_intensity_level": (ExperimentalMapping, FULL.model_dump(mode="json"),
                                                   lambda d, v: {**d, "off_is_intensity_level": v}),
    "FeatureRange.clip": (FeatureRange, {"lo": 0.0, "hi": 1.0, "clip": True}, lambda d, v: {**d, "clip": v}),
    "PatchResult.valid": (PatchResult, PATCH, lambda d, v: {**d, "valid": v}),
}
def _tuples(v):
    """Python strict mode wants the actual container types (tuples); JSON-form test data uses lists."""
    if isinstance(v, dict):
        return {k: _tuples(x) for k, x in v.items()}
    if isinstance(v, list):
        return tuple(_tuples(x) for x in v)
    return v


MODES = {
    "construct": lambda cls, d: cls(**d),
    "validate": lambda cls, d: cls.model_validate(d),
    "validate strict=True": lambda cls, d: cls.model_validate(_tuples(d), strict=True),
    "validate strict=False": lambda cls, d: cls.model_validate(d, strict=False),
    "json": lambda cls, d: cls.model_validate_json(json.dumps(d)),
    "json strict=True": lambda cls, d: cls.model_validate_json(json.dumps(d), strict=True),
    "json strict=False": lambda cls, d: cls.model_validate_json(json.dumps(d), strict=False),
}


def boolean_error(exc: ValidationError, field: str) -> bool:
    return any(e["loc"] and e["loc"][-1] == field and "valid boolean" in e["msg"] for e in exc.errors())


# ============================================================================================ A/B: entry-point matrix
@pytest.mark.parametrize("mode", list(MODES))
@pytest.mark.parametrize("field", list(FIELDS))
def test_b_only_actual_booleans_in_every_mode(field, mode):
    cls, base, put = FIELDS[field]
    name = field.split(".")[1]
    for v in BAD_BOOLS:
        with pytest.raises(ValidationError) as ei:
            MODES[mode](cls, put(base, v))
        assert boolean_error(ei.value, name), (v, ei.value.errors())
    for v in (True, False):  # an actual boolean always passes the TYPE rule (semantics may still refuse it)
        try:
            obj = MODES[mode](cls, put(base, v))
            assert getattr(obj, name) is v
        except ValidationError as e:
            assert not boolean_error(e, name), e.errors()
    obj = MODES[mode](cls, base)  # the valid base itself round-trips
    assert type(obj).model_validate_json(obj.model_dump_json(), strict=False) == obj


INT_FIELDS = {
    "MappingEntry.wire_state": (MappingEntry, {"wire_state": 15, "off": True}, "wire_state"),
    "MappingEntry.intensity_level": (MappingEntry, {"wire_state": 3, "intensity_level": 1, "pattern": "p"},
                                     "intensity_level"),
    "TactileCommand.wire_state": (TactileCommand, OFF_CMD, "wire_state"),
    "WireCommand.wire_state": (WireCommand, OFF_WIRE, "wire_state"),
    "TactileCommand.intensity_level": (TactileCommand, {**OFF_CMD, "off": False, "intensity_level": 0, "duty": 0.5,
                                                        "pattern": "p", "pattern_spec": {"kind": "continuous"}},
                                       "intensity_level"),
}


@pytest.mark.parametrize("mode", list(MODES))
@pytest.mark.parametrize("field", list(INT_FIELDS))
def test_b_wire_state_and_intensity_integers_are_actual_integers_in_every_mode(field, mode):
    cls, base, name = INT_FIELDS[field]
    for v in BAD_INTS:
        if v is None and name == "intensity_level":
            continue  # None is the documented "no level" value
        with pytest.raises(ValidationError) as ei:
            MODES[mode](cls, {**base, name: v})
        assert any(e["loc"] and e["loc"][-1] == name for e in ei.value.errors()), (v, ei.value.errors())
    assert getattr(MODES[mode](cls, base), name) == base[name]


@pytest.mark.parametrize("mode", ["validate strict=False", "json strict=False", "construct"])
def test_b_legacy_wire_states_are_actual_integers(mode):
    for v in (True, 1.0, "1"):
        with pytest.raises(ValidationError):
            MODES[mode](LegacyMapping, {"name": "x", "entries": {"a": v}})
        with pytest.raises(ValidationError):
            MODES[mode](PatchResult, {**PATCH, "legacy_state": v})
    assert MODES[mode](LegacyMapping, {"name": "x", "entries": {"a": 1}}).entries["a"] == 1


@pytest.mark.parametrize("model,data", [
    (MappingEntry, {"wire_state": "15", "off": "true"}),
    (MappingEntry, {"wire_state": "15", "off": "yes"}),
    (MappingEntry, {"wire_state": "15", "off": "false"}),
    (MappingEntry, {"wire_state": "15"}),  # a string wire state is not an actual integer either
    (FeatureRange, {"lo": "0", "hi": "1", "clip": "true"}),
    (FeatureRange, {"lo": "0", "hi": "1", "clip": "1"}),
])
def test_a_model_validate_strings_is_not_a_supported_entry_point(model, data):
    """Strings mode presents every value as a string, so an actual boolean / integer cannot be expressed: always
    rejected, never converted into an actionable command (documented policy)."""
    with pytest.raises(ValidationError):
        model.model_validate_strings(data)
    with pytest.raises(ValidationError):
        model.model_validate_strings(data, strict=False)


# ============================================================================================ D: nested validation
def _set(d, path, v):
    d = json.loads(json.dumps(d))
    cur = d
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = v
    return d


RESULT_JSON = RESULT.model_dump(mode="json")
NESTED = {
    "mapping entry": (ExperimentalMapping, FULL.model_dump(mode="json"), ["entries", "e0_m0", "off"]),
    "mapping unavailable fallback": (ExperimentalMapping, P.EXAMPLE_NINE_STATE_MAPPING.model_copy(
        update={"unavailable": {"wire_state": 15, "off": True}}).model_dump(mode="json"), ["unavailable", "off"]),
    "mapping unmapped fallback": (ExperimentalMapping, P.EXAMPLE_NINE_STATE_MAPPING.model_copy(
        update={"unmapped": {"wire_state": 15, "off": True}}).model_dump(mode="json"), ["unmapped", "off"]),
    "result patch command": (TactileFrameResult, RESULT_JSON, ["patches", 3, "experimental", "off"]),
    "result patch valid": (TactileFrameResult, RESULT_JSON, ["patches", 15, "valid"]),
    "result mapping snapshot": (TactileFrameResult, RESULT_JSON, ["mapping", "entries", "e0_m0", "off"]),
    "result mapping snapshot flag": (TactileFrameResult, RESULT_JSON, ["mapping", "off_is_intensity_level"]),
    "result normalization snapshot": (TactileFrameResult, RESULT_JSON, ["normalization", "edge", "clip"]),
    "normalization config": (NormalizationConfig, P.EXAMPLE_NORMALIZATION.model_dump(mode="json"),
                             ["motion", "clip"]),
}


@pytest.mark.parametrize("mode", ["validate", "validate strict=False", "json strict=False", "json strict=True"])
@pytest.mark.parametrize("where", list(NESTED))
def test_d_nested_flags_cannot_be_coerced(where, mode):
    cls, base, path = NESTED[where]
    assert MODES[mode](cls, base) is not None  # the valid document validates in this mode
    for v in ("yes", 1, "true", 0.0, None):
        with pytest.raises(ValidationError) as ei:
            MODES[mode](cls, _set(base, path, v))
        assert any("valid boolean" in e["msg"] for e in ei.value.errors()), ei.value.errors()


@pytest.mark.parametrize("path", [["legacy_mapping", "entries", "e0_m0"], ["patches", 0, "legacy_state"],
                                  ["patches", 0, "experimental", "wire_state"], ["mapping", "entries", "e0_m0",
                                                                                "wire_state"]])
def test_d_nested_wire_state_integers_cannot_be_coerced(path):
    for v in (True, 1.0, "1"):
        for mode in ("validate strict=False", "json strict=False"):
            with pytest.raises(ValidationError):
                MODES[mode](TactileFrameResult, _set(RESULT_JSON, path, v))


def test_d_constructed_and_copied_instances_are_revalidated():
    for v in ("yes", 1):
        bad = TactileCommand.model_construct(**{**OFF_CMD, "off": v})
        for op in (bad.revalidated, bad.model_copy, lambda: TactileCommand.model_validate(bad, strict=False)):
            with pytest.raises(ValidationError):
                op()
        with pytest.raises(ValidationError):
            TactileCommand(**OFF_CMD).model_copy(update={"off": v})
        with pytest.raises(ValidationError):
            FULL.model_copy(update={"unavailable": MappingEntry.model_construct(wire_state=15, off=v)})
        entries = {**FULL.entries, "e0_m0": MappingEntry.model_construct(wire_state=15, off=v)}
        with pytest.raises(ValidationError):  # a constructed nested instance inside a lax validation
            ExperimentalMapping.model_validate({**vars(FULL), "entries": entries}, strict=False)
    with pytest.raises(ValidationError):
        MappingEntry.model_construct(wire_state=True, off=True).revalidated()


# ============================================================================================ C/E: routes
def running(n=None):
    if n is None:
        c = ErmChannel(ErmParams(command_timeout_us=300_000))
        c.command(0, 1.0, P60)
        c.advance_to(T_RUN)
        return c
    a = ErmArray(n, ErmParams(command_timeout_us=300_000))
    a.apply(0, [FULL.command_for_wire_state(8)] * n)
    a.advance_to(T_RUN)
    return a


def snap(x):
    return [c._snapshot() for c in x.channels] if isinstance(x, ErmArray) else x._snapshot()


def off_result_json(v):
    d = json.loads(json.dumps(RESULT_JSON))
    for p in d["patches"]:
        p["experimental"]["off"] = v
    return json.dumps(d)


ROUTES = {
    "1 ErmChannel.apply": (None, lambda x, v, m: x.apply(T_BAD, m(TactileCommand, {**OFF_CMD, "off": v})),
                           lambda x: x.apply(T_BAD, TactileCommand(**OFF_CMD))),
    "2 ErmArray.apply": (16, lambda x, v, m: x.apply(T_BAD, [m(TactileCommand, {**OFF_CMD, "off": v})] * 16),
                         lambda x: x.apply(T_BAD, [TactileCommand(**OFF_CMD)] * 16)),
    "3 ErmArray.apply_result": (16, lambda x, v, m: x.apply_result(T_BAD, m(TactileFrameResult,
                                                                            json.loads(off_result_json(v)))),
                                lambda x: x.apply_result(T_BAD, RESULT)),
    "4 ErmArray.apply_wire_states": (16, lambda x, v, m: x.apply_wire_states(
        T_BAD, [15] * 16, m(ExperimentalMapping, _set(FULL.model_dump(mode="json"), ["entries", "e0_m0", "off"], v))),
        lambda x: x.apply_wire_states(T_BAD, [15] * 16, FULL)),
}


@pytest.mark.parametrize("mode", ["validate strict=False", "json strict=False", "json"])
@pytest.mark.parametrize("route", list(ROUTES))
def test_c_e_routes_reject_before_mutation_and_match_the_control(route, mode):
    n, bad_op, good_op = ROUTES[route]
    for v in ("yes", 1, "true", 1.0):
        x, control = running(n), running(n)
        before = snap(x)
        with pytest.raises(ValidationError):
            bad_op(x, v, MODES[mode])
        assert snap(x) == before  # time, speed, drive, off, pattern, phase, expiry, segments
        for op in (good_op, lambda y: y.advance_to(200_000), lambda y: y.advance_to(400_000)):
            op(x)
            op(control)
            assert snap(x) == snap(control)  # the future trajectory equals the untouched control's
        c0 = x.channels[0] if isinstance(x, ErmArray) else x
        assert c0.off is True and c0.duty == 0.0  # the LEGITIMATE off command still switches it off


# ============================================================================================ F: valid behaviour
@pytest.mark.parametrize("mode", ["validate strict=False", "json strict=False", "json strict=True", "construct"])
def test_f_valid_booleans_round_trip_and_behave_identically(mode):
    on = {**OFF_CMD, "off": False, "intensity_level": 0, "duty": 0.0, "pattern": "p",
          "pattern_spec": {"kind": "pulse", "on_ms": 60, "off_ms": 60}}
    seq = [(0, {**on, "duty": 1.0}), (50_000, {**on, "duty": 1.0}), (100_000, on), (150_000, OFF_CMD),
           (200_000, {**on, "duty": 1.0})]
    a = ErmChannel(ErmParams(command_timeout_us=250_000))
    b = ErmChannel(ErmParams(command_timeout_us=250_000))
    for t, d in seq:
        a.apply(t, TactileCommand(**d))
        b.apply(t, MODES[mode](TactileCommand, d))  # through the selected public entry point
        assert a._snapshot() == b._snapshot()
    assert a.pattern_t0_us == 200_000 and a.off is False  # re-activation after explicit off starts a new cycle
    for x in (a, b):
        x.advance_to(450_000)
    assert not a.active(450_000) and a._snapshot() == b._snapshot()  # expiry
    a.apply(600_000, TactileCommand(**{**on, "duty": 1.0, "pattern_spec": CONTINUOUS.model_dump()}))
    assert a.active(600_000)  # re-arm
    m = MODES[mode](ExperimentalMapping, FULL.model_dump(mode="json"))
    assert m == FULL and m.config_id() == FULL.config_id()
    direct, receiver = ErmArray(16, ErmParams()), ErmArray(16, ErmParams())
    direct.apply(10_000, [FULL.command_for_wire_state(s) for s in [8] * 8 + [15] * 8])
    receiver.apply_wire_states(10_000, [8] * 8 + [15] * 8, m)
    assert snap(direct) == snap(receiver)  # direct and receiver-side application stay equivalent


RECORDED_IDS = {  # config_id() of every preset, recorded at 771a115 (unchanged at 5eaa1bd)
    "EXAMPLE_COMBINED_TABLE": "d22c95adf24ec88a", "EXAMPLE_COMBINED_WEIGHTED": "130fb8f00d91794b",
    "EXAMPLE_EDGE_ONLY": "57e9f89139c56185", "EXAMPLE_FIVE_LEVEL_OFF_INCLUDED": "17f7c27b313d116b",
    "EXAMPLE_LEGACY_TABLE": "77d6c30f6a2d3bd3", "EXAMPLE_MOTION_ONLY": "7b684b7c8fee0f94",
    "EXAMPLE_NINE_STATE_MAPPING": "9e7696afe006f717", "EXAMPLE_NORMALIZATION": "144f47bfb138076a",
}


@pytest.mark.parametrize("name", sorted(RECORDED_IDS))
def test_f_preset_identities_unchanged_in_every_json_mode(name):
    obj = getattr(P, name)
    assert obj.config_id() == RECORDED_IDS[name]
    for strict in (None, True, False):
        again = type(obj).model_validate_json(obj.model_dump_json(), strict=strict)
        assert again == obj and again.config_id() == RECORDED_IDS[name]
