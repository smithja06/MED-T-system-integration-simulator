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

from .. import __version__
from ..comms import v1
from ..comms.states import PROFILES
from ..contracts import SimulatorConfig
from ..integration import IntegrationConfig, export_wire_states, mapping_wire_states
from ..sources import SyntheticSource, VideoFileSource, resolve_media
from ..contracts import SyntheticSourceConfig, VideoSourceConfig
from ..tactile.classify import classify_feature_frame
from ..vision.pipeline import FeaturePipeline
from . import cgroup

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
    source: Literal["synthetic", "video"] = "synthetic"
    scene: Literal["uniform", "static_shapes", "translating_object", "global_translation"] = "global_translation"
    width: int = Field(640, ge=64, le=1920)
    height: int = Field(480, ge=64, le=1920)
    fps: float = Field(30.0, gt=0, le=240)
    speed_px_per_frame: float = Field(2.0, ge=-64, le=64)
    seed: int = 1234
    video: Optional[str] = Field(None, description="bare file name in the media directory")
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

    @model_validator(mode="after")
    def _check(self):
        if self.source == "video" and not self.video:
            raise ValueError("source 'video' needs 'video' (a file name in the media directory)")
        if self.canny_low >= self.canny_high:
            raise ValueError("canny_low must be less than canny_high")
        return self


