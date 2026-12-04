"""Phase 4A.2 reproductions of Codex's findings on 231ad0c (tactile components only; no native host needed).

A case PASSES when the invalid input is rejected (or made impossible) and no motor channel keeps any change from the
rejected operation. Malformed data is produced by editing dumped results or with pydantic's unvalidated
model_construct, exactly as an external producer could; only methods that exist before and after the fix are used.
Run:  PYTHONPATH=backend python scripts/repro_phase4a2.py
"""
import json

from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import FeatureRange, PatchInput, PatternSpec, TactileCommand, TactileFrameResult
from medt_sim.tactile.erm import ErmArray, ErmParams


def result():
    src, inp = inputs_from_arrays(4, 4, [i / 16 * 0.3 for i in range(16)], [(15 - i) * 1.3 for i in range(16)],
                                  "motion_raw_px", "repro")
    return classify_inputs(src, 4, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE,
                           P.EXAMPLE_NINE_STATE_MAPPING, P.EXAMPLE_LEGACY_TABLE)


def state(arr):
    return [(c.t_us, c.omega_rpm, c.duty, c.off, c.pattern, c.pattern_t0_us, c.command_t_us) for c in arr.channels]


def a_contradictory_command():
    d = json.loads(result().model_dump_json())
    p = next(x for x in d["patches"] if x["experimental"] and not x["experimental"]["off"])
    p["experimental"]["duty"] = 0.05 if p["experimental"]["duty"] != 0.05 else 0.95  # same wire state + mapping id
    try:
        r = TactileFrameResult.model_validate(d)
    except Exception as e:
        return True, f"rejected at deserialization ({type(e).__name__})"
    direct = ErmArray(16, ErmParams())
    try:
        direct.apply_result(0, r)
    except Exception as e:
        return True, f"rejected before application ({type(e).__name__})"
    m = P.EXAMPLE_NINE_STATE_MAPPING
    decoded = [m.command_for_wire_state(s).duty for s in r.experimental_wire_states()]
    same = [c.duty for c in direct.channels] == decoded
    return same, f"ACCEPTED; direct duties == receiver-decoded duties: {same}"


def b_desynchronised_times():
    arr = ErmArray(2, ErmParams())
    arr.channels[1].advance_to(100_000)
    before = state(arr)
    try:
        arr.advance_to(50_000)
        return False, "ACCEPTED a target earlier than channel 1"
    except Exception as e:
        kept = state(arr) == before
        return kept, f"rejected ({type(e).__name__}); state unchanged: {kept}"


def b_partial_command_application():
    arr = ErmArray(3, ErmParams())
    good = TactileCommand(category="a", wire_state=1, off=False, intensity_level=0, duty=1.0, pattern="s",
                          pattern_spec=PatternSpec(kind="continuous"))
    bad = TactileCommand.model_construct(category="b", wire_state=2, off=False, intensity_level=0, duty=1.0,
                                         pattern=None, pattern_spec=None)
    before = state(arr)
    try:
        arr.apply(10_000, [good, good, bad])
        return False, "ACCEPTED an active command without a pattern"
    except Exception as e:
        kept = state(arr) == before
        return kept, f"rejected ({type(e).__name__}); state unchanged: {kept}"


def c_signed_zero():
    a = P.EXAMPLE_NORMALIZATION.model_copy(update={"edge": FeatureRange(lo=0.0, hi=0.3)})
    b = P.EXAMPLE_NORMALIZATION.model_copy(update={"edge": FeatureRange(lo=-0.0, hi=0.3)})
    same = a.config_id() == b.config_id()
    return same, f"ids of lo=0.0 and lo=-0.0 equal: {same}"


def c_stale_identity():
    r = result()
    other = P.EXAMPLE_NORMALIZATION.model_copy(update={"motion": FeatureRange(lo=0.0, hi=40.0)})
    try:
        c = r.model_copy(update={"normalization": other})
    except Exception as e:
        return True, f"rejected ({type(e).__name__})"
    return c.normalization_id == other.config_id(), f"ACCEPTED copy with normalization_id stale: {c.normalization_id != other.config_id()}"


def c_patchinput_copy():
    p = PatchInput(grid_rows=4, grid_cols=4, patch_id=0, row=0, col=0, edge_density=0.1, motion=1.0,
                   motion_source="motion_raw_px")
    try:
        p.model_copy(update={"edge_unavailable": "edge_unavailable"})
        return False, "ACCEPTED a value together with an unavailable reason"
    except Exception as e:
        return True, f"rejected ({type(e).__name__})"


def c_segment_cap():
    arr = ErmArray(1, ErmParams())
    arr.channels[0].command(0, 1.0)
    bad = []
    for cap in (2.5, True, -1, 0):
        try:
            arr.advance_to(arr.t_us + 1000, max_segments=cap)
            bad.append(repr(cap))
        except (TypeError, ValueError):
            pass
    return not bad, ("all invalid caps rejected" if not bad else f"ACCEPTED caps {', '.join(bad)}")


if __name__ == "__main__":
    for name, fn in (("A contradictory state/command pair in a deserialized result", a_contradictory_command),
                     ("B desynchronised channel times partially advance", b_desynchronised_times),
                     ("B invalid later command partially applies", b_partial_command_application),
                     ("C signed-zero configuration identity", c_signed_zero),
                     ("C stale normalization identity in a validated copy", c_stale_identity),
                     ("C PatchInput copy with contradictory availability", c_patchinput_copy),
                     ("C invalid segment caps", c_segment_cap)):
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
