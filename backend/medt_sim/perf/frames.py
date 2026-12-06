"""Reading a run's per-frame record and rebuilding its frames on the host (ADR-0017).

- ``FrameRun.summary()``: compact per-frame series for the timeline (timings, status, usage) plus the external
  container samples placed on the same time axis;
- ``FrameRun.detail(i)``: one frame's full line, its usage over the interval since the previous frame, and the
  NEAREST external sample with the time between them (never interpolated);
- ``FrameRun.image(i)``: the input frame rebuilt from the recorded source index (synthetic settings and seed, or the
  same video file, checked by SHA-256), and whether its fingerprint matches the one recorded during the run. A frame
  that does not match is reported as ``mismatch``: the viewer must not present it as the frame that was processed.
"""
from __future__ import annotations

import bisect
import gzip
import hashlib
import json
import statistics
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Optional

import cv2

from ..contracts import SyntheticSourceConfig
from ..sources import SourceError, SyntheticSource, resolve_media
from .framelog import FILE_NAME, SCHEMA, fingerprint

MiB = 2**20
CACHE_RUNS = 2
CPU_WINDOW_S = 0.25  # CPU is also reported over the window ending at each frame (counter difference, not smoothing)


class FrameLogError(RuntimeError):
    pass


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rate(a: Optional[float], b: Optional[float], scale: float, dt: float) -> Optional[float]:
    if a is None or b is None or dt <= 0:
        return None
    return round((b - a) / scale / dt, 4)


