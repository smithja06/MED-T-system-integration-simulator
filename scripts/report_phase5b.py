"""Summarize a Phase 5B matrix (results/constrained/matrix-*.json) as Markdown tables (stdout).

    python scripts/report_phase5b.py [results/constrained/matrix-<ts>.json]

Reads only the stored records. Values that were not measured print as "n/a".
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from medt_sim.perf.constrained import summarize  # noqa: E402

OUT = ROOT / "results" / "constrained"


def g(d, *p):
    for k in p:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def fmt(x, d=1):
    return "n/a" if x is None else (f"{x:.{d}f}" if isinstance(x, (int, float)) else str(x))


def load(rid):
    return json.loads((OUT / rid / "record.json").read_text(encoding="utf-8"))


def stage(rec, name):
    w = rec.get("workload_result") or {}
    if rec.get("workload") == "embedded_workload":
        return g(w, "latency_ms", f"vision.{name}", "p50") if name != "total_ms" else g(w, "latency_ms", "total_ms", "p50")
    return g(w, "measurement", "stats", name, "p50")


def table(rows, cols):
    out = ["| " + " | ".join(c[0] for c in cols) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        out.append("| " + " | ".join(fmt(fn(r), d) for _, fn, d in cols) + " |")
    return "\n".join(out)


def main():
    f = Path(sys.argv[1]) if len(sys.argv) > 1 else max(OUT.glob("matrix-*.json"))
    idx = json.loads(f.read_text(encoding="utf-8"))
    print(f"Matrix {f.name}: {idx['started']} .. {idx.get('finished')}\n")
    base = [("run", lambda r: r[0]["name"], 0), ("status", lambda r: r[0]["status"], 0),
            ("limits", lambda r: {True: "verified", False: "NOT verified", None: "n/a"}[r[1]["limits_verified"]], 0)]
    perf = [("FPS", lambda r: r[1]["fps"], 1), ("proc-only FPS", lambda r: r[1].get("processing_only_fps"), 1),
            ("total p50 ms", lambda r: r[1]["latency_p50_ms"], 2), ("total p95 ms", lambda r: r[1]["latency_p95_ms"], 2),
            ("DIS p50", lambda r: stage(r[0], "dis_flow"), 2), ("Canny p50", lambda r: stage(r[0], "canny"), 2),
            ("CPU eq (cgroup)", lambda r: r[1]["cpu_equivalents"], 2),
            ("CPU eq (process)", lambda r: r[1].get("process_cpu_equivalents"), 2),
            ("% quota", lambda r: None if r[1]["cpu_fraction_of_quota"] is None else 100 * r[1]["cpu_fraction_of_quota"], 1),
            ("throttled %", lambda r: None if r[1]["throttled_fraction"] is None else 100 * r[1]["throttled_fraction"], 1),
            ("mem max MiB", lambda r: r[1]["memory_current_max_mib"], 1),
            ("mem peak MiB", lambda r: r[1]["memory_peak_mib_kernel"], 1),
            ("RSS peak MB", lambda r: r[1].get("process_rss_peak_mb"), 1)]
    for grp, ids in idx["groups"].items():
        rows = []
        for rid in ids:
            rec = load(rid)
            rows.append((rec, summarize(rec)))
        print(f"### Group {grp}\n")
        if grp == "T":
            for rec, _ in rows:
                w = rec.get("workload_result") or {}
                cps = w.get("checkpoints") or []
                print(f"- {rec['name']}: {rec['status']} ({rec.get('reason') or 'all checks passed'}); checks "
                      f"{w.get('checks')}; first/last checkpoint: {cps[:1]} / {cps[-1:]}; recovery "
                      f"{json.dumps(w.get('recovery', {}).get('closing_packet'))[:300]}; cgroup memory peak "
                      f"{fmt(rec['resources'].get('memory_peak_mib_kernel'))} MiB; flags {rec.get('resource_flags')}")
            print()
            continue
        extra = []
        if grp in ("A", "D", "F"):
            extra = [("mode", lambda r: r[1]["benchmark_mode"], 0), ("input FPS", lambda r: r[1].get("input_fps"), 1),
                     ("superseded", lambda r: r[1].get("superseded_fraction"), 3)]
        if grp == "C":
            extra = [("width", lambda r: r[1]["process_width"], 0)]
        print(table(rows, base + extra + perf) + "\n")
        # repeat statistics for throughput groups
        by = {}
        for rec, s in rows:
            key = rec["name"].rsplit("-", 1)[0] if rec["name"][-1].isdigit() else None
            if key and s["fps"] is not None:
                by.setdefault(key, []).append(s["fps"])
        for k, v in by.items():
            if len(v) > 1:
                print(f"- {k}: FPS mean {statistics.mean(v):.1f}, min {min(v):.1f}, max {max(v):.1f} (n={len(v)})")
        print()


if __name__ == "__main__":
    main()
