"""Measured performance telemetry (simulator-specific). No values are synthesised."""
from __future__ import annotations

import os
import platform
import sys
import threading
import time
from collections import deque
from typing import Optional

import cv2
import numpy as np

from .contracts import MeasurementProvenance, StatSummary

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

WINDOW_S = 10.0
RATE_WINDOW_S = 2.0


class RollingStat:
    def __init__(self, window_s: float = WINDOW_S, maxlen: int = 4096):
        self.window_ns = int(window_s * 1e9)
        self._d: deque[tuple[int, float]] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def add(self, value: float, t_ns: Optional[int] = None) -> None:
        with self._lock:
            self._d.append((t_ns if t_ns is not None else time.perf_counter_ns(), float(value)))

    def summary(self, now_ns: Optional[int] = None) -> StatSummary:
        now_ns = now_ns or time.perf_counter_ns()
        with self._lock:
            vals = [v for t, v in self._d if now_ns - t <= self.window_ns]
            last = self._d[-1][1] if self._d else None
        if not vals:
            return StatSummary(count=0, last=last, mean=None, p50=None, p95=None, p99=None, max=None)
        a = np.asarray(vals)
        p50, p95, p99 = np.percentile(a, [50, 95, 99])
        r = lambda x: round(float(x), 4)
        return StatSummary(count=len(vals), last=r(last), mean=r(a.mean()), p50=r(p50), p95=r(p95), p99=r(p99), max=r(a.max()))


class RateMeter:
    def __init__(self, window_s: float = RATE_WINDOW_S):
        self.window_ns = int(window_s * 1e9)
        self._d: deque[int] = deque(maxlen=2048)
        self._lock = threading.Lock()

    def tick(self, t_ns: Optional[int] = None) -> None:
        with self._lock:
            self._d.append(t_ns if t_ns is not None else time.perf_counter_ns())

    def rate(self, now_ns: Optional[int] = None) -> Optional[float]:
        now_ns = now_ns or time.perf_counter_ns()
        with self._lock:
            ts = [t for t in self._d if now_ns - t <= self.window_ns]
        if len(ts) < 2 or ts[-1] == ts[0]:
            return None
        return round((len(ts) - 1) / ((ts[-1] - ts[0]) / 1e9), 3)


class ProcessSampler:
    """Process CPU % (sum over cores, psutil semantics) and RSS, sampled at most once per second."""

    def __init__(self):
        self._proc = psutil.Process(os.getpid()) if psutil else None
        self._last = 0.0
        self.cpu: Optional[float] = None
        self.rss_mb: Optional[float] = None
        if self._proc:
            self._proc.cpu_percent(None)

    def sample(self) -> tuple[Optional[float], Optional[float]]:
        if self._proc is None:
            return None, None
        now = time.monotonic()
        if now - self._last >= 1.0:
            self._last = now
            self.cpu = round(self._proc.cpu_percent(None), 1)
            self.rss_mb = round(self._proc.memory_info().rss / 2**20, 1)
        return self.cpu, self.rss_mb


def _cpu_name() -> str:
    if sys.platform == "win32":
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    if sys.platform.startswith("linux"):
        try:
            for line in open("/proc/cpuinfo", encoding="utf-8"):
                if line.lower().startswith(("model name", "hardware")):
                    return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return platform.processor() or "unknown"


_PROVENANCE: Optional[MeasurementProvenance] = None


def provenance() -> MeasurementProvenance:
    global _PROVENANCE
    if _PROVENANCE is None:
        _PROVENANCE = MeasurementProvenance(
            host_platform=f"{platform.system()} {platform.release()} ({platform.machine()})",
            host_cpu=_cpu_name(),
            logical_cpus=os.cpu_count() or 0,
            python=platform.python_version(),
            opencv=cv2.__version__,
            opencv_threads=cv2.getNumThreads(),
            note="Measured on this host by the running engine. Not a Raspberry Pi CM4 measurement.",
        )
    return _PROVENANCE


HARDWARE_PROFILE_NOTES = {
    "desktop_host": "Desktop host profile: figures are measurements of this machine.",
    "cm4_1gb": "Raspberry Pi CM4 1 GB profile selected for labelling only. No CM4 performance model exists yet "
               "(deferred); every figure shown is measured on THIS host and is not CM4 performance.",
}
