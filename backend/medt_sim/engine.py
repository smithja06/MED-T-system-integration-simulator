"""Real-time execution engine (simulator-specific). Phase 2.1 revision (RT-01, RT-02, RT-03, PERF-01).

Sessions
--------
Every Start, Restart and source switch creates a new ``Session`` with a fresh 128-bit ``session_id``. A session
owns its source, its two worker threads, its capture slot, its pipeline, its accounting and its latest result.
Workers only ever touch their own session object, so an old session can never clear or overwrite a newer one.

Lifecycle operations are serialised by ``Engine._lifecycle`` (a plain lock):
start, stop, pause, resume, restart, update_config, shutdown. Workers never take that lock, so the lifecycle
holder can join workers without deadlock. Workers and readers share only ``Session.lock``.

Operations:

=====================  ======================================================================================
start                  new session (opens the source and validates geometry first; on failure: no session,
                       ``state=error`` with the reason)
stop                   ends the current session (bounded join). On a join timeout the session stays current
                       with ``state=error`` and its source is NOT released while a worker may still use it.
pause / resume         same session. Webcam resume starts a new continuity generation.
restart                new session on the same requested config, preserving paused state
update_config (no      same session; validated against the session's source geometry; applied by the
 source change)        processing worker between frames
update_config (source  transactional switch: the new source is opened and validated BEFORE the old session is
 change)               stopped. On failure the old session continues unchanged and the request is rejected.
                       Exception: switching a webcam to the same device (exclusive); see ``update_config``.
shutdown               stop + publisher stop (bounded)
=====================  ======================================================================================

Threads per session
-------------------
* capture     reads the source, puts frames into the session slot (capacity 1). realtime: overwrite; the
              overwritten frame is counted as ``superseded``. every_frame: wait for the slot (no drops).
              The capture worker owns the source and closes it when it exits (stop, EOF, error).
* processing  takes the newest frame, applies pending config between frames, runs the pipeline.
Publisher: one thread per engine; builds one JSON message per tick from ONE session snapshot.

Accounting invariant (under ``Session.lock`` at all times):
    captured == completed + superseded + discarded + failed + queued + in_flight

Retirement (Phase 2.2, RT-01A)
------------------------------
Stop sets the session to ``stopping``, invalidates publication, then joins the workers with a bounded deadline.
If a worker is still alive, the session stays CURRENT with ``state=retiring``. It keeps its source (still owned by
the blocked worker), Stop raises ``StopTimeout``, and Start/Restart/source switch are refused. When the last worker
exits, it finalises the queue itself (``discarded_on_retire``) and records ``end_ns``. A later Stop completes
cleanup. A session is FULLY STOPPED only when all its workers have exited, its slot is finalised, its source is
closed and it has been moved to ``_last_session``. Only then does Stop return success.

Publication (Phase 2.2, PUB-01 / PERF-01A)
------------------------------------------
"Publication" means a correctly scoped LiveMessage committed to the engine's broadcast cache. It is not proof
that a WebSocket subscriber received or rendered it. One transaction per publisher tick:
  1. snapshot: read (publication generation, current session) under ``_pub_lock``, then status, freshness, frame
     and telemetry from that session under ``Session.lock``;
  2. encode (JPEG + JSON) outside every lock;
  3. commit under ``_pub_lock``: discard unless the generation and the session are unchanged; then write the cache
     and count the publication (the single authoritative commit point).
Lifecycle transitions (stop, retire, new session) bump the generation and commit a status-only message under
``_pub_lock`` before they return, so an in-progress encode can never commit afterwards.
Lock order: ``_pub_lock`` -> ``Session.lock``. Workers only take ``Session.lock``.
"""
from __future__ import annotations

import base64
import logging
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import cv2

from . import extensions
from .contracts import (EngineStatus, FlowVectors, LiveMessage, PerformanceSnapshot, PublisherError,
                        SessionAccounting, SimulatorConfig, ThroughputWindow)
from .sources import FrameSource, SourceError, SourceFrame, create_source, resolve_media
from .telemetry import HARDWARE_PROFILE_NOTES, ProcessSampler, RollingStat, provenance
from .vision.geometry import validate_for_source
from .vision.optical_flow import subsample_vectors
from .vision.pipeline import FeaturePipeline, PipelineOutput

log = logging.getLogger(__name__)

STAGES = ("preprocess", "edge_density", "dis_flow", "flow_aggregation", "motion_compensation",
          "combined_strategy", "total",
          # Phase 5A sub-stages (contained in preprocess / edge_density) and per-capture / per-publication timings
          "resize", "grayscale", "canny", "edge_aggregation", "acquire", "jpeg_encode", "publish_serialize")
