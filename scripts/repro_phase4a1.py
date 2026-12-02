"""Phase 4A.1 reproductions of Codex's P1 findings on d5e1095 (tactile components; no native host needed).

Each case builds the malformed input the way Codex did (by constructing configs or by editing a dumped, valid result)
so the same script runs against the reviewed baseline and the remediation. A case PASSES when the malformed data is
rejected (or the conflict is impossible) and nothing invalid is exported or applied.
Run:  PYTHONPATH=backend python scripts/repro_phase4a1.py
"""
import numpy as np

from medt_sim.contracts import SimulatorConfig
from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_feature_frame, classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import (ExperimentalMapping, LegacyMapping, MappingEntry, PatternSpec,
                                        TactileFrameResult)
from medt_sim.tactile.erm import ErmArray, ErmParams
from medt_sim.vision.pipeline import FeaturePipeline


def rejected(fn):
    try:
        out = fn()
    except Exception as e:
        return True, f"rejected ({type(e).__name__})"
    return False, f"ACCEPTED -> {out}"


def frame(grid):
    p = FeaturePipeline(SimulatorConfig.model_validate({"grid": {"mode": grid}}), "s")
    img = np.random.default_rng(3).integers(0, 256, (240, 320, 3), dtype=np.uint8)
    f = None
    for i in range(2):
        f = p.process(np.roll(img, 3 * i, axis=1), frame_id=i, source_kind="synthetic", source_index=i,
                      source_time_s=i / 30, capture_ns=i).features
    return f


def legacy_result():
    src, inp = inputs_from_arrays(4, 4, [i / 16 * 0.3 for i in range(16)], [i * 1.2 for i in range(16)],
                                  "motion_raw_px", "repro")
    return classify_inputs(src, 4, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE,
                           P.EXAMPLE_NINE_STATE_MAPPING, P.EXAMPLE_LEGACY_TABLE)


def c01():
    steady = PatternSpec(kind="continuous")
    return rejected(lambda: ExperimentalMapping(
        name="x", intensity_duty=(1.0,), patterns={"steady": steady},
        entries={"a": MappingEntry(wire_state=15, off=True),
                 "b": MappingEntry(wire_state=15, intensity_level=0, pattern="steady")}).name)


def c02a():
    f = frame("6x4")
    sliced = f.model_copy(update={"patches": f.patches[:16], "grid_rows": 4})  # grid_mode stays "6x4"
    return rejected(lambda: classify_feature_frame(sliced, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE,
                                                   legacy=P.EXAMPLE_LEGACY_TABLE).legacy_wire_states())


def c02b():
    good = legacy_result()
    d = good.model_dump()
    d["patches"] = list(reversed(d["patches"]))

    def apply():
        r = TactileFrameResult.model_validate(d)
        arr = ErmArray(16, ErmParams())
        arr.apply_result(0, r)
        got = [c.duty for c in arr.channels]
        want = [p.experimental.duty for p in good.patches]
        return "channel 15 got patch 0's command" if got != want else "applied correctly"
    ok, msg = rejected(apply)
    return ok or msg.endswith("applied correctly"), msg


def c02c():
    d = legacy_result().model_dump()
    d["patches"] = d["patches"][:1]
    return rejected(lambda: TactileFrameResult.model_validate(d).legacy_wire_states())


def c03a():
    legacy = LegacyMapping(name="m", entries={f"e{e}_m{m}": (e << 2) | m for e in range(3) for m in range(3)})

    def run():
        legacy.entries["e0_m0"] = 15  # mutate the validated, "frozen" mapping
        src, inp = inputs_from_arrays(4, 4, [0.0] * 16, [0.0] * 16, "motion_raw_px", "repro")
        r = classify_inputs(src, 4, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE, legacy=legacy)
        return r.legacy_wire_states()
    return rejected(run)


def c03b():
    d = legacy_result().model_dump()
    d["patches"][0]["legacy_state"] = 15
    return rejected(lambda: TactileFrameResult.model_validate(d).legacy_wire_states())


def c03_ids():
    a = LegacyMapping(name="m", entries={"x": 0, "y": 5})
    b = LegacyMapping(name="m", entries={"y": 5, "x": 0})
    same = a.config_id() == b.config_id()
    return same, f"insertion-order ids equal={same}"


if __name__ == "__main__":
    for name, fn in (("C-01 off and full drive share wire state 15", c01),
                     ("C-02A 6x4 frame sliced to 16 with grid_rows=4", c02a),
                     ("C-02B reversed patch records drive motors", c02b),
                     ("C-02C one-patch 4x4 result exported", c02c),
                     ("C-03A mutated legacy mapping exports state 15", c03a),
                     ("C-03B deserialized legacy_state=15 exported", c03b),
                     ("C-03 semantically equal mappings, different insertion order", c03_ids)):
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
