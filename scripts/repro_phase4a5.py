"""Phase 4A.5 reproductions of Codex's finding on 771a115 (tactile components only).

A non-boolean ``off`` value ("yes", 1) is coerced to True by the command / mapping models and then switches an
already-running motor off through the four application routes. A case PASSES when the malformed command is rejected
and the motor state (time, speed, drive, off, pattern, phase, expiry, segments) is unchanged.
Run:  PYTHONPATH=backend python scripts/repro_phase4a5.py
"""
import warnings

from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import ExperimentalMapping, MappingEntry, PatternSpec, TactileCommand
from medt_sim.tactile.erm import ErmArray, ErmChannel, ErmParams

P60 = PatternSpec(kind="pulse", on_ms=60, off_ms=60)
FULL = P.EXAMPLE_NINE_STATE_MAPPING


def running_channel():
    c = ErmChannel(ErmParams(command_timeout_us=300_000))
    c.command(0, 1.0, P60)
    c.advance_to(70_000)
    return c


def running_array(n=16):
    a = ErmArray(n, ErmParams(command_timeout_us=300_000))
    for c in a.channels:
        c.command(0, 1.0, P60)
    a.advance_to(70_000)
    return a


def state(x):
    chans = x.channels if isinstance(x, ErmArray) else [x]
    return [c._snapshot() for c in chans]


def bad_off_command(value):
    return TactileCommand.model_construct(category="c", wire_state=15, off=value, intensity_level=None, duty=0.0,
                                          pattern=None, pattern_spec=None)


def attempt(target, op):
    before = state(target)
    try:
        op()
        res = "ACCEPTED"
    except (TypeError, ValueError) as e:
        res = f"rejected ({type(e).__name__})"
    after = state(target)
    c0 = (target.channels[0] if isinstance(target, ErmArray) else target)
    return res, before == after, f"t={c0.t_us} off={c0.off} duty={c0.duty}"


def route_channel_apply():
    out = []
    for v in ("yes", 1):
        c = running_channel()
        res, same, desc = attempt(c, lambda: c.apply(100_000, bad_off_command(v)))
        out.append((res.startswith("rejected") and same, f"off={v!r}: {res}, state unchanged {same} ({desc})"))
    return all(o for o, _ in out), "; ".join(d for _, d in out)


def route_array_apply():
    out = []
    for v in ("yes", 1):
        a = running_array()
        res, same, desc = attempt(a, lambda: a.apply(100_000, [bad_off_command(v)] * 16))
        out.append((res.startswith("rejected") and same, f"off={v!r}: {res}, state unchanged {same} ({desc})"))
    return all(o for o, _ in out), "; ".join(d for _, d in out)


def route_apply_result():
    src, inp = inputs_from_arrays(4, 4, [0.0] * 16, [0.0] * 16, "motion_raw_px", "repro")  # every patch -> e0_m0 (off)
    r = classify_inputs(src, 4, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE, FULL)
    out = []
    for v in ("yes", 1):
        bad = r.model_construct(**{**vars(r), "patches": tuple(
            p.model_construct(**{**vars(p), "experimental": TactileCommand.model_construct(
                **{**vars(p.experimental), "off": v})}) for p in r.patches)})
        a = running_array()
        res, same, desc = attempt(a, lambda: a.apply_result(100_000, bad))
        out.append((res.startswith("rejected") and same, f"off={v!r}: {res}, state unchanged {same} ({desc})"))
    return all(o for o, _ in out), "; ".join(d for _, d in out)


def route_apply_wire_states():
    out = []
    for v in ("yes", 1):
        entries = dict(FULL.entries)
        entries["e0_m0"] = MappingEntry.model_construct(wire_state=15, off=v, intensity_level=None, pattern=None)
        m = ExperimentalMapping.model_construct(**{**vars(FULL), "entries": entries})
        a = running_array()
        res, same, desc = attempt(a, lambda: a.apply_wire_states(100_000, [15] * 16, m))
        out.append((res.startswith("rejected") and same, f"off={v!r}: {res}, state unchanged {same} ({desc})"))
    return all(o for o, _ in out), "; ".join(d for _, d in out)


def model_coercion():
    found = []
    for name, build in (("TactileCommand", lambda v: TactileCommand(category="c", wire_state=15, off=v,
                                                                    intensity_level=None, duty=0.0, pattern=None,
                                                                    pattern_spec=None)),
                        ("MappingEntry", lambda v: MappingEntry(wire_state=15, off=v))):
        for v in ("yes", 1):
            try:
                build(v)
                found.append(f"{name}(off={v!r}) ACCEPTED")
            except ValueError:
                pass
    return not found, "; ".join(found) or "all rejected"


if __name__ == "__main__":
    warnings.filterwarnings("ignore", message="Pydantic serializer warnings")  # the malformed values are the point
    for name, fn in (("Model construction coerces off", model_coercion),
                     ("Route 1 ErmChannel.apply", route_channel_apply),
                     ("Route 2 ErmArray.apply", route_array_apply),
                     ("Route 3 ErmArray.apply_result", route_apply_result),
                     ("Route 4 ErmArray.apply_wire_states", route_apply_wire_states)):
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
