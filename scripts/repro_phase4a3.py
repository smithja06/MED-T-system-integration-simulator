"""Phase 4A.3 reproductions of Codex's findings on aeac2a3 (tactile components only).

A case PASSES when the invalid operation is rejected (or the defect is impossible) and no committed motor state,
diagnostic, provenance or configuration is left changed. Uses only methods present before and after the fix.
Run:  PYTHONPATH=backend python scripts/repro_phase4a3.py
"""
import json

from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import ExperimentalMapping, MappingEntry, PatternSpec, TactileFrameResult
from medt_sim.tactile.erm import ErmArray, ErmParams

STEADY = PatternSpec(kind="continuous")


def full_state(arr):
    return [(c.t_us, c.omega_rpm, c.duty, c.off, c.pattern, c.pattern_t0_us, c.command_t_us, c.segments)
            for c in arr.channels]


def c04_partial_mapping_drives_motors():
    full = P.EXAMPLE_NINE_STATE_MAPPING
    partial = ExperimentalMapping(name="partial", intensity_duty=full.intensity_duty, patterns=dict(full.patterns),
                                  entries={k: v for k, v in full.entries.items() if k != "e1_m1"}, unavailable=None)
    edge, motion = [0.15] * 16, [9.0] * 16  # every patch classifies as e1_m1, which the mapping lacks
    src, inp = inputs_from_arrays(4, 4, edge, motion, "motion_raw_px", "repro")
    r = classify_inputs(src, 4, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE, partial)
    try:
        r.experimental_wire_states()
        export = "exported"
    except ValueError:
        export = "rejected"
    arr = ErmArray(16, ErmParams())
    arr.channels[0].command(0, 1.0, STEADY)  # an already-running motor
    arr.advance_to(20_000)
    before = full_state(arr)
    try:
        arr.apply_result(30_000, r)
        applied = "ACCEPTED"
    except ValueError:
        applied = "rejected"
    unchanged = full_state(arr) == before
    ok = export == "rejected" and applied == "rejected" and unchanged
    return ok, f"export {export}; apply_result {applied}; running motor off={arr.channels[0].off}; state unchanged={unchanged}"


def c05_trace_partial_advance():
    arr = ErmArray(2, ErmParams())
    for c in arr.channels:
        c.command(0, 1.0, PatternSpec(kind="pulse", on_ms=60, off_ms=60))
    before = full_state(arr)
    try:
        arr.trace([50_000, 40_000])
        res = "ACCEPTED"
    except (ValueError, TypeError):
        res = "rejected"
    unchanged = full_state(arr) == before
    return res == "rejected" and unchanged, (f"trace {res}; channels at t={arr.channels[0].t_us} us, "
                                             f"{arr.channels[0].omega_rpm:.3f} rpm; state unchanged={unchanged}")


def diag_segments_after_rollback():
    arr = ErmArray(3, ErmParams())
    for c in arr.channels:
        c.command(0, 1.0, PatternSpec(kind="pulse", on_ms=10, off_ms=10))
    seg_before = [c.segments for c in arr.channels]
    # injected at _step, the analytic primitive present in every version (the array's channel entry point changed in
    # Phase 4A.4: it now runs the channels' private execution path)
    def boom(*a, **k):
        raise RuntimeError("injected failure after channels 0 and 1 advanced")

    arr.channels[2]._step = boom
    try:
        arr.advance_to(100_000)
    except RuntimeError:
        pass
    del arr.channels[2]._step
    same = [c.segments for c in arr.channels] == seg_before
    return same, f"segments before {seg_before}, after rolled-back failure {[c.segments for c in arr.channels]}"


def provenance_erased():
    src, inp = inputs_from_arrays(4, 4, [0.1] * 16, [None] * 16, "motion_raw_px", "repro")
    r = classify_inputs(src, 4, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_EDGE_ONLY)
    d = json.loads(r.model_dump_json())
    d["patches"][0]["unavailable_reasons"] = []  # motion is still missing, the reason is erased
    try:
        TactileFrameResult.model_validate(d)
        return False, "ACCEPTED a missing motion value with its unavailability reason erased"
    except Exception as e:
        return True, f"rejected ({type(e).__name__})"


def nested_config_copy():
    m = P.EXAMPLE_NINE_STATE_MAPPING
    bad = MappingEntry.model_construct(wire_state=99, off=False, intensity_level=0, pattern="steady")
    try:
        c = m.model_copy(update={"entries": {**m.entries, "e1_m1": bad}})
        return False, f"ACCEPTED a copy holding wire_state {c.entries['e1_m1'].wire_state}"
    except Exception as e:
        return True, f"rejected ({type(e).__name__})"


if __name__ == "__main__":
    for name, fn in (("C-04 non-exportable result drives motors", c04_partial_mapping_drives_motors),
                     ("C-05 rejected trace partially advances", c05_trace_partial_advance),
                     ("Diagnostic segments counter after rollback", diag_segments_after_rollback),
                     ("Deserialization erases an unavailability reason", provenance_erased),
                     ("Copy keeps an unvalidated nested entry", nested_config_copy)):
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
