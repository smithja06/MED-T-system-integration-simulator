"""Phase 4A.6 reproductions of Codex's finding on 5eaa1bd (tactile components only).

pydantic's caller-selected ``strict=False`` (model_validate / model_validate_json) overrides StrictBool, and
model_validate_strings parses "yes" as True: a malformed ``off`` becomes a genuine True and switches an already-running
motor off (30000 -> 73000 us) through the four application routes. A case PASSES when the malformed input is rejected
during deserialization and the motor state (time, speed, drive, off, pattern, phase, expiry, segments) is unchanged.
Run:  PYTHONPATH=backend python scripts/repro_phase4a6.py
"""
import json
import warnings

from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import (ExperimentalMapping, LegacyMapping, MappingEntry, PatternSpec, TactileCommand,
                                        TactileFrameResult, WireCommand)
from medt_sim.tactile.erm import ErmArray, ErmChannel, ErmParams

P60 = PatternSpec(kind="pulse", on_ms=60, off_ms=60)
FULL = P.EXAMPLE_NINE_STATE_MAPPING
T_RUN, T_BAD = 30_000, 73_000
OFF = dict(category="c", wire_state=15, intensity_level=None, duty=0.0, pattern=None, pattern_spec=None)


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


def state(x):
    return [c._snapshot() for c in (x.channels if isinstance(x, ErmArray) else [x])]


def attempt(target, op):
    before = state(target)
    try:
        op()
        res = "ACCEPTED"
    except (TypeError, ValueError) as e:
        res = f"rejected ({type(e).__name__})"
    c0 = target.channels[0] if isinstance(target, ErmArray) else target
    return res.startswith("rejected") and state(target) == before, f"{res}, t={c0.t_us} off={c0.off} duty={c0.duty}"


def off_result_json(value):
    src, inp = inputs_from_arrays(4, 4, [0.0] * 16, [0.0] * 16, "motion_raw_px", "repro")  # every patch -> e0_m0 (off)
    r = classify_inputs(src, 4, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE, FULL)
    d = r.model_dump(mode="json")
    for p in d["patches"]:
        p["experimental"]["off"] = value
    return json.dumps(d)


def mapping_json(value):
    d = FULL.model_dump(mode="json")
    d["entries"]["e0_m0"]["off"] = value
    return json.dumps(d)


def cases():
    out = []
    for v in ("yes", 1):
        out.append((f"TactileCommand.model_validate(strict=False) off={v!r}",
                    lambda v=v: TactileCommand.model_validate({**OFF, "off": v}, strict=False), None))
        out.append((f"WireCommand.model_validate_json(strict=False) off={v!r}",
                    lambda v=v: WireCommand.model_validate_json(json.dumps(
                        {"mapping_id": "m", "categories": ["c"], **{k: OFF[k] for k in ("wire_state", "intensity_level",
                                                                                          "duty", "pattern_spec")},
                         "off": v}), strict=False), None))
    out.append(("MappingEntry.model_validate_strings off='yes'",
                lambda: MappingEntry.model_validate_strings({"wire_state": "15", "off": "yes"}), None))
    out.append(("LegacyMapping entry True (wire-state integer)",
                lambda: LegacyMapping(name="x", entries={"a": True}), None))
    for v in ("yes", 1):
        out.append((f"Route 1 ErmChannel.apply, command from model_validate(strict=False) off={v!r}", None,
                    lambda c, v=v: c.apply(T_BAD, TactileCommand.model_validate({**OFF, "off": v}, strict=False))))
        out.append((f"Route 2 ErmArray.apply, commands from model_validate_json(strict=False) off={v!r}", 16,
                    lambda a, v=v: a.apply(T_BAD, [TactileCommand.model_validate_json(json.dumps({**OFF, "off": v}),
                                                                                     strict=False)] * 16)))
        out.append((f"Route 3 ErmArray.apply_result, result from model_validate_json(strict=False) off={v!r}", 16,
                    lambda a, v=v: a.apply_result(T_BAD, TactileFrameResult.model_validate_json(off_result_json(v),
                                                                                               strict=False))))
        out.append((f"Route 4 ErmArray.apply_wire_states, mapping from model_validate_json(strict=False) off={v!r}", 16,
                    lambda a, v=v: a.apply_wire_states(T_BAD, [15] * 16, ExperimentalMapping.model_validate_json(
                        mapping_json(v), strict=False))))
    return out


if __name__ == "__main__":
    warnings.filterwarnings("ignore", message="Pydantic serializer warnings")
    for name, build, route in cases():
        if route is None:
            try:
                build()
                ok, detail = False, "ACCEPTED (converted)"
            except ValueError as e:
                ok, detail = True, f"rejected ({type(e).__name__})"
        else:
            target = running(build)
            ok, detail = attempt(target, lambda: route(target))
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
