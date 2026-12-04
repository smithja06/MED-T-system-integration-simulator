"""Phase 5B measured desktop experiment matrix (bounded, sequential; never concurrent with test suites).

    python scripts/run_phase5b_matrix.py [--groups A,B,C,D,E,F,G,T] [--repeats 2]

Every run goes through the same launcher library as scripts/medt_container.py and writes its own record to
results/constrained/<id>/record.json. The matrix index (group -> run ids) goes to results/constrained/matrix-<ts>.json.
Desktop / container measurements only: nothing here is physical CM4 performance.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from medt_sim.perf import container as C  # noqa: E402
from medt_sim.perf.embedded import EmbeddedSpec  # noqa: E402

OUT = ROOT / "results" / "constrained"
BASE = {"scene": "global_translation", "width": 640, "height": 480, "fps": 30.0, "seed": 1234,
        "profile": "experimental24", "strategy": "combined_table", "process_width": 320, "instrumentation": "full"}
TP = {"mode": "throughput", "warmup_frames": 60, "measure_frames": 1500}
RT = {"mode": "realtime", "warmup_s": 3.0, "measure_s": 20.0}


def emb(api, profile, name, local=False, **kw):
    spec = EmbeddedSpec.model_validate({**BASE, "name": name, **kw}).model_dump()
    if local:
        rec = C.LocalRun(out_root=OUT, name=name, spec=spec).run()
    else:
        p = C.resolve_profile(profile, vm=api.get("/info")) if not isinstance(profile, dict) else profile
        rec = C.ContainerRun(workload="embedded_workload", profile=p, out_root=OUT, name=name, spec=spec, api=api,
                             media_dir=None).run()
    r = (rec.get("workload_result") or {}).get("window") or {}
    print(f"  {name:42s} {rec['status']:22s} rates={json.dumps(r.get('rates', {}))[:150]}", flush=True)
    return rec["id"]


def sim(api, profile, name, run):
    p = C.resolve_profile(profile, vm=api.get("/info"))
    rec = C.ContainerRun(workload="complete_simulator", profile=p, out_root=OUT, name=name,
                         spec={"run": {"name": name, **run}, "port": 18765}, api=api).run()
    print(f"  {name:42s} {rec['status']}", flush=True)
    return rec["id"]


def endurance(api, profile, name, args):
    p = C.resolve_profile(profile, vm=api.get("/info"))
    rec = C.ContainerRun(workload="truncation_endurance", profile=p, out_root=OUT, name=name, spec={"args": args},
                         api=api, deadline_s=1800).run()
    print(f"  {name:42s} {rec['status']} {rec.get('reason') or ''}", flush=True)
    return rec["id"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--groups", default="A,B,C,D,E,F,G,T")
    ap.add_argument("--repeats", type=int, default=2)
    a = ap.parse_args()
    api = C.DockerAPI()
    groups = a.groups.split(",")
    idx: dict = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "base": BASE, "groups": {}}
    R = range(a.repeats)
    if "A" in groups:  # environment comparison: same workload and input, four environments
        print("Group A: environment comparison", flush=True)
        g = idx["groups"]["A"] = []
        for i in R:
            g.append(emb(api, None, f"A-local-throughput-{i}", local=True, **TP))
            g.append(emb(api, "desktop", f"A-container-desktop-throughput-{i}", **TP))
            g.append(emb(api, "cm4_ceiling", f"A-cm4_ceiling-throughput-{i}", **TP))
            g.append(emb(api, "cm4_budget", f"A-cm4_budget-throughput-{i}", **TP))
        g.append(emb(api, None, "A-local-realtime", local=True, **RT))
        g.append(emb(api, "cm4_budget", "A-cm4_budget-realtime", **RT))
    if "B" in groups:  # resource degradation (4 -> 2 -> 1 CPU with their memory budgets) + a resource failure
        print("Group B: resource degradation", flush=True)
        g = idx["groups"]["B"] = []
        for i in R:
            g.append(emb(api, "reduced", f"B-reduced-throughput-{i}", **TP))
            g.append(emb(api, "severe", f"B-severe-throughput-{i}", **TP))
        g.append(emb(api, "severe", "B-severe-realtime-640", **{**RT, "process_width": 640}))
        tiny = C.resolve_profile("custom", cpus=1.0, memory_mib=64, vm=api.get("/info"))
        g.append(emb(api, tiny, "B-custom-1cpu-64MiB-throughput-640", **{**TP, "process_width": 640,
                                                                          "measure_frames": 300}))
    if "C" in groups:  # resolution under one profile
        print("Group C: resolution", flush=True)
        g = idx["groups"]["C"] = []
        for w in (160, 320, 640):
            g.append(emb(api, "cm4_budget", f"C-cm4_budget-w{w}-throughput", **{**TP, "process_width": w,
                                                                                 "measure_frames": 1000}))
    if "D" in groups:  # real-time vs maximum throughput at 640 (the 320 pair is in A)
        print("Group D: real-time vs throughput", flush=True)
        g = idx["groups"]["D"] = []
        g.append(emb(api, "cm4_budget", "D-cm4_budget-w640-realtime", **{**RT, "process_width": 640}))
        g.append(emb(api, "cm4_budget", "D-cm4_budget-w640-throughput", **{**TP, "process_width": 640,
                                                                            "measure_frames": 1000}))
    if "E" in groups:  # instrumentation overhead, repeated
        print("Group E: instrumentation", flush=True)
        g = idx["groups"]["E"] = []
        for i in range(3):
            g.append(emb(api, "cm4_budget", f"E-cm4_budget-full-{i}", **{**TP, "instrumentation": "full"}))
            g.append(emb(api, "cm4_budget", f"E-cm4_budget-reduced-{i}", **{**TP, "instrumentation": "reduced"}))
    if "F" in groups:  # workload boundary: complete simulator container vs embedded workload, same config
        print("Group F: workload boundary", flush=True)
        g = idx["groups"]["F"] = []
        g.append(sim(api, "cm4_budget", "F-cm4_budget-complete-simulator", {
            "warmup_s": 3.0, "measure_s": 20.0, "process_width": 320, "profile": "experimental24",
            "strategy": "combined_table", "instrumentation": "full"}))
        g.append(emb(api, "cm4_budget", "F-cm4_budget-embedded-realtime", **RT))
        g.append(sim(api, "cm4_budget", "F-cm4_budget-complete-simulator-legacy16", {
            "warmup_s": 3.0, "measure_s": 20.0, "process_width": 320, "profile": "legacy16",
            "strategy": "combined_table", "instrumentation": "full"}))
    if "G" in groups:  # existing motion compensation off vs on
        print("Group G: motion compensation", flush=True)
        g = idx["groups"]["G"] = []
        for comp in ("none", "homography_orb"):
            g.append(emb(api, "cm4_budget", f"G-cm4_budget-comp-{comp}", **{**TP, "compensation": comp,
                                                                             "measure_frames": 600}))
    if "T" in groups:  # deliberately faulted: sustained truncation (TD-13), separate from the algorithm workloads
        print("Group T: sustained truncation endurance", flush=True)
        g = idx["groups"]["T"] = []
        g.append(endurance(api, "severe", "T-severe-experimental24-50k",
                           ["--profile", "experimental24", "--packets", "50000", "--checkpoints", "25"]))
        g.append(endurance(api, "severe", "T-severe-legacy16-20k",
                           ["--profile", "legacy16", "--packets", "20000", "--checkpoints", "20"]))
    idx["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    f = OUT / f"matrix-{time.strftime('%Y%m%d-%H%M%S')}.json"
    f.write_text(json.dumps(idx, indent=1), encoding="utf-8")
    print(f"matrix index: {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
