"""Real-time execution engine (simulator-specific).

Threads (one process; OpenCV releases the GIL in heavy calls):

* capture    reads the source and puts frames into a size-1 slot.
               realtime:    overwrite (latest wins) and count the superseded frame as dropped;
                            seekable sources are paced at their nominal FPS.
               every_frame: block until the processor has taken the previous frame (no drops,
                            deterministic; runs as fast as processing allows).
               Webcams are always realtime.
* processing takes the newest frame, applies any pending config atomically between frames,
               runs the FeaturePipeline and stores the latest result.
* publisher  at ``visualization.preview_fps`` encodes previews and a telemetry snapshot into one
               JSON message. WebSocket clients read the latest message; they never touch the
               processing thread, so a slow client cannot slow processing.

Accounting invariant after ``stop()``: captured == processed + dropped.
"""
from __future__ import annotations

import base64
import json
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

import cv2
import numpy as np

from .contracts import (EngineStatus, LiveMessage, FlowVectors, PerformanceSnapshot, SimulatorConfig)
from .sources import FrameSource, SourceError, SourceFrame, create_source
from .telemetry import HARDWARE_PROFILE_NOTES, ProcessSampler, RateMeter, RollingStat, provenance, WINDOW_S
from .vision.optical_flow import subsample_vectors
from .vision.pipeline import FeaturePipeline, PipelineOutput

STAGES = ("preprocess", "edge_density", "dis_flow", "flow_aggregation", "motion_compensation",
          "combined_strategy", "total")


@dataclass
class Captured:
    frame_id: int
    capture_ns: int
    frame: SourceFrame


class LatestSlot:
    """Bounded (capacity 1) hand-off. ``put`` overwrites; ``put_wait`` blocks until empty."""

    capacity = 1

    def __init__(self):
        self._cond = threading.Condition()
        self._item: Optional[Captured] = None

    def put(self, item: Captured) -> Optional[Captured]:
        with self._cond:
            old, self._item = self._item, item
            self._cond.notify_all()
            return old

    def put_wait(self, item: Captured, stop: threading.Event) -> bool:
        with self._cond:
            while self._item is not None:
                if stop.is_set():
                    return False
                self._cond.wait(0.05)
            self._item = item
            self._cond.notify_all()
            return True

    def get(self, timeout: float) -> Optional[Captured]:
        with self._cond:
            if self._item is None:
                self._cond.wait(timeout)
            item, self._item = self._item, None
            if item is not None:
                self._cond.notify_all()
            return item

    def clear(self) -> Optional[Captured]:
        with self._cond:
            item, self._item = self._item, None
            self._cond.notify_all()
            return item

    @property
    def occupancy(self) -> int:
        return 0 if self._item is None else 1


