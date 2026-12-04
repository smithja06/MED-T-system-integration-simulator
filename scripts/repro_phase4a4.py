"""Phase 4A.4 reproductions of Codex's findings on b88a744 (tactile components only).

A case PASSES when the invalid input is rejected before it becomes actionable motor state (or the failure leaves the
committed state unchanged). Uses only methods present before and after the fix.
Run:  PYTHONPATH=backend python scripts/repro_phase4a4.py
"""
import math

from medt_sim.tactile import erm as E
from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import PatternSpec
from medt_sim.tactile.erm import ErmArray, ErmChannel, ErmParams

STEADY = PatternSpec(kind="continuous")


def state(c):
    return (c.t_us, c.omega_rpm, c.duty, c.off, c.pattern, c.pattern_t0_us, c.command_t_us, c.segments)


def a_infinite_params(kind):
    bad = ErmParams.model_construct(omega_max_rpm=float("inf"))
    try:
        if kind == "array":
            arr = ErmArray(16, bad)
            arr.apply_wire_states(0, [4] * 16, P.EXAMPLE_NINE_STATE_MAPPING)
            arr.advance_to(25_000)
            snap = arr.snapshot()
        else:
            ch = ErmChannel(bad)
            ch.command(0, 1.0, STEADY)
            ch.advance_to(25_000)
            snap = [ch.sample()]
    except (TypeError, ValueError) as e:
        return True, f"rejected ({type(e).__name__})"
    nonfinite = sum(1 for s in snap if not (math.isfinite(s["omega_rpm"]) and math.isfinite(s["amplitude_proxy"])))
    return False, f"ACCEPTED; advance to 25 ms reported non-finite speed/amplitude on {nonfinite}/{len(snap)} channel(s)"


def b_zero_period_pulse():
    ch = ErmChannel(ErmParams())
    ch.command(0, 0.5, STEADY)
    ch.advance_to(10_000)
    before = state(ch)
    bad = PatternSpec.model_construct(kind="pulse", on_ms=0, off_ms=0)
    try:
        ch.command(20_000, 1.0, bad)
        cmd = "ACCEPTED"
    except (TypeError, ValueError) as e:
        cmd = f"rejected ({type(e).__name__})"
    unchanged = state(ch) == before
    try:
        ch.advance_to(30_000)
        later = "next advance ok"
    except Exception as e:
        later = f"next advance raised {type(e).__name__}"
    return cmd.startswith("rejected") and unchanged and later == "next advance ok", \
        f"command: {cmd}; state unchanged: {unchanged}; {later}"


class Boom(RuntimeError):
    pass


def _fault_after_first_segment(ch):
    real, calls = ch._step, [0]

    def step(dt, target):
        calls[0] += 1
        if calls[0] == 2:
            raise Boom("injected failure in the second segment")
        return real(dt, target)
    ch._step = step


def f_standalone_advance_rollback():
    ch, control = ErmChannel(ErmParams()), ErmChannel(ErmParams())
    pulse = PatternSpec(kind="pulse", on_ms=10, off_ms=10)
    for c in (ch, control):
        c.command(0, 1.0, pulse)
    before = state(ch)
    _fault_after_first_segment(ch)
    try:
        ch.advance_to(30_000)
    except Boom:
        pass
    del ch._step
    after = state(ch)
    restored = after == before
    ch.advance_to(100_000)
    control.advance_to(100_000)
    same = state(ch) == state(control)
    return restored and same, (f"restored: {restored} (time after the failure {after[0]} us, committed segments "
                               f"{after[7]}; before {before[0]} us, {before[7]}); future equals control: {same}")


def g_standalone_command_rollback():
    ch, control = ErmChannel(ErmParams()), ErmChannel(ErmParams())
    pulse = PatternSpec(kind="pulse", on_ms=10, off_ms=10)
    for c in (ch, control):
        c.command(0, 1.0, pulse)
    before = state(ch)
    _fault_after_first_segment(ch)
    try:
        ch.command(30_000, 0.5, STEADY)
    except Boom:
        pass
    del ch._step
    restored = state(ch) == before
    for c in (ch, control):
        c.command(40_000, 0.5, STEADY)
        c.advance_to(100_000)
    same = state(ch) == state(control)
    return restored and same, f"restored: {restored}; future equals control: {same}"


def h_oversized_range():
    arr = ErmArray(4, ErmParams())
    out = []
    for r in (range(0, ErmArray.MAX_TRACE_POINTS + 1), range(0, 2**70)):
        try:
            arr.trace(r)
            out.append("ACCEPTED")
        except ValueError as e:
            out.append("rejected (ValueError)" if "MAX_TRACE_POINTS" in str(e) else f"ValueError: {e}")
        except Exception as e:
            out.append(f"raw {type(e).__name__}")
    ok = all(o == "rejected (ValueError)" for o in out) and arr.t_us == 0
    return ok, f"len 100001: {out[0]}; len 2**70: {out[1]}"


def i_missing_diagnostic():
    edge, motion = [0.0] * 16, [0.0] * 16
    for i in range(10):
        edge[i] = float("nan")  # ten unavailable patches; the mapping has no unavailable command
    src, inp = inputs_from_arrays(4, 4, edge, motion, "motion_raw_px", "repro")
    m = P.EXAMPLE_NINE_STATE_MAPPING.model_copy(update={"unavailable": None})
    r = classify_inputs(src, 4, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE, m)
    try:
        r.experimental_wire_states()
        return False, "exported"
    except ValueError as e:
        msg = str(e)
    missing = [p.patch_id for p in r.patches if p.experimental is None]
    named = [pid for pid in missing if f"patch {pid}:" in msg]
    return len(named) == len(missing), f"{len(missing)} missing, {len(named)} named in the diagnostic"


if __name__ == "__main__":
    for name, fn in (("A infinite omega_max via model_construct -> ErmArray", lambda: a_infinite_params("array")),
                     ("A infinite omega_max via model_construct -> ErmChannel", lambda: a_infinite_params("channel")),
                     ("B zero-period pulse via ErmChannel.command", b_zero_period_pulse),
                     ("F standalone advance_to failure after the first segment", f_standalone_advance_rollback),
                     ("G standalone command failure during command-time advance", g_standalone_command_rollback),
                     ("H oversized trace range", h_oversized_range),
                     ("I complete missing-command diagnostic", i_missing_diagnostic)):
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
