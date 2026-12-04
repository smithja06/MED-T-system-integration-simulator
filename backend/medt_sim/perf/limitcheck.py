"""Phase 5B: small isolated workloads that demonstrate cgroup enforcement (run INSIDE a constrained container).

    python -m medt_sim.perf.limitcheck cpu --workers 4 --seconds 6 --out result.json
    python -m medt_sim.perf.limitcheck memory --step-mib 16 --max-mib 1024 --out result.json

cpu     N busy worker PROCESSES for S seconds. Reports the kernel's own CPU accounting (``cpu.stat`` usage and
        throttling deltas) over the interval: with N above the quota, CPU equivalents settle at the quota and
        ``nr_throttled`` grows. Host impact is bounded by the container quota and S.
memory  a CHILD process allocates and touches memory in steps until ``--max-mib`` (hard cap 4096) or until it is
        killed. With a memory limit and swap disabled the kernel OOM-kills the child at the limit; the parent records
        the child's signal and the ``memory.events`` deltas (oom, oom_kill, max). The allocation can never exceed the
        container's own limit, so the host is not exhausted.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import signal
import subprocess
import sys
import time

from . import cgroup

CHILD = r"""
import sys, time
step, cap = int(sys.argv[1]), int(sys.argv[2])
blocks, n = [], 0
while n + step <= cap:
    b = bytearray(step * 1024 * 1024)
    b[::4096] = b"\x01" * len(b[::4096])   # touch every page: resident, not just reserved
    blocks.append(b)
    n += step
    print(n, flush=True)
    time.sleep(0.03)
print("cap_reached", flush=True)
"""


def _busy(stop_at: float) -> None:
    x = 0
    while time.monotonic() < stop_at:
        x += 1


def cpu(workers: int, seconds: float) -> dict:
    a = cgroup.read_own()
    t0 = time.monotonic()
    stop_at = t0 + seconds
    ps = [mp.Process(target=_busy, args=(stop_at,)) for _ in range(workers)]
    for p in ps:
        p.start()
    for p in ps:
        p.join()
    el = time.monotonic() - t0
    b = cgroup.read_own()
    sa, sb = a["counters"]["cpu_stat"] or {}, b["counters"]["cpu_stat"] or {}
    used = (sb.get("usage_usec", 0) - sa.get("usage_usec", 0)) / 1e6
    lim = b["limits"]["cpu"] or {}
    return {"check": "cpu", "workers": workers, "seconds": seconds, "elapsed_s": round(el, 3),
            "cgroup_cpu_s": round(used, 3), "cpu_equivalents": round(used / el, 3) if el else None,
            "quota_cpu_equivalents": lim.get("cpu_equivalents"),
            "nr_periods": sb.get("nr_periods", 0) - sa.get("nr_periods", 0),
            "nr_throttled": sb.get("nr_throttled", 0) - sa.get("nr_throttled", 0),
            "throttled_s": round((sb.get("throttled_usec", 0) - sa.get("throttled_usec", 0)) / 1e6, 3),
            "limits": b["limits"], "os_cpu_count_not_a_limit": os.cpu_count()}


def memory(step_mib: int, max_mib: int) -> dict:
    max_mib = min(max_mib, 4096)
    a = cgroup.read_own()
    t0 = time.monotonic()
    p = subprocess.Popen([sys.executable, "-c", CHILD, str(step_mib), str(max_mib)], stdout=subprocess.PIPE, text=True)
    last, cap = 0, False
    for line in p.stdout:
        line = line.strip()
        if line == "cap_reached":
            cap = True
        elif line.isdigit():
            last = int(line)
    rc = p.wait(timeout=120)
    b = cgroup.read_own()
    ea, eb = a["counters"]["memory_events"] or {}, b["counters"]["memory_events"] or {}
    return {"check": "memory", "step_mib": step_mib, "max_mib": max_mib, "elapsed_s": round(time.monotonic() - t0, 3),
            "child_exit": rc, "child_signal": -rc if rc < 0 else None,
            "child_killed_by_sigkill": rc == -signal.SIGKILL, "last_reported_mib": last, "cap_reached": cap,
            "memory_events_delta": {k: eb.get(k, 0) - ea.get(k, 0) for k in sorted(set(ea) | set(eb))},
            "memory_peak_bytes": b["counters"]["memory_peak_bytes"], "limits": b["limits"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="medt_sim.perf.limitcheck")
    sub = ap.add_subparsers(dest="check", required=True)
    c = sub.add_parser("cpu")
    c.add_argument("--workers", type=int, default=4)
    c.add_argument("--seconds", type=float, default=6.0)
    m = sub.add_parser("memory")
    m.add_argument("--step-mib", type=int, default=16)
    m.add_argument("--max-mib", type=int, default=1024)
    for p in (c, m):
        p.add_argument("--out")
    a = ap.parse_args(argv)
    print("MEDT_PHASE measure_start", file=sys.stderr, flush=True)
    res = cpu(min(a.workers, 64), min(a.seconds, 60)) if a.check == "cpu" else memory(a.step_mib, a.max_mib)
    print("MEDT_PHASE measure_end", file=sys.stderr, flush=True)
    res.update(status="completed", reason=None, cgroup_end=cgroup.read_own())
    text = json.dumps(res, indent=1)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
