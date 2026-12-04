"""Phase 5A desktop baselines (A-E) and the instrumentation-overhead comparison.

Runs REAL integrated experiments through the Performance Laboratory runner (in-process, the same code the API
uses) and prints a Markdown summary. Results are stored as JSON in ``results/baselines`` (gitignored) unless
``--out`` is given. These are DESKTOP measurements of this host; they are not Raspberry Pi CM4 performance.

    PYTHONPATH=backend python scripts/run_baselines.py [--warmup 2] [--measure 15] [--repeats 3] [--only A,B]

Sustained-truncation runs are deliberately not part of the baselines (TD-13).
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from medt_sim.comms.runtime import CommsEngine  # noqa: E402
from medt_sim.engine import Engine  # noqa: E402
from medt_sim.integration import IntegrationCoordinator  # noqa: E402
from medt_sim.perf.experiments import ExperimentRunner, ResultStore, _get  # noqa: E402
from medt_sim.perf.live import EventBus  # noqa: E402

BASE = {"source_kind": "synthetic", "profile": "experimental24", "process_width": 320, "strategy": "combined_table",
        "send_hz": 20.0, "compensation": "none", "instrumentation": "full"}


def plan(repeats: int) -> list[tuple[str, dict]]:
    out = [("A", {"name": "A synthetic 6x4 combined 20Hz comp-off"}),
           ("B", {"name": "B native legacy 4x4", "profile": "legacy16"})]
    out += [("C", {"name": f"C width {w}", "process_width": w}) for w in (160, 320, 640)]
    out += [("D", {"name": f"D {s}", "strategy": s}) for s in ("edge_only", "motion_only", "combined_table")]
    out += [("E", {"name": f"E compensation {m}", "compensation": m}) for m in ("none", "homography_orb")]
    for i in range(repeats):  # interleaved so drift affects both modes alike
        out += [("O", {"name": f"O full #{i + 1}", "instrumentation": "full"}),
                ("O", {"name": f"O reduced #{i + 1}", "instrumentation": "reduced"})]
    return out


ROW = [("processing fps", "measurement.rates.processing_fps", 1), ("vision mean ms", "measurement.stats.total.mean", 2),
       ("vision p95 ms", "measurement.stats.total.p95", 2), ("classify mean ms", "measurement.stats.classify.mean", 2),
       ("apply Hz", "measurement.rates.apply_hz", 1),
       ("CPU % (1 CPU)", "measurement.resources.cpu_from_cpu_times.backend_cpu_pct_one_cpu", 0),
       ("native CPU %", "measurement.resources.cpu_from_cpu_times.native_cpu_pct_one_cpu", 0),
       ("peak RSS MiB", "measurement.resources.sampled.rss_mb_peak", 0),
       ("superseded", "measurement.counters.superseded_fraction", 3)]


def fmt(v, d):
    return "n/a" if v is None else f"{v:.{d}f}"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--warmup", type=float, default=2.0)
    ap.add_argument("--measure", type=float, default=15.0)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--only", default="")
    ap.add_argument("--out", type=Path, default=ROOT / "results" / "baselines")
    a = ap.parse_args()
    runs = [(g, {**BASE, **spec, "warmup_s": a.warmup, "measure_s": a.measure})
            for g, spec in plan(a.repeats) if not a.only or g in a.only.split(",")]
    engine, comms = Engine(), CommsEngine()
    ic = IntegrationCoordinator(engine, comms)
    bus = EventBus()
    engine.event_sink = ic.event_sink = bus
    runner = ExperimentRunner(engine, comms, ic, bus, ResultStore(a.out, max_results=500))
    results = []
    try:
        ids = runner.enqueue([s for _, s in runs[:10]])
        rest = runs[10:]
        while True:
            time.sleep(0.5)
            st = runner.status()
            if rest and len(st["queue"]) < 5:
                ids += runner.enqueue([s for _, s in rest[:5]])
                rest = rest[5:]
            if st["active"] is None and not st["queue"] and not rest and all(runner.store.get(i) for i in ids):
                break
        results = [(g, runner.store.get(i)) for (g, _), i in zip(runs, ids)]
    finally:
        runner.shutdown()
        ic.shutdown()
        comms.shutdown()
        engine.shutdown()
    env = results[0][1]["environment"]
    print(f"Host: {env['host_cpu']} · {env['logical_cpus']} logical CPUs · {env['os']} {env['os_release']} · "
          f"Python {env['python']} · OpenCV {env['opencv']} ({env['opencv_threads']} threads)")
    print(f"Warm-up {a.warmup} s, measurement {a.measure} s, realtime synthetic playback at 30 fps. DESKTOP, not CM4.\n")
    print("| run | status | measured s | " + " | ".join(h for h, _, _ in ROW) + " |")
    print("|---|---|---|" + "---|" * len(ROW))
    for g, r in results:
        print(f"| {r['name']} | {r['status']} | {fmt(_get(r, 'measurement.elapsed_s'), 2)} | "
              + " | ".join(fmt(_get(r, p), d) for _, p, d in ROW) + " |")
    ov = [r for g, r in results if g == "O"]
    if ov:
        import statistics as stt
        print("\nInstrumentation overhead (mean ± sample std over repeats; no significance claimed):")
        for mode in ("full", "reduced"):
            rs = [r for r in ov if r["spec"]["instrumentation"] == mode]
            for label, p in (("processing fps", "measurement.rates.processing_fps"),
                             ("CPU % (1 CPU)", "measurement.resources.cpu_from_cpu_times.backend_cpu_pct_one_cpu")):
                vs = [_get(r, p) for r in rs if _get(r, p) is not None]
                sd = stt.stdev(vs) if len(vs) > 1 else float("nan")
                print(f"- {mode:7s} {label}: {stt.mean(vs):.2f} ± {sd:.2f} (n={len(vs)}, values {[round(v, 2) for v in vs]})")
    print(f"\nResults: {a.out} ({len(results)} JSON files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
