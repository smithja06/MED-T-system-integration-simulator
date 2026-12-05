"""Phase 5C: the per-instance identity / command memo (``tactile.contracts._M._memo``).

The optimisation must be invisible: identities equal a fresh recomputation, nothing is shared across instances,
equality and immutability are unchanged, stale or substituted identities are still rejected, and a mapping mutated
outside the public contract is still caught at the result boundary (results embed fresh validated copies).
"""
import gc

import pytest
from pydantic import ValidationError

from medt_sim.tactile import contracts as T
from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_inputs, inputs_from_arrays

MAP = P.EXAMPLE_NINE_STATE_MAPPING
NORM = P.EXAMPLE_NORMALIZATION


def result(mapping=MAP):
    src, inp = inputs_from_arrays(6, 4, [0.05 * (i % 6) for i in range(24)], [1.5 * (i % 8) for i in range(24)],
                                  "motion_raw_px", "t")
    return classify_inputs(src, 6, 4, inp, NORM, P.EXAMPLE_COMBINED_TABLE, mapping=mapping)


@pytest.mark.parametrize("cfg", [MAP, NORM, P.EXAMPLE_COMBINED_TABLE, P.EXAMPLE_LEGACY_TABLE,
                                 P.EXAMPLE_FIVE_LEVEL_OFF_INCLUDED])
def test_memoised_identity_equals_a_fresh_computation(cfg):
    assert cfg.config_id() == cfg._compute_config_id() == cfg.config_id()
    copy = type(cfg).model_validate(cfg.model_dump())
    assert copy is not cfg and copy.config_id() == cfg.config_id()


def test_memo_never_crosses_instances_and_is_released():
    other = MAP.model_copy(update={"intensity_duty": (0.0, 0.3, 0.6, 0.8, 1.0)})
    assert other.config_id() != MAP.config_id() == MAP._compute_config_id()
    k = id(other)
    assert k in T._ID_MEMO
    del other
    gc.collect()
    assert k not in T._ID_MEMO  # released with its instance (no unbounded growth, no id() reuse)


def test_memo_does_not_change_equality_or_immutability():
    a = type(MAP).model_validate(MAP.model_dump())
    b = type(MAP).model_validate(MAP.model_dump())
    a.config_id()
    a.command_for_wire_state(a.entries[next(iter(a.entries))].wire_state)
    assert a == b and hash(a) == hash(b)  # the memo is not model state
    with pytest.raises(ValidationError):
        a.name = "changed"


def test_memoised_commands_equal_fresh_commands_and_errors_are_not_memoised():
    states = sorted({e.wire_state for e in MAP.entries.values()})
    for s in states:
        assert MAP.command_for_wire_state(s) == MAP._command_for_wire_state(s)
        assert MAP.command_for_wire_state(s) is MAP.command_for_wire_state(s)  # frozen, shared safely
    unmapped = next(s for s in range(16) if s not in states and not (MAP.unavailable and MAP.unavailable.wire_state == s)
                    and not (MAP.unmapped and MAP.unmapped.wire_state == s))
    for _ in range(2):
        with pytest.raises(ValueError, match="not mapped"):
            MAP.command_for_wire_state(unmapped)
    for bad in (True, 16, -1, 1.0):
        with pytest.raises(ValueError):
            MAP.command_for_wire_state(bad)


def test_stale_and_substituted_identities_are_still_rejected():
    r = result()
    with pytest.raises(ValidationError, match="stale"):
        r.model_copy(update={"normalization": NORM.model_copy(update={"motion": T.FeatureRange(lo=0.0, hi=40.0)})})
    with pytest.raises(ValidationError):
        r.model_copy(update={"mapping": P.EXAMPLE_FIVE_LEVEL_OFF_INCLUDED})
    assert r.model_copy() == r


def test_mutation_outside_the_contract_is_caught_at_the_result_boundary():
    m = type(MAP).model_validate(MAP.model_dump())
    r0 = result(m)  # identity memoised on the caller's instance
    assert r0.mapping is not m and r0.mapping_id == m.config_id()
    object.__setattr__(m, "intensity_duty", (0.0, 0.1, 0.2, 0.3, 0.4))  # outside the public contract
    assert m.config_id() != m._compute_config_id()  # the caller's own memo is now stale ...
    with pytest.raises(ValidationError, match="mapping identity/name/label do not match"):
        result(m)  # ... but the embedded snapshot is a fresh copy: its identity contradicts the stored one
