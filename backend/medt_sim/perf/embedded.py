"""Phase 5B Mode B: the isolated embedded workload (the components intended to run on the Raspberry Pi CM4).

    python -m medt_sim.perf.embedded --spec spec.json --out result.json
    python -m medt_sim.perf.embedded --mode throughput --measure-frames 300 --out result.json

Measured boundary (per frame): input acquisition (synthetic render or video decode), preprocessing, Canny edge density,
DIS optical flow, the existing optional homography motion compensation, per-patch aggregation, normalization,
classification (the approved ``classify_feature_frame``), the integrated export rule (``export_wire_states``) and V1
packet preparation (``v1.raw_frame`` + ``v1.cobs_frame``). Every stage is the production implementation; nothing is
re-implemented here.

Outside the boundary: the virtual UART, the native firmware host, the experimental receiver, the ERM model, the
dashboard, JPEG/visualization and experiment analysis. Prepared packets are verified AFTER the measurement (decoded
with ``v1.decode_frame`` against the receiver contract); that check is not timed.

Modes:
  * ``realtime`` (default): the source is paced at its own source time; a single latest-frame slot is shared with the
    processing loop (the engine's documented policy), so a slow pipeline supersedes frames. A stable rate at the
    source fps is a SOURCE-LIMITED result, not maximum capacity.
  * ``throughput``: every frame of a finite, ordered input is processed with no pacing and no slot (no frame loss).
    Source timestamps are the source's own (nominal index / video PTS), so DIS intervals, ``motion px/s`` and the
    classifier inputs mean the same as in real time; faster processing is NOT faster scene motion.

One packet is prepared per actionable classification result. The transmission schedule (``send_hz``) and receiver
application rate belong to the comms runtime and are not part of this workload.

This is a headless benchmark, NOT live split-process integration with the simulator. Desktop or container results
are never physical CM4 measurements.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import signal
import sys
import threading
import time
import uuid
from array import array
from pathlib import Path
from typing import Literal, Optional

import cv2
import numpy as np
import psutil
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .. import __version__, cvthreads
from ..comms import v1
from ..comms.states import PROFILES
from ..contracts import SimulatorConfig
from ..integration import IntegrationConfig, export_wire_states, mapping_wire_states
from ..sources import SyntheticSource, VideoFileSource, WebcamSource, resolve_media
from ..contracts import SyntheticSourceConfig, VideoSourceConfig, WebcamSourceConfig
from ..tactile.classify import classify_feature_frame
from ..vision.pipeline import FeaturePipeline
from . import cgroup
from .framelog import FILE_NAME as FRAME_LOG_FILE, FrameLog, fingerprint

SCHEMA = "medt-sim/embedded-workload/1"
MAX_SAMPLES = 200_000  # per-frame timing values retained per series (bounded; truncation is reported)
BOUNDARY = {
    "workload": "embedded_workload",
    "included": ["input acquisition (synthetic render / video decode)", "preprocessing", "canny edge density",
                 "DIS optical flow", "motion compensation (when enabled)", "feature aggregation", "normalization",
                 "classification", "integrated export rule", "V1 packet preparation (raw frame + CRC + COBS)"],
    "excluded": ["virtual UART", "native firmware host", "experimental receiver", "ERM model", "backend API",
                 "dashboard / JPEG / visualization", "experiment analysis", "packet verification (after the window)"],
    "note": "Headless benchmark of the CM4-intended workload; not live split-process integration and not a CM4 "
            "measurement.",
}
EXIT = {"completed": 0, "failed": 1, "incomplete": 2, "cancelled": 3}


class EmbeddedSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = "embedded"
    mode: Literal["realtime", "throughput"] = "realtime"
    profile: Literal["experimental24", "legacy16"] = "experimental24"
    strategy: Literal["combined_table", "combined_weighted", "edge_only", "motion_only"] = "combined_table"
    unavailable_policy: Literal["no_command", "mapping"] = "no_command"
    source: Literal["synthetic", "video", "webcam"] = "synthetic"
    scene: Literal["uniform", "static_shapes", "translating_object", "global_translation"] = "global_translation"
    width: int = Field(640, ge=64, le=1920)
    height: int = Field(480, ge=64, le=1920)
    fps: float = Field(30.0, gt=0, le=240)
    speed_px_per_frame: float = Field(2.0, ge=-64, le=64)
    seed: int = 1234
    video: Optional[str] = Field(None, description="bare file name in the media directory")
    webcam_device: int = Field(0, ge=0, le=16, description="Phase 6A: camera index for source 'webcam' (real time)")
    process_width: int = Field(320, ge=64, le=1920)
    flow_preset: Literal["ultrafast", "fast", "medium"] = "ultrafast"
    compensation: Literal["none", "homography_orb"] = "none"
    canny_low: int = 60
    canny_high: int = 150
    warmup_frames: int = Field(30, ge=0, le=10_000, description="throughput mode")
    measure_frames: int = Field(300, ge=2, le=100_000, description="throughput mode")
    warmup_s: float = Field(2.0, ge=0, le=600, description="realtime mode")
    measure_s: float = Field(10.0, gt=0, le=3600, description="realtime mode")
    max_duration_s: float = Field(900.0, gt=0, le=7200,
                                  description="hard bound on the mode's execution from the moment the input is open "
                                              "(warm-up + measurement; start-up and result writing excluded). "
                                              "Reaching it before the target is 'incomplete', never 'completed'")
    cv_threads: Optional[int] = Field(None, ge=0, le=64, description="None = OpenCV default (recorded)")
    instrumentation: Literal["full", "reduced"] = "full"
    trace_frames: int = Field(24, ge=0, le=500, description="per-frame correctness trace (full instrumentation)")
    packets_keep: int = Field(64, ge=0, le=4096)
    hardware: Optional[dict] = Field(None, description="Phase 6A: hardware configuration snapshot (provenance only)")
    frame_log: bool = Field(False, description="ADR-0017: write frames.jsonl.gz (every frame, with usage) next to the "
                                               "result; its cost is part of the measurement")
    frame_log_max_s: float = Field(600.0, gt=0, le=3600, description="frames after this many seconds are counted, "
                                                                       "not logged")

    @model_validator(mode="after")
    def _check(self):
        if self.source == "video" and not self.video:
            raise ValueError("source 'video' needs 'video' (a file name in the media directory)")
        if self.source == "webcam" and self.mode != "realtime":
            raise ValueError("source 'webcam' is a live input: use mode 'realtime'")
        if self.canny_low >= self.canny_high:
            raise ValueError("canny_low must be less than canny_high")
        return self


def resolve(spec: EmbeddedSpec) -> tuple[SimulatorConfig, IntegrationConfig]:
    rows, cols = PROFILES[spec.profile]
    vision = SimulatorConfig.model_validate({
        "source": {"kind": spec.source, "playback": "realtime" if spec.mode == "realtime" else "every_frame",
                   "synthetic": {"scene": spec.scene, "width": spec.width, "height": spec.height, "fps": spec.fps,
                                 "speed_px_per_frame": spec.speed_px_per_frame, "seed": spec.seed},
                   "video": {"file": spec.video, "loop": False},
                   "webcam": {"device_index": spec.webcam_device, "width": spec.width, "height": spec.height,
                              "fps": spec.fps}},
        "preprocessing": {"process_width": spec.process_width},
        "grid": {"mode": f"{rows}x{cols}"},
        "edge": {"canny_low": spec.canny_low, "canny_high": spec.canny_high},
        "flow": {"preset": spec.flow_preset},
        "compensation": {"mode": spec.compensation},
        "visualization": {"send_images": False},
    })
    integ = IntegrationConfig(profile=spec.profile, strategy=spec.strategy, unavailable_policy=spec.unavailable_policy)
    return vision, integ


class _Series:
    """Bounded per-frame values (float64) with an explicit truncation count."""
    __slots__ = ("a", "dropped")

    def __init__(self):
        self.a, self.dropped = array("d"), 0

    def add(self, v: float) -> None:
        if len(self.a) < MAX_SAMPLES:
            self.a.append(v)
        else:
            self.dropped += 1

    def summary(self) -> Optional[dict]:
        if not self.a:
            return None
        x = np.frombuffer(self.a, dtype=np.float64)
        p = np.percentile(x, [50, 95, 99])
        return {"n": int(x.size), "mean": round(float(x.mean()), 4), "std": round(float(x.std()), 4),
                "p50": round(float(p[0]), 4), "p95": round(float(p[1]), 4), "p99": round(float(p[2]), 4),
                "min": round(float(x.min()), 4), "max": round(float(x.max()), 4), "not_retained": self.dropped}


class _MemSampler(threading.Thread):
    """Process RSS every 0.25 s (bounded: running max and count only)."""

    def __init__(self):
        super().__init__(daemon=True, name="rss-sampler")
        self.proc, self.stop_evt = psutil.Process(), threading.Event()
        self.max_rss, self.n = 0, 0

    def run(self):
        while not self.stop_evt.is_set():
            try:
                self.max_rss = max(self.max_rss, self.proc.memory_info().rss)
                self.n += 1
            except psutil.Error:
                pass
            self.stop_evt.wait(0.25)


def _input_identity(spec: EmbeddedSpec) -> dict:
    if spec.source == "webcam":
        return {"kind": "webcam", "device_index": spec.webcam_device, "deterministic": False}
    if spec.source == "synthetic":
        return {"kind": "synthetic", "deterministic": True,
                "settings": {k: getattr(spec, k) for k in ("scene", "width", "height", "fps", "speed_px_per_frame",
                                                           "seed")}}
    path = resolve_media(spec.video)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return {"kind": "video", "file": spec.video, "bytes": path.stat().st_size, "sha256": h.hexdigest()}


def _open_source(spec: EmbeddedSpec, vision: SimulatorConfig):
    if spec.source == "synthetic":
        src = SyntheticSource(SyntheticSourceConfig.model_validate(vision.source.synthetic.model_dump()))
    elif spec.source == "webcam":
        src = WebcamSource(WebcamSourceConfig.model_validate(vision.source.webcam.model_dump()))
    else:
        src = VideoFileSource(VideoSourceConfig(file=spec.video, loop=False))
    src.open()
    return src


def environment() -> dict:
    return {"python": platform.python_version(), "platform": platform.platform(), "machine": platform.machine(),
            "opencv": cv2.__version__, "opencv_threads": cv2.getNumThreads(), "numpy": np.__version__,
            "medt_sim": __version__, "software_commit": os.environ.get("MEDT_SIM_COMMIT"),
            "image": os.environ.get("MEDT_SIM_IMAGE"), "in_container": Path("/.dockerenv").exists(),
            "os_cpu_count_not_a_limit": os.cpu_count()}


class Workload:
    def __init__(self, spec: EmbeddedSpec, cancel: Optional[threading.Event] = None, sink=None,
                 frame_log_path: Optional[Path] = None):
        self.spec = spec
        self.frame_log_path = frame_log_path
        self.flog: Optional[FrameLog] = None
        # Phase 6A: optional packet sink (deployment runner). Called with every prepared V1 frame AFTER the measured
        # boundary (commit), so it never changes the timed stages; it must not block (the transport queues).
        self.sink = sink
        self.cancel = cancel or CancelSignal()
        self.vision, self.integ = resolve(spec)
        self.mapping = self.integ.exp_mapping() if spec.profile == "experimental24" else None
        self.legacy = self.integ.leg_mapping() if spec.profile == "legacy16" else None
        self.clf = self.integ.classifier()
        self.valid = tuple(sorted(mapping_wire_states(self.mapping))) if self.mapping else v1.LEGACY_VALID_STATES
        self.pipeline = FeaturePipeline(self.vision, session_id=uuid.uuid4().hex)
        self.patches = PROFILES[spec.profile][0] * PROFILES[spec.profile][1]
        self.wire_id = 0
        self.full = spec.instrumentation == "full"
        self.series: dict[str, _Series] = {}
        self.counts = {"offered": 0, "completed": 0, "superseded": 0, "actionable": 0, "not_actionable": 0,
                       "classification_failed": 0, "packets_prepared": 0}
        self.digest = hashlib.sha256()
        self.packets: list[dict] = []
        self.trace: list[dict] = []
        self.reasons: dict[str, int] = {}
        self.flow_resets: dict[str, int] = {}

    def _add(self, k: str, v: float) -> None:
        s = self.series.get(k)
        if s is None:
            s = self.series[k] = _Series()
        s.add(v)

    def step(self, frame, frame_id: int, capture_ns: int, measured: bool, acquire_ms: Optional[float]) -> None:
        self.commit(self.compute(frame, frame_id, capture_ns), measured, acquire_ms)

    def compute(self, frame, frame_id: int, capture_ns: int) -> tuple:
        """One frame through the measured boundary (pure with respect to the counters)."""
        t0 = time.perf_counter_ns()
        out = self.pipeline.process(frame.image_bgr, frame_id=frame_id, source_kind=self.spec.source,
                                    source_index=frame.source_index, source_time_s=frame.source_time_s,
                                    time_basis=frame.time_basis, capture_ns=capture_ns)
        t1 = time.perf_counter_ns()
        f = out.features
        try:
            result, err = classify_feature_frame(f, self.integ.normalization, self.clf, mapping=self.mapping,
                                                 legacy=self.legacy), None
        except (ValueError, ValidationError) as e:
            result, err = None, f"classification failed: {e}"
        t2 = time.perf_counter_ns()
        states, reason = export_wire_states(result, self.spec.profile, self.spec.unavailable_policy) \
            if result is not None else (None, err)
        t3 = time.perf_counter_ns()
        wire = None
        if states is not None:
            wire = v1.cobs_frame(v1.raw_frame(self.wire_id, list(states), valid=self.valid))
        t4 = time.perf_counter_ns()
        return (frame, frame_id, f, result, states, reason, wire, (t0, t1, t2, t3, t4))

    def commit(self, rec: tuple, measured: bool, acquire_ms: Optional[float], extra_ms: Optional[dict] = None) -> None:
        """Record one computed frame. The wire id advances for every prepared packet (measured or not)."""
        frame, frame_id, f, result, states, reason, wire, (t0, t1, t2, t3, t4) = rec
        if self.flog is not None:
            self._log_frame(rec, measured, acquire_ms, extra_ms)
        if wire is not None and self.sink is not None:
            self.sink(wire, frame_id)
        if not measured:
            if wire is not None:
                self.wire_id = (self.wire_id + 1) & 0xFFFF
            return
        c = self.counts
        c["completed"] += 1
        if result is None:
            c["classification_failed"] += 1
        elif states is None:
            c["not_actionable"] += 1
        else:
            c["actionable"] += 1
        if reason:
            key = reason.split(" (")[0][:80]
            self.reasons[key] = self.reasons.get(key, 0) + 1
        if f.flow_reset_reason:
            self.flow_resets[f.flow_reset_reason] = self.flow_resets.get(f.flow_reset_reason, 0) + 1
        if wire is not None:
            c["packets_prepared"] += 1
            self.digest.update(wire)
            if len(self.packets) < self.spec.packets_keep:
                self.packets.append({"frame_id": frame_id, "wire_frame_id": self.wire_id, "wire_hex": wire.hex()})
            self.wire_id = (self.wire_id + 1) & 0xFFFF
        total = (t4 - t0) / 1e6
        self._add("total_ms", total)
        if acquire_ms is not None:
            self._add("acquire_ms", acquire_ms)
            self._add("acquire_plus_total_ms", acquire_ms + total)
        if self.full:
            for k, v in f.stage_ms.items():
                self._add(f"vision.{k}", v)
            self._add("classify_ms", (t2 - t1) / 1e6)
            self._add("export_ms", (t3 - t2) / 1e6)
            self._add("encode_ms", (t4 - t3) / 1e6)
            if len(self.trace) < self.spec.trace_frames:
                self.trace.append({
                    "frame_id": frame_id, "source_index": frame.source_index, "source_time_s": f.source_time_s,
                    "time_basis": f.time_basis, "processed": [f.processed_size.width, f.processed_size.height],
                    "grid": [f.grid_rows, f.grid_cols], "flow_dt_s": f.flow_interval.dt_s if f.flow_interval else None,
                    "flow_reset_reason": f.flow_reset_reason,
                    "patch_ids": [p.patch_id for p in f.patches],
                    "edge_density": [None if p.edge_density is None else round(p.edge_density, 5) for p in f.patches],
                    "motion_px": [None if p.motion_raw_px is None else round(p.motion_raw_px, 4) for p in f.patches],
                    "categories": [p.category for p in result.patches] if result is not None else None,
                    "actionable": states is not None, "states": list(states) if states is not None else None,
                    "reason": (reason or "")[:160] or None, "wire_hex": wire.hex() if wire is not None else None})

    def _log_frame(self, rec: tuple, measured: bool, acquire_ms: Optional[float], extra_ms: Optional[dict]) -> None:
        frame, frame_id, f, result, states, reason, wire, (t0, t1, t2, t3, t4) = rec
        ms = {"total": round((t4 - t0) / 1e6, 4), "classify": round((t2 - t1) / 1e6, 4),
              "export": round((t3 - t2) / 1e6, 4), "encode": round((t4 - t3) / 1e6, 4),
              **{k: round(v, 4) for k, v in f.stage_ms.items()}}
        if acquire_ms is not None:
            ms["acquire"] = round(acquire_ms, 4)
        for k, v in (extra_ms or {}).items():
            ms[k] = round(v, 4)
        self.flog.frame(t4, {
            "fid": frame_id, "src": frame.source_index, "st": round(f.source_time_s, 6), "m": measured,
            "ps": [f.processed_size.width, f.processed_size.height], "ms": ms, "fp": fingerprint(frame.image_bgr),
            "pid": [p.patch_id for p in f.patches],
            "ed": [None if p.edge_density is None else round(p.edge_density, 5) for p in f.patches],
            "mo": [None if p.motion_raw_px is None else round(p.motion_raw_px, 4) for p in f.patches],
            "cat": [p.category for p in result.patches] if result is not None else None,
            "s": list(states) if states is not None else None, "why": (reason or "")[:160] or None,
            "fr": f.flow_reset_reason, "wire": wire.hex() if wire is not None else None,
            "wid": self.wire_id if wire is not None else None})

    # ------------------------------------------------------------------ modes
    def run_throughput(self) -> dict:
        sp = self.spec
        src = _open_source(sp, self.vision)
        n_total = sp.warmup_frames + sp.measure_frames
        ev = Events(_now(), sp.max_duration_s)  # the cap covers warm-up + measurement from the moment the input is open
        if self.flog is not None:
            self.flog.start_clock(ev.start_ns)
        a_ns = b_ns = None
        cpu_a = cpu_b = None
        done = 0  # frames fully processed (warm-up + measured)
        crossed = None  # frame index whose processing completed after the deadline
        proc = psutil.Process()
        try:
            for i in range(n_total):
                # terminal conditions are only RECORDED here; the outcome is selected once, from their times
                if self.cancel.is_set() or _now() > ev.deadline_ns:
                    break
                measured = i >= sp.warmup_frames
                if measured and a_ns is None:
                    phase("measure_start")
                    cpu_a, cpu_a_ns = proc.cpu_times(), time.perf_counter_ns()
                    a_ns = ev.measure_start_ns = _now()
                ta = time.perf_counter_ns()
                frame = src.read()
                tb = time.perf_counter_ns()
                if frame is None:
                    ev.input_end_ns = _now()
                    break
                if measured:
                    self.counts["offered"] += 1
                self.step(frame, i, tb, measured, (tb - ta) / 1e6)  # never interrupted (OpenCV)
                t_done = _now()
                done += 1
                if measured:
                    b_ns = t_done
                if t_done > ev.deadline_ns and crossed is None:
                    crossed = i
                if i == n_total - 1:
                    ev.success_ns = t_done  # the target: the last frame has completed
                if t_done > ev.deadline_ns:
                    break
            ev.processing_end_ns = _now()
            if a_ns is not None:
                cpu_b, cpu_b_ns = proc.cpu_times(), time.perf_counter_ns()
                phase("measure_end")
        finally:
            if ev.processing_end_ns is None:
                ev.processing_end_ns = _now()
            src.close()
        status, kind = ev.select(self.cancel)
        duration = ev.report(_now(), crossed)
        late = (f"frame {crossed} ({'measured' if crossed >= sp.warmup_frames else 'warm-up'}) was in flight and "
                f"completed {duration['deadline_overshoot_s']:.3f} s after the deadline") if crossed is not None else None
        reason = {
            "completed": None,
            "max_duration": (f"max_duration_s {sp.max_duration_s} reached after {done} of {n_total} frames"
                             + (f"; {late}" if late else " (between frames)")
                             + f": {self.counts['completed']} of {sp.measure_frames} measured frames completed, "
                               "target not met within the budget"),
            "cancelled": f"cancelled after {done} of {n_total} frames" + (f"; {late}" if late else ""),
            "input_ended": f"input exhausted after {done} of {n_total} frames",
        }[kind]
        win = None
        if a_ns is not None and b_ns is not None:
            el = (b_ns - a_ns) / 1e9
            done = self.counts["completed"]
            proc_s = sum(self.series["total_ms"].a) / 1000 if "total_ms" in self.series else None
            win = {"definition": "A = before acquiring the first measured frame; B = after the last measured frame "
                                 "completed (perf_counter, host monotonic)",
                   "elapsed_s": round(el, 6), "requested_measure_frames": sp.measure_frames,
                   "warmup_frames": sp.warmup_frames,
                   "rates": {"completed_fps_acquisition_inclusive": round(done / el, 3) if el > 0 else None,
                             "processing_only_fps": round(done / proc_s, 3) if proc_s else None,
                             "packets_prepared_per_s": round(self.counts["packets_prepared"] / el, 3) if el > 0 else None,
                             "source_nominal_fps": getattr(src, "nominal_fps", None),
                             "note": "processing_only_fps = completed / sum(per-frame processing time); it excludes "
                                     "acquisition. Neither is a camera input rate."},
                   "cpu": _cpu(cpu_a, cpu_b, (cpu_b_ns - cpu_a_ns) / 1e9)}
        return {"status": status, "reason": reason, "window": win, "duration": duration}

    def run_realtime(self) -> dict:
        sp = self.spec
        src = _open_source(sp, self.vision)
        lock = threading.Condition()
        slot: list = []  # at most one (frame, frame_id, capture_ns, acquire_ms)
        # exhausted_ns: monotonic time the source READ returned no frame (actual finite-input exhaustion, observed by
        # the capture thread even while the processing loop is busy with an in-flight frame)
        state = {"done": False, "exhausted": False, "exhausted_ns": None, "occupied_on_capture": 0, "captures": 0,
                 "error": None}
        t_start = _now()
        ev = Events(t_start, sp.max_duration_s)
        if self.flog is not None:
            self.flog.start_clock(t_start)
        deadline_ns = ev.deadline_ns
        a_ns = t_start + int(sp.warmup_s * 1e9)  # scheduled boundaries
        b_ns = a_ns + int(sp.measure_s * 1e9)
        ev.scheduled_end_ns = b_ns
        # membership never extends past the deadline: work completing after it cannot count toward the target
        bm_ns = min(b_ns, deadline_ns)
        end = {"ns": None}  # ACTUAL end of processing (monotonic), set under the lock when the processing loop stops
        stop = threading.Event()

        def capture():
            i = 0
            t0_src = None
            try:
                while not stop.is_set() and not self.cancel.is_set():
                    ta = time.perf_counter_ns()
                    frame = src.read()
                    t_read = _now()
                    tb = time.perf_counter_ns()
                    if frame is None:
                        if not stop.is_set():  # shutdown during cleanup is not exhaustion
                            with lock:
                                if state["exhausted_ns"] is None:
                                    state["exhausted"], state["exhausted_ns"] = True, t_read
                        break
                    if t0_src is None:
                        t0_src = frame.source_time_s
                    due = t_start + int((frame.source_time_s - t0_src) * 1e9)  # paced at SOURCE time
                    wait = (due - _now()) / 1e9
                    if wait > 0 and stop.wait(wait):
                        break
                    now = _now()
                    if now > bm_ns:
                        break
                    in_win = a_ns <= now <= bm_ns
                    with lock:
                        if end["ns"] is not None:  # the run has ended: later captures are not offered
                            break
                        state["captures"] += 1
                        if in_win:
                            self.counts["offered"] += 1
                        if slot:
                            if in_win:
                                self.counts["superseded"] += 1
                                state["occupied_on_capture"] += 1
                            if self.flog is not None:
                                old, old_id = slot[0][0], slot[0][1]
                                self.flog.superseded(now, old_id, old.source_index, old.source_time_s, in_win,
                                                     fingerprint(old.image_bgr))
                            slot.clear()
                        slot.append((frame, i, now, (tb - ta) / 1e6))
                        lock.notify_all()
                    i += 1
            except Exception as e:  # pragma: no cover - surfaced in the result
                state["error"] = f"capture failed: {type(e).__name__}: {e}"
            finally:
                with lock:
                    state["done"] = True
                    lock.notify_all()

        proc = psutil.Process()
        cpu_a = cpu_b = None
        cpu_a_ns = cpu_b_ns = None
        crossed = None  # frame id whose processing completed after the deadline (in flight when it passed)
        th = threading.Thread(target=capture, name="rt-capture", daemon=True)
        th.start()
        try:
            while True:
                now = _now()
                if cpu_a is None and a_ns <= now and now <= deadline_ns:
                    phase("measure_start")
                    cpu_a, cpu_a_ns = proc.cpu_times(), time.perf_counter_ns()
                    ev.measure_start_ns = now
                if now > b_ns and ev.success_ns is None:
                    # no frame is in flight here (a frame completing after B ends the loop below), so nothing was
                    # outstanding at the scheduled endpoint: the target was reached AT B
                    ev.success_ns = b_ns
                # terminal conditions are only RECORDED; the outcome is selected once, from their times
                if ev.success_ns is not None or self.cancel.is_set() or now > deadline_ns:
                    break
                with lock:
                    if not slot:
                        if state["exhausted"]:
                            break  # its observed time is collected below, before the outcome is selected
                        if state["error"]:
                            break
                        lock.wait(max(0.001, min(0.05, (min(b_ns, deadline_ns) - now) / 1e9)))
                        continue  # re-evaluate the terminal conditions before taking any frame
                    frame, fid, cap_ns, acq = slot.pop()
                t_take = _now()
                rec = self.compute(frame, fid, cap_ns)  # never interrupted (OpenCV)
                t_done = _now()
                if t_done > deadline_ns and crossed is None:
                    crossed = fid
                # membership: completion time in [A, min(B, deadline)]
                member = a_ns <= t_done <= bm_ns
                self.commit(rec, measured=member, acquire_ms=None,
                            extra_ms={"capture_to_done": (t_done - cap_ns) / 1e6,
                                      "wait_in_slot": (t_take - cap_ns) / 1e6})
                if member:
                    self._add("capture_to_done_ms", (t_done - cap_ns) / 1e6)
                    self._add("wait_in_slot_ms", (t_take - cap_ns) / 1e6)
                if t_done > b_ns:
                    ev.success_ns = t_done  # the frame in flight at B was outstanding: the target is reached now
                    break
        finally:
            with lock:
                end["ns"] = ev.processing_end_ns = _now()  # processing ended (any in-flight frame has finished)
            if cpu_a is not None:
                cpu_b, cpu_b_ns = proc.cpu_times(), time.perf_counter_ns()
                phase("measure_end")
            stop.set()
            th.join(5)
            src.close()
        with lock:  # pending source-terminal evidence: the earliest OBSERVED exhaustion, never a reconstructed time
            ev.input_end_ns = state["exhausted_ns"]
        status, kind = ev.select(self.cancel, failure=state["error"])
        end_kind = "window_end" if kind == "completed" else kind
        duration = ev.report(_now(), crossed)
        late = (f"frame {crossed} was in flight and completed {duration['deadline_overshoot_s']:.3f} s after the "
                "deadline") if crossed is not None else None
        reason = {
            "window_end": None,
            "error": state["error"],
            "max_duration": (f"max_duration_s {sp.max_duration_s} reached before the target (warm-up {sp.warmup_s} s "
                             f"+ measurement {sp.measure_s} s)" + (f"; {late}" if late else "")),
            "cancelled": "cancelled during the run" + (f"; {late}" if late else ""),
            "input_ended": "input ended before the end of the measurement window",
        }[end_kind]
        # ACTUAL measurement interval: [A, min(B, deadline, actual end)]; 0 when it never started within the budget
        started = end["ns"] >= a_ns and bm_ns > a_ns
        el = max(0.0, (min(bm_ns, end["ns"]) - a_ns) / 1e9) if started else 0.0
        c = self.counts

        def rate(x):
            return round(x / el, 3) if el > 0 else None
        win = {"definition": "A = start + warmup_s (scheduled), B = min(A + measure_s, start + max_duration_s, actual "
                             "end of the run) (perf_counter, monotonic). Offered = captures in [A, B]; completed = "
                             "frames whose processing completed in [A, B]. Rates divide by the ACTUAL B - A.",
               "elapsed_s": round(el, 6), "requested_measure_s": sp.measure_s, "warmup_s": sp.warmup_s,
               "measurement_started": started, "end": end_kind,
               "run_elapsed_s": round((end["ns"] - t_start) / 1e9, 6), "max_duration_s": sp.max_duration_s,
               "rates": {"input_fps": rate(c["offered"]), "completed_fps": rate(c["completed"]),
                         "classification_fps": rate(c["actionable"] + c["not_actionable"]),
                         "packets_prepared_per_s": rate(c["packets_prepared"]),
                         "superseded_fraction": round(c["superseded"] / c["offered"], 4) if c["offered"] else None,
                         "slot_occupied_at_capture": state["occupied_on_capture"],
                         "source_nominal_fps": getattr(src, "nominal_fps", None),
                         "note": "Real-time playback is source-limited: completed_fps at the source fps is not "
                                 "maximum processing capacity."},
               "cpu": _cpu(cpu_a, cpu_b, (cpu_b_ns - cpu_a_ns) / 1e9) if cpu_a_ns is not None else None}
        return {"status": status, "reason": reason, "window": win, "duration": duration}

    def run(self) -> dict:
        sp = self.spec
        if sp.cv_threads is not None:
            cvthreads.apply(sp.cv_threads)  # 0 or 1 = sequential; same meaning on every OpenCV parallel framework
        result = {"schema": SCHEMA, "id": uuid.uuid4().hex[:12], "name": sp.name, "created_wall": time.time(),
                  "workload": BOUNDARY, "benchmark_mode": sp.mode, "spec": sp.model_dump(),
                  "resolved_config": {"vision": self.vision.model_dump(), "integration": self.integ.model_dump(),
                                      "classifier_id": self.clf.config_id(),
                                      "mapping_id": self.mapping.config_id() if self.mapping else None,
                                      "legacy_mapping_id": self.legacy.config_id() if self.legacy else None,
                                      "valid_nibbles": list(self.valid), "patch_count": self.patches,
                                      "cv_threads_requested": sp.cv_threads},
                  "environment": environment(), "cgroup_start": cgroup.read_own()}
        try:
            result["input"] = _input_identity(sp)
        except Exception as e:
            return {**result, "status": "failed", "reason": f"input unavailable: {e}"}
        if sp.frame_log and self.frame_log_path is not None:
            self.flog = FrameLog(self.frame_log_path, {
                "name": sp.name, "benchmark_mode": sp.mode, "spec": sp.model_dump(), "input": result["input"],
                "grid": {"rows": PROFILES[sp.profile][0], "cols": PROFILES[sp.profile][1],
                         "patch_ids": "row-major: patch_id = row * cols + col (processed image, no padding or crop)"},
                "receiver_profile": sp.profile,
                "valid_nibbles": list(self.valid), "environment": result["environment"]},
                sp.frame_log_max_s, progress_path=self.frame_log_path.parent / "progress.json")
        mem = _MemSampler()
        mem.start()
        try:
            out = self.run_throughput() if sp.mode == "throughput" else self.run_realtime()
        except Exception as e:
            out = {"status": "failed", "reason": f"{type(e).__name__}: {e}"[:400], "window": None}
        finally:
            mem.stop_evt.set()
            mem.join(2)
            if self.flog is not None:
                result["frame_log"] = self.flog.close()
        result.update(out)
        result["counts"] = self.counts
        result["not_actionable_reasons"] = self.reasons
        result["flow_resets"] = self.flow_resets
        result["latency_ms"] = {k: s.summary() for k, s in sorted(self.series.items())}
        result["process"] = {"rss_peak_sampled_mb": round(mem.max_rss / 2**20, 2), "rss_samples": mem.n,
                             "rss_end_mb": round(psutil.Process().memory_info().rss / 2**20, 2),
                             "ru_maxrss_mb": _ru_maxrss_mb(),
                             "boundary": "this Python process only (no native host, no browser)"}
        result["packets"] = {"prepared": self.counts["packets_prepared"], "sha256": self.digest.hexdigest(),
                             "retained": self.packets, "verification": verify_packets(self.packets, self.patches,
                                                                                      self.valid)}
        result["trace"] = self.trace
        result["cgroup_end"] = cgroup.read_own()
        result["opencv_threads_effective"] = cv2.getNumThreads()
        result["finished_wall"] = time.time()
        return result


def phase(name: str) -> None:
    """A measurement-window marker on stderr. The host controller reads it with ``docker logs -t`` so the window
    is located in the SAME (Docker daemon) clock domain as the external resource samples."""
    print(f"MEDT_PHASE {name}", file=sys.stderr, flush=True)


def _now() -> int:
    """The one monotonic clock for every terminal-outcome event (perf_counter, ns)."""
    return time.perf_counter_ns()


class CancelSignal(threading.Event):
    """A cancellation request that keeps the monotonic time it was RECEIVED (the first ``set``), not the later time
    a busy loop happens to notice it. Timestamps are taken when the event happens, never reconstructed."""

    def __init__(self):
        super().__init__()
        self.received_ns: Optional[int] = None
        self._lk = threading.Lock()

    def set(self) -> None:
        with self._lk:
            if self.received_ns is None:
                self.received_ns = _now()
        super().set()


# precedence when two decisive events carry the SAME timestamp (documented in docs/performance-lab.md section 11):
# success at the deadline is within budget; the deadline beats a cancel received exactly at it; input exhaustion last
_PRECEDENCE = {"completed": 0, "max_duration": 1, "cancelled": 2, "input_ended": 3}
_STATUS = {"completed": "completed", "max_duration": "incomplete", "cancelled": "cancelled",
           "input_ended": "incomplete"}


class Events:
    """Monotonic event times of one Mode B run, and the ONE terminal-outcome policy shared by both modes.

    The loops only record what happened and when; ``select`` decides the outcome once, after processing has stopped
    (terminal commitment), from the order of the events, never from which branch ran last:

    * an operational failure keeps the existing accepted semantics: it is ``failed`` whatever else happened;
    * candidates: success (``success_ns``, only if at or before the deadline), the deadline (only if processing was
      still running after it), cancellation (its RECEIPT time) and input exhaustion. The earliest wins; equal
      times follow ``_PRECEDENCE``;
    * so a cancel received before the deadline and before success stays ``cancelled`` even if an in-flight frame then
      crosses the deadline; a cancel after the deadline, or after success, changes nothing; a scheduled window end
      reached while a frame was still in flight is success only when that frame completes within the deadline.
    """

    def __init__(self, start_ns: int, cap_s: float):
        self.start_ns, self.cap_s = start_ns, cap_s
        self.deadline_ns = start_ns + int(cap_s * 1e9)
        self.measure_start_ns: Optional[int] = None
        self.scheduled_end_ns: Optional[int] = None  # real time only
        self.success_ns: Optional[int] = None  # the target was reached (no required processing outstanding)
        self.input_end_ns: Optional[int] = None
        self.processing_end_ns: Optional[int] = None  # any in-flight frame has finished
        self.cancel_ns: Optional[int] = None
        self.cancel_basis: Optional[str] = None
        self.committed_ns: Optional[int] = None
        self.decisive: Optional[str] = None

    def select(self, cancel: threading.Event, failure: Optional[str] = None) -> tuple[str, str]:
        self.committed_ns = _now()  # terminal commitment: a cancel after this cannot rewrite the outcome
        if cancel.is_set():
            received = getattr(cancel, "received_ns", None)
            # receipt time when known; otherwise only the (later) time processing stopped is known
            self.cancel_ns, self.cancel_basis = ((received, "received") if received is not None
                                                 else (self.processing_end_ns, "observed_at_processing_end"))
        if failure:
            self.decisive = "error"
            return "failed", "error"
        cands = []
        if self.success_ns is not None and self.success_ns <= self.deadline_ns:
            cands.append((self.success_ns, "completed"))
        if self.processing_end_ns is not None and self.processing_end_ns > self.deadline_ns:
            cands.append((self.deadline_ns, "max_duration"))
        if self.cancel_ns is not None:
            cands.append((self.cancel_ns, "cancelled"))
        if self.input_end_ns is not None:
            cands.append((self.input_end_ns, "input_ended"))
        if not cands:  # pragma: no cover - every loop exit records one of the events above
            raise RuntimeError("no terminal event recorded")
        _, kind = min(cands, key=lambda c: (c[0], _PRECEDENCE[c[1]]))
        self.decisive = kind
        return _STATUS[kind], kind

    def report(self, teardown_end_ns: int, crossed) -> dict:
        """Measured times: overshoot (processing past the deadline, e.g. an in-flight OpenCV frame) is kept apart from
        teardown (stopping the capture thread, closing the input), which is not budgeted."""
        rel = lambda t: None if t is None else round((t - self.start_ns) / 1e9, 6)  # noqa: E731
        end = self.processing_end_ns
        return {"max_duration_s": self.cap_s, "scope": "warm-up + measurement, from the moment the input is open",
                "processing_elapsed_s": rel(end),
                "deadline_exceeded": end > self.deadline_ns,
                "deadline_overshoot_s": round(max(0, end - self.deadline_ns) / 1e9, 6),
                "teardown_s": round((teardown_end_ns - end) / 1e9, 6),
                "frame_completed_after_deadline": crossed,
                "decisive_event": self.decisive,
                "events_s": {"clock": "perf_counter, seconds from the moment the input is open",
                             "measurement_start": rel(self.measure_start_ns),
                             "scheduled_measurement_end": rel(self.scheduled_end_ns),
                             "deadline": rel(self.deadline_ns), "cancel": rel(self.cancel_ns),
                             "cancel_basis": self.cancel_basis, "success": rel(self.success_ns),
                             "input_end": rel(self.input_end_ns), "processing_end": rel(end),
                             "terminal_commitment": rel(self.committed_ns)}}


def _watch_signal_receipt(cancel: CancelSignal) -> None:
    """Timestamp SIGTERM/SIGINT when they arrive. Python runs signal handlers only in the main thread between
    bytecodes, so a signal arriving during a long OpenCV call would otherwise be noticed only after that call
    returns. The C-level handler writes the signal number to the wakeup fd at once; this thread (OpenCV releases the
    GIL) records the receipt. Nothing is interrupted. Unavailable platforms keep the handler-time receipt."""
    try:
        r, w = os.pipe()
        os.set_blocking(w, False)
        signal.set_wakeup_fd(w, warn_on_full_buffer=False)
    except (ValueError, OSError, AttributeError):  # pragma: no cover - not POSIX / not the main thread
        return

    def watch():
        while True:
            try:
                data = os.read(r, 64)
            except OSError:  # pragma: no cover
                return
            if not data:  # pragma: no cover
                return
            if any(b in (signal.SIGTERM, signal.SIGINT) for b in data):
                cancel.set()
    threading.Thread(target=watch, name="signal-receipt", daemon=True).start()


def _cpu(a, b, elapsed_s: float) -> Optional[dict]:
    if a is None or b is None or elapsed_s <= 0:
        return None
    used = (b.user - a.user) + (b.system - a.system)
    return {"process_cpu_s": round(used, 4), "cpu_equivalents_used": round(used / elapsed_s, 4),
            "interval_s": round(elapsed_s, 6),
            "note": "this process's user+system CPU time / the monotonic interval between the two CPU readings "
                    "(1.0 = one CPU busy)"}


def _ru_maxrss_mb() -> Optional[float]:
    try:
        import resource
        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2)  # Linux: KiB
    except Exception:
        return None


def verify_packets(packets: list[dict], patches: int, valid) -> dict:
    """Decode each retained packet with the production decoder against the receiver contract (not timed)."""
    ok, bad = 0, []
    for p in packets:
        wire = bytes.fromhex(p["wire_hex"])
        d = v1.decode_frame(wire[:-1], expected_patches=patches, valid=valid) if wire.endswith(b"\x00") else None
        if d is not None and d.accepted and d.frame_id == p["wire_frame_id"]:
            ok += 1
        else:
            bad.append({"frame_id": p["frame_id"], "reason": d.reason if d else "no 0x00 delimiter"})
    return {"checked": len(packets), "valid": ok, "invalid": bad[:10]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="medt_sim.perf.embedded", description=__doc__.split("\n\n")[0])
    ap.add_argument("--spec", help="JSON spec file (EmbeddedSpec); CLI options override it")
    ap.add_argument("--out", help="write the JSON result here (default: stdout)")
    ap.add_argument("--cancel-stdin", action="store_true",
                    help="ADR-0017: a 'cancel' line or end of input cancels the run (a local run's parent uses this)")
    for k, f in EmbeddedSpec.model_fields.items():
        ap.add_argument("--" + k.replace("_", "-"), dest=k, default=None)
    a = ap.parse_args(argv)
    d = json.loads(Path(a.spec).read_text(encoding="utf-8")) if a.spec else {}
    for k in EmbeddedSpec.model_fields:
        v = getattr(a, k)
        if v is not None:
            d[k] = json.loads(v) if v[:1] in "0123456789-[{" or v in ("true", "false", "null") else v
    spec = EmbeddedSpec.model_validate(d)
    cancel = CancelSignal()

    def on_signal(signum, _frame):
        cancel.set()
    # SIGBREAK: Windows CTRL_BREAK_EVENT (a local run started in its own process group is cancelled this way)
    for sig in (signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGBREAK", None)):
        if sig is not None:
            signal.signal(sig, on_signal)
    _watch_signal_receipt(cancel)
    if a.cancel_stdin:
        def watch_stdin():
            for line in sys.stdin:
                if line.strip() == "cancel":
                    break
            cancel.set()
        threading.Thread(target=watch_stdin, name="cancel-stdin", daemon=True).start()
    flog = Path(a.out).resolve().parent / FRAME_LOG_FILE if (spec.frame_log and a.out) else None
    res = Workload(spec, cancel, frame_log_path=flog).run()
    text = json.dumps(res, indent=1, default=str)
    if a.out:
        tmp = Path(a.out).with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, a.out)
    else:
        sys.stdout.write(text + "\n")
    w = res.get("window") or {}
    print(f"[embedded] {res['status']} {spec.mode} {spec.name}: counts={res['counts']} rates={w.get('rates')}",
          file=sys.stderr)
    return EXIT.get(res["status"], 1)


if __name__ == "__main__":
    sys.exit(main())
