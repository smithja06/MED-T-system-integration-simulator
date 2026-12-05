"""Phase 5A: reproducible controlled experiments on the REAL integrated simulator.

One experiment at a time (a short sequential queue). Each run:

    preparing -> warmup -> measuring -> stopping -> completed | incomplete | cancelled | failed

* Ownership (Phase 5A.1): the runner acquires experiment ownership from the coordinator when a queue is admitted and
  releases it only after the queue's last run has stopped its integrated session AND restored the workstation
  configuration (vision, standalone comms, integrated). While held, every standalone and integrated state change is
  refused (``ExperimentActive``); observation is not blocked. The operation gate is not held for the run.
* Windows (Phase 5A.1): membership in the measurement window [mark A, mark B] is decided by each observation's
  PRODUCER timestamp and session id (see MEMBERSHIP_RULE), at finalization after the producers were stopped, never by
  callback delivery time. Rates use the actual elapsed window; counters are deltas between the marks.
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
from ..engine import _deep_merge
from ..hardware.profiles import HardwareConfig, applied_output_profile, integration_output
from ..integration import CLASSIFIERS, PROFILES, IntegrationConfig, merge_integration_config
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
    send_hz: float = Field(20.0, ge=0.5, le=60.0)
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
    output: Optional[Literal["direct_erm", "dual_pca9685"]] = Field(
        None, description="Phase 6A: None = keep the active hardware configuration's output (legacy16: no motor output)")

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
        if self.profile == "legacy16":
            p["output"] = "direct_erm"  # legacy16 drives the native LED firmware; no motor output stage applies
        elif self.output is not None:
            p["output"] = self.output
        return p

    def resolve(self, engine_cfg: SimulatorConfig, int_cfg: IntegrationConfig) -> tuple[dict, dict]:
        """PRE-VALIDATION only, through the runtime's own merges (Engine deep merge, the coordinator's
        ``merge_integration_config``) and contracts. The saved record never uses this: it records the configuration
        the runtime actually applied (``applied``), read back after start."""
        vis = SimulatorConfig.model_validate(_deep_merge(engine_cfg.model_dump(), self.vision_patch()))
        integ = merge_integration_config(int_cfg, self.integration_patch())
        return vis.model_dump(), integ.model_dump()

    def export_dump(self) -> dict:
        """The spec as exported: input fields of other source kinds are omitted (no stray file names)."""
        d = self.model_dump()
        if self.source_kind != "video":
            d.pop("video_file", None)
            d.pop("video_loop", None)
        if self.source_kind != "webcam":
            d.pop("webcam_device", None)
        if self.source_kind != "synthetic":
            d.pop("synthetic", None)
        return d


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
# Phase 5A.1 MEMBERSHIP RULE. An observation belongs to the measurement window [A, B] (wall clock,
# time.perf_counter_ns; the engine's default clock) iff it comes from THIS run's sessions and its PRODUCER timestamp
# lies in [A, B]:
#   vision frame stages ...... completion time (``end_ns``)        acquisition ........ read completion (``t_ns``)
#   publication timings ...... commit time (``t_ns``)              classification ..... classifier completion
#   motor application/advance  coordinator completion (``t_ns``)   packet encode ...... encode completion
# Delivery time never decides membership. Observations are buffered (bounded) and assigned to the window at
# finalization, after the run's producers were stopped and joined by the integrated Stop (the sinks are synchronous,
# so every observation produced before Stop has been delivered by then).
EVENT_TIME = {"completed": "end_ns", "captured": "t_ns", "published": "t_ns", "republished": "t_ns",
              "classified": "t_ns", "applied": "t_ns", "application_skipped": "t_ns", "motor_advance": "t_ns"}
VISION_EVENTS = ("completed", "captured", "published", "republished")
MAX_PENDING_EVENTS = 250_000
MEMBERSHIP_RULE = ("observation in window iff its producer timestamp (frame completion end_ns, acquisition/publication/"
                   "classification/application/advance completion t_ns, packet encode completion) lies in [A, B] "
                   "(wall perf_counter_ns) and it belongs to this run's sessions; assigned after Stop, never by "
                   "delivery time")


class Collector:
    """Per-run subscriber: buffers this run's observations with their producer timestamps (see MEMBERSHIP_RULE)."""

    def __init__(self, detailed: bool, test_hook=None):
        self.detailed = detailed
        self.vision_sessions: list[str] = []  # the integrated session's live list (a source switch appends)
        self.integrated_session: Optional[str] = None
        self._lock = threading.Lock()
        self._pending: list[tuple[int, dict]] = []
        self._encodes: list[tuple[int, int, float]] = []  # (seq, producer t_ns, ms) as read from the history
        self._encode_gaps: list[tuple[int, int]] = []  # seq ranges that left the bounded history unread
        self.encode_overflow = 0
        self.encodes_in_window: list[float] = []
        self.encode_population: dict = {}
        self.overflow = 0
        self.closed = False
        self.late = 0
        self.progress_from_ns: Optional[int] = None  # live progress display / measure_frames only
        self.progress_frames = 0
        self._hook = test_hook
        u = {k: "ms" for k in METRIC_DEFINITIONS}
        for k in ("virtual_transport", "virtual_receiver", "virtual_enqueue_to_applied"):
            u[k] = "us"
        self.res = {k: Reservoir(u[k], seed=i) for i, k in enumerate(METRIC_DEFINITIONS)}
        self.categories: dict[str, int] = {}
        self.wire_states: dict[str, int] = {}
        self.events = {"completed": 0, "captured": 0, "published": 0, "republished": 0, "classified": 0,
                       "applied": 0, "application_skipped": 0, "explicit_off_applications": 0, "motor_advance": 0}
        self.max_expired_channels = 0
        self.segments_first: Optional[int] = None
        self.segments_last: Optional[int] = None
        self.bins: dict[int, list] = {}
        self.membership: dict = {}

    def __call__(self, ev: dict) -> None:
        k = ev.get("ev")
        field = EVENT_TIME.get(k)
        if field is None:
            return
        if k in VISION_EVENTS:
            if ev.get("session") not in self.vision_sessions:
                return
        elif self.integrated_session is None or ev.get("integrated_session") != self.integrated_session:
            return
        t = ev.get(field)
        if t is None:
            return
        if self._hook is not None:
            self._hook(ev)
        with self._lock:
            if self.closed:
                self.late += 1
                return
            if k == "completed" and self.progress_from_ns is not None and t >= self.progress_from_ns:
                self.progress_frames += 1
            if not self.detailed:
                return
            if len(self._pending) >= MAX_PENDING_EVENTS:
                self.overflow += 1
                return
            self._pending.append((t, ev))

    def add_encodes(self, items: list[tuple[int, int, float]], gaps: list[tuple[int, int]] = ()) -> None:
        with self._lock:
            if self.closed or not self.detailed:
                return
            room = MAX_PENDING_EVENTS - len(self._encodes)
            self._encodes.extend(items[:max(0, room)])
            self.encode_overflow += max(0, len(items) - max(0, room))
            self._encode_gaps.extend(gaps)

    def finalize(self, a_ns: int, b_ns: int) -> None:
        with self._lock:
            self.closed = True
            items, self._pending = self._pending, []
            encs, self._encodes = self._encodes, []
            gaps, self._encode_gaps = self._encode_gaps, []
        before = after = inside = 0
        for t, ev in items:
            if t < a_ns:
                before += 1
            elif t > b_ns:
                after += 1
            else:
                inside += 1
                self._ingest(t, ev, a_ns)
        self.encodes_in_window, self.encode_population = encode_population(encs, gaps, a_ns, b_ns,
                                                                            self.encode_overflow)
        self.membership = {"rule": MEMBERSHIP_RULE, "buffered": len(items), "in_window": inside,
                           "excluded_before_window": before, "excluded_after_window": after,
                           "overflow_dropped": self.overflow}

    def _ingest(self, t: int, ev: dict, a_ns: int) -> None:
        k = ev["ev"]
        self.events[k] += 1
        if k == "completed":
            sm = ev.get("stage_ms") or {}
            for st, v in sm.items():
                if st in self.res:
                    self.res[st].add(v)
            self.res["frame_age_at_processing"].add((ev["start_ns"] - ev["capture_ns"]) / 1e6)
            b = int((t - a_ns) // 1_000_000_000)
            if 0 <= b < MAX_TIMELINE_BINS:
                slot = self.bins.setdefault(b, [0, 0.0])
                slot[0] += 1
                slot[1] += sm.get("total", 0.0)
        elif k == "captured":
            self.res["acquire"].add(ev.get("acquire_ms"))
        elif k in ("published", "republished"):
            self.res["jpeg_encode"].add(ev.get("jpeg_encode_ms"))  # None (not performed) is never a sample
            self.res["publish_serialize"].add(ev.get("publish_serialize_ms"))
        elif k == "classified":
            self.res["classify"].add(ev["classify_ms"])
            self.res["export"].add(ev.get("export_ms"))
            self.res["classification_total"].add(ev["total_ms"])
            for c, n in ev["categories"].items():
                self.categories[c] = self.categories.get(c, 0) + n
            for w, n in ev["wire_states"].items():
                self.wire_states[w] = self.wire_states.get(w, 0) + n
        elif k == "applied":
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
        elif k == "motor_advance":
            self.res["motor_advance"].add(ev["advance_ms"])
            self.max_expired_channels = max(self.max_expired_channels, ev["expired_channels"])
            if self.segments_first is None:
                self.segments_first = ev["segments_total"]
            self.segments_last = ev["segments_total"]


def encode_population(encs: list[tuple[int, int, float]], gaps: list[tuple[int, int]], a_ns: int, b_ns: int,
                      overflow: int = 0) -> tuple[list[float], dict]:
    """Phase 5A.2: the packet-encode population of the window [A, B], by the same membership rule as every other
    observation (producer timestamp = encode completion), from the encodes read with their sequence numbers.

    Encodes are recorded under the comms session lock in sequence order, so producer timestamps are non-decreasing in
    sequence. An unread gap (lo..hi) therefore lies between the timestamps of its neighbours lo-1 and hi+1: wholly
    inside the window (counted as in-window history loss), wholly outside (not part of the population) or straddling
    a boundary (unattributable: the exact population is unknown and only bounds are reported)."""
    t_of = {q: t for q, t, _ in encs}
    in_win = [(q, t, ms) for q, t, ms in encs if a_ns <= t <= b_ns]
    boundary_excluded = len(encs) - len(in_win)
    merged: list[list[int]] = []
    for lo, hi in sorted(gaps):  # adjacent gaps from consecutive reads form one unread range
        if merged and lo <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    missed_in = missed_out = ambiguous = 0
    for lo, hi in merged:
        n = hi - lo + 1
        t_prev = float("-inf") if lo <= 1 else t_of.get(lo - 1)
        t_next = t_of.get(hi + 1)
        if t_next is not None and t_next < a_ns or t_prev is not None and t_prev > b_ns:
            missed_out += n
        elif t_prev is not None and t_next is not None and t_prev >= a_ns and t_next <= b_ns:
            missed_in += n
        else:
            ambiguous += n
    exact = ambiguous == 0 and overflow == 0
    observed = len(in_win)
    offered = observed + missed_in
    return [ms for _, _, ms in in_win], {
        "offered": offered, "offered_exact": exact, "offered_upper_bound": offered + ambiguous + overflow,
        "observed": observed, "boundary_excluded": boundary_excluded, "history_missed_in_window": missed_in,
        "history_missed_outside_window": missed_out, "history_missed_unattributable": ambiguous,
        "read_overflow": overflow}


class EncodeDrain:
    """Phase 5A.1: reads a comms session's bounded encode history by sequence number while the run is in progress.
    Phase 5A.2: returns (seq, t_ns, ms) and the sequence ranges that left the history before they were read; whether
    those belong to the window is decided by ``encode_population`` (never by counters)."""

    def __init__(self, cs):
        self.cs, self.last_seq, self.missed = cs, 0, 0

    def drain(self) -> tuple[list[tuple[int, int, float]], list[tuple[int, int]]]:
        cs = self.cs
        with cs.lock:
            count = cs.encode_count
            new = [(q, t, ms) for t, ms, q in cs.encode_ms if q > self.last_seq]
        gaps = []
        first = new[0][0] if new else count + 1  # the history holds a contiguous suffix of the sequence
        if first > self.last_seq + 1:
            gaps.append((self.last_seq + 1, first - 1))
            self.missed += first - 1 - self.last_seq
        self.last_seq = count
        return new, gaps


# ------------------------------------------------------------------------------------------------ ordering / store
_ORDER_SEQ = [0]
_ORDER_LOCK = threading.Lock()


def new_order() -> dict:
    """Chronological identity of a run: wall-clock start (ns) plus a process-local sequence (tie-breaker)."""
    with _ORDER_LOCK:
        _ORDER_SEQ[0] += 1
        return {"started_ns": time.time_ns(), "seq": _ORDER_SEQ[0],
                "basis": "run start wall time (time.time_ns) + process sequence"}


def order_key(r: dict, mtime_ns: int = 0) -> tuple:
    """Chronological sort key. Phase 5A.1 records: ``order.started_ns`` (+ seq). Earlier records (compatibility): the
    second-resolution ``started_utc``, tie-broken by the result file's modification time (runs execute and are written
    sequentially). Random id suffixes never decide chronology."""
    o = r.get("order") or {}
    if o.get("started_ns") is not None:
        return (int(o["started_ns"]), int(o.get("seq") or 0), 0)
    try:
        t = int(_dt.datetime.fromisoformat(r.get("started_utc")).timestamp()) * 1_000_000_000
    except (TypeError, ValueError):
        t = 0
    return (t, 0, int(mtime_ns))


class ResultStore:
    def __init__(self, directory: Optional[Path] = None, max_results: int = MAX_RESULTS):
        self.dir = Path(directory) if directory else results_dir()
        self.max_results = max_results
        self._lock = threading.Lock()

    def _load(self, f: Path) -> Optional[dict]:
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
            mt = f.stat().st_mtime_ns
        except (OSError, ValueError):
            return None
        k = order_key(r, mt)
        r["order_effective"] = {"key": list(k), "basis": "order.started_ns" if (r.get("order") or {}).get(
            "started_ns") is not None else "legacy: started_utc (s) + result file mtime"}
        return r

    def _ordered(self) -> list[tuple[tuple, Path, dict]]:
        """All results, oldest first."""
        if not self.dir.is_dir():
            return []
        out = []
        for f in self.dir.glob("exp-*.json"):
            r = self._load(f)
            if r is not None:
                out.append((tuple(r["order_effective"]["key"]), f, r))
        out.sort(key=lambda x: (x[0], x[1].name))
        return out

    def save(self, result: dict) -> None:
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / f".{result['id']}.tmp"
            tmp.write_text(json.dumps({k: v for k, v in result.items() if k != "order_effective"}, indent=1),
                           encoding="utf-8")
            os.replace(tmp, self.dir / f"{result['id']}.json")
            items = self._ordered()
            for _, f, _r in items[: max(0, len(items) - self.max_results)]:  # bounded: chronologically oldest first
                f.unlink(missing_ok=True)

    def get(self, exp_id: str) -> Optional[dict]:
        if not exp_id.startswith("exp-") or "/" in exp_id or "\\" in exp_id or ".." in exp_id:
            return None
        p = self.dir / f"{exp_id}.json"
        if not p.is_file():
            return None
        return self._load(p)

    def delete(self, exp_id: str) -> bool:
        if self.get(exp_id) is None:
            return False
        with self._lock:
            (self.dir / f"{exp_id}.json").unlink(missing_ok=True)
        return True

    def summaries(self) -> list[dict]:
        """Newest first."""
        return [summary_row(r) for _, _, r in reversed(self._ordered())]


# ------------------------------------------------------------------------------------------------ runner
def _applied_vision(cfg: dict) -> dict:
    """The executed vision configuration without the unused source sub-configurations (no stray file names)."""
    d = json.loads(json.dumps(cfg))
    src = d.get("source") or {}
    for k in ("synthetic", "video", "webcam"):
        if k != src.get("kind"):
            src.pop(k, None)
    return d


class ExperimentRunner:
    """Ownership policy (Phase 5A.1): the runner acquires experiment ownership from the coordinator when a queue is
    admitted (under the operation gate) and releases it only after the LAST run of that queue has stopped its
    integrated session and restored the workstation configuration. While held, standalone and integrated state
    changes are refused (``409 experiment_active``); observation is never blocked. Cancellation belongs to the active
    run (its own event) and clears the queue; a new Run is refused while an acknowledged cancellation is being
    carried out."""

    def __init__(self, engine, comms, integration, bus: EventBus, store: Optional[ResultStore] = None,
                 monitor: Optional[ResourceMonitor] = None, live=None):
        self.engine, self.comms, self.ic, self.bus = engine, comms, integration, bus
        self.store = store or ResultStore()
        self.monitor = monitor or ResourceMonitor()
        self.live = live
        self._lock = threading.Lock()
        self._queue: deque = deque()
        self._hw_resolution: dict[str, dict] = {}  # Phase 6A.1: per-run hardware resolution (see resolve_hardware)
        self._active: Optional[dict] = None
        self._owner: Optional[str] = None
        self._thread: Optional[threading.Thread] = None
        self._closed = False
        self._test_hooks: dict = {}

    def _hook(self, name, *args):
        h = self._test_hooks.get(name)
        if h:
            h(*args)

    # ------------------------------------------------------------------ public
    @property
    def active_id(self) -> Optional[str]:
        a = self._active
        return a["id"] if a else None

    @property
    def owner(self) -> Optional[str]:
        return self._owner

    # ------------------------------------------------------------------ hardware resolution (Phase 6A.1)
    def resolve_hardware(self, sp: ExperimentSpec) -> tuple[ExperimentSpec, dict]:
        """ONE authoritative receiver / grid / output for a run, from the selected hardware configuration and the
        run's EXPLICIT overrides (``model_fields_set``), through the registry's own mapping (``integration_output``).

        * A hardware configuration was activated (UI, API or ``--hardware-config`` at process start): its output
          profile decides the receiver profile (hence grid) and the motor output stage. A run that omits them
          inherits them; an explicit override must agree, otherwise the run is rejected (never substituted).
        * No configuration was activated: the specification governs (the Phase 5A behaviour), and the recorded
          hardware block is derived from what the run applies, so provenance never contradicts the applied output.
        The applied configuration is still read back after start (Phase 5A requested-vs-applied policy)."""
        hw = getattr(self, "hardware", None)
        explicit = sp.model_fields_set & {"profile", "output"}
        if hw is None:
            return sp, {"source": "specification (no hardware manager)", "explicit": sorted(explicit)}
        cfg = hw.active
        if hw.activated_utc is not None:
            prof, out = integration_output(cfg.output)
            if "profile" in explicit and sp.profile != prof:
                raise ValueError(f"profile {sp.profile!r} contradicts the active hardware configuration "
                                 f"{cfg.name!r} (output {cfg.output} -> {prof}); change the hardware configuration "
                                 "instead")
            if "output" in explicit and sp.output is not None and sp.output != out:
                raise ValueError(f"output {sp.output!r} contradicts the active hardware configuration {cfg.name!r} "
                                 f"(output {cfg.output})")
            sp = sp.model_copy(update={"profile": prof, "output": out})
            return sp, {"source": "active hardware configuration", "config_id": cfg.config_id(),
                        "explicit": sorted(explicit), "output_profile": cfg.output}
        out = None if sp.profile == "legacy16" else (sp.output or self.ic.config.output)
        derived = HardwareConfig.model_validate({**cfg.model_dump(), "output": applied_output_profile(sp.profile, out)})
        sp = sp.model_copy(update={"output": out})
        return sp, {"source": "specification (no hardware configuration activated)", "config_id": cfg.config_id(),
                    "explicit": sorted(explicit), "output_profile": derived.output, "derived": derived}

    def validate(self, specs: list[dict]) -> list[ExperimentSpec]:
        return [sp for sp, _ in self._validate(specs)]

    def _validate(self, specs: list[dict]) -> list[tuple[ExperimentSpec, dict]]:
        parsed = [self.resolve_hardware(ExperimentSpec.model_validate(x)) for x in specs]
        if not parsed:
            raise ValueError("no experiment runs given")
        for sp, _ in parsed:
            sp.resolve(self.engine.config, self.ic.config)  # the runtime's own merges + contracts, before queueing
            if sp.source_kind == "video":
                resolve_media(sp.video_file)
        return parsed

    def enqueue(self, specs: list[dict]) -> list[str]:
        parsed = self._validate(specs)
        hw = getattr(self, "hardware", None)
        hw_ids = {res.get("config_id") for _, res in parsed} - {None}

        def precheck():  # inside the operation gate: the hardware the runs were resolved against is still active
            self._precheck()
            if hw is not None and hw_ids and hw_ids != {hw.active.config_id()}:
                raise ExperimentBusy("the active hardware configuration changed while the runs were being validated; "
                                     "submit them again")
        with self._lock:
            if self._closed:
                raise ExperimentBusy("the experiment runner is shut down")
            a = self._active
            if a is not None and a["_cancel"].is_set():
                raise ExperimentBusy(f"cancellation of {a['id']} is in progress; run again when it has finished")
            if len(self._queue) + len(parsed) + (1 if a else 0) > MAX_QUEUE:
                raise ExperimentBusy(f"at most {MAX_QUEUE} queued runs")
            if self._owner is None:  # admission: ownership from now until the queue's last restoration
                owner = "lab-" + uuid.uuid4().hex[:8]
                self.ic.acquire_experiment(owner, precheck=precheck)
                self._owner = owner
            elif hw is not None and hw_ids and hw_ids != {hw.active.config_id()}:
                # ownership is already held, so no activation can have happened since; checked for completeness
                raise ExperimentBusy("the runs were resolved against a different hardware configuration")
            batch = uuid.uuid4().hex[:8]
            ids = []
            for sp, res in parsed:
                eid = "exp-" + _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
                self._hw_resolution[eid] = res
                self._queue.append((eid, sp, batch))
                ids.append(eid)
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
        """Clear the queued successors and cancel the ACTIVE run if its terminal outcome is not yet committed.

        Decided under the runner lock, the same lock under which ``_commit_locked`` fixes a run's terminal outcome, so
        exactly one of these holds: the cancellation is acknowledged (``cancelled_active``) and the stored outcome is
        ``cancelled``, or the outcome was already committed and the response says so (``not_cancelled``)."""
        with self._lock:
            dropped = [eid for eid, _, _ in self._queue]
            self._queue.clear()
            a = self._active
            out = {"cancelled_active": None, "removed_from_queue": dropped}
            if a is not None and not a["_committed"]:
                a["_cancel"].set()  # this run's own cancellation: nothing can reset it
                a["cancel_requested"] = True
                a["_cancel_phase"] = a["phase"]
                out["cancelled_active"] = a["id"]
            elif a is not None:
                out["not_cancelled"] = {"id": a["id"], "reason": "its terminal outcome was already committed "
                                                                 f"({a['_outcome']}); only the queue was cleared"}
        return out

    def _commit_locked(self, result: dict) -> dict:
        """Fix the active run's terminal outcome (caller holds ``_lock``). An acknowledged cancellation is never
        overwritten: a run that would otherwise be stored as completed or incomplete is stored as ``cancelled``,
        with its measurement kept."""
        a = self._active
        cancelled = a is not None and a["_cancel"].is_set()
        prior = result.get("status")
        if cancelled:
            result["cancellation"] = {"acknowledged": True, "phase": a.get("_cancel_phase"),
                                      "status_without_cancellation": prior}
            if result.get("operational_failure"):  # an already-observed failure is never erased by a Cancel
                result["cancellation"]["failure_preserved"] = True
                result["reason"] = (result.get("reason") or "") + (
                    f"; cancellation acknowledged during {a.get('_cancel_phase')} (the operational failure observed "
                    "earlier is preserved)")
            elif prior in ("completed", "incomplete"):
                why = result.get("reason")
                result["status"], result["complete"] = "cancelled", False
                result["reason"] = (f"cancelled: acknowledged during {a.get('_cancel_phase')} before the terminal "
                                    "outcome was committed; the measurement is kept"
                                    + (f" (also: {why})" if why else ""))
        if a is not None:
            a["_committed"] = True
            a["_outcome"] = result.get("status")
            a["phase"] = "committed"
        return result

    def shutdown(self, timeout_s: float = 30.0) -> None:
        with self._lock:
            self._closed = True
        self.cancel()
        if self._thread is not None:
            self._thread.join(timeout_s)

    def status(self) -> dict:
        with self._lock:
            a = {k: v for k, v in self._active.items() if not k.startswith("_")} if self._active else None
            t0 = self._active["_phase_t0"] if self._active else None
            q = [{"id": eid, "name": sp.name, "warmup_s": sp.warmup_s, "measure_s": sp.measure_s}
                 for eid, sp, _ in self._queue]
            owner = self._owner
        if a is not None:
            a["phase_elapsed_s"] = round(time.monotonic() - t0, 2)
        planned = sum(x["warmup_s"] + x["measure_s"] for x in q) + (
            (a["warmup_s"] + a["measure_s"]) if a else 0)
        return {"active": a, "queue": q, "owner": owner, "planned_remaining_s_upper": round(planned, 1),
                "max_queue": MAX_QUEUE, "results_dir_name": self.store.dir.name,
                "defaults": ExperimentSpec().model_dump(), "options": {
                    "strategies": sorted(CLASSIFIERS), "profiles": sorted(PROFILES),
                    "truncate_limit": TRUNCATE_LIMIT}}

    # ------------------------------------------------------------------ worker
    def _worker(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._finish_locked()
                    return
                eid, spec, batch = self._queue.popleft()
                self._active = {"id": eid, "name": spec.name, "phase": "preparing", "_phase_t0": time.monotonic(),
                                "warmup_s": spec.warmup_s, "measure_s": spec.measure_s, "batch": batch,
                                "measured_s": 0.0, "frames_measured": 0, "cancel_requested": False,
                                "_cancel": threading.Event(), "_committed": False, "_outcome": None,
                                "_cancel_phase": None}
                cancel = self._active["_cancel"]
                owner = self._owner
            try:
                result = self._run(eid, spec, batch, cancel, owner)
            except Exception as e:  # never lose a run silently
                log.exception("experiment %s crashed", eid)
                result = self._failure_record(eid, spec, batch, f"runner error: {type(e).__name__}: {e}")
            self._hook("before_commit", eid)
            with self._lock:  # terminal-result commitment: serialized with cancel()
                result = self._commit_locked(result)
            self._hook("after_commit", eid)
            try:
                self.store.save(result)
            except OSError as e:
                log.error("could not store experiment %s: %s", eid, e)
            with self._lock:
                if (result.get("cleanup") or {}).get("error"):
                    self._queue.clear()  # the integrated session could not be retired: nothing else may start
                self._active = None
                if not self._queue:  # idle and released in ONE step: "idle" never shows while ownership is held
                    self._finish_locked()
                    return

    def _finish_locked(self) -> None:
        """The queue's last run has stopped and restored: release experiment ownership (caller holds ``_lock``)."""
        self._active = None
        owner, self._owner = self._owner, None
        if owner is not None:
            try:
                self.ic.release_experiment(owner)
            except Exception as e:
                log.error("could not release experiment ownership: %s", e)

    def _phase(self, name: str) -> None:
        with self._lock:
            if self._active is not None:
                self._active["phase"] = name
                self._active["_phase_t0"] = time.monotonic()

    def _counters(self, s) -> dict:
        """One measurement mark. The mark time is taken while the vision session's accounting lock is held, so the
        vision counters and the membership boundary agree (to within one in-flight frame per boundary)."""
        out: dict = {}
        vs = self.engine.session
        if vs is not None and vs.id in s.vision_sessions:
            with vs.lock:
                out["t_ns"] = time.perf_counter_ns()
                out["vision"] = {"session": vs.id, "state": vs.state, "captured": vs.captured,
                                 "completed": vs.completed, "superseded": vs.superseded, "failed": vs.failed,
                                 "discarded": sum(vs.discarded.values()), "published_unique": vs.publications_unique,
                                 "published_repeat": vs.publications_repeat,
                                 "publication_failures": vs.publication_failures}
        else:
            out["t_ns"] = time.perf_counter_ns()
        with s.lock:
            out["integrated"] = dict(s.counts)
            out["integrated_state"] = s.state
            out["motor_t_us"] = s.motor_t_us
        cs = s.comms
        if cs is not None:
            with cs.lock:
                out["comms"] = dict(cs.counts)
                out["comms"]["rx_applied_total"] = cs.rx_applied_total
                out["comms"]["encode_count"] = cs.encode_count
                out["comms_state"] = cs.state
                out["vt_us"] = cs.vt_us
        out["cpu"] = self.monitor.cpu_times()
        return out

    def _workstation(self) -> dict:
        return {"vision": _cfg(self.engine.config), "comms": _cfg(self.comms.config),
                "integration": _cfg(self.ic.config)}

    def _run(self, eid: str, spec: ExperimentSpec, batch: str, cancel: threading.Event, owner: str) -> dict:
        started = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
        order = new_order()
        detailed = spec.instrumentation == "full"
        ident = input_identity(spec)
        col = Collector(detailed, self._test_hooks.get("collector_event"))
        live_was = self.live.enabled if self.live is not None else None
        s = None
        drain = None
        failure = None
        status, reason = "completed", None
        a = b = None
        samples: list[dict] = []
        applied = None
        cleanup = {"stopped": None, "error": None, "config_restored": None, "config_restore": None}
        prior = self._workstation()  # under experiment ownership: nobody else can change it from here on
        start_error = None
        if cancel.is_set():
            r = self._failure_record(eid, spec, batch, "cancelled before start", status="cancelled", order=order,
                                     ident=ident)
            r["cleanup"] = {**cleanup, "config_restored": True, "config_restore": {
                "restored": True, "errors": None, "mismatched": [], "note": "nothing was changed"}}
            return r
        try:
            if not detailed and self.live is not None:
                self.live.set_enabled(False)  # reduced: live sampling paused for the run
            self.bus.add(col)
            try:
                s = self.ic.configure_and_start(spec.vision_patch(), spec.integration_patch(), owner=owner)
            except Exception as e:
                start_error = f"start failed: {type(e).__name__}: {e}"
            if s is not None:
                col.integrated_session = s.id
                col.vision_sessions = s.vision_sessions
                applied = {"vision": _applied_vision(_cfg(self.engine.config)),
                           "integration": {**_cfg(s.cfg), "normalization": s.norm.model_dump()},
                           "comms": _cfg(self.comms.config)}
                if s.comms is not None and detailed:
                    drain = EncodeDrain(s.comms)
                # ---------------- warm-up (excluded from the measurement window)
                self._phase("warmup")
                cancelled_now = cancel.wait(spec.warmup_s)
                failure = self._operational_failure(s, "warm-up")  # an observed failure outranks a Cancel
                if failure:
                    status, reason = "failed", failure["reason"]
                elif cancelled_now:
                    status, reason = "cancelled", "cancelled during warm-up (no measurement window)"
                if drain is not None:
                    col.add_encodes(*drain.drain())
                # ---------------- measurement
                if status == "completed":
                    self._phase("measuring")
                    self.monitor.sample()  # interval start for the periodic CPU sampler
                    a = self._counters(s)
                    col.progress_from_ns = a["t_ns"]
                    t0 = time.monotonic()
                    next_sample = t0 + spec.resource_sample_s
                    while True:
                        now = time.monotonic()
                        el = now - t0
                        frames = col.progress_frames
                        with self._lock:
                            if self._active is not None:
                                self._active["measured_s"] = round(el, 2)
                                self._active["frames_measured"] = frames
                        if el >= spec.measure_s or (spec.measure_frames and frames >= spec.measure_frames):
                            break
                        failure = self._operational_failure(s, "measurement")
                        if failure:
                            status, reason = "incomplete", failure["reason"]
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
                        self._hook("measuring_tick", el)
                        if drain is not None:
                            col.add_encodes(*drain.drain())
                        if cancel.wait(min(0.05, spec.resource_sample_s)):
                            failure = self._operational_failure(s, "measurement")
                            if failure:  # observed before the run reacted to the Cancel: keep the failure
                                status, reason = "incomplete", failure["reason"]
                            else:
                                status, reason = "cancelled", f"cancelled after {el:.2f} s of measurement"
                            break
                    b = self._counters(s)
        finally:
            cur = self.ic.session
            if s is None and cur is not None and self.ic.experiment_owner == owner:
                s_cleanup = cur  # a failed start that left its integrated session retained (start_failed)
            else:
                s_cleanup = s
            if s_cleanup is not None:
                self._phase("stopping")
                try:
                    self.ic.stop(owner=owner)
                    cleanup["stopped"] = True
                except Exception as e:
                    cleanup["stopped"] = False
                    cleanup["error"] = f"{type(e).__name__}: {e}"
                    status = "failed"
                    reason = (reason + "; " if reason else "") + f"cleanup incomplete: {cleanup['error']}"
            if drain is not None:
                col.add_encodes(*drain.drain())  # producers stopped: the rest of the history
            self.bus.remove(col)
            self._hook("after_stop")
            self._phase("restoring")
            cleanup["config_restore"] = self._restore(owner, prior, blocked=cleanup["error"])
            cleanup["config_restored"] = cleanup["config_restore"]["restored"]
            if live_was is not None:
                self.live.set_enabled(live_was)
        if start_error is not None:
            r = self._failure_record(eid, spec, batch, start_error, order=order, ident=ident)
            r["cleanup"] = cleanup
            return r
        if a is not None and b is not None:
            col.finalize(a["t_ns"], b["t_ns"])
        r = self._build(eid, spec, batch, started, order, status, reason, s, a, b, col, drain, samples, applied,
                        ident, cleanup)
        if failure:
            r["operational_failure"] = failure
        return r

    @staticmethod
    def _operational_failure(s, phase: str) -> Optional[dict]:
        """Phase 5A closure: the integrated session's own failure state (native host EOF, comms or vision error,
        coordinator failure), checked BEFORE a cancellation is honoured. Cancel never touches the session, so a
        failure seen here is not an effect of the cancellation; the expected effects of the cancel (the Stop that
        follows) happen later and are never classified as failures."""
        if s.state == "running":
            return None
        return {"phase": phase, "integrated_state": s.state, "error": s.error,
                "reason": f"integrated session {s.state} during {phase}: {s.error}"}

    def _restore(self, owner: str, prior: dict, blocked: Optional[str]) -> dict:
        """Put back the workstation configuration captured before the experiment's first mutation (vision, standalone
        comms and integrated), through the gated coordinator routes and still under experiment ownership; then
        VERIFY. ``restored`` is True only if every part equals the captured configuration."""
        if blocked:
            return {"restored": False, "errors": {"all": f"not attempted: integrated session not retired ({blocked})"},
                    "mismatched": sorted(prior)}
        errors = {}
        now = self._workstation()
        steps = (("vision", lambda v: self.ic.route_vision_config(v, owner=owner)),
                 ("comms", lambda v: self.ic.standalone(self.comms.update_config, v, owner=owner)),
                 ("integration", lambda v: self.ic.update_config(v, owner=owner)))
        for part, fn in steps:
            if now[part] != prior[part]:
                try:
                    fn(prior[part])
                except Exception as e:
                    errors[part] = f"{type(e).__name__}: {e}"
        after = self._workstation()
        mismatched = sorted(k for k in prior if after[k] != prior[k])
        if errors or mismatched:
            log.error("experiment configuration restore incomplete: errors=%s mismatched=%s", errors, mismatched)
        return {"restored": not errors and not mismatched, "errors": errors or None, "mismatched": mismatched}

    # ------------------------------------------------------------------ result assembly
    def _base(self, eid, spec, batch, started, order, applied=None, ident=None) -> dict:
        return {"schema": "medt-sim/experiment-result/2", "id": eid, "name": spec.name, "batch": batch,
                "order": order, "started_utc": started,
                "finished_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
                "spec": spec.export_dump(),
                "requested": {"vision_patch": spec.vision_patch(), "integration_patch": spec.integration_patch()},
                "applied": applied, "input": ident, "environment": environment(),
                **self._hardware_blocks(eid, applied),
                "policy": {"warmup_s": spec.warmup_s, "measure_s": spec.measure_s,
                           "measure_frames": spec.measure_frames, "instrumentation": spec.instrumentation,
                           "resource_sample_s": spec.resource_sample_s,
                           "window": "warm-up excluded; measurement window = [mark A, mark B] wall clock",
                           "membership": MEMBERSHIP_RULE},
                "definitions": {"metrics": METRIC_DEFINITIONS, "rates": RATE_DEFINITIONS,
                                "percentiles": PERCENTILE_METHOD, "std": STD_METHOD, "cpu": CPU_CONVENTION},
                "limitations": LIMITATIONS}

    def _hardware_blocks(self, eid: str, applied: Optional[dict]) -> dict:
        """``hardware``: provenance of the configuration the run executed under (derived from the run when none was
        activated); ``applied_hardware``: what the runtime actually applied (read back after start) and whether it
        agrees with that configuration."""
        hw = getattr(self, "hardware", None)
        res = dict(self._hw_resolution.get(eid) or {})
        derived = res.pop("derived", None)
        if hw is None:
            return {"hardware": None, "applied_hardware": None}
        prov = hw.provenance(derived)
        prov["resolution"] = res
        out = {"hardware": prov, "applied_hardware": None}
        if applied:
            ai = applied["integration"]
            op = applied_output_profile(ai["profile"], ai.get("output"))
            out["applied_hardware"] = {
                "tactile_profile": ai["profile"], "grid": (applied.get("vision") or {}).get("grid", {}).get("mode"),
                "output_profile": op, "motor_output_stage": ai.get("output") if op != "legacy_led" else None,
                "pca9685": ai.get("pca9685") if op == "dual_pca9685" else None,
                "consistent_with_hardware": op == prov["output"]}
        return out

    def _failure_record(self, eid, spec, batch, reason, status="failed", order=None, ident=None) -> dict:
        r = self._base(eid, spec, batch, _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
                       order or new_order(), None, ident)
        r.update({"status": status, "complete": False, "reason": reason, "measurement": None})
        return r

    @staticmethod
    def _stage_status(k: str, st: dict, applied: dict, motors: bool) -> str:
        if st.get("count"):
            return "measured"
        vis = applied["vision"]
        if k == "jpeg_encode" and not vis["visualization"]["send_images"]:
            return "disabled"
        if k == "motion_compensation" and vis["compensation"]["mode"] == "none":
            return "disabled"
        if k == "combined_strategy" and vis.get("combined_strategy") in (None, "", "none"):
            return "disabled"
        if k == "virtual_receiver" and applied["integration"]["profile"] != "legacy16":
            return "not_applicable"
        if k in ("motor_apply", "motor_advance") and not motors:
            return "not_applicable"
        return "not_observed"

    def _build(self, eid, spec, batch, started, order, status, reason, s, a, b, col, drain, samples, applied, ident,
               cleanup) -> dict:
        r = self._base(eid, spec, batch, started, order, applied, ident)
        r["identities"] = {
            "integrated_session_id": s.id, "vision_session_ids": list(s.vision_sessions),
            "comms_session_id": s.comms_session_id,
            "classifier_id": s.clf_id, "classifier_strategy": s.clf.strategy,
            "normalization_id": s.norm.config_id(), "mapping_id": s.mapping_id,
            "mapping_name": s.mapping.name if s.mapping else None,
            "legacy_mapping_id": s.legacy_id, "motor_config_id": _h(applied["integration"]["motor"]),
            "vision_config_id": _h(applied["vision"]),
            "grid": PROFILES[spec.profile]["grid"], "receiver_profile": spec.profile}
        r["cleanup"] = cleanup
        with s.lock:
            lost_end = s.counts["rx_events_lost"]
            counts_end = dict(s.counts)
        lost_a = (a or {}).get("integrated", {}).get("rx_events_lost")
        lost_b = (b or {}).get("integrated", {}).get("rx_events_lost")
        trajectory = {
            "complete": lost_end == 0,  # same contract as the integrated snapshot: whole-session authority
            "lost_session_total": lost_end,
            "lost_events": lost_end,  # Phase 5A name, kept for readers of earlier results (= lost_session_total)
            "lost_warmup": lost_a,
            "lost_measurement": (lost_b - lost_a) if lost_a is not None and lost_b is not None else None,
            "lost_teardown": (lost_end - lost_b) if lost_b is not None else None,
            "note": None if lost_end == 0 else
            "receiver-applied history was lost: the modeled motor trajectory is incomplete (losses are attributed to "
            "the phase in which the coordinator detected them); lost applications are never fabricated"}
        if lost_end and status == "completed":
            status = "incomplete"
            reason = (f"trajectory authority incomplete: receiver-event history lost {lost_end} event(s) "
                      f"(warm-up {lost_a}, measurement {trajectory['lost_measurement']}, teardown "
                      f"{trajectory['lost_teardown']}); performance statistics are kept")
        if a is None or b is None:
            r.update({"status": status if status != "completed" else "failed", "complete": False,
                      "reason": reason or "no measurement window", "measurement": None,
                      "trajectory": trajectory, "session_counts_at_end": counts_end})
            return r
        elapsed = (b["t_ns"] - a["t_ns"]) / 1e9

        def delta(group):
            ga, gb = a.get(group) or {}, b.get(group) or {}
            return {k: gb[k] - ga.get(k, 0) for k in gb if isinstance(gb[k], (int, float))}
        dv, di, dc = delta("vision"), delta("integrated"), delta("comms")
        rate = (lambda n: round(n / elapsed, 3) if (n is not None and elapsed > 0) else None)
        motors = s.motors is not None
        if status == "completed" and spec.measure_frames and col.progress_frames < spec.measure_frames \
                and elapsed < spec.measure_s:
            status = "incomplete"
        stats = {}
        if col.detailed:
            for k, v in col.res.items():
                st = v.summary()
                st["population"] = "all in-window observations" if not st["approximate"] else \
                    f"uniform reservoir sample of {st['count']} of {st['offered']} in-window observations"
                stats[k] = st
            rs = Reservoir("ms", seed=991)
            for v in col.encodes_in_window:
                rs.add(v)
            pe = rs.summary()
            pop = dict(col.encode_population) if s.comms is not None else {
                "offered": 0, "offered_exact": True, "offered_upper_bound": 0, "observed": 0}
            sampled = rs.offered > pe["count"]
            pe.update(pop)
            pe["approximate"] = bool(sampled or pop["observed"] < pop["offered"] or not pop["offered_exact"])
            parts = []
            if pop.get("history_missed_in_window"):
                parts.append(f"{pop['history_missed_in_window']} in-window encode(s) left the bounded producer "
                             "history unread")
            if not pop["offered_exact"]:
                parts.append(f"population not exactly reconstructable: between {pop['offered']} and "
                             f"{pop['offered_upper_bound']} in-window encodes (history loss across a window boundary)")
            if sampled:
                parts.append("uniform reservoir sample")
            pe["population"] = (f"all {pop['offered']} in-window encodes" if not pe["approximate"] else
                                f"{pe['count']} retained of {'at least ' if not pop['offered_exact'] else ''}"
                                f"{pop['offered']} in-window encodes ({'; '.join(parts)})")
            stats["packet_encode"] = pe
            for k, st in stats.items():
                st["status"] = self._stage_status(k, st, applied, motors)
        cpu = cpu_from_times(a["cpu"], b["cpu"])
        res_window = None
        if samples:
            res_window = {"nominal_period_s": spec.resource_sample_s, "count": len(samples),
                          "first_sample_s": samples[0]["t_s"], "last_sample_s": samples[-1]["t_s"],
                          "note": "periodic samples start one period after mark A (the sampler interval is reset at "
                                  "A) and end at the last sample before B; cpu_from_cpu_times covers exactly [A, B]"}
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
                       "sampling_window": res_window,
                       "logical_cpus": os.cpu_count(), "convention": CPU_CONVENTION,
                       "boundary": "backend process (all threads incl. HTTP server and publisher) and native firmware "
                                   "children separately; the browser is not measured"}
        captured = dv.get("captured")
        collection = dict(col.membership) if col.detailed else {"rule": MEMBERSHIP_RULE, "detail": "reduced"}
        collection["late_after_finalize"] = col.late
        collection["complete"] = bool(cleanup.get("stopped")) and not col.overflow
        if not collection["complete"] and status == "completed":
            status, reason = "incomplete", ("measurement collection incomplete (producers not confirmed stopped or "
                                            "event buffer overflow)")
        r.update({
            "status": status, "complete": status == "completed", "reason": reason,
            "measurement": {
                "window_ns": {"start": a["t_ns"], "end": b["t_ns"], "clock": "time.perf_counter_ns (host, monotonic)"},
                "elapsed_s": round(elapsed, 4), "configured_measure_s": spec.measure_s,
                "frames_processed": dv.get("completed"),
                "frames_in_window_by_membership": col.events["completed"] if col.detailed else None,
                "rates": {"capture_fps": rate(captured), "processing_fps": rate(dv.get("completed")),
                          "publish_fps": rate(dv.get("published_unique")),
                          "classification_hz": rate(di.get("frames_classified")),
                          "send_hz": rate(dc.get("generated")),
                          "apply_hz": rate(di.get("motor_applications") if motors else dc.get("applied"))},
                "counters": {"vision": dv, "integrated": di, "comms": dc,
                             "superseded_fraction": round(dv["superseded"] / captured, 4) if captured else None,
                             "events_observed": col.events if col.detailed else None},
                "collection": collection,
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
                "trajectory": trajectory,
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
    ("hardware", "hardware.name"), ("hardware_config_id", "hardware.config_id"),
    ("execution", "hardware.execution_class"), ("cv_threads_applied", "hardware.cv_threads.applied"),
    ("output", "applied_hardware.output_profile"), ("motor_output_stage", "applied_hardware.motor_output_stage"),
]


def compare(results: list[dict]) -> dict:
    """Baseline = the chronologically OLDEST selected run (``order_key``), whatever order the ids were given in."""
    if len(results) < 2:
        raise ValueError("select at least two experiments")
    results = sorted(results, key=lambda r: (tuple((r.get("order_effective") or {}).get("key") or order_key(r)),
                                             r["id"]))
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
    hw = [_get(r, "hardware.config_id") for r in results]
    if len(set(hw)) > 1 and all(_get(r, "hardware.execution_class") == "virtual_desktop" for r in results):
        warnings.append("hardware configurations differ but every run is ordinary virtual desktop execution: only "
                        "OpenCV threads and the output model were applied; CPU/memory budgets were not enforced")
    return {"baseline": base["id"],
            "experiments": [summary_row(r) for r in results],
            "metrics": metrics, "conditions": conds, "warnings": warnings,
            "note": "Differences are relative to the first (baseline) experiment; percentages are omitted for zero or "
                    "unavailable baselines. Performance only: a faster configuration is not a better tactile "
                    "mapping."}


def summary_row(r: dict) -> dict:
    return {"id": r["id"], "name": r.get("name"), "status": r.get("status"), "complete": r.get("complete"),
            "reason": r.get("reason"), "started_utc": r.get("started_utc"), "batch": r.get("batch"),
            "order_key": (r.get("order_effective") or {}).get("key") or list(order_key(r)),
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
            "rss_peak_mb": _get(r, "measurement.resources.sampled.rss_mb_peak"),
            "hardware_name": _get(r, "hardware.name"), "hardware_config_id": _get(r, "hardware.config_id"),
            "execution_class": _get(r, "hardware.execution_class"),
            "cv_threads_applied": _get(r, "hardware.cv_threads.applied"), "output": _get(r, "applied_hardware.output_profile")}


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
    ("trajectory_lost_warmup", "measurement.trajectory.lost_warmup"),
    ("trajectory_lost_measurement", "measurement.trajectory.lost_measurement"),
    ("config_restored", "cleanup.config_restored"),
    ("classifier_id", "identities.classifier_id"), ("mapping_id", "identities.mapping_id"),
    ("hardware_name", "hardware.name"), ("hardware_config_id", "hardware.config_id"),
    ("hardware_module", "hardware.config.module"), ("nominal_ram_mib", "hardware.config.ram_mib"),
    ("execution_class", "hardware.execution_class"), ("cv_threads_requested", "hardware.cv_threads.requested"),
    ("cv_threads_applied", "hardware.cv_threads.applied"), ("output_profile", "applied_hardware.output_profile"),
]
STAT_COLUMNS = ["status", "offered", "count", "min", "max", "mean", "p50", "p95", "p99", "std", "approximate",
                "population"]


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
