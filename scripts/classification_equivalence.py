"""Classification output-equivalence check (Phase 5C). Run from the repository root with PYTHONPATH=backend.

  python scripts/classification_equivalence.py capture <features.jsonl>
      vision features for 2 grids x 6 scene/compensation cases x 40 frames, captured ONCE
      (DIS is not bit-reproducible between runs, TD-30, so features are captured, never recomputed)
  python scripts/classification_equivalence.py classify <features.jsonl> <out.json>
      replay the identical features through Workload.compute (classification, export, V1) under
      2 profiles x 4 strategies x 2 unavailable policies

Compare two <out.json> files (before / after a change) for equality. Keep outputs out of Git.

Per configuration: SHA-256 over every frame's full classification result JSON (all identities, provenance and
reasons), wire states, non-actionable reason and V1 bytes; plus counts and the packet digest."""
import hashlib
import itertools
import json
import sys
from types import SimpleNamespace
from medt_sim.contracts import FeatureFrame
from medt_sim.perf.embedded import EmbeddedSpec, Workload, _open_source

N = 40
SCENES = [(s, "none") for s in ("uniform", "static_shapes", "translating_object", "global_translation")] + \
         [(s, "homography_orb") for s in ("translating_object", "global_translation")]
GRID = {"experimental24": (6, 4), "legacy16": (4, 4)}

if sys.argv[1] == "capture":
    with open(sys.argv[2], "w") as fh:
        for prof, (scene, comp) in itertools.product(GRID, SCENES):
            spec = EmbeddedSpec(mode="throughput", profile=prof, scene=scene, compensation=comp, warmup_frames=0,
                                measure_frames=N, cv_threads=1)
            w = Workload(spec)
            src = _open_source(spec, w.vision)
            for i in range(N):
                fr = src.read()
                f = w.pipeline.process(fr.image_bgr, frame_id=i, source_kind="synthetic", source_index=fr.source_index,
                                       source_time_s=fr.source_time_s, time_basis=fr.time_basis, capture_ns=0).features
                fh.write(json.dumps({"profile": prof, "scene": scene, "comp": comp, "i": i,
                                     "image_sha": hashlib.sha256(fr.image_bgr.tobytes()).hexdigest()[:16],
                                     "f": f.model_dump_json()}) + "\n")
            src.close()
    sys.exit(0)

feats: dict = {}
for line in open(sys.argv[2]):
    d = json.loads(line)
    feats.setdefault((d["profile"], d["scene"], d["comp"]), []).append(FeatureFrame.model_validate_json(d["f"]))
out = {}
for prof, strat, pol in itertools.product(GRID, ["combined_table", "combined_weighted", "edge_only", "motion_only"],
                                          ["no_command", "mapping"]):
    for scene, comp in SCENES:
        frames = feats[(prof, scene, comp)]
        w = Workload(EmbeddedSpec(mode="throughput", profile=prof, strategy=strat, unavailable_policy=pol,
                                  scene=scene, compensation=comp, cv_threads=1))
        it = iter(frames)
        w.pipeline = SimpleNamespace(process=lambda *a, **k: SimpleNamespace(features=next(it)))  # vision replayed
        h, n_act = hashlib.sha256(), 0
        for i, f in enumerate(frames):
            fake = SimpleNamespace(image_bgr=None, source_index=i, source_time_s=0.0, time_basis=None)  # unused
            rec = w.compute(fake, i, 0)
            _, _, _, result, states, reason, wire, _ = rec
            w.commit(rec[:7] + ((0, 0, 0, 0, 0),), True, None)
            h.update(json.dumps({"result": result.model_dump_json() if result is not None else None,
                                 "states": list(states) if states is not None else None, "reason": reason,
                                 "wire": wire.hex() if wire is not None else None}, sort_keys=True).encode())
            n_act += states is not None
        out["|".join((prof, strat, pol, scene, comp))] = {"sha256": h.hexdigest(), "actionable": n_act,
                                                          "not_actionable": len(frames) - n_act,
                                                          "packets_sha256": w.digest.hexdigest()}
json.dump(out, open(sys.argv[3], "w"), indent=1)
print(len(out), "configurations;", sum(len(v) for v in feats.values()), "feature frames;",
      sum(v["actionable"] for v in out.values()), "actionable /", sum(v["not_actionable"] for v in out.values()),
      "not actionable")