THROUGHPUT_WINDOW_S = 2.0
LATENCY_WINDOW_S = 10.0
SLOT_CAPACITY = 1


class EngineBusy(RuntimeError):
    """Another lifecycle operation holds the engine (e.g. a slow camera open)."""


class PublicationFailed(Exception):
    """A publication attempt failed. Carries the attempt's identity so the error envelope is committed through the
    same guarded commit as a success (PUB-01 error path)."""

    def __init__(self, gen: int, session: "Optional[Session]", cause: BaseException):
        super().__init__(f"{type(cause).__name__}: {cause}")
        self.gen, self.session, self.cause = gen, session, cause


class StopTimeout(RuntimeError):
    """A worker did not stop within the bounded join; the session is left in an error state."""


@dataclass
class Captured:
    frame_id: int
    capture_ns: int
    generation: int
    frame: SourceFrame


@dataclass
class Session:
    id: str
    source: FrameSource
    config: SimulatorConfig  # configuration applied by processing (updated between frames)
    pipeline: FeaturePipeline
    state: str  # running | paused | ended | error | stopped
    start_ns: int
    lock: threading.Condition = field(default_factory=threading.Condition)
    pending_config: Optional[SimulatorConfig] = None
    error: Optional[str] = None
    end_ns: Optional[int] = None
    stop_evt: threading.Event = field(default_factory=threading.Event)
    pause_evt: threading.Event = field(default_factory=threading.Event)
    capture_done: threading.Event = field(default_factory=threading.Event)
    threads: list = field(default_factory=list)
    # slot + accounting (session.lock)
    slot: Optional[Captured] = None
    next_frame_id: int = 0
    captured: int = 0
    completed: int = 0
    superseded: int = 0
    failed: int = 0
    in_flight: int = 0
    discarded: dict = field(default_factory=dict)
    # continuity (RT-02)
    generation: int = 0
    generation_reasons: dict = field(default_factory=lambda: {0: None})
    # results + telemetry
    latest: Optional[PipelineOutput] = None
    ev_capture: deque = field(default_factory=lambda: deque(maxlen=1 << 15))
    ev_complete: deque = field(default_factory=lambda: deque(maxlen=1 << 15))
    ev_publish: deque = field(default_factory=lambda: deque(maxlen=1 << 15))
    publications_unique: int = 0
    publications_repeat: int = 0
    publication_failures: int = 0
    publications_discarded: int = 0
    last_published: Optional[int] = None
    workers_running: int = 0
    stage_stats: dict = field(default_factory=lambda: {s: RollingStat(LATENCY_WINDOW_S) for s in STAGES})
    age_processing: RollingStat = field(default_factory=lambda: RollingStat(LATENCY_WINDOW_S))
    age_publish: RollingStat = field(default_factory=lambda: RollingStat(LATENCY_WINDOW_S))

    # ---- invariants -----------------------------------------------------------------------------
    @property
    def queued(self) -> int:
        return 0 if self.slot is None else 1

    def check_invariant(self) -> bool:
        return self.captured == (self.completed + self.superseded + sum(self.discarded.values()) + self.failed
                                 + self.queued + self.in_flight)

    def discard_queued(self, reason: str) -> None:
        if self.slot is not None:
            self.slot = None
            self.discarded[reason] = self.discarded.get(reason, 0) + 1

    def new_generation(self, reason: str) -> None:
        self.generation += 1
        self.generation_reasons[self.generation] = reason

    def alive_threads(self) -> list:
        return [t for t in self.threads if t.is_alive()]


