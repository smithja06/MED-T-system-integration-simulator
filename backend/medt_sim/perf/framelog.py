"""Per-frame record of an embedded-workload run (ADR-0017): ``frames.jsonl.gz``, written next to ``result.json``.

One JSON line per frame (warm-up and measurement), after a header line:

- ``{"k": "header", ...}``: schema, run name, input identity, grid, clocks, which usage sources are available;
- ``{"k": "f", ...}``: a completed frame (identity, timings, usage at completion, per-patch values, packet);
- ``{"k": "s", ...}``: a frame superseded in realtime mode before processing (identity and time only);
- ``{"k": "end", ...}``: counts, including lines dropped or not logged.

Cost and honesty rules:

- the processing thread only builds a small dict and puts it on a bounded queue; a background thread serialises and
  compresses. A full queue DROPS the line and counts it: processing is never blocked by the log;
- usage is read at frame completion: process CPU time (all threads) and RSS, and, inside a container, the container's
  own cgroup counters (``cpu.stat`` ``usage_usec``, ``memory.current``). Nothing is estimated or interpolated;
- logging stops after ``max_s`` seconds from the moment the input is open; later frames are counted as not logged.
  The run's summary statistics still cover the whole run.
"""
from __future__ import annotations

import gzip
import json
import os
import queue
import threading
import time
import zlib
from pathlib import Path
from typing import Optional

import numpy as np
import psutil

SCHEMA = "medt-sim/frame-log/1"
FILE_NAME = "frames.jsonl.gz"
QUEUE_MAX = 4096
_CG = Path("/sys/fs/cgroup")


def fingerprint(img: np.ndarray) -> int:
    """CRC-32 of a 4x subsampled copy of the input frame (cheap; identifies the frame for re-render verification)."""
    return zlib.crc32(np.ascontiguousarray(img[::4, ::4]).tobytes())


