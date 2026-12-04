"""Phase 5A: reproducible controlled experiments on the REAL integrated simulator.

One experiment at a time (a short sequential queue). Each run:

    preparing -> warmup -> measuring -> stopping -> completed | incomplete | cancelled | failed

* Ownership: the run configures the vision engine and the integrated session and starts it through
  ``IntegrationCoordinator.configure_and_start`` (one operation-gate section) and then OWNS the integrated session
  (``experiment_owner``): standalone and integrated controls are refused until the experiment stops it.
* Windows: warm-up samples are never in the measurement statistics. The measurement window is
  [mark A, mark B] in wall clock (perf_counter_ns); rates use the ACTUAL elapsed window, counters are deltas of the
  sessions' cumulative counters between the marks (cumulative session totals are reported separately).
* Statuses: ``completed`` (full window, trajectory authority complete), ``incomplete`` (window measured but the
  receiver-event history was lost, the source ended early, or the session reported an error), ``cancelled``
  (user cancel; partial data kept, flagged), ``failed`` (could not start or measure).
* Results are local JSON files (bounded count) in ``results/experiments`` (``MEDT_SIM_RESULTS_DIR``); no images,
  video content, tokens or user paths are stored.
"""
from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import io
import json
import logging
import os
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..contracts import CompensationMode, DisPreset, PlaybackMode, SimulatorConfig, SyntheticSourceConfig
from ..engine import STAGES
from ..integration import CLASSIFIERS, PROFILES, IntegrationConfig
from ..sources import resolve_media
from .live import EventBus
from .resources import ResourceMonitor, cpu_from_times, environment
from .stats import (CPU_CONVENTION, METRIC_DEFINITIONS, PERCENTILE_METHOD, RATE_DEFINITIONS, STD_METHOD, Reservoir,
                    summarize)

log = logging.getLogger(__name__)

MAX_QUEUE = 10
MAX_RESULTS = 100
MAX_RESOURCE_SAMPLES = 600
MAX_TIMELINE_BINS = 180
TRUNCATE_LIMIT = 0.2  # TD-13: no unrestricted sustained-truncation experiments before Phase 5B


def results_dir() -> Path:
    env = os.environ.get("MEDT_SIM_RESULTS_DIR")
    return Path(env).resolve() if env else (Path(__file__).resolve().parents[3] / "results" / "experiments")


class ExperimentBusy(RuntimeError):
    pass


