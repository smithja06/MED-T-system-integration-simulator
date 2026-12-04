"""Phase 5A: process resource sampling (psutil). Desktop only; Phase 5B adds container / cgroup measurements.

Boundary: the backend process (all its threads: vision, coordinator, comms, publisher, HTTP server) and, separately,
native firmware host child processes (``medt_fw_host``). The browser is NOT measured. Whole-host utilization is never
labelled as pipeline utilization. CPU convention: see ``stats.CPU_CONVENTION``.
"""
from __future__ import annotations

import os
import platform
import sys
import time
from typing import Optional

import cv2
import numpy as np

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

from ..telemetry import provenance

NATIVE_NAME = "medt_fw_host"


class ResourceMonitor:
    def __init__(self):
        self.available = psutil is not None
        self.logical_cpus = os.cpu_count() or 1
        self._proc = psutil.Process(os.getpid()) if self.available else None
        self._children: dict[int, "psutil.Process"] = {}
        if self._proc:
            self._proc.cpu_percent(None)

    def _native(self) -> list:
        if not self._proc:
            return []
        out = []
        try:
            for c in self._proc.children(recursive=True):
                try:
                    if NATIVE_NAME in c.name().lower():
                        out.append(c)
                except (psutil.Error, OSError):
                    pass
        except (psutil.Error, OSError):
            pass
        return out

    def sample(self) -> dict:
        """One sample. ``cpu_pct_one_cpu`` covers the interval since the previous ``sample()`` of this monitor."""
        t = time.perf_counter_ns()
        if not self._proc:
            return {"t_ns": t, "available": False}
        try:
            with self._proc.oneshot():
                cpu = self._proc.cpu_percent(None)
                rss = self._proc.memory_info().rss / 2**20
                threads = self._proc.num_threads()
        except (psutil.Error, OSError):
            return {"t_ns": t, "available": False}
        n_cpu, n_rss, n_count, fresh = 0.0, 0.0, 0, False
        seen = set()
        for c in self._native():
            pid = c.pid
            seen.add(pid)
            p = self._children.get(pid)
            try:
                if p is None:
                    p = self._children[pid] = c
                    p.cpu_percent(None)  # first call has no interval: not a measurement
                    fresh = True
                else:
                    n_cpu += p.cpu_percent(None)
                n_rss += p.memory_info().rss / 2**20
                n_count += 1
            except (psutil.Error, OSError):
                pass
        for pid in list(self._children):
            if pid not in seen:
                del self._children[pid]
        return {"t_ns": t, "available": True, "cpu_pct_one_cpu": round(cpu, 2),
                "cpu_equivalents": round(cpu / 100, 4), "cpu_pct_host": round(cpu / self.logical_cpus, 2),
                "rss_mb": round(rss, 2), "threads": threads, "native_processes": n_count,
                "native_cpu_pct_one_cpu": None if (fresh or n_count == 0) else round(n_cpu, 2),
                "native_rss_mb": round(n_rss, 2) if n_count else None}

    def cpu_times(self) -> dict:
        """Cumulative CPU seconds (user + system) of the backend process and of each native child (by pid)."""
        if not self._proc:
            return {"available": False}
        try:
            ct = self._proc.cpu_times()
            backend = ct.user + ct.system
            rss = self._proc.memory_info().rss / 2**20
        except (psutil.Error, OSError):
            return {"available": False}
        native = {}
        for c in self._native():
            try:
                t = c.cpu_times()
                native[c.pid] = t.user + t.system
            except (psutil.Error, OSError):
                pass
        return {"available": True, "t_ns": time.perf_counter_ns(), "backend_cpu_s": backend, "native_cpu_s": native,
                "rss_mb": round(rss, 2)}


def cpu_from_times(a: dict, b: dict) -> dict:
    """Average CPU over [a, b] from cumulative CPU seconds (independent of the periodic sampler)."""
    if not (a.get("available") and b.get("available")):
        return {"available": False}
    dt = (b["t_ns"] - a["t_ns"]) / 1e9
    if dt <= 0:
        return {"available": False}
    n = os.cpu_count() or 1
    be = (b["backend_cpu_s"] - a["backend_cpu_s"]) / dt * 100
    common = set(a["native_cpu_s"]) & set(b["native_cpu_s"])  # only children alive for the whole window
    nat = sum(b["native_cpu_s"][p] - a["native_cpu_s"][p] for p in common) / dt * 100 if common else None
    return {"available": True, "window_s": round(dt, 3), "backend_cpu_pct_one_cpu": round(be, 2),
            "backend_cpu_equivalents": round(be / 100, 4), "backend_cpu_pct_host": round(be / n, 2),
            "native_cpu_pct_one_cpu": None if nat is None else round(nat, 2),
            "rss_mb_start": a["rss_mb"], "rss_mb_end": b["rss_mb"]}


def environment() -> dict:
    """Host and runtime metadata for experiment records (no user names, paths or network identity)."""
    prov = provenance()
    mem = None
    if psutil is not None:
        try:
            mem = round(psutil.virtual_memory().total / 2**30, 2)
        except (psutil.Error, OSError):
            pass
    import fastapi
    import pydantic
    return {"measurement_class": "desktop_measured", "host_platform": prov.host_platform, "host_cpu": prov.host_cpu,
            "logical_cpus": os.cpu_count(), "physical_cpus": psutil.cpu_count(logical=False) if psutil else None,
            "host_memory_gb": mem, "os": platform.system(), "os_release": platform.release(),
            "architecture": platform.machine(), "python": platform.python_version(),
            "python_implementation": sys.implementation.name, "opencv": cv2.__version__,
            "opencv_threads": cv2.getNumThreads(), "numpy": np.__version__, "pydantic": pydantic.VERSION,
            "fastapi": fastapi.__version__, "psutil": psutil.__version__ if psutil else None,
            "note": "Desktop measurement on this host. NOT Raspberry Pi CM4 performance (no CM4 model exists; "
                    "Phase 5B adds container resource limits)."}