class FrameRun:
    def __init__(self, run_dir: Path, record: dict):
        f = run_dir / FILE_NAME
        if not f.is_file():
            raise FrameLogError("this run has no per-frame record (frames.jsonl.gz); only runs started with "
                                "frame logging (the dashboard does this) have one")
        self.header: dict = {}
        self.end: dict = {}
        lines: list[dict] = []
        with gzip.open(f, "rt", encoding="utf-8") as g:
            for raw in g:
                d = json.loads(raw)
                k = d.get("k")
                if k == "header":
                    self.header = d
                elif k == "end":
                    self.end = d
                elif k in ("f", "s"):
                    lines.append(d)
        if self.header.get("schema") != SCHEMA:
            raise FrameLogError(f"not a {SCHEMA} file")
        self.lines = sorted(lines, key=lambda d: d["t"])
        self.record = record
        self._lock = threading.Lock()
        self._video = None  # (cv2.VideoCapture, next index)
        self._video_ok: Optional[tuple[bool, str]] = None
        self._usage = self._frame_usage()
        self.offset = self._clock_offset()
        self.samples = self._samples()

    # ------------------------------------------------------------------ usage
    def _frame_usage(self) -> list[dict]:
        """Per completed frame, from the workload's own readings (container cgroup when present, process otherwise):
        memory at completion; CPU (cores) over the interval since the previous completed frame; and CPU over the
        ``CPU_WINDOW_S`` window ending at the frame (from the latest completed frame at least that long before; a
        shorter window at the start of the run is reported as such). Both CPU figures are counter differences. The
        window figure matters where the counter is coarse (Windows process CPU time advances in ~15.6 ms steps)."""
        out, prev = [], None
        done: list[dict] = []
        j = 0
        for d in self.lines:
            if d["k"] != "f":
                out.append({})
                continue
            u = d.get("u") or {}
            e = {"cg_mem_mib": round(u["cg_mem"] / MiB, 2) if u.get("cg_mem") is not None else None,
                 "rss_mib": round(u["rss"] / MiB, 2) if u.get("rss") is not None else None,
                 "cg_cpu": None, "proc_cpu": None, "interval_s": None,
                 "cg_cpu_w": None, "proc_cpu_w": None, "window_s": None}
            if prev is not None:
                pu = prev.get("u") or {}
                dt = d["t"] - prev["t"]
                e["interval_s"] = round(dt, 6)
                e["cg_cpu"] = _rate(pu.get("cg_cpu_us"), u.get("cg_cpu_us"), 1e6, dt)
                e["proc_cpu"] = _rate(pu.get("cpu_s"), u.get("cpu_s"), 1.0, dt)
            if done:
                while j + 1 < len(done) and done[j + 1]["t"] <= d["t"] - CPU_WINDOW_S:
                    j += 1
                a = done[j]
                au = a.get("u") or {}
                wdt = d["t"] - a["t"]
                e["window_s"] = round(wdt, 4)
                e["cg_cpu_w"] = _rate(au.get("cg_cpu_us"), u.get("cg_cpu_us"), 1e6, wdt)
                e["proc_cpu_w"] = _rate(au.get("cpu_s"), u.get("cpu_s"), 1.0, wdt)
            done.append(d)
            out.append(e)
            prev = d
        return out

    def _clock_offset(self) -> Optional[float]:
        """wall (w) - monotonic (t) for this run; places the external samples (daemon clock) on the frame axis."""
        diffs = [d["w"] - d["t"] for d in self.lines if d.get("w") is not None]
        return statistics.median(diffs) if diffs else None

    def _samples(self) -> list[dict]:
        res = (self.record or {}).get("resources") or {}
        raw = [s for s in (res.get("samples") or []) if s.get("daemon_t") is not None]
        if not raw or self.offset is None:
            return []
        out, prev = [], None
        for s in sorted(raw, key=lambda s: s["daemon_t"]):
            e = {"t": round(s["daemon_t"] - self.offset, 4),
                 "memory_mib": round(s["mem_current"] / MiB, 2) if s.get("mem_current") is not None else None,
                 "cpu": None, "throttled_fraction": None}
            if prev is not None:
                dt = s["daemon_t"] - prev["daemon_t"]
                e["cpu"] = _rate(prev.get("cpu_total_ns"), s.get("cpu_total_ns"), 1e9, dt)
                dp = (s.get("periods") or 0) - (prev.get("periods") or 0)
                if dp > 0:
                    e["throttled_fraction"] = round(((s.get("throttled_periods") or 0)
                                                     - (prev.get("throttled_periods") or 0)) / dp, 4)
            out.append(e)
            prev = s
        return out

    def nearest_sample(self, t: float) -> Optional[dict]:
        if not self.samples:
            return None
        ts = [s["t"] for s in self.samples]
        i = bisect.bisect_left(ts, t)
        cands = [j for j in (i - 1, i) if 0 <= j < len(ts)]
        j = min(cands, key=lambda j: abs(ts[j] - t))
        return {**self.samples[j], "index": j, "dt_s": round(self.samples[j]["t"] - t, 4)}

    # ------------------------------------------------------------------ views
    def summary(self) -> dict:
        h = {k: v for k, v in self.header.items() if k not in ("environment",)}
        series = {"k": [], "fid": [], "src": [], "t": [], "m": [], "total_ms": [], "cg_cpu": [], "proc_cpu": [],
                  "cg_cpu_w": [], "proc_cpu_w": [], "cg_mem_mib": [], "rss_mib": [], "actionable": []}
        for d, u in zip(self.lines, self._usage):
            series["k"].append(d["k"])
            series["fid"].append(d["fid"])
            series["src"].append(d.get("src"))
            series["t"].append(d["t"])
            series["m"].append(d.get("m"))
            series["total_ms"].append((d.get("ms") or {}).get("total"))
            series["actionable"].append(d.get("s") is not None if d["k"] == "f" else None)
            short = u.get("window_s") is not None and u["window_s"] < CPU_WINDOW_S / 2
            for key in ("cg_cpu", "proc_cpu", "cg_cpu_w", "proc_cpu_w", "cg_mem_mib", "rss_mib"):
                # timeline: a windowed CPU figure from less than half the window (start of the run) is left out; the
                # frame's detail still reports it with its actual window
                series[key].append(None if (short and key.endswith("_w")) else u.get(key))
        return {"header": h, "end": self.end, "count": len(self.lines), "series": series, "samples": self.samples,
                "cpu_window_s": CPU_WINDOW_S,
                "alignment": {"clock_offset_s": self.offset, "note": (
                    "external samples are placed on the frame time axis with the run's wall-minus-monotonic offset; "
                    "inside a container both clocks belong to the Docker VM") if self.samples else
                    "no external samples (local run, or no container monitoring)"}}

    def _index(self, i: int) -> dict:
        if not 0 <= i < len(self.lines):
            raise IndexError(i)
        return self.lines[i]

    def detail(self, i: int) -> dict:
        d = self._index(i)
        return {"index": i, "line": d, "usage": self._usage[i], "nearest_sample": self.nearest_sample(d["t"]),
                "grid": self.header.get("grid"), "previous": i - 1 if i > 0 else None,
                "next": i + 1 if i + 1 < len(self.lines) else None}

    # ------------------------------------------------------------------ re-render
    def _render_synthetic(self, src: int):
        inp = self.header.get("input") or {}
        cfg = SyntheticSourceConfig.model_validate(inp.get("settings") or {})
        return SyntheticSource(cfg)._render(src)

    def _check_video(self) -> tuple[bool, str]:
        if self._video_ok is None:
            inp = self.header.get("input") or {}
            try:
                p = resolve_media(inp.get("file") or "")
            except SourceError:
                self._video_ok = (False, f"video {inp.get('file')!r} is not in this host's media folder")
            else:
                same = _sha256(p) == inp.get("sha256")
                self._video_ok = (same, "same file (SHA-256)" if same else
                                  "the media file differs from the one the run used (SHA-256)")
        return self._video_ok

    def _render_video(self, src: int):
        ok, why = self._check_video()
        if not ok:
            raise FrameLogError(why)
        inp = self.header.get("input") or {}
        if self._video is None or self._video[1] > src:  # (re)open and decode forward to the index
            if self._video is not None:
                self._video[0].release()
            cap = cv2.VideoCapture(str(resolve_media(inp["file"])))
            if not cap.isOpened():
                raise FrameLogError("could not open the video")
            self._video = [cap, 0]
        cap = self._video[0]
        while self._video[1] < src:
            if not cap.grab():
                raise FrameLogError(f"the video ended before frame {src}")
            self._video[1] += 1
        ok, img = cap.read()
        if not ok:
            raise FrameLogError(f"the video ended before frame {src}")
        self._video[1] += 1
        return img

    def image(self, i: int) -> tuple[Optional[bytes], dict]:
        d = self._index(i)
        kind = (self.header.get("input") or {}).get("kind")
        with self._lock:
            try:
                if kind == "synthetic":
                    img = self._render_synthetic(d["src"])
                elif kind == "video":
                    img = self._render_video(d["src"])
                else:
                    return None, {"verified": "unavailable", "note": f"input {kind!r} cannot be rebuilt"}
            except (FrameLogError, ValueError) as e:
                return None, {"verified": "unavailable", "note": str(e)[:200]}
        fp = fingerprint(img)
        ok = fp == d.get("fp")
        info = {"verified": "verified" if ok else "mismatch",
                "note": ("rebuilt frame matches the run's fingerprint" if ok else
                         "the rebuilt frame differs from the frame the run processed (for example a different "
                         "video decoder on this host): shown for orientation only"),
                "source_index": d["src"], "width": int(img.shape[1]), "height": int(img.shape[0])}
        good, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 88])
        return (jpg.tobytes() if good else None), info


class FrameRuns:
    """A small cache of parsed frame records (a 10-minute run is ~18 000 lines)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: OrderedDict = OrderedDict()

    def forget(self, run_dir: Path) -> None:
        """Drop a deleted run from the cache."""
        with self._lock:
            for k in [k for k in self._cache if k[0] == str(run_dir)]:
                del self._cache[k]

    def get(self, run_dir: Path, record: dict) -> FrameRun:
        f = run_dir / FILE_NAME
        key = (str(run_dir), f.stat().st_mtime_ns if f.is_file() else None)
        with self._lock:
            run = self._cache.get(key)
            if run is not None:
                self._cache.move_to_end(key)
                return run
        run = FrameRun(run_dir, record)
        with self._lock:
            self._cache[key] = run
            while len(self._cache) > CACHE_RUNS:
                self._cache.popitem(last=False)
        return run