def resolve(spec: EmbeddedSpec) -> tuple[SimulatorConfig, IntegrationConfig]:
    rows, cols = PROFILES[spec.profile]
    vision = SimulatorConfig.model_validate({
        "source": {"kind": spec.source, "playback": "realtime" if spec.mode == "realtime" else "every_frame",
                   "synthetic": {"scene": spec.scene, "width": spec.width, "height": spec.height, "fps": spec.fps,
                                 "speed_px_per_frame": spec.speed_px_per_frame, "seed": spec.seed},
                   "video": {"file": spec.video, "loop": False}},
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
    def __init__(self, spec: EmbeddedSpec, cancel: Optional[threading.Event] = None):
        self.spec = spec
        self.cancel = cancel or threading.Event()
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

    def commit(self, rec: tuple, measured: bool, acquire_ms: Optional[float]) -> None:
        """Record one computed frame. The wire id advances for every prepared packet (measured or not)."""
        frame, frame_id, f, result, states, reason, wire, (t0, t1, t2, t3, t4) = rec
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

    # ------------------------------------------------------------------ modes
    def run_throughput(self) -> dict:
        sp = self.spec
        src = _open_source(sp, self.vision)
        n_total = sp.warmup_frames + sp.measure_frames
        t_start = time.perf_counter_ns()  # the cap covers warm-up + measurement from the moment the input is open
        deadline_ns = t_start + int(sp.max_duration_s * 1e9)
        loop_end_ns = None
        crossed = None  # frame index whose processing completed after the deadline
        a_ns = b_ns = None
        cpu_a = cpu_b = None
        status, reason = "completed", None
        proc = psutil.Process()
        try:
            for i in range(n_total):
                if self.cancel.is_set():
                    status, reason = "cancelled", f"cancelled after {i} of {n_total} frames"
                    break
                if time.perf_counter_ns() > deadline_ns:
                    status, reason = "incomplete", (f"max_duration_s {sp.max_duration_s} reached after {i} of "
                                                    f"{n_total} frames (between frames)")
                    break
                measured = i >= sp.warmup_frames
                if measured and a_ns is None:
                    phase("measure_start")
                    cpu_a, a_ns = proc.cpu_times(), time.perf_counter_ns()
                ta = time.perf_counter_ns()
                frame = src.read()
                tb = time.perf_counter_ns()
                if frame is None:
                    status, reason = "incomplete", f"input exhausted after {i} of {n_total} frames"
                    break
                if measured:
                    self.counts["offered"] += 1
                self.step(frame, i, tb, measured, (tb - ta) / 1e6)
                t_done = time.perf_counter_ns()
                if measured:
                    b_ns = t_done
                # an in-flight frame (OpenCV is never interrupted) may cross the deadline: a frame completing after it
                # never satisfies the within-budget target, even when it is the last one
                if t_done > deadline_ns:
                    crossed = i
                    status, reason = "incomplete", (
                        f"max_duration_s {sp.max_duration_s} exceeded during frame {i} "
                        f"({'measured' if measured else 'warm-up'}; it completed "
                        f"{(t_done - deadline_ns) / 1e9:.3f} s after the deadline): {self.counts['completed']} of "
                        f"{sp.measure_frames} measured frames completed, target not met within the budget")
                    break
            loop_end_ns = time.perf_counter_ns()
            if a_ns is not None:
                cpu_b, cpu_b_ns = proc.cpu_times(), time.perf_counter_ns()
                phase("measure_end")
        finally:
            if loop_end_ns is None:
                loop_end_ns = time.perf_counter_ns()
            src.close()
        duration = _duration(sp.max_duration_s, t_start, deadline_ns, loop_end_ns, time.perf_counter_ns())
        duration["frame_completed_after_deadline"] = crossed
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
                   "cpu": _cpu(cpu_a, cpu_b, (cpu_b_ns - a_ns) / 1e9)}
        return {"status": status, "reason": reason, "window": win, "duration": duration}

    def run_realtime(self) -> dict:
        sp = self.spec
        src = _open_source(sp, self.vision)
        lock = threading.Condition()
        slot: list = []  # at most one (frame, frame_id, capture_ns, acquire_ms)
        state = {"done": False, "occupied_on_capture": 0, "captures": 0, "error": None}
        t_start = time.perf_counter_ns()
        deadline_ns = t_start + int(sp.max_duration_s * 1e9)
        a_ns = t_start + int(sp.warmup_s * 1e9)  # scheduled boundaries
        b_ns = a_ns + int(sp.measure_s * 1e9)
        # membership never extends past the deadline: work completing after it cannot count toward the target
        bm_ns = min(b_ns, deadline_ns)
        end = {"ns": None}  # ACTUAL end of the run (monotonic), set under the lock when the processing loop stops
        stop = threading.Event()

        def capture():
            i = 0
            t0_src = None
            try:
                while not stop.is_set() and not self.cancel.is_set():
                    ta = time.perf_counter_ns()
                    frame = src.read()
                    tb = time.perf_counter_ns()
                    if frame is None:
                        break
                    if t0_src is None:
                        t0_src = frame.source_time_s
                    due = t_start + int((frame.source_time_s - t0_src) * 1e9)  # paced at SOURCE time
                    wait = (due - time.perf_counter_ns()) / 1e9
                    if wait > 0 and stop.wait(wait):
                        break
                    now = time.perf_counter_ns()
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
        status, reason = "completed", None
        end_kind = "window_end"
        crossed = None  # frame id whose processing completed after the deadline (in flight when it passed)
        th = threading.Thread(target=capture, name="rt-capture", daemon=True)
        th.start()
        try:
            while True:
                now = time.perf_counter_ns()
                if self.cancel.is_set():
                    status, reason, end_kind = "cancelled", "cancelled during the run", "cancelled"
                    break
                if now > deadline_ns:
                    end_kind = "max_duration"
                    status, reason = "incomplete", (
                        f"max_duration_s {sp.max_duration_s} reached before the target (warm-up {sp.warmup_s} s + "
                        f"measurement {sp.measure_s} s)")
                    break
                if cpu_a is None and now >= a_ns:
                    phase("measure_start")
                    cpu_a, cpu_a_ns = proc.cpu_times(), time.perf_counter_ns()
                if now > b_ns:
                    break
                with lock:
                    if not slot:
                        if state["done"]:
                            end_kind = "input_ended"
                            break
                        lock.wait(max(0.001, min(0.05, (deadline_ns - now) / 1e9)))
                        if not slot:
                            continue
                    frame, fid, cap_ns, acq = slot.pop()
                t_take = time.perf_counter_ns()
                rec = self.compute(frame, fid, cap_ns)
                t_done = time.perf_counter_ns()
                if t_done > deadline_ns and crossed is None:
                    crossed = fid
                # membership: completion time in [A, min(B, deadline)]
                member = a_ns <= t_done <= bm_ns
                self.commit(rec, measured=member, acquire_ms=None)
                if member:
                    self._add("capture_to_done_ms", (t_done - cap_ns) / 1e6)
                    self._add("wait_in_slot_ms", (t_take - cap_ns) / 1e6)
                if t_done > bm_ns:
                    break
        finally:
            with lock:
                end["ns"] = time.perf_counter_ns()  # processing ended (any in-flight frame has finished)
            if cpu_a is not None:
                cpu_b, cpu_b_ns = proc.cpu_times(), time.perf_counter_ns()
                phase("measure_end")
            stop.set()
            th.join(5)
            src.close()
        duration = _duration(sp.max_duration_s, t_start, deadline_ns, end["ns"], time.perf_counter_ns())
        duration["frame_completed_after_deadline"] = crossed
        # outcome, decided once from the monotonic times (cancellation and failures keep their semantics):
        # completed only if the scheduled window end lies within the budget AND was reached
        if state["error"]:
            status, reason, end_kind = "failed", state["error"], "error"
        elif status == "cancelled":
            pass
        elif end["ns"] >= b_ns and b_ns <= deadline_ns:
            status, reason, end_kind = "completed", None, "window_end"
        elif end["ns"] > deadline_ns or end_kind == "max_duration":
            status, end_kind = "incomplete", "max_duration"
            reason = (f"max_duration_s {sp.max_duration_s} reached before the target (warm-up {sp.warmup_s} s + "
                      f"measurement {sp.measure_s} s)"
                      + (f"; frame {crossed} was in flight and completed {duration['deadline_overshoot_s']:.3f} s "
                         "after the deadline" if crossed is not None else ""))
        else:
            status, reason, end_kind = "incomplete", "input ended before the end of the measurement window", \
                "input_ended"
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
            cv2.setNumThreads(sp.cv_threads)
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
        mem = _MemSampler()
        mem.start()
        try:
            out = self.run_throughput() if sp.mode == "throughput" else self.run_realtime()
        except Exception as e:
            out = {"status": "failed", "reason": f"{type(e).__name__}: {e}"[:400], "window": None}
        finally:
            mem.stop_evt.set()
            mem.join(2)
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


def _duration(cap_s: float, t_start: int, deadline_ns: int, processing_end_ns: int, teardown_end_ns: int) -> dict:
    """The duration cap, measured: overshoot (processing that ran past the deadline, e.g. an in-flight OpenCV
    frame) is kept apart from teardown (stopping the capture thread, closing the input), which is not budgeted."""
    return {"max_duration_s": cap_s, "scope": "warm-up + measurement, from the moment the input is open",
            "processing_elapsed_s": round((processing_end_ns - t_start) / 1e9, 6),
            "deadline_exceeded": processing_end_ns > deadline_ns,
            "deadline_overshoot_s": round(max(0, processing_end_ns - deadline_ns) / 1e9, 6),
            "teardown_s": round((teardown_end_ns - processing_end_ns) / 1e9, 6)}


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
    for k, f in EmbeddedSpec.model_fields.items():
        ap.add_argument("--" + k.replace("_", "-"), dest=k, default=None)
    a = ap.parse_args(argv)
    d = json.loads(Path(a.spec).read_text(encoding="utf-8")) if a.spec else {}
    for k in EmbeddedSpec.model_fields:
        v = getattr(a, k)
        if v is not None:
            d[k] = json.loads(v) if v[:1] in "0123456789-[{" or v in ("true", "false", "null") else v
    spec = EmbeddedSpec.model_validate(d)
    cancel = threading.Event()

    def on_signal(signum, _frame):
        cancel.set()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, on_signal)
    res = Workload(spec, cancel).run()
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