class Engine:
    def __init__(self, config: Optional[SimulatorConfig] = None, clock=time.perf_counter_ns):
        self.clock = clock
        self.epoch_ns = clock()
        self.epoch_wall = time.time()
        self._lock = threading.RLock()
        self._config = config or SimulatorConfig()
        self._pending_config: Optional[SimulatorConfig] = None
        self.state = "idle"
        self.error: Optional[str] = None
        self.session_id: Optional[str] = None
        self.source: Optional[FrameSource] = None
        self.pipeline: Optional[FeaturePipeline] = None
        self.slot = LatestSlot()
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._capture_done = threading.Event()
        self._seek_lock = threading.Lock()
        self._restart_requested = False
        self._discontinuity_reason: Optional[str] = None
        self._threads: list[threading.Thread] = []
        self.latest: Optional[PipelineOutput] = None
        self._sampler = ProcessSampler()
        self._reset_counters()
        # publisher runs for the engine's lifetime
        self._pub_stop = threading.Event()
        self._message_lock = threading.Lock()
        self._message: tuple[int, str] = (0, "")
        self._publisher = threading.Thread(target=self._publish_loop, name="publisher", daemon=True)
        self._publisher.start()

    # ------------------------------------------------------------------ state
    def _reset_counters(self) -> None:
        self._next_frame_id = 0
        self.captured = 0
        self.processed = 0
        self.dropped: dict[str, int] = {}
        self.stage_stats = {s: RollingStat() for s in STAGES}
        self.age_processing = RollingStat()
        self.age_publish = RollingStat()
        self.capture_rate = RateMeter()
        self.process_rate = RateMeter()
        self.publish_rate = RateMeter()

    def _drop(self, reason: str, n: int = 1) -> None:
        with self._lock:
            self.dropped[reason] = self.dropped.get(reason, 0) + n

    @property
    def dropped_total(self) -> int:
        return sum(self.dropped.values())

    @property
    def config(self) -> SimulatorConfig:
        return self._pending_config or self._config

    def status(self) -> EngineStatus:
        src = None
        if self.source is not None:
            try:
                src = self.source.info()
            except Exception:  # source may be closing
                src = None
        return EngineStatus(state=self.state, session_id=self.session_id, error=self.error, source=src,
                            config_revision=self.config.revision, epoch_wall_time=self.epoch_wall,
                            captured_frames=self.captured, processed_frames=self.processed,
                            dropped_frames=self.dropped_total)

    # --------------------------------------------------------------- control
    def start(self) -> None:
        with self._lock:
            if self.state in ("running", "paused"):
                raise RuntimeError("engine already running")
            self._join_threads()
            if self.source is not None:
                self.source.close()
                self.source = None
            self._discontinuity_reason = None
            self._restart_requested = False
            if self._pending_config is not None:
                self._config, self._pending_config = self._pending_config, None
            cfg = self._config
            self.error = None
            source = create_source(cfg.source)
            try:
                source.open()
            except Exception:
                source.close()
                raise
            self.source = source
            self.session_id = uuid.uuid4().hex[:12]
            self._reset_counters()
            self.pipeline = FeaturePipeline(cfg, self.session_id)
            self.latest = None
            self.slot.clear()
            self._stop.clear()
            self._pause.clear()
            self._capture_done.clear()
            self.state = "running"
            self._threads = [
                threading.Thread(target=self._capture_loop, name="capture", daemon=True),
                threading.Thread(target=self._process_loop, name="processing", daemon=True),
            ]
            for t in self._threads:
                t.start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            self._pause.clear()
        self._join_threads()
        with self._lock:
            left = self.slot.clear()
            if left is not None:
                self._drop("discarded_on_stop")
            if self.source is not None:
                self.source.close()
            if self.state != "error":
                self.state = "idle"

    def _join_threads(self) -> None:
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(timeout=5.0)
                if t.is_alive():
                    raise RuntimeError(f"thread {t.name} did not stop")
        self._threads = []

    def pause(self) -> None:
        with self._lock:
            if self.state != "running":
                raise RuntimeError("engine is not running")
            self._pause.set()
            self.state = "paused"

    def resume(self) -> None:
        with self._lock:
            if self.state != "paused":
                raise RuntimeError("engine is not paused")
            if self.source is not None and not self.source.seekable:
                self._discontinuity_reason = "resumed_after_pause"
            self._pause.clear()
            self.state = "running"

    def restart(self) -> None:
        """Restart the current source from its first frame (seekable sources only)."""
        with self._lock:
            if self.source is None or not self.source.seekable:
                raise RuntimeError("current source cannot restart")
            finished = self.state in ("ended", "error", "idle") or not any(t.is_alive() for t in self._threads)
            if not finished:
                self._restart_requested = True
                return
        self.stop()
        self.start()

    def update_config(self, patch: dict[str, Any]) -> SimulatorConfig:
        """Validate a partial update (deep merge) and schedule it. Raises pydantic.ValidationError."""
        with self._lock:
            base = self.config.model_dump()
            merged = _deep_merge(base, patch)
            merged["revision"] = self.config.revision + 1
            new = SimulatorConfig.model_validate(merged)
            from . import extensions
            if new.combined_strategy not in extensions.available():
                raise ValueError(f"unknown combined strategy {new.combined_strategy!r}")
            if new.source.kind == "video" and new.source.video.file:
                from .sources import resolve_media
                resolve_media(new.source.video.file)
            source_changed = new.source != self.config.source
            self._pending_config = new
            running = self.state in ("running", "paused")
        if running and source_changed:
            self.stop()
            self.start()  # start() promotes the pending config
        return new

    def shutdown(self) -> None:
        self.stop()
        self._pub_stop.set()
        self._publisher.join(timeout=5.0)

    # --------------------------------------------------------------- threads
    def _capture_loop(self) -> None:
        src = self.source
        cfg = self._config
        realtime = (not src.seekable) or cfg.source.playback == "realtime"
        fps = src.nominal_fps or 30.0
        pace_t0 = time.perf_counter()
        pace_n = 0
        try:
            while not self._stop.is_set():
                if self._pause.is_set():
                    time.sleep(0.02)
                    pace_t0, pace_n = time.perf_counter(), 0
                    continue
                if self._restart_requested:
                    with self._lock:
                        self._restart_requested = False
                        src.restart()
                        if self.slot.clear() is not None:
                            self._drop("discarded_on_restart")
                        self._discontinuity_reason = "restart"
                    pace_t0, pace_n = time.perf_counter(), 0
                if realtime and src.seekable:
                    target = pace_t0 + pace_n / fps
                    delay = target - time.perf_counter()
                    if delay > 0:
                        self._stop.wait(delay)
                        if self._stop.is_set():
                            break
                    elif delay < -1.0:  # far behind (e.g. after a stall): re-anchor instead of bursting
                        pace_t0, pace_n = time.perf_counter(), 0
                frame = src.read()
                if frame is None:
                    break
                pace_n += 1
                now = self.clock()
                with self._lock:
                    if self._discontinuity_reason is not None:
                        frame.discontinuity = True
                        frame.reason = self._discontinuity_reason
                        self._discontinuity_reason = None
                    elif frame.discontinuity:
                        frame.reason = "source_discontinuity"
                    item = Captured(self._next_frame_id, now, frame)
                    self._next_frame_id += 1
                    self.captured += 1
                self.capture_rate.tick(now)
                if realtime:
                    if self.slot.put(item) is not None:
                        self._drop("superseded_by_newer_frame")
                else:
                    if not self.slot.put_wait(item, self._stop):
                        self._drop("discarded_on_stop")
                        break
        except SourceError as e:
            with self._lock:
                self.error = str(e)
                self.state = "error"
        except Exception as e:  # pragma: no cover - unexpected
            with self._lock:
                self.error = f"capture failed: {e!r}"
                self.state = "error"
        finally:
            self._capture_done.set()

    def _process_loop(self) -> None:
        last_ns = 0
        try:
            while not self._stop.is_set():
                max_fps = self._config.processing.max_fps
                if max_fps > 0 and last_ns:
                    wait = (last_ns + 1e9 / max_fps - self.clock()) / 1e9
                    if wait > 0 and self._stop.wait(wait):
                        break
                item = self.slot.get(timeout=0.05)
                if item is None:
                    if self._capture_done.is_set() and self.slot.occupancy == 0:
                        with self._lock:
                            if self.state in ("running", "paused"):
                                self.state = "ended"
                        return
                    continue
                with self._lock:
                    if self._pending_config is not None:
                        self._config, self._pending_config = self._pending_config, None
                        self.pipeline.apply_config(self._config)
                start = self.clock()
                self.age_processing.add((start - item.capture_ns) / 1e6, start)
                f = item.frame
                out = self.pipeline.process(
                    f.image_bgr, frame_id=item.frame_id, source_kind=self.source.kind,
                    source_index=f.source_index, source_time_s=f.source_time_s, capture_ns=item.capture_ns,
                    discontinuity=f.discontinuity, discontinuity_reason=f.reason,
                    clock=self.clock, epoch_ns=self.epoch_ns)
                end = self.clock()
                for k, v in out.features.stage_ms.items():
                    if k in self.stage_stats:
                        self.stage_stats[k].add(v, end)
                with self._lock:
                    self.processed += 1
                    self.latest = out
                self.process_rate.tick(end)
                last_ns = end
        except Exception as e:
            with self._lock:
                self.error = f"processing failed: {e!r}"
                self.state = "error"
            self._stop.set()

    # -------------------------------------------------------------- publish
    def performance(self) -> PerformanceSnapshot:
        now = self.clock()
        cpu, rss = self._sampler.sample()
        cfg = self.config
        return PerformanceSnapshot(
            window_s=WINDOW_S,
            capture_fps=self.capture_rate.rate(now), processing_fps=self.process_rate.rate(now),
            publish_fps=self.publish_rate.rate(now),
            stage_ms={k: s.summary(now) for k, s in self.stage_stats.items()},
            frame_age_ms_at_processing=self.age_processing.summary(now),
            frame_age_ms_at_publish=self.age_publish.summary(now),
            captured_frames=self.captured, processed_frames=self.processed,
            dropped_frames=self.dropped_total, dropped_by_reason=dict(self.dropped),
            queue_occupancy={"capture_to_processing": self.slot.occupancy},
            queue_capacity={"capture_to_processing": LatestSlot.capacity},
            process_cpu_percent=cpu, process_rss_mb=rss, provenance=provenance(),
            hardware_profile=cfg.hardware_profile, hardware_profile_note=HARDWARE_PROFILE_NOTES[cfg.hardware_profile],
        )

    def build_message(self) -> LiveMessage:
        out = self.latest
        cfg = self.config
        images: dict[str, str] = {}
        flow_raw = flow_comp = None
        if out is not None:
            vis = cfg.visualization
            if vis.send_images:
                q = [cv2.IMWRITE_JPEG_QUALITY, vis.jpeg_quality]
                for name, img in (("original", out.pre.bgr), ("gray", out.pre.gray), ("edges", out.edge.edge_map)):
                    ok, buf = cv2.imencode(".jpg", img, q)
                    if ok:
                        images[name] = base64.b64encode(buf.tobytes()).decode("ascii")
            sp = vis.flow_vector_spacing_px
            if out.flow is not None:
                flow_raw = FlowVectors(spacing_px=sp, data=subsample_vectors(out.flow.flow, sp))
            if out.residual is not None:
                flow_comp = FlowVectors(spacing_px=sp, data=subsample_vectors(out.residual, sp))
            now = self.clock()
            self.age_publish.add((now - (out.features.capture_ns + self.epoch_ns)) / 1e6, now)
        return LiveMessage(status=self.status(), features=out.features if out else None,
                           performance=self.performance(), images=images, flow_raw=flow_raw, flow_comp=flow_comp)

    def latest_message(self) -> tuple[int, str]:
        with self._message_lock:
            return self._message

    def _publish_loop(self) -> None:
        last_frame = None
        next_t = time.perf_counter()
        while not self._pub_stop.is_set():
            fps = self.config.visualization.preview_fps
            active = self.state in ("running", "paused")
            period = 1.0 / fps if active else 0.5
            next_t += period
            delay = next_t - time.perf_counter()
            if delay < -period:
                next_t = time.perf_counter()
            elif delay > 0:
                self._pub_stop.wait(delay)
            try:
                out = self.latest
                fid = out.features.frame_id if out else None
                msg = self.build_message()
                if fid is not None and fid != last_frame:
                    self.publish_rate.tick()
                    last_frame = fid
                text = msg.model_dump_json()
                with self._message_lock:
                    self._message = (self._message[0] + 1, text)
            except Exception as e:  # never let publishing kill the engine
                with self._message_lock:
                    self._message = (self._message[0] + 1, json.dumps({"type": "error", "error": str(e)}))


def _deep_merge(base: dict, patch: dict) -> dict:
    out = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out
