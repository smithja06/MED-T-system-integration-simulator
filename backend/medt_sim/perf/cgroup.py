"""Phase 5B: kernel-observed cgroup v2 limits and counters (read-only file parsing, no Docker access).

Used INSIDE a container (the workload records what the kernel enforces on its own cgroup) and by the host-side
controller to parse the same files read through ``docker exec``. Nothing is inferred: a file that is absent or
unreadable is reported as ``None`` with the reason in ``unavailable``. ``os.cpu_count()`` is NOT a CPU limit; the
effective CPU capacity is ``cpu.max`` quota / period, and affinity (cpuset) is reported separately.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

CGROUP_ROOT = Path("/sys/fs/cgroup")
LIMIT_FILES = ("cpu.max", "memory.max", "memory.swap.max", "cpuset.cpus.effective", "pids.max", "memory.high")
COUNTER_FILES = ("cpu.stat", "memory.current", "memory.peak", "memory.events", "memory.swap.current",
                 "pids.current", "memory.stat")


def _num(v: str) -> Optional[int]:
    v = v.strip()
    return None if v == "max" else int(v)


def parse_cpu_max(text: str) -> dict:
    quota, period = text.split()[:2]
    q, p = _num(quota), int(period)
    return {"quota_us": q, "period_us": p, "cpu_equivalents": round(q / p, 4) if q is not None else None}


def parse_kv(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2:
            out[parts[0]] = int(parts[1])
    return out


def cpuset_count(spec: str) -> Optional[int]:
    spec = spec.strip()
    if not spec:
        return None
    n = 0
    for part in spec.split(","):
        a, _, b = part.partition("-")
        n += (int(b) - int(a) + 1) if b else 1
    return n


def parse(files: dict[str, Optional[str]]) -> dict:
    """Parse raw cgroup file contents ({name: text or None}) into limits + counters."""
    lim: dict = {"cgroup_version": None, "unavailable": []}
    if files.get("cgroup.controllers") is not None or files.get("cpu.max") is not None:
        lim["cgroup_version"] = 2
    t = files.get("cpu.max")
    lim["cpu"] = parse_cpu_max(t) if t else None
    t = files.get("memory.max")
    lim["memory_max_bytes"] = _num(t) if t else None
    t = files.get("memory.high")
    lim["memory_high_bytes"] = _num(t) if t else None
    t = files.get("memory.swap.max")
    lim["memory_swap_max_bytes"] = _num(t) if t else None
    t = files.get("cpuset.cpus.effective")
    lim["cpuset_effective"] = t.strip() if t else None
    lim["cpuset_cpu_count"] = cpuset_count(t) if t else None
    t = files.get("pids.max")
    lim["pids_max"] = _num(t) if t else None
    cnt: dict = {}
    t = files.get("cpu.stat")
    cnt["cpu_stat"] = parse_kv(t) if t else None
    for name, key in (("memory.current", "memory_current_bytes"), ("memory.peak", "memory_peak_bytes"),
                      ("memory.swap.current", "memory_swap_current_bytes"), ("pids.current", "pids_current")):
        t = files.get(name)
        cnt[key] = int(t.strip()) if t else None
    t = files.get("memory.events")
    cnt["memory_events"] = parse_kv(t) if t else None
    t = files.get("memory.stat")
    if t:
        st = parse_kv(t)
        cnt["memory_stat"] = {k: st.get(k) for k in ("anon", "file", "kernel", "sock", "shmem", "file_mapped")}
    else:
        cnt["memory_stat"] = None
    for name in (*LIMIT_FILES, *COUNTER_FILES):
        if files.get(name) is None:
            lim["unavailable"].append(name)
    return {"limits": lim, "counters": cnt}


def read_own(root: Path = CGROUP_ROOT) -> dict:
    """Read this process's cgroup v2 files (inside a container with a private cgroup namespace this is the container
    cgroup). Returns parse() output plus where it was read from."""
    files: dict[str, Optional[str]] = {}
    for name in ("cgroup.controllers", *LIMIT_FILES, *COUNTER_FILES):
        try:
            files[name] = (root / name).read_text()
        except OSError:
            files[name] = None
    out = parse(files)
    out["source"] = str(root) if files.get("cgroup.controllers") is not None else None
    try:
        out["affinity_cpus"] = len(os.sched_getaffinity(0))  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        out["affinity_cpus"] = None
    out["os_cpu_count"] = os.cpu_count()  # NOT a limit: reported only to show the difference
    return out