class Engine:
    def __init__(self, config: Optional[SimulatorConfig] = None, clock=time.perf_counter_ns,
                 source_factory: Callable[[Any], FrameSource] = None, join_timeout_s: float = 5.0,
                 lifecycle_timeout_s: float = 30.0, event_sink: Optional[Callable[[dict], None]] = None):
        self.clock = clock
        self.epoch_ns = clock()
        self.epoch_wall = time.time()
        self.source_factory = source_factory or create_source
        self.join_timeout_s = join_timeout_s
        self.lifecycle_timeout_s = lifecycle_timeout_s
        self.event_sink = event_sink
        self._lifecycle = threading.Lock()
        self._requested = config or SimulatorConfig()
        self._session: Optional[Session] = None  # current
        self._last_session: Optional[Session] = None  # most recent ended/stopped one (accounting only)
        self._last_error: Optional[str] = None
        self._sampler = ProcessSampler()
        self._test_hooks: dict[str, Callable[[], None]] = {}
        # publisher (engine lifetime)
        self._pub_stop = threading.Event()
        self._pub_lock = threading.Lock()
        self._pub_gen = 0
        self._seq = 0
        self._message: tuple[int, str] = (0, "")
        self._publisher_error: Optional[str] = None
        self._publisher = threading.Thread(target=self._publish_loop, name="publisher", daemon=True)
        self._publisher.start()

    # ====================================================================== helpers
    def _hook(self, name: str) -> None:
        h = self._test_hooks.get(name)
        if h:
            h()

    def _emit(self, ev: dict) -> None:
        if self.event_sink is not None:
            try:
                self.event_sink(ev)
            except Exception:  # never let instrumentation break the engine
                log.exception("event sink failed")

    def _locked(self):
        engine = self

        class _Ctx:
            def __enter__(self):
                if not engine._lifecycle.acquire(timeout=engine.lifecycle_timeout_s):
                    raise EngineBusy("another lifecycle operation is still in progress")

            def __exit__(self, *exc):
                engine._lifecycle.release()

        return _Ctx()

    @property
    def config(self) -> SimulatorConfig:
        """Requested (latest accepted) configuration."""
        return self._requested

    @property
    def session(self) -> Optional[Session]:
        return self._session

    def _acct_session(self) -> Optional[Session]:
        return self._session or self._last_session

    @property
    def state(self) -> str:
        s = self._session
        if s is None:
            return "error" if self._last_error else "idle"
        return s.state

    # --- convenience accessors (tests, benchmark) ---
    @property
    def latest(self) -> Optional[PipelineOutput]:
        s = self._acct_session()
        return s.latest if s else None

    @property
    def captured(self) -> int:
        s = self._acct_session()
        return s.captured if s else 0

    @property
    def processed(self) -> int:
        s = self._acct_session()
        return s.completed if s else 0

    @property
    def dropped(self) -> dict:
        s = self._acct_session()
        if not s:
            return {}
        with s.lock:
            d = dict(s.discarded)
            if s.superseded:
                d["superseded_by_newer_frame"] = s.superseded
            if s.failed:
                d["processing_failed"] = s.failed
            return d

    @property
    def dropped_total(self) -> int:
        return sum(self.dropped.values())

    @property
    def session_id(self) -> Optional[str]:
        s = self._session
        return s.id if s else None

    def workers_alive(self) -> int:
        s = self._session  # a retiring session stays current until it is fully stopped
        return len(s.alive_threads()) if s is not None else 0

    def status(self) -> EngineStatus:
        return self._status_for(self._session)

    def _status_for(self, s: Optional[Session]) -> EngineStatus:
        """Status derived from ONE session object (never mixes sessions)."""
        src = None
        if s is not None:
            try:
                src = s.source.info()
            except Exception:
                src = None
            # A publisher snapshot can race with finalisation; a fully stopped session is reported as idle (its
            # publication is discarded at commit anyway because it is no longer the current session).
            state = "idle" if s.state == "stopped" else s.state
            error = s.error
        else:
            state = "error" if self._last_error else "idle"
            error = self._last_error
        return EngineStatus(state=state, session_id=s.id if s else None, error=error, source=src,
                            requested_config_revision=self._requested.revision,
                            applied_config_revision=s.config.revision if s else None,
                            epoch_wall_time=self.epoch_wall,
                            workers_alive=len(s.alive_threads()) if s is not None else 0)

    # ===================================================================== lifecycle
    def _open_source(self, cfg: SimulatorConfig) -> FrameSource:
        src = self.source_factory(cfg.source)
        try:
            src.open()
            self._hook("after_source_open")
            size = src.size
            if size is None:
                raise SourceError("source did not report a frame size")
            validate_for_source(size[0], size[1], cfg.preprocessing, cfg.grid.mode, cfg.flow.preset)
        except Exception:
            src.close()
            raise
        return src

    def _launch(self, cfg: SimulatorConfig, source: FrameSource, paused: bool) -> Session:
        sid = uuid.uuid4().hex
        s = Session(id=sid, source=source, config=cfg, pipeline=FeaturePipeline(cfg, sid),
                    state="paused" if paused else "running", start_ns=self.clock())
        if paused:
            s.pause_evt.set()
        s.threads = [threading.Thread(target=self._capture_loop, args=(s,), name="capture", daemon=True),
                     threading.Thread(target=self._process_loop, args=(s,), name="processing", daemon=True)]
        s.workers_running = len(s.threads)
        self._session = s
        self._last_error = None
        self._invalidate_publication()  # nothing from a previous session can be committed from now on
        for t in s.threads:
            t.start()
        self._emit({"ev": "session_start", "session": sid, "t_ns": s.start_ns})
        return s

    def _end(self, s: Session, reason: str) -> None:
        """Stop and fully retire ``s`` or raise StopTimeout leaving it current and ``retiring``.

        Caller holds the lifecycle lock (never s.lock). Idempotent: a retry re-joins and completes cleanup.
        """
        with s.lock:
            if s.state not in ("retiring", "stopped"):
                s.state = "stopping"
            s.stop_evt.set()
            s.pause_evt.clear()
            s.lock.notify_all()
        self._invalidate_publication()  # PUB-01: no live preview of s survives past this point
        self._hook("before_join")
        deadline = time.monotonic() + self.join_timeout_s
        for t in s.threads:
            if t is not threading.current_thread():
                t.join(max(0.0, deadline - time.monotonic()))
        self._hook("after_join")
        alive = s.alive_threads()
        if alive:
            names = ", ".join(t.name for t in alive)
            msg = (f"worker(s) {names} did not stop within {self.join_timeout_s:.1f}s; session is retiring: its "
                   f"source stays owned by the worker and no new session can start until it exits")
            with s.lock:
                s.state = "retiring"
                s.error = msg
            log.error("session %s: %s", s.id, msg)
            self._invalidate_publication()
            raise StopTimeout(msg)
        # all workers exited: finalise (idempotent; the last worker may already have done this)
        with s.lock:
            s.discard_queued(f"discarded_on_{reason}")
            if s.end_ns is None:
                s.end_ns = self.clock()
            s.state = "stopped"
            assert s.in_flight == 0 and s.check_invariant()
        s.source.close()  # idempotent; safe: no worker can be inside read() any more
        if self._session is s:
            self._session = None
        self._last_session = s
        self._invalidate_publication()
        self._emit({"ev": "session_end", "session": s.id, "t_ns": s.end_ns, "reason": reason})

    def _retire_current(self, reason: str) -> None:
        """Fully retire the current session (if any) or raise StopTimeout; it stays current while retiring."""
        s = self._session
        if s is not None:
            self._end(s, reason)

    def _worker_exited(self, s: Session) -> None:
        """Called by each worker on exit. The last one finalises the queue of a stopped/retiring session."""
        with s.lock:
            s.workers_running -= 1
            if s.workers_running == 0 and s.stop_evt.is_set():
                reason = {"retiring": "discarded_on_retire", "error": "discarded_on_error"}.get(s.state, "discarded_on_stop")
                s.discard_queued(reason)
                if s.end_ns is None:
                    s.end_ns = self.clock()
            s.lock.notify_all()

    def start(self) -> None:
        with self._locked():
            s = self._session
            if s is not None and s.state in ("running", "paused"):
                raise RuntimeError("engine already running")
            self._retire_current("restart")
            cfg = self._requested
            try:
                src = self._open_source(cfg)
            except Exception as e:
                self._last_error = f"start failed: {e}"
                raise
            self._launch(cfg, src, paused=False)

    def stop(self) -> None:
        """Returns only when the session is fully stopped; raises StopTimeout while it is still retiring."""
        with self._locked():
            if self._session is not None:
                self._retire_current("stop")
            self._last_error = None

    def pause(self) -> None:
        with self._locked():
            s = self._session
            if s is None or s.state != "running":
                raise RuntimeError("engine is not running")
            with s.lock:
                s.pause_evt.set()
                s.state = "paused"

    def resume(self) -> None:
        with self._locked():
            s = self._session
            if s is None or s.state != "paused":
                raise RuntimeError("engine is not paused")
            with s.lock:
                if not s.source.seekable:
                    s.new_generation("resumed_after_pause")
                s.pause_evt.clear()
                s.state = "running"

    def restart(self) -> None:
        """New session on the requested configuration, preserving the paused state."""
        with self._locked():
            s = self._session
            if s is not None and not s.source.seekable and s.state in ("running", "paused"):
                raise RuntimeError("current source cannot restart (use stop/start)")
            paused = s is not None and s.state == "paused"
            cfg = self._requested
            if s is not None and s.state in ("running", "paused") and not _exclusive(s.config, cfg):
                src = self._open_source(cfg)  # pre-open; the old session is untouched on failure
                try:
                    self._retire_current("restart")
                except Exception:
                    src.close()
                    raise
            else:
                self._retire_current("restart")
                try:
                    src = self._open_source(cfg)
                except Exception as e:
                    self._last_error = f"restart failed: {e}"
                    raise
            self._launch(cfg, src, paused=paused)

    def update_config(self, patch: dict[str, Any]) -> SimulatorConfig:
        """Validate a partial update (deep merge) and apply it. Raises ValidationError/ValueError/SourceError.

        Source switch while a session is active is transactional: the new source is opened and validated
        before the old session stops; if that fails the old session and the requested config are unchanged.
        A webcam->same-webcam switch cannot pre-open (exclusive device). The old session is stopped first, and
        if the new open fails the engine is left with no session, ``state=error`` and the previous requested
        configuration.
        """
        with self._locked():
            base = self._requested.model_dump()
            merged = _deep_merge(base, patch)
            merged["revision"] = self._requested.revision + 1
            new = SimulatorConfig.model_validate(merged)
            if new.combined_strategy not in extensions.available():
                raise ValueError(f"unknown combined strategy {new.combined_strategy!r}")
            if new.source.kind == "video" and new.source.video.file:
                resolve_media(new.source.video.file)
            s = self._session
            active = s is not None and s.state in ("running", "paused")
            if not active:
                self._requested = new
                return new
            if new.source != s.config.source:
                paused = s.state == "paused"
                if not _exclusive(s.config, new):
                    src = self._open_source(new)
                    try:
                        self._retire_current("source_switch")
                    except Exception:
                        src.close()
                        raise
                else:
                    old_requested = self._requested
                    self._retire_current("source_switch")
                    try:
                        src = self._open_source(new)
                    except Exception as e:
                        self._requested = old_requested
                        self._last_error = (f"source switch failed after releasing the exclusive device; "
                                            f"previous session was stopped: {e}")
                        raise
                self._requested = new
                self._launch(new, src, paused=paused)
                return new
            # same source: validate geometry against the session's source, then hand to the worker
            size = s.source.size
            if size is not None:
                validate_for_source(size[0], size[1], new.preprocessing, new.grid.mode, new.flow.preset)
            self._requested = new
            with s.lock:
                s.pending_config = new
            return new

    def shutdown(self) -> None:
        """Stop (bounded), then stop the publisher. A retiring session stays reported (not hidden) if its worker
        is still blocked; daemon threads do not keep the process alive."""
        try:
            self.stop()
        except (StopTimeout, EngineBusy) as e:
            log.error("shutdown: %s", e)
        self._pub_stop.set()
        self._publisher.join(timeout=self.join_timeout_s)
        if self._publisher.is_alive():
            log.error("publisher did not stop within %.1fs", self.join_timeout_s)

    # ===================================================================== workers
    def _capture_loop(self, s: Session) -> None:
        src = s.source
        realtime = (not src.seekable) or s.config.source.playback == "realtime"
        fps = src.nominal_fps or 30.0
        pace_t0, pace_n = time.perf_counter(), 0
        try:
            while not s.stop_evt.is_set():
                if s.pause_evt.is_set():
                    s.stop_evt.wait(0.02)
                    pace_t0, pace_n = time.perf_counter(), 0
                    continue
                if realtime and src.seekable:
                    delay = pace_t0 + pace_n / fps - time.perf_counter()
                    if delay > 0:
                        if s.stop_evt.wait(delay):
                            break
                    elif delay < -1.0:  # far behind (stall): re-anchor instead of bursting
                        pace_t0, pace_n = time.perf_counter(), 0
                t_read = time.perf_counter_ns()
                frame = src.read()
                acquire_ms = (time.perf_counter_ns() - t_read) / 1e6  # Phase 5A: source frame acquisition
                if frame is None:
                    break
                pace_n += 1
                now = self.clock()
                with s.lock:
                    if frame.discontinuity:
                        s.new_generation("video_loop")
                    item = Captured(s.next_frame_id, now, s.generation, frame)
                    s.next_frame_id += 1
                    if realtime:
                        if s.slot is not None:
                            s.superseded += 1
                            self._emit({"ev": "superseded", "session": s.id, "frame_id": s.slot.frame_id, "t_ns": now})
                        s.slot = item
                        s.captured += 1
                        s.ev_capture.append(now)
                        s.lock.notify_all()
                    else:
                        while s.slot is not None and not s.stop_evt.is_set():
                            s.lock.wait(0.05)
                        s.captured += 1
                        s.ev_capture.append(now)
                        if s.stop_evt.is_set():
                            s.discarded["discarded_on_stop"] = s.discarded.get("discarded_on_stop", 0) + 1
                            break
                        s.slot = item
                        s.lock.notify_all()
                s.stage_stats["acquire"].add(acquire_ms, now)
                self._emit({"ev": "captured", "session": s.id, "frame_id": item.frame_id, "t_ns": now,
                            "acquire_ms": acquire_ms})
        except SourceError as e:
            with s.lock:
                s.state, s.error = "error", f"source error: {e}"
        except Exception as e:
            log.exception("capture worker failed")
            with s.lock:
                s.state, s.error = "error", f"capture failed ({type(e).__name__})"
        finally:
            src.close()  # RT-03: the owner releases the device/decoder on stop, EOF and error
            s.capture_done.set()
            self._worker_exited(s)

    def _process_loop(self, s: Session) -> None:
        try:
            self._process_frames(s)
        finally:
            self._worker_exited(s)

    def _process_frames(self, s: Session) -> None:
        last_ns = 0
        while not s.stop_evt.is_set():
            max_fps = s.config.processing.max_fps
            if max_fps > 0 and last_ns:
                wait = (last_ns + 1e9 / max_fps - self.clock()) / 1e9
                if wait > 0 and s.stop_evt.wait(wait):
                    break
            with s.lock:
                if s.slot is None:
                    if s.capture_done.is_set():
                        if s.state in ("running", "paused"):
                            s.state = "ended"
                            s.end_ns = self.clock()
                        return
                    s.lock.wait(0.05)
                    if s.slot is None:
                        continue
                item, s.slot = s.slot, None
                s.in_flight = 1
                apply, s.pending_config = s.pending_config, None
                gen_reason = s.generation_reasons.get(item.generation)
                s.lock.notify_all()
            start = self.clock()
            try:
                if apply is not None:
                    self._hook("before_apply_config")
                    s.pipeline.apply_config(apply)
                    with s.lock:
                        s.config = apply  # RT-01B: "applied" only after successful application
                f = item.frame
                out = s.pipeline.process(
                    f.image_bgr, frame_id=item.frame_id, source_kind=s.source.kind, source_index=f.source_index,
                    source_time_s=f.source_time_s, time_basis=f.time_basis, capture_ns=item.capture_ns,
                    generation=item.generation, generation_reason=gen_reason, clock=self.clock,
                    epoch_ns=self.epoch_ns)
            except Exception as e:
                log.exception("session %s: processing failed on frame %d", s.id, item.frame_id)
                with s.lock:
                    s.in_flight = 0
                    s.failed += 1
                    s.state = "error"
                    s.error = f"processing failed on frame {item.frame_id} ({type(e).__name__}: {str(e)[:200]})"
                    s.end_ns = self.clock()
                self._emit({"ev": "failed", "session": s.id, "frame_id": item.frame_id, "t_ns": self.clock()})
                s.stop_evt.set()  # the capture worker exits and releases the source
                return
            end = self.clock()
            with s.lock:
                s.in_flight = 0
                s.completed += 1
                s.latest = out
                s.ev_complete.append(end)
                s.age_processing.add((start - item.capture_ns) / 1e6, end)
                for k, v in out.features.stage_ms.items():
                    if k in s.stage_stats:
                        s.stage_stats[k].add(v, end)
            self._emit({"ev": "completed", "session": s.id, "frame_id": item.frame_id, "capture_ns": item.capture_ns,
                        "start_ns": start, "end_ns": end, "stage_ms": out.features.stage_ms,
                        "flow_reset_reason": out.features.flow_reset_reason})
            last_ns = end

    # ================================================================ telemetry/publish
    def performance(self, s: Optional[Session] = None) -> PerformanceSnapshot:
        """One consistent snapshot (PERF-01): every figure is computed under the session lock at one time."""
        s = s or self._acct_session()
        cpu, rss = self._sampler.sample()
        cfg = self._requested
        empty = RollingStat(LATENCY_WINDOW_S).summary()
        if s is None:
            now = self.clock()
            return PerformanceSnapshot(
                session_id=None, snapshot_ns=now - self.epoch_ns, throughput=None, accounting=None,
                latency_window_s=LATENCY_WINDOW_S, stage_ms={k: empty for k in STAGES},
                frame_age_ms_at_processing=empty, frame_age_ms_at_publish=empty,
                queue_occupancy={"capture_to_processing": 0}, queue_capacity={"capture_to_processing": SLOT_CAPACITY},
                process_cpu_percent=cpu, process_rss_mb=rss, provenance=provenance(),
                hardware_profile=cfg.hardware_profile, hardware_profile_note=HARDWARE_PROFILE_NOTES[cfg.hardware_profile])
        with s.lock:
            now = self.clock()
            frozen = s.end_ns is not None
            end = s.end_ns if frozen else now
            win_ns = int(THROUGHPUT_WINDOW_S * 1e9)
            start = max(end - win_ns, s.start_ns)
            dur = (end - start) / 1e9

            def count(ev):
                return sum(1 for t in ev if start < t <= end)

            c_cap, c_done, c_pub = count(s.ev_capture), count(s.ev_complete), count(s.ev_publish)
            rate = (lambda n: round(n / dur, 3)) if dur >= 0.25 else (lambda n: None)
            tp = ThroughputWindow(start_ns=start - self.epoch_ns, end_ns=end - self.epoch_ns, duration_s=round(dur, 4),
                                  nominal_window_s=THROUGHPUT_WINDOW_S, partial=(end - s.start_ns) < win_ns,
                                  frozen=frozen, captured=c_cap, completed=c_done, published_unique=c_pub,
                                  capture_fps=rate(c_cap), processing_fps=rate(c_done), publish_fps=rate(c_pub))
            acct = SessionAccounting(captured=s.captured, completed=s.completed, superseded=s.superseded,
                                     discarded=sum(s.discarded.values()), failed=s.failed, queued=s.queued,
                                     in_flight=s.in_flight, discarded_by_reason=dict(s.discarded),
                                     publications_unique=s.publications_unique,
                                     publications_repeat=s.publications_repeat,
                                     publication_failures=s.publication_failures,
                                     publications_discarded=s.publications_discarded)
            assert s.check_invariant(), "accounting invariant violated"
            stages = {k: st.summary(end) for k, st in s.stage_stats.items()}
            age_p = s.age_processing.summary(end)
            age_pub = s.age_publish.summary(end)
            occ = s.queued
        return PerformanceSnapshot(
            session_id=s.id, snapshot_ns=now - self.epoch_ns, throughput=tp, accounting=acct,
            latency_window_s=LATENCY_WINDOW_S, stage_ms=stages, frame_age_ms_at_processing=age_p,
            frame_age_ms_at_publish=age_pub, queue_occupancy={"capture_to_processing": occ},
            queue_capacity={"capture_to_processing": SLOT_CAPACITY}, process_cpu_percent=cpu, process_rss_mb=rss,
            provenance=provenance(), hardware_profile=cfg.hardware_profile,
            hardware_profile_note=HARDWARE_PROFILE_NOTES[cfg.hardware_profile])

    # ------------------------------------------------------------------ publication transaction
    def _invalidate_publication(self) -> None:
        """Bump the publication generation and atomically replace the cache with a status-only message.

        Called by lifecycle transitions before they return, so an encode that started earlier fails its commit check.
        """
        with self._pub_lock:
            self._pub_gen += 1
            s = self._session
            msg = LiveMessage(seq=0, published_ns=0, publication_generation=self._pub_gen, status=self._status_for(s),
                              freshness="none", features=None, performance=self.performance(s))
            self._commit_locked(msg.model_dump_json(exclude={"seq", "published_ns"}))

    def _commit_guarded(self, gen: int, s: "Optional[Session]", body: str) -> Optional[int]:
        """THE commit for every asynchronous publisher write (success and error).

        Atomically: reject if the attempt's generation or session is obsolete, else write the cache. Returns the
        commit time, or None if discarded. Caller must hold ``_pub_lock``.
        """
        if gen != self._pub_gen or self._session is not s:
            return None
        return self._commit_locked(body)

    def _commit_locked(self, body: str) -> int:
        """Raw cache write. Only for lifecycle-owned invalidation (which bumps the generation under the same lock)
        and for ``_commit_guarded``."""
        self._seq += 1
        now = self.clock()
        text = '{"seq":%d,"published_ns":%d,%s' % (self._seq, now - self.epoch_ns, body[1:])
        self._message = (self._seq, text)
        return now

    def _claim(self):
        """Step 0: the attempt's identity (generation, session), captured before any work."""
        with self._pub_lock:
            return self._pub_gen, self._session

    def _snapshot(self, gen: int, s: "Optional[Session]"):
        """Step 1: everything derived from that ONE session."""
        out = None
        freshness = "none"
        if s is not None:
            with s.lock:
                state = s.state
                if state == "running":
                    freshness = "live"
                elif state == "paused":
                    freshness = "paused"
                elif state == "ended" and s.source.kind != "webcam":
                    freshness = "historical"
                out = s.latest if freshness != "none" else None
                vis = s.config.visualization
        else:
            vis = self._requested.visualization
        if out is None:
            freshness = "none"
        return out, freshness, self._status_for(s), self.performance(s), vis

    def _encode_preview(self, out: PipelineOutput, vis) -> dict:
        """Step 2 (outside all locks). Raises on encode failure."""
        images: dict[str, str] = {}
        if vis.send_images:
            q = [cv2.IMWRITE_JPEG_QUALITY, vis.jpeg_quality]
            for name, img in (("original", out.pre.bgr), ("gray", out.pre.gray), ("edges", out.edge.edge_map)):
                ok, buf = cv2.imencode(".jpg", img, q)
                if not ok:
                    raise RuntimeError(f"JPEG encoding failed for preview {name!r}")
                images[name] = base64.b64encode(buf.tobytes()).decode("ascii")
        return images

    def publish_once(self) -> Optional[dict]:
        """One publication transaction. Returns the committed message (parsed) or None if it was discarded.

        Raises PublicationFailed (carrying the attempt's identity) if any step failed; the caller commits the error
        envelope through ``_commit_guarded``.
        """
        gen, s = self._claim()
        try:
            out, freshness, status, perf, vis = self._snapshot(gen, s)
            images: dict[str, str] = {}
            flow_raw = flow_comp = None
            encode_ms = None
            if out is not None:
                if vis.send_images:  # Phase 5A.1: a duration only when JPEG encoding was actually performed
                    t_enc = time.perf_counter_ns()
                    images = self._encode_preview(out, vis)
                    encode_ms = (time.perf_counter_ns() - t_enc) / 1e6  # JPEG preview encoding (all views)
                sp = vis.flow_vector_spacing_px
                if out.flow is not None:
                    flow_raw = FlowVectors(spacing_px=sp, data=subsample_vectors(out.flow.flow, sp))
                if out.residual is not None:
                    flow_comp = FlowVectors(spacing_px=sp, data=subsample_vectors(out.residual, sp))
            self._hook("publisher_encoded")
            t_ser = time.perf_counter_ns()
            msg = LiveMessage(seq=0, published_ns=0, publication_generation=gen, status=status, freshness=freshness,
                              features=out.features if out else None, performance=perf, images=images,
                              flow_raw=flow_raw, flow_comp=flow_comp)
            body = self._serialize(msg)
            serialize_ms = (time.perf_counter_ns() - t_ser) / 1e6  # Phase 5A: message build + JSON serialization
        except Exception as e:
            if s is not None:
                with s.lock:
                    s.publication_failures += 1
            raise PublicationFailed(gen, s, e) from e
        # Step 3: atomic validate + commit + count (single authoritative commit point)
        with self._pub_lock:
            now = self._commit_guarded(gen, s, body)
            if now is None:
                if s is not None:
                    with s.lock:
                        s.publications_discarded += 1
                return None
            if s is not None:
                with s.lock:
                    unique = out is not None and out.features.frame_id != s.last_published
                    if unique:
                        s.last_published = out.features.frame_id
                        s.publications_unique += 1
                        s.ev_publish.append(now)
                        s.age_publish.add((now - (out.features.capture_ns + self.epoch_ns)) / 1e6, now)
                    else:
                        s.publications_repeat += 1
                    if encode_ms is not None:  # committed publications that performed JPEG encoding
                        s.stage_stats["jpeg_encode"].add(encode_ms, now)
                    s.stage_stats["publish_serialize"].add(serialize_ms, now)
                if out is not None:
                    # "published" = first commit of a (session, frame); "republished" = repeated broadcast commit
                    self._emit({"ev": "published" if unique else "republished", "session": s.id,
                                "frame_id": out.features.frame_id, "t_ns": now, "jpeg_encode_ms": encode_ms,
                                "publish_serialize_ms": serialize_ms})
            text = self._message[1]
        import json as _json
        return _json.loads(text)

    def _serialize(self, msg: LiveMessage) -> str:
        return msg.model_dump_json(exclude={"seq", "published_ns"})

    def latest_message(self) -> tuple[int, str]:
        with self._pub_lock:
            return self._message

    def _publish_loop(self) -> None:
        next_t = time.perf_counter()
        while not self._pub_stop.is_set():
            s = self._session
            fps = (s.config if s else self._requested).visualization.preview_fps
            active = s is not None and s.state in ("running", "paused")
            period = 1.0 / fps if active else 0.5
            next_t += period
            delay = next_t - time.perf_counter()
            if delay < -period:
                next_t = time.perf_counter()
            elif delay > 0:
                self._pub_stop.wait(delay)
            try:
                self.publish_once()
                self._publisher_error = None
            except PublicationFailed as e:  # never let publishing kill the engine; tell current clients only
                log.error("publisher failed: %s", e, exc_info=e.cause)
                self._commit_error(e)
            except Exception:  # pragma: no cover - publish_once wraps everything in PublicationFailed
                log.exception("publisher loop failure")

    def _commit_error(self, e: PublicationFailed) -> bool:
        """Commit an error envelope ONLY if the failed attempt still belongs to the current generation/session.

        An obsolete failure (Stop/Start happened meanwhile) is discarded: lifecycle messages stay authoritative.
        """
        s = e.session
        err = PublisherError(seq=0, published_ns=0, session_id=s.id if s else None, publication_generation=e.gen,
                             error=f"publisher failed ({type(e.cause).__name__})")
        body = err.model_dump_json(exclude={"seq", "published_ns"})  # small; built outside the lock
        with self._pub_lock:
            committed = self._commit_guarded(e.gen, s, body) is not None
        if committed:
            self._publisher_error = str(e)
        elif s is not None:
            with s.lock:
                s.publications_discarded += 1
        return committed


def _exclusive(old: SimulatorConfig, new: SimulatorConfig) -> bool:
    """True if the new source cannot be opened while the old one is open (same physical camera)."""
    return (old.source.kind == "webcam" and new.source.kind == "webcam"
            and old.source.webcam.device_index == new.source.webcam.device_index)


def _deep_merge(base: dict, patch: dict) -> dict:
    out = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out