# ------------------------------------------------------------------------------------------------ specification
class ExperimentSpec(BaseModel):
    """One run. Fields map onto the existing validated contracts (SimulatorConfig, IntegrationConfig)."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field("experiment", min_length=1, max_length=80)
    source_kind: Literal["synthetic", "video", "webcam"] = "synthetic"
    synthetic: SyntheticSourceConfig = SyntheticSourceConfig()
    video_file: Optional[str] = None
    video_loop: bool = True
    webcam_device: int = Field(0, ge=0, le=16)
    playback: PlaybackMode = "realtime"
    process_width: int = Field(320, ge=64, le=1920)
    canny_low: int = Field(60, ge=0, le=1000)
    canny_high: int = Field(150, ge=1, le=1000)
    dis_preset: DisPreset = "ultrafast"
    compensation: CompensationMode = "none"
    profile: Literal["experimental24", "legacy16"] = "experimental24"
    strategy: str = "combined_table"
    experimental_mapping: Optional[str] = None
    legacy_mapping: Optional[str] = None
    normalization: Optional[dict] = None
    send_hz: float = Field(20.0, gt=0, le=200)
    delivery_delay_us: int = Field(0, ge=0, le=5_000_000)
    drop_probability: float = Field(0.0, ge=0, le=1)
    corrupt_probability: float = Field(0.0, ge=0, le=1)
    truncate_probability: float = Field(0.0, ge=0, le=TRUNCATE_LIMIT,
                                        description="Limited until TD-13 (open-frame provenance growth) is fixed")
    uart_seed: int = Field(1, ge=0)
    motor_command_timeout_us: Optional[int] = Field(250_000, ge=1)
    warmup_s: float = Field(2.0, ge=0, le=30)
    measure_s: float = Field(15.0, ge=1, le=120)
    measure_frames: Optional[int] = Field(None, ge=1, le=10_000,
                                          description="Stop earlier once this many frames were processed")
    instrumentation: Literal["full", "reduced"] = "full"
    resource_sample_s: float = Field(0.5, ge=0.1, le=5)

    @model_validator(mode="after")
    def _check(self):
        if self.strategy not in CLASSIFIERS:
            raise ValueError(f"unknown strategy {self.strategy!r}")
        if self.source_kind == "video" and not self.video_file:
            raise ValueError("a recorded-video experiment needs video_file")
        if self.canny_low >= self.canny_high:
            raise ValueError("canny_low must be below canny_high")
        return self

    def vision_patch(self) -> dict:
        src = {"kind": self.source_kind, "playback": self.playback, "synthetic": self.synthetic.model_dump()}
        if self.source_kind == "video":
            src["video"] = {"file": self.video_file, "loop": self.video_loop}
        if self.source_kind == "webcam":
            src["webcam"] = {"device_index": self.webcam_device}
        return {"source": src, "preprocessing": {"process_width": self.process_width},
                "grid": {"mode": PROFILES[self.profile]["grid"]},
                "edge": {"canny_low": self.canny_low, "canny_high": self.canny_high},
                "flow": {"preset": self.dis_preset}, "compensation": {"mode": self.compensation}}

    def integration_patch(self) -> dict:
        p = {"profile": self.profile, "strategy": self.strategy, "experimental_mapping": self.experimental_mapping,
             "legacy_mapping": self.legacy_mapping, "send_hz": self.send_hz,
             "uart": {"delivery_delay_us": self.delivery_delay_us, "drop_probability": self.drop_probability,
                      "corrupt_probability": self.corrupt_probability,
                      "truncate_probability": self.truncate_probability, "seed": self.uart_seed},
             "motor": {"command_timeout_us": self.motor_command_timeout_us}}
        if self.normalization is not None:
            p["normalization"] = self.normalization
        return p

    def resolve(self, engine_cfg: SimulatorConfig, int_cfg: IntegrationConfig) -> tuple[dict, dict]:
        """Validate against the actual contracts; returns the resolved (vision, integration) configurations."""
        def merge(base: dict, patch: dict) -> dict:
            out = dict(base)
            for k, v in patch.items():
                out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
            return out
        vis = SimulatorConfig.model_validate(merge(engine_cfg.model_dump(), self.vision_patch()))
        integ = IntegrationConfig.model_validate(merge(int_cfg.model_dump(), self.integration_patch()))
        return vis.model_dump(), integ.model_dump()


def _cfg(model) -> dict:
    return {k: v for k, v in model.model_dump().items() if k != "revision"}


def _h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


_HASH_CACHE: dict[tuple, str] = {}


def input_identity(spec: ExperimentSpec) -> dict:
    if spec.source_kind == "synthetic":
        params = spec.synthetic.model_dump()
        return {"kind": "synthetic", "parameters": params, "identity": "synthetic:" + _h(params),
                "reproducible": True,
                "note": "deterministic generator (scene, size, fps, speed, seed); with realtime playback the frames "
                        "PROCESSED depend on host timing (latest-frame policy)"}
    if spec.source_kind == "video":
        p = resolve_media(spec.video_file)
        st = p.stat()
        key = (str(p), st.st_size, st.st_mtime_ns)
        if key not in _HASH_CACHE:
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            _HASH_CACHE[key] = h.hexdigest()
        return {"kind": "video", "file_name": p.name, "size_bytes": st.st_size, "sha256": _HASH_CACHE[key],
                "identity": "sha256:" + _HASH_CACHE[key][:16], "loop": spec.video_loop, "reproducible": True,
                "note": "content hash identifies the input (not the file name); video content is never exported"}
    return {"kind": "webcam", "device_index": spec.webcam_device, "identity": f"webcam:{spec.webcam_device}",
            "reproducible": False, "note": "live camera: NON-REPRODUCIBLE observational run"}


# ------------------------------------------------------------------------------------------------ collection
class Collector:
    """Per-run event subscriber. Only events of THIS run's sessions inside the measurement window are recorded."""

    VISION_STAGES = tuple(s for s in STAGES if s not in ("acquire", "jpeg_encode", "publish_serialize"))

    def __init__(self, detailed: bool):
        self.detailed = detailed
        self.measuring = False
        self.vision_sessions: set[str] = set()
        self.integrated_session: Optional[str] = None
        self.t0_ns = 0
        u = {k: "ms" for k in METRIC_DEFINITIONS}
        for k in ("virtual_transport", "virtual_receiver", "virtual_enqueue_to_applied"):
            u[k] = "us"
        self.res = {k: Reservoir(u[k], seed=i) for i, k in enumerate(METRIC_DEFINITIONS)}
        self.categories: dict[str, int] = {}
        self.wire_states: dict[str, int] = {}
        self.events = {"completed": 0, "captured": 0, "published": 0, "republished": 0, "classified": 0,
                       "applied": 0, "application_skipped": 0, "explicit_off_applications": 0}
        self.max_expired_channels = 0
        self.segments_first: Optional[int] = None
        self.segments_last: Optional[int] = None
        self.bins: dict[int, list] = {}

    def __call__(self, ev: dict) -> None:
        if not self.measuring:
            return
        k = ev.get("ev")
        if k in ("completed", "captured", "published", "republished"):
            if ev.get("session") not in self.vision_sessions:
                return
            self.events[k] += 1
            if not self.detailed:
                return
            if k == "completed":
                for st, v in (ev.get("stage_ms") or {}).items():
                    if st in self.res:
                        self.res[st].add(v)
                self.res["frame_age_at_processing"].add((ev["start_ns"] - ev["capture_ns"]) / 1e6)
                b = int((ev["end_ns"] - self.t0_ns) // 1_000_000_000)
                if 0 <= b < MAX_TIMELINE_BINS:
                    slot = self.bins.setdefault(b, [0, 0.0])
                    slot[0] += 1
                    slot[1] += (ev.get("stage_ms") or {}).get("total", 0.0)
            elif k == "captured":
                self.res["acquire"].add(ev.get("acquire_ms"))
            else:
                self.res["jpeg_encode"].add(ev.get("jpeg_encode_ms"))
                self.res["publish_serialize"].add(ev.get("publish_serialize_ms"))
            return
        if ev.get("integrated_session") != self.integrated_session:
            return
        if k == "classified":
            self.events["classified"] += 1
            if self.detailed:
                self.res["classify"].add(ev["classify_ms"])
                self.res["export"].add(ev.get("export_ms"))
                self.res["classification_total"].add(ev["total_ms"])
                for c, n in ev["categories"].items():
                    self.categories[c] = self.categories.get(c, 0) + n
                for w, n in ev["wire_states"].items():
                    self.wire_states[w] = self.wire_states.get(w, 0) + n
        elif k in ("applied", "application_skipped"):
            self.events[k] += 1
            if k == "applied" and self.detailed:
                self.res["motor_apply"].add(ev.get("motor_apply_ms"))
                if ev.get("explicit_off_channels"):
                    self.events["explicit_off_applications"] += 1
                enq, dl, ap = ev.get("vt_enqueue_us"), ev.get("vt_delivered_us"), ev.get("vt_applied_us")
                if enq is not None and ap is not None:
                    self.res["virtual_enqueue_to_applied"].add(ap - enq)
                    if dl is not None:
                        self.res["virtual_transport"].add(dl - enq)
                        if ev.get("basis") == "firmware_observed":  # see METRIC_DEFINITIONS["virtual_receiver"]
                            self.res["virtual_receiver"].add(ap - dl)
        elif k == "motor_advance" and self.detailed:
            self.res["motor_advance"].add(ev["advance_ms"])
            self.max_expired_channels = max(self.max_expired_channels, ev["expired_channels"])
            if self.segments_first is None:
                self.segments_first = ev["segments_total"]
            self.segments_last = ev["segments_total"]


# ------------------------------------------------------------------------------------------------ store
class ResultStore:
    def __init__(self, directory: Optional[Path] = None, max_results: int = MAX_RESULTS):
        self.dir = Path(directory) if directory else results_dir()
        self.max_results = max_results
        self._lock = threading.Lock()

    def _files(self) -> list[Path]:
        if not self.dir.is_dir():
            return []
        return sorted(self.dir.glob("exp-*.json"))

    def save(self, result: dict) -> None:
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / f".{result['id']}.tmp"
            tmp.write_text(json.dumps(result, indent=1), encoding="utf-8")
            os.replace(tmp, self.dir / f"{result['id']}.json")
            files = self._files()
            for f in files[: max(0, len(files) - self.max_results)]:  # bounded: oldest first (ids sort by time)
                f.unlink(missing_ok=True)

    def get(self, exp_id: str) -> Optional[dict]:
        if not exp_id.startswith("exp-") or "/" in exp_id or "\\" in exp_id or ".." in exp_id:
            return None
        p = self.dir / f"{exp_id}.json"
        if not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    def delete(self, exp_id: str) -> bool:
        if self.get(exp_id) is None:
            return False
        with self._lock:
            (self.dir / f"{exp_id}.json").unlink(missing_ok=True)
        return True

    def summaries(self) -> list[dict]:
        out = []
        for f in reversed(self._files()):
            try:
                r = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append(summary_row(r))
        return out


# ------------------------------------------------------------------------------------------------ runner
class ExperimentRunner:
    def __init__(self, engine, comms, integration, bus: EventBus, store: Optional[ResultStore] = None,
                 monitor: Optional[ResourceMonitor] = None, live=None):
        self.engine, self.comms, self.ic, self.bus = engine, comms, integration, bus
        self.store = store or ResultStore()
        self.monitor = monitor or ResourceMonitor()
        self.live = live
        self._lock = threading.Lock()
        self._queue: deque[tuple[str, ExperimentSpec]] = deque()
        self._active: Optional[dict] = None
        self._cancel = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._closed = False
        self._batch: Optional[str] = None
        self._test_hooks: dict = {}

    # ------------------------------------------------------------------ public
    @property
    def active_id(self) -> Optional[str]:
        a = self._active
        return a["id"] if a else None

    def enqueue(self, specs: list[dict]) -> list[str]:
        parsed = [ExperimentSpec.model_validate(x) for x in specs]
        if not parsed:
            raise ValueError("no experiment runs given")
        for sp in parsed:
            sp.resolve(self.engine.config, self.ic.config)  # contract validation now, not mid-queue
            if sp.source_kind == "video":
                resolve_media(sp.video_file)
        with self._lock:
            if self._closed:
                raise ExperimentBusy("the experiment runner is shut down")
            if len(self._queue) + len(parsed) + (1 if self._active else 0) > MAX_QUEUE:
                raise ExperimentBusy(f"at most {MAX_QUEUE} queued runs")
            if self._active is None and not self._queue:
                self._precheck()
            batch = uuid.uuid4().hex[:8]
            ids = []
            for sp in parsed:
                eid = "exp-" + _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
                self._queue.append((eid, sp, batch))
                ids.append(eid)
            self._cancel.clear()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._worker, name="experiments", daemon=True)
                self._thread.start()
            return ids

    def _precheck(self) -> None:
        if self.ic.session is not None:
            raise ExperimentBusy("an integrated session is active; stop it before running experiments")
        vs, cs = self.engine.session, self.comms.session
        if vs is not None and vs.state in ("running", "paused"):
            raise ExperimentBusy("a standalone vision session is running; stop it first")
        if cs is not None and cs.state == "running":
            raise ExperimentBusy("a standalone comms session is running; stop it first")

    def cancel(self) -> dict:
        with self._lock:
            dropped = [eid for eid, _, _ in self._queue]
            self._queue.clear()
            active = self._active["id"] if self._active else None
        self._cancel.set()
        return {"cancelled_active": active, "removed_from_queue": dropped}

    def shutdown(self, timeout_s: float = 30.0) -> None:
        with self._lock:
            self._closed = True
        self.cancel()
        if self._thread is not None:
            self._thread.join(timeout_s)

    def status(self) -> dict:
        with self._lock:
            a = dict(self._active) if self._active else None
            q = [{"id": eid, "name": sp.name, "warmup_s": sp.warmup_s, "measure_s": sp.measure_s}
                 for eid, sp, _ in self._queue]
        if a is not None:
            now = time.monotonic()
            a["phase_elapsed_s"] = round(now - a.pop("_phase_t0"), 2)
            a.pop("_spec", None)
        planned = sum(x["warmup_s"] + x["measure_s"] for x in q) + (
            (a["warmup_s"] + a["measure_s"]) if a else 0)
        return {"active": a, "queue": q, "planned_remaining_s_upper": round(planned, 1),
                "max_queue": MAX_QUEUE, "results_dir_name": self.store.dir.name,
                "defaults": ExperimentSpec().model_dump(), "options": {
                    "strategies": sorted(CLASSIFIERS), "profiles": sorted(PROFILES),
                    "truncate_limit": TRUNCATE_LIMIT}}

    # ------------------------------------------------------------------ worker
    def _worker(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._active = None
                    return
                eid, spec, batch = self._queue.popleft()
                self._active = {"id": eid, "name": spec.name, "phase": "preparing", "_phase_t0": time.monotonic(),
                                "warmup_s": spec.warmup_s, "measure_s": spec.measure_s, "batch": batch,
                                "measured_s": 0.0, "frames_measured": 0, "_spec": spec}
            try:
                result = self._run(eid, spec, batch)
            except Exception as e:  # never lose a run silently
                log.exception("experiment %s crashed", eid)
                result = self._failure_record(eid, spec, batch, f"runner error: {type(e).__name__}: {e}")
            try:
                self.store.save(result)
            except OSError as e:
                log.error("could not store experiment %s: %s", eid, e)
            with self._lock:
                if result["status"] == "cancelled":
                    self._queue.clear()
                self._active = None

    def _phase(self, name: str) -> None:
        with self._lock:
            if self._active is not None:
                self._active["phase"] = name
                self._active["_phase_t0"] = time.monotonic()

    def _counters(self, s) -> dict:
        out: dict = {"t_ns": time.perf_counter_ns()}
        vs = self.engine.session
        if vs is not None and vs.id in s.vision_sessions:
            with vs.lock:
                out["vision"] = {"session": vs.id, "state": vs.state, "captured": vs.captured,
                                 "completed": vs.completed, "superseded": vs.superseded, "failed": vs.failed,
                                 "discarded": sum(vs.discarded.values()), "published_unique": vs.publications_unique,
                                 "published_repeat": vs.publications_repeat,
                                 "publication_failures": vs.publication_failures}
        with s.lock:
            out["integrated"] = dict(s.counts)
            out["integrated_state"] = s.state
            out["motor_t_us"] = s.motor_t_us
        cs = s.comms
        if cs is not None:
            with cs.lock:
                out["comms"] = dict(cs.counts)
                out["comms"]["rx_applied_total"] = cs.rx_applied_total
                out["comms_state"] = cs.state
                out["vt_us"] = cs.vt_us
        out["cpu"] = self.monitor.cpu_times()
        return out

    def _run(self, eid: str, spec: ExperimentSpec, batch: str) -> dict:
        started = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
        detailed = spec.instrumentation == "full"
        vis_cfg, int_cfg = spec.resolve(self.engine.config, self.ic.config)
        ident = input_identity(spec)
        col = Collector(detailed)
        live_was = self.live.enabled if self.live is not None else None
        notes: list[str] = []
        s = None
        status, reason = "completed", None
        a = b = None
        samples: list[dict] = []
        cleanup = {"stopped": False, "error": None, "config_restored": None}
        prev_vis, prev_int = _cfg(self.engine.config), _cfg(self.ic.config)
        attempted = False
        try:
            if self._cancel.is_set():
                return self._failure_record(eid, spec, batch, "cancelled before start", status="cancelled")
            if not detailed and self.live is not None:
                self.live.set_enabled(False)  # reduced: live sampling paused for the run
            self.bus.add(col)
            attempted = True
            try:
                s = self.ic.configure_and_start(spec.vision_patch(), spec.integration_patch(), owner=eid)
            except Exception as e:
                return self._failure_record(eid, spec, batch, f"start failed: {type(e).__name__}: {e}",
                                            vis_cfg=vis_cfg, int_cfg=int_cfg, ident=ident)
            col.integrated_session = s.id
            col.vision_sessions = set(s.vision_sessions)
            # ---------------- warm-up (excluded from the measurement window)
            self._phase("warmup")
            if self._cancel.wait(spec.warmup_s):
                status, reason = "cancelled", "cancelled during warm-up (no measurement window)"
            elif s.state != "running":
                status, reason = "failed", f"integrated session {s.state} during warm-up: {s.error}"
            # ---------------- measurement
            if status == "completed":
                self._phase("measuring")
                self.monitor.sample()  # interval start for the periodic CPU sampler
                col.vision_sessions = set(s.vision_sessions)
                col.t0_ns = time.perf_counter_ns()
                a = self._counters(s)
                col.measuring = True
                t0 = time.monotonic()
                next_sample = t0 + spec.resource_sample_s
                while True:
                    now = time.monotonic()
                    el = now - t0
                    frames = col.events["completed"]
                    with self._lock:
                        if self._active is not None:
                            self._active["measured_s"] = round(el, 2)
                            self._active["frames_measured"] = frames
                    if el >= spec.measure_s or (spec.measure_frames and frames >= spec.measure_frames):
                        break
                    if s.state != "running":
                        status, reason = "incomplete", f"integrated session {s.state} during measurement: {s.error}"
                        break
                    vs = self.engine.session
                    if vs is None or vs.id not in s.vision_sessions or vs.state != "running":
                        status = "incomplete"
                        reason = f"vision session {'ended' if vs is None else vs.state} during measurement"
                        break
                    if detailed and now >= next_sample and len(samples) < MAX_RESOURCE_SAMPLES:
                        smp = self.monitor.sample()
                        try:
                            smp["fifo_bytes"] = self.comms.snapshot().get("fifo_bytes")
                        except Exception:
                            smp["fifo_bytes"] = None
                        smp["t_s"] = round(now - t0, 3)
                        samples.append(smp)
                        next_sample += spec.resource_sample_s
                    hook = self._test_hooks.get("measuring_tick")
                    if hook:
                        hook(el)
                    if self._cancel.wait(min(0.05, spec.resource_sample_s)):
                        status, reason = "cancelled", f"cancelled after {el:.2f} s of measurement"
                        break
                b = self._counters(s)
                col.measuring = False
        finally:
            self.bus.remove(col)
            if s is not None:
                self._phase("stopping")
                try:
                    self.ic.stop(owner=eid)
                    cleanup["stopped"] = True
                except Exception as e:
                    cleanup["error"] = f"{type(e).__name__}: {e}"
                    status = "failed"
                    reason = (reason + "; " if reason else "") + f"cleanup incomplete: {cleanup['error']}"
            if attempted and not cleanup["error"]:
                cleanup["config_restored"] = self._restore(prev_vis, prev_int)
            if live_was is not None:
                self.live.set_enabled(live_was)
        return self._build(eid, spec, batch, started, status, reason, s, a, b, col, samples, vis_cfg, int_cfg,
                           ident, cleanup, notes)

    def _restore(self, vis: dict, integ: dict):
        """Put back the user's vision and integration configuration (gated coordinator paths). An experiment's
        settings never persist as the workstation configuration."""
        try:
            if _cfg(self.engine.config) != vis:
                self.ic.route_vision_config(vis)
            if _cfg(self.ic.config) != integ:
                self.ic.update_config(integ)
            return True
        except Exception as e:
            log.error("could not restore the configuration after an experiment: %s", e)
            return f"{type(e).__name__}: {e}"

    # ------------------------------------------------------------------ result assembly
    def _base(self, eid, spec, batch, started, vis_cfg=None, int_cfg=None, ident=None) -> dict:
        return {"schema": "medt-sim/experiment-result/1", "id": eid, "name": spec.name, "batch": batch,
                "started_utc": started, "finished_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
                "spec": spec.model_dump(), "resolved": {"vision": vis_cfg, "integration": int_cfg},
                "input": ident, "environment": environment(),
                "policy": {"warmup_s": spec.warmup_s, "measure_s": spec.measure_s,
                           "measure_frames": spec.measure_frames, "instrumentation": spec.instrumentation,
                           "resource_sample_s": spec.resource_sample_s,
                           "window": "warm-up excluded; measurement window = [mark A, mark B] wall clock"},
                "definitions": {"metrics": METRIC_DEFINITIONS, "rates": RATE_DEFINITIONS,
                                "percentiles": PERCENTILE_METHOD, "std": STD_METHOD, "cpu": CPU_CONVENTION},
                "limitations": LIMITATIONS}

    def _failure_record(self, eid, spec, batch, reason, status="failed", vis_cfg=None, int_cfg=None,
                        ident=None) -> dict:
        r = self._base(eid, spec, batch, _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
                       vis_cfg, int_cfg, ident)
        r.update({"status": status, "complete": False, "reason": reason, "measurement": None})
        return r

    def _build(self, eid, spec, batch, started, status, reason, s, a, b, col, samples, vis_cfg, int_cfg, ident,
               cleanup, notes) -> dict:
        r = self._base(eid, spec, batch, started, vis_cfg, int_cfg, ident)
        r["identities"] = {
            "integrated_session_id": s.id if s else None, "vision_session_ids": list(s.vision_sessions) if s else [],
            "comms_session_id": s.comms_session_id if s else None,
            "classifier_id": s.clf_id if s else None, "classifier_strategy": s.clf.strategy if s else None,
            "normalization_id": s.norm.config_id() if s else None, "mapping_id": s.mapping_id if s else None,
            "mapping_name": s.mapping.name if s and s.mapping else None,
            "legacy_mapping_id": s.legacy_id if s else None, "motor_config_id": _h(int_cfg["motor"]),
            "vision_config_id": _h({k: v for k, v in vis_cfg.items() if k != "revision"}),
            "grid": PROFILES[spec.profile]["grid"], "receiver_profile": spec.profile}
        r["cleanup"] = cleanup
        if a is None or b is None:
            r.update({"status": status if status != "completed" else "failed", "complete": False,
                      "reason": reason or "no measurement window", "measurement": None})
            return r
        elapsed = (b["t_ns"] - a["t_ns"]) / 1e9

        def delta(group):
            ga, gb = a.get(group) or {}, b.get(group) or {}
            return {k: gb[k] - ga.get(k, 0) for k in gb if isinstance(gb[k], (int, float))}
        dv, di, dc = delta("vision"), delta("integrated"), delta("comms")
        rate = (lambda n: round(n / elapsed, 3) if (n is not None and elapsed > 0) else None)
        motors = s.motors is not None
        lost = di.get("rx_events_lost", 0)
        if status == "completed" and lost:
            status, reason = "incomplete", f"receiver-event history lost {lost} event(s): trajectory authority incomplete"
        if status == "completed" and spec.measure_frames and col.events["completed"] < spec.measure_frames \
                and elapsed < spec.measure_s:
            status = "incomplete"
        stats = {k: v.summary() for k, v in col.res.items()} if col.detailed else {}
        if col.detailed and s.comms is not None:
            with s.comms.lock:
                enc = [v for t, v in s.comms.encode_ms if a["t_ns"] <= t <= b["t_ns"]]
            stats["packet_encode"] = {**summarize(enc, "ms"), "offered": len(enc), "approximate": False}
        cpu = cpu_from_times(a["cpu"], b["cpu"])
        res_summary = {"cpu_from_cpu_times": cpu,
                       "sampled": {
                           "count": len(samples),
                           "cpu_pct_one_cpu": summarize([x.get("cpu_pct_one_cpu") for x in samples], "%"),
                           "rss_mb": summarize([x.get("rss_mb") for x in samples], "MiB"),
                           "rss_mb_peak": max((x["rss_mb"] for x in samples if x.get("rss_mb") is not None),
                                              default=None),
                           "threads_max": max((x["threads"] for x in samples if x.get("threads") is not None),
                                              default=None),
                           "native_cpu_pct_one_cpu": summarize([x.get("native_cpu_pct_one_cpu") for x in samples], "%"),
                           "native_rss_mb_peak": max((x["native_rss_mb"] for x in samples
                                                      if x.get("native_rss_mb") is not None), default=None),
                           "fifo_bytes": summarize([x.get("fifo_bytes") for x in samples], "bytes"),
                       } if samples else None,
                       "logical_cpus": os.cpu_count(), "convention": CPU_CONVENTION,
                       "boundary": "backend process (all threads incl. HTTP server and publisher) and native firmware "
                                   "children separately; the browser is not measured"}
        captured = dv.get("captured")
        r.update({
            "status": status, "complete": status == "completed", "reason": reason,
            "measurement": {
                "elapsed_s": round(elapsed, 4), "configured_measure_s": spec.measure_s,
                "frames_processed": dv.get("completed"),
                "rates": {"capture_fps": rate(captured), "processing_fps": rate(dv.get("completed")),
                          "publish_fps": rate(dv.get("published_unique")),
                          "classification_hz": rate(di.get("frames_classified")),
                          "send_hz": rate(dc.get("generated")),
                          "apply_hz": rate(di.get("motor_applications") if motors else dc.get("applied"))},
                "counters": {"vision": dv, "integrated": di, "comms": dc,
                             "superseded_fraction": round(dv["superseded"] / captured, 4) if captured else None,
                             "events_observed": col.events if col.detailed else None},
                "cumulative_at_end": {"vision": b.get("vision"), "integrated": b.get("integrated"),
                                      "comms": b.get("comms")},
                "virtual": {"comms_vt_us_start": a.get("vt_us"), "comms_vt_us_end": b.get("vt_us"),
                            "motor_t_us_start": a.get("motor_t_us"), "motor_t_us_end": b.get("motor_t_us")},
                "stats": stats,
                "distributions": {"categories": col.categories, "wire_states": col.wire_states} if col.detailed
                else None,
                "motors": {"applications": di.get("motor_applications"), "skipped": di.get("applications_skipped"),
                           "explicit_off_applications": col.events["explicit_off_applications"] if col.detailed
                           else None,
                           "max_expired_channels": col.max_expired_channels if col.detailed else None,
                           "segments_committed": (col.segments_last - col.segments_first)
                           if col.segments_first is not None else None} if motors else None,
                "trajectory": {"complete": lost == 0, "lost_events": lost},
                "resources": res_summary,
                "resource_samples": samples,
                "timeline": [{"t_s": k, "frames_completed": v[0],
                              "processing_total_ms_mean": round(v[1] / v[0], 4) if v[0] else None}
                             for k, v in sorted(col.bins.items())],
            },
        })
        return r


LIMITATIONS = [
    "Desktop measurements on this host; NOT Raspberry Pi CM4 performance (Phase 5B adds container limits).",
    "Wall-clock durations and comms virtual times are separate; no end-to-end camera-to-motor latency is computed.",
    "Native legacy receiver time is the host observation window, not measured physical firmware latency.",
    "Normalization is not separable from classification (classify includes it).",
    "CPU and memory cover the backend process (incl. HTTP server and publisher) and native children; the browser "
    "is not measured.",
    "Realtime playback: the frames processed depend on host timing (latest-frame policy).",
    "Fault experiments are bounded: truncation probability <= 0.2 until TD-13 is fixed.",
    "Performance only: nothing here measures perceptual or tactile effectiveness.",
]


# ------------------------------------------------------------------------------------------------ comparison/export
def _get(d, path):
    for p in path.split("."):
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


COMPARE_METRICS = [
    ("capture_fps", "measurement.rates.capture_fps", "fps"),
    ("processing_fps", "measurement.rates.processing_fps", "fps"),
    ("classification_hz", "measurement.rates.classification_hz", "Hz"),
    ("send_hz", "measurement.rates.send_hz", "Hz"),
    ("apply_hz", "measurement.rates.apply_hz", "Hz"),
    ("processing_total_mean_ms", "measurement.stats.total.mean", "ms"),
    ("processing_total_p50_ms", "measurement.stats.total.p50", "ms"),
    ("processing_total_p95_ms", "measurement.stats.total.p95", "ms"),
    ("processing_total_p99_ms", "measurement.stats.total.p99", "ms"),
] + [(f"{st}_mean_ms", f"measurement.stats.{st}.mean", "ms") for st in
     ("acquire", "resize", "grayscale", "canny", "edge_aggregation", "dis_flow", "flow_aggregation",
      "motion_compensation", "classify", "export", "packet_encode", "motor_apply", "jpeg_encode")] + [
    ("cpu_backend_pct_one_cpu", "measurement.resources.cpu_from_cpu_times.backend_cpu_pct_one_cpu", "%"),
    ("cpu_backend_equivalents", "measurement.resources.cpu_from_cpu_times.backend_cpu_equivalents", "CPUs"),
    ("rss_peak_mb", "measurement.resources.sampled.rss_mb_peak", "MiB"),
    ("superseded_fraction", "measurement.counters.superseded_fraction", "fraction"),
    ("packets_generated", "measurement.counters.comms.generated", "count"),
    ("packets_accepted", "measurement.counters.comms.accepted", "count"),
    ("packets_rejected", "measurement.counters.comms.rejected", "count"),
    ("packets_dropped", "measurement.counters.comms.dropped", "count"),
    ("packets_incomplete", "measurement.counters.comms.incomplete", "count"),
    ("packets_unresolved", "measurement.counters.comms.unresolved", "count"),
    ("virtual_enqueue_to_applied_p50_us", "measurement.stats.virtual_enqueue_to_applied.p50", "us"),
    ("virtual_enqueue_to_applied_p95_us", "measurement.stats.virtual_enqueue_to_applied.p95", "us"),
]

CONDITIONS = [
    ("input", "input.identity"), ("receiver_profile", "spec.profile"), ("process_width", "spec.process_width"),
    ("strategy", "spec.strategy"), ("compensation", "spec.compensation"), ("dis_preset", "spec.dis_preset"),
    ("send_hz", "spec.send_hz"), ("playback", "spec.playback"), ("warmup_s", "spec.warmup_s"),
    ("measure_s", "spec.measure_s"), ("instrumentation", "spec.instrumentation"),
    ("faults", None), ("host", "environment.host_cpu"),
]


def compare(results: list[dict]) -> dict:
    if len(results) < 2:
        raise ValueError("select at least two experiments")
    base = results[0]
    metrics = []
    for key, path, unit in COMPARE_METRICS:
        vals = [_get(r, path) for r in results]
        b = vals[0]
        diffs = []
        for v in vals:
            if v is None or b is None:
                diffs.append({"abs": None, "pct": None})
            else:
                diffs.append({"abs": round(v - b, 4),
                              "pct": round((v - b) / abs(b) * 100, 2) if b != 0 else None})
        metrics.append({"key": key, "unit": unit, "values": vals, "diffs": diffs})
    conds = []
    for name, path in CONDITIONS:
        if path is None:
            vals = [{k: _get(r, f"spec.{k}") for k in ("delivery_delay_us", "drop_probability", "corrupt_probability",
                                                      "truncate_probability")} for r in results]
        else:
            vals = [_get(r, path) for r in results]
        conds.append({"field": name, "values": vals, "equal": all(v == vals[0] for v in vals)})
    warnings = []
    for c in conds:
        if not c["equal"] and c["field"] in ("input", "warmup_s", "measure_s", "instrumentation", "host", "playback",
                                             "faults"):
            warnings.append(f"{c['field']} differs between the compared experiments")
    for r in results:
        if r.get("status") != "completed":
            warnings.append(f"{r['id']} is {r.get('status')} (not a completed measurement)")
        el = _get(r, "measurement.elapsed_s")
        if el is not None and abs(el - _get(r, "spec.measure_s")) > 0.25 * _get(r, "spec.measure_s"):
            warnings.append(f"{r['id']} measured {el:.1f} s instead of the configured {_get(r, 'spec.measure_s')} s")
        if not _get(r, "input.reproducible"):
            warnings.append(f"{r['id']} used a non-reproducible input")
    return {"baseline": base["id"],
            "experiments": [summary_row(r) for r in results],
            "metrics": metrics, "conditions": conds, "warnings": warnings,
            "note": "Differences are relative to the first (baseline) experiment; percentages are omitted for zero or "
                    "unavailable baselines. Performance only: a faster configuration is not a better tactile "
                    "mapping."}


def summary_row(r: dict) -> dict:
    return {"id": r["id"], "name": r.get("name"), "status": r.get("status"), "complete": r.get("complete"),
            "reason": r.get("reason"), "started_utc": r.get("started_utc"), "batch": r.get("batch"),
            "source_kind": _get(r, "spec.source_kind"), "input_identity": _get(r, "input.identity"),
            "profile": _get(r, "spec.profile"), "process_width": _get(r, "spec.process_width"),
            "strategy": _get(r, "spec.strategy"), "compensation": _get(r, "spec.compensation"),
            "send_hz": _get(r, "spec.send_hz"), "instrumentation": _get(r, "spec.instrumentation"),
            "elapsed_s": _get(r, "measurement.elapsed_s"),
            "processing_fps": _get(r, "measurement.rates.processing_fps"),
            "apply_hz": _get(r, "measurement.rates.apply_hz"),
            "processing_total_mean_ms": _get(r, "measurement.stats.total.mean"),
            "processing_total_p95_ms": _get(r, "measurement.stats.total.p95"),
            "cpu_backend_pct_one_cpu": _get(r, "measurement.resources.cpu_from_cpu_times.backend_cpu_pct_one_cpu"),
            "rss_peak_mb": _get(r, "measurement.resources.sampled.rss_mb_peak")}


SUMMARY_COLUMNS = [
    ("experiment_id", "id"), ("name", "name"), ("status", "status"), ("started_utc", "started_utc"),
    ("source_kind", "spec.source_kind"), ("input_identity", "input.identity"), ("receiver_profile", "spec.profile"),
    ("grid", "identities.grid"), ("process_width_px", "spec.process_width"), ("strategy", "spec.strategy"),
    ("compensation", "spec.compensation"), ("dis_preset", "spec.dis_preset"), ("send_hz_configured", "spec.send_hz"),
    ("instrumentation", "spec.instrumentation"), ("warmup_s", "spec.warmup_s"),
    ("measure_s_configured", "spec.measure_s"), ("measure_s_actual", "measurement.elapsed_s"),
    ("frames_processed", "measurement.frames_processed"),
    ("capture_fps", "measurement.rates.capture_fps"), ("processing_fps", "measurement.rates.processing_fps"),
    ("classification_hz", "measurement.rates.classification_hz"), ("send_hz_actual", "measurement.rates.send_hz"),
    ("apply_hz", "measurement.rates.apply_hz"),
    ("processing_total_mean_ms", "measurement.stats.total.mean"), ("processing_total_p50_ms", "measurement.stats.total.p50"),
    ("processing_total_p95_ms", "measurement.stats.total.p95"), ("processing_total_p99_ms", "measurement.stats.total.p99"),
    ("superseded_fraction", "measurement.counters.superseded_fraction"),
    ("cpu_backend_pct_one_cpu", "measurement.resources.cpu_from_cpu_times.backend_cpu_pct_one_cpu"),
    ("cpu_backend_equivalents", "measurement.resources.cpu_from_cpu_times.backend_cpu_equivalents"),
    ("cpu_native_pct_one_cpu", "measurement.resources.cpu_from_cpu_times.native_cpu_pct_one_cpu"),
    ("rss_peak_mib", "measurement.resources.sampled.rss_mb_peak"),
    ("packets_generated", "measurement.counters.comms.generated"),
    ("packets_accepted", "measurement.counters.comms.accepted"),
    ("packets_rejected", "measurement.counters.comms.rejected"),
    ("packets_dropped", "measurement.counters.comms.dropped"),
    ("packets_incomplete", "measurement.counters.comms.incomplete"),
    ("receiver_applications", "measurement.counters.integrated.motor_applications"),
    ("virtual_enqueue_to_applied_p50_us", "measurement.stats.virtual_enqueue_to_applied.p50"),
    ("trajectory_complete", "measurement.trajectory.complete"),
    ("classifier_id", "identities.classifier_id"), ("mapping_id", "identities.mapping_id"),
]
STAT_COLUMNS = ["count", "min", "max", "mean", "p50", "p95", "p99", "std", "approximate"]


def export_csv(results: list[dict], table: str) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    if table == "summary":
        w.writerow([c for c, _ in SUMMARY_COLUMNS])
        for r in results:
            w.writerow(["" if _get(r, p) is None else _get(r, p) for _, p in SUMMARY_COLUMNS])
    elif table == "stages":
        w.writerow(["experiment_id", "metric", "unit", "clock"] + STAT_COLUMNS)
        for r in results:
            for k, st in sorted((_get(r, "measurement.stats") or {}).items()):
                clock = (METRIC_DEFINITIONS.get(k) or {}).get("clock", "")
                w.writerow([r["id"], k, st.get("unit"), "virtual" if "virtual" in clock else "wall"]
                           + ["" if st.get(c) is None else st.get(c) for c in STAT_COLUMNS])
    elif table == "samples":
        cols = ["t_s", "cpu_pct_one_cpu", "cpu_pct_host", "rss_mb", "threads", "native_cpu_pct_one_cpu",
                "native_rss_mb", "fifo_bytes"]
        w.writerow(["experiment_id"] + [c.replace("rss_mb", "rss_mib") for c in cols])
        for r in results:
            for smp in _get(r, "measurement.resource_samples") or []:
                w.writerow([r["id"]] + ["" if smp.get(c) is None else smp.get(c) for c in cols])
    elif table == "timeline":
        w.writerow(["experiment_id", "t_s_bin_start", "frames_completed", "processing_total_ms_mean"])
        for r in results:
            for p in _get(r, "measurement.timeline") or []:
                w.writerow([r["id"], p["t_s"], p["frames_completed"],
                            "" if p["processing_total_ms_mean"] is None else p["processing_total_ms_mean"]])
    else:
        raise ValueError("table must be summary, stages, samples or timeline")
    return buf.getvalue()
