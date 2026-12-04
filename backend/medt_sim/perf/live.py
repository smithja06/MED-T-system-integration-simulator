"""Phase 5A: event fan-out and live rolling performance metrics.

``EventBus`` is installed as the vision engine's ``event_sink`` and the integration coordinator's ``event_sink``; the
live metrics and a running experiment subscribe to it. With no subscriber it costs one function call per event.

``LiveMetrics`` keeps ROLLING statistics (10 s windows) and a bounded 1 Hz time series (300 points = 5 min). It reads
the authoritative cumulative counters of the vision, integrated and comms sessions; it never invents values. Points
carry the session ids they were sampled from, and ``live`` is False when nothing is running (the UI then labels the
series historical). Phase 5A.1: the coordinator-side rolling statistics belong to ONE integrated session: they reset
when a new session's first event arrives, events of any session other than the current one (late callbacks) are
ignored, and when that session is no longer current they are reported as historical, never as current work.
Sampling can be disabled (``set_enabled(False)``) and is paused during "reduced" experiments.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Callable, Optional

from ..telemetry import RollingStat
from .resources import ResourceMonitor
from .stats import CPU_CONVENTION, METRIC_DEFINITIONS, RATE_DEFINITIONS, summarize

log = logging.getLogger(__name__)

SERIES_LEN = 300
ROLLING_S = 10.0


class EventBus:
    def __init__(self):
        self._subs: tuple[Callable[[dict], None], ...] = ()
        self._lock = threading.Lock()

    def add(self, fn) -> None:
        with self._lock:
            self._subs = self._subs + (fn,)

    def remove(self, fn) -> None:
        with self._lock:
            self._subs = tuple(x for x in self._subs if x is not fn)

    def __call__(self, ev: dict) -> None:
        for fn in self._subs:  # copy-on-write tuple: no lock on the hot path
            try:
                fn(ev)
            except Exception:
                log.exception("performance subscriber failed")


def _rs():
    return RollingStat(ROLLING_S)


class LiveMetrics:
    SERIES = ("capture_fps", "processing_fps", "processing_total_ms", "classification_hz", "send_hz", "apply_hz",
              "cpu_pct_one_cpu", "rss_mb", "native_rss_mb", "fifo_bytes", "virtual_enqueue_to_applied_us")

    def __init__(self, engine, comms, integration, bus: EventBus, monitor: Optional[ResourceMonitor] = None,
                 period_s: float = 1.0, runner_ref: Callable[[], Optional[str]] = lambda: None):
        self.engine, self.comms, self.integration = engine, comms, integration
        self.monitor = monitor or ResourceMonitor()
        self.period_s = period_s
        self.enabled = True
        self._runner_ref = runner_ref
        self._lock = threading.Lock()
        self.rolling = self._new_rolling()
        self._rolling_session: Optional[str] = None  # the integrated session the rolling statistics belong to
        self.ignored_events = 0  # late events of sessions that are no longer current
        self.series: deque[dict] = deque(maxlen=SERIES_LEN)
        self._prev: Optional[dict] = None
        self._last_resources: Optional[dict] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        bus.add(self._on_event)

    @staticmethod
    def _new_rolling() -> dict:
        return {k: _rs() for k in ("classify", "export", "classification_total", "motor_apply", "motor_advance",
                                   "virtual_transport", "virtual_receiver", "virtual_enqueue_to_applied")}

    def _rolling_current(self) -> bool:
        cur = self.integration.session
        return cur is not None and cur.id == self._rolling_session

    # ------------------------------------------------------------------ events (hot path: cheap)
    def _on_event(self, ev: dict) -> None:
        if not self.enabled:
            return
        k = ev.get("ev")
        if k not in ("classified", "applied", "motor_advance"):
            return
        sid = ev.get("integrated_session")
        cur = self.integration.session
        if cur is None or sid != cur.id:
            self.ignored_events += 1  # late callback of a previous session (or none current): never mixed in
            return
        if sid != self._rolling_session:
            with self._lock:
                if sid != self._rolling_session:
                    self.rolling, self._rolling_session = self._new_rolling(), sid
        t = ev.get("t_ns")
        if k == "classified":
            self.rolling["classify"].add(ev["classify_ms"], t)
            if ev.get("export_ms") is not None:
                self.rolling["export"].add(ev["export_ms"], t)
            self.rolling["classification_total"].add(ev["total_ms"], t)
        elif k == "applied":
            if ev.get("motor_apply_ms") is not None:
                self.rolling["motor_apply"].add(ev["motor_apply_ms"], t)
            enq, dl, ap = ev.get("vt_enqueue_us"), ev.get("vt_delivered_us"), ev.get("vt_applied_us")
            if enq is not None and ap is not None:
                self.rolling["virtual_enqueue_to_applied"].add(ap - enq, t)
                if dl is not None:
                    self.rolling["virtual_transport"].add(dl - enq, t)
                    if ev.get("basis") == "firmware_observed":
                        self.rolling["virtual_receiver"].add(ap - dl, t)
        elif k == "motor_advance":
            self.rolling["motor_advance"].add(ev["advance_ms"], t)

    # ------------------------------------------------------------------ sampler
    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="perf-live", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(2.0)

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        if not on:
            with self._lock:
                self._prev = None

    def _loop(self) -> None:
        while not self._stop.wait(self.period_s):
            if self.enabled:
                try:
                    self.sample_once()
                except Exception:
                    log.exception("live performance sample failed")

    def _counters(self) -> dict:
        vs = self.engine.session
        isess = self.integration.session
        cs = self.comms.session
        out = {"t_ns": time.perf_counter_ns(), "vision_session": vs.id if vs else None,
               "vision_state": vs.state if vs else None,
               "integrated_session": isess.id if isess else None, "integrated_state": isess.state if isess else None,
               "comms_session": cs.id if cs else None, "comms_state": cs.state if cs else None}
        if isess is not None:
            with isess.lock:
                out["classified"] = isess.counts["frames_classified"]
                out["applications"] = isess.counts["motor_applications"]
        if cs is not None:
            with cs.lock:
                out["generated"] = cs.counts["generated"]
                out["comms_applied"] = cs.counts["applied"]
        return out

    def sample_once(self) -> dict:
        perf = self.engine.performance()
        c = self._counters()
        res = self.monitor.sample()
        fifo = None
        if self.comms.session is not None:
            try:
                fifo = self.comms.snapshot().get("fifo_bytes")
            except Exception:
                fifo = None
        with self._lock:
            prev, self._prev = self._prev, c
            self._last_resources = res

        def rate(key, sess):
            if prev is None or prev.get(sess) is None or prev.get(sess) != c.get(sess) or key not in c \
                    or key not in prev:
                return None
            dt = (c["t_ns"] - prev["t_ns"]) / 1e9
            return round((c[key] - prev[key]) / dt, 3) if dt > 0 else None
        tp = perf.throughput
        apply_key = "applications" if (self.integration.session is not None
                                       and self.integration.session.motors is not None) else "comms_applied"
        apply_sess = "integrated_session" if apply_key == "applications" else "comms_session"
        vl = self.rolling["virtual_enqueue_to_applied"].summary() if self._rolling_current() else None
        point = {
            "t_wall": time.time(), "vision_session": c["vision_session"], "integrated_session": c["integrated_session"],
            "live": c["vision_state"] in ("running", "paused") or c["comms_state"] == "running",
            "capture_fps": tp.capture_fps if tp and not tp.frozen else None,
            "processing_fps": tp.processing_fps if tp and not tp.frozen else None,
            "processing_total_ms": perf.stage_ms["total"].mean if c["vision_state"] == "running" else None,
            "classification_hz": rate("classified", "integrated_session"),
            "send_hz": rate("generated", "comms_session"),
            "apply_hz": rate(apply_key, apply_sess),
            "cpu_pct_one_cpu": res.get("cpu_pct_one_cpu"), "rss_mb": res.get("rss_mb"),
            "native_rss_mb": res.get("native_rss_mb"), "fifo_bytes": fifo,
            "virtual_enqueue_to_applied_us": vl.mean if vl is not None else None,
        }
        with self._lock:
            self.series.append(point)
        return point

    # ------------------------------------------------------------------ snapshot (observation only; no gate)
    def snapshot(self) -> dict:
        perf = self.engine.performance()
        c = self._counters()
        isess = self.integration.session
        cs = self.comms.session
        integ = None
        if isess is not None:
            with isess.lock:
                integ = {"state": isess.state, "counts": dict(isess.counts),
                         "trajectory_complete": isess.counts["rx_events_lost"] == 0}
        comms = None
        if cs is not None:
            snap = self.comms.snapshot()
            with cs.lock:
                enc = [v for t, v, _ in cs.encode_ms if time.perf_counter_ns() - t <= ROLLING_S * 1e9]
            comms = {"state": snap.get("state"), "counts": snap.get("counts"), "fifo_bytes": snap.get("fifo_bytes"),
                     "fifo_capacity": snap.get("fifo_capacity"), "in_flight": snap.get("in_flight"),
                     "packet_encode": summarize(enc, "ms")}
        with self._lock:
            res = self._last_resources
            series = list(self.series)
        return {
            "enabled": self.enabled, "period_s": self.period_s, "rolling_window_s": ROLLING_S,
            "current": {**{k: c.get(k) for k in ("vision_session", "vision_state", "integrated_session",
                                                 "integrated_state", "comms_session", "comms_state")},
                        "experiment_id": self._runner_ref()},
            "live": c["vision_state"] in ("running", "paused") or c["comms_state"] == "running",
            "vision": perf.model_dump(),
            "rolling_session": {"integrated_session": self._rolling_session, "current": self._rolling_current(),
                                "note": None if self._rolling_current() else
                                "historical: classification, virtual and motor statistics below belong to a session "
                                "that is no longer current" if self._rolling_session else None},
            "classification": {k: self.rolling[k].summary().model_dump() for k in
                               ("classify", "export", "classification_total")},
            "virtual": {k: self.rolling[k].summary().model_dump() for k in
                        ("virtual_transport", "virtual_receiver", "virtual_enqueue_to_applied")},
            "motors": {k: self.rolling[k].summary().model_dump() for k in ("motor_apply", "motor_advance")},
            "integrated": integ, "comms": comms, "resources": res,
            "resources_note": "Backend process (all threads) and native firmware children separately; the browser "
                              "is not measured. " + CPU_CONVENTION,
            "series": series[-SERIES_LEN:],
            "definitions": {"metrics": METRIC_DEFINITIONS, "rates": RATE_DEFINITIONS},
        }