class _CgroupReader:
    """The container's OWN cgroup v2 counters, read with pread on descriptors opened once (cheap per frame)."""

    def __init__(self, root: Path = _CG):
        self.cpu_fd = self.mem_fd = None
        if not Path("/.dockerenv").exists():  # outside a container these files describe the host's cgroup
            return
        try:
            self.cpu_fd = os.open(root / "cpu.stat", os.O_RDONLY)
            self.mem_fd = os.open(root / "memory.current", os.O_RDONLY)
        except OSError:
            self.close()

    @property
    def available(self) -> bool:
        return self.cpu_fd is not None and self.mem_fd is not None

    def read(self) -> tuple[Optional[int], Optional[int]]:
        if not self.available:
            return None, None
        try:
            cpu = os.pread(self.cpu_fd, 256, 0).split(b"\n", 1)[0].split()
            usage = int(cpu[1]) if cpu and cpu[0] == b"usage_usec" else None
            return usage, int(os.pread(self.mem_fd, 64, 0))
        except (OSError, ValueError, IndexError):
            return None, None

    def close(self) -> None:
        for fd in (self.cpu_fd, self.mem_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self.cpu_fd = self.mem_fd = None


class FrameLog:
    def __init__(self, path: Path, header: dict, max_s: float, progress_path: Optional[Path] = None):
        self.path, self.max_ns = Path(path), int(max_s * 1e9)
        self.progress_path = progress_path
        self.q: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
        self.counts = {"frames": 0, "superseded": 0, "dropped_queue_full": 0, "not_logged_after_cap": 0}
        self.t0_ns: Optional[int] = None
        self.proc = psutil.Process()
        self.cg = _CgroupReader()
        self.header = {"k": "header", "schema": SCHEMA, **header, "max_s": max_s,
                       "usage_sources": {"process": "time.process_time() (all threads) and RSS at frame completion",
                                         "cgroup": ("the container's own cpu.stat usage_usec and memory.current at "
                                                    "frame completion") if self.cg.available else None},
                       "clocks": {"t": "seconds from the moment the input is open (perf_counter, monotonic)",
                                  "w": "wall clock (time.time()) at the event; inside a container this is the Docker "
                                       "VM clock, the same clock as the external monitor's daemon_t"}}
        self._last_progress = 0.0
        self._progress = {"phase": "starting", "frames": 0, "measured_frames": 0, "t_s": 0.0}
        self._th = threading.Thread(target=self._writer, name="frame-log", daemon=True)
        self._th.start()

    # -------------------------------------------------------------- producer side (processing / capture threads)
    def start_clock(self, t0_ns: int) -> None:
        self.t0_ns = t0_ns

    def _rel(self, now_ns: int) -> Optional[float]:
        return None if self.t0_ns is None else (now_ns - self.t0_ns) / 1e9

    def _admit(self, now_ns: int) -> bool:
        if self.t0_ns is not None and now_ns - self.t0_ns > self.max_ns:
            self.counts["not_logged_after_cap"] += 1
            return False
        return True

    def _put(self, line: dict) -> None:
        try:
            self.q.put_nowait(line)
        except queue.Full:
            self.counts["dropped_queue_full"] += 1

    def usage(self) -> dict:
        cpu_us, mem = self.cg.read()
        try:
            rss = self.proc.memory_info().rss
        except psutil.Error:
            rss = None
        return {"cpu_s": round(time.process_time(), 6), "rss": rss, "cg_cpu_us": cpu_us, "cg_mem": mem}

    def frame(self, now_ns: int, line: dict) -> None:
        if not self._admit(now_ns):
            return
        self.counts["frames"] += 1
        self._put({"k": "f", "t": round(self._rel(now_ns), 6), "w": round(time.time(), 6), **line,
                   "u": self.usage()})

    def superseded(self, now_ns: int, fid: int, source_index: int, source_time_s: float, measured: bool,
                   fp: int) -> None:
        if not self._admit(now_ns):
            return
        self.counts["superseded"] += 1
        self._put({"k": "s", "t": round(self._rel(now_ns), 6), "w": round(time.time(), 6), "fid": fid,
                   "src": source_index, "st": round(source_time_s, 6), "m": measured, "fp": fp})

    # -------------------------------------------------------------- writer thread
    def _writer(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=1) as g:
            g.write(json.dumps(self.header, separators=(",", ":"), default=str) + "\n")
            while True:
                line = self.q.get()
                if line is None:
                    break
                g.write(json.dumps(line, separators=(",", ":")) + "\n")
                if line["k"] == "f":
                    p = self._progress
                    p["frames"] += 1
                    p["measured_frames"] += 1 if line.get("m") else 0
                    p["phase"] = "measuring" if line.get("m") else "warm-up"
                    p["t_s"] = line["t"]
                    self._write_progress()
            g.write(json.dumps({"k": "end", **self.counts}, separators=(",", ":")) + "\n")
        os.replace(tmp, self.path)

    def _write_progress(self, force: bool = False) -> None:
        if self.progress_path is None:
            return
        now = time.monotonic()
        if not force and now - self._last_progress < 1.0:
            return
        self._last_progress = now
        try:
            tmp = self.progress_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._progress), encoding="utf-8")
            os.replace(tmp, self.progress_path)
        except OSError:
            pass

    def close(self) -> dict:
        """Flush and close; returns the summary stored in the run's result."""
        self.q.put(None)  # blocking put: the writer drains the queue
        self._th.join(60)
        self._progress["phase"] = "finished"
        self._write_progress(force=True)
        self.cg.close()
        return {"file": self.path.name, "schema": SCHEMA, **self.counts, "max_s": self.max_ns / 1e9,
                "cgroup_usage": self.header["usage_sources"]["cgroup"] is not None,
                "note": "frame logging was on during this run; its cost (building each line, reading the usage "
                        "counters, a background compression thread) is part of the measurement"}
