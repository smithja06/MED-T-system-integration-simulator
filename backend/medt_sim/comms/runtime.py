"""Session-owned communications runtime (SIMULATOR-SPECIFIC). Phase 3.

``CommsEngine`` runs one ``CommsSession`` at a time, independent of the vision engine (no camera is needed).
It follows the established contracts (ADR-0011/0013, Phase 2.2/2.3):
  * a lifecycle lock (start / stop / config / shutdown) that workers never take;
  * every Start creates a fresh session (uuid4) that OWNS its state source, virtual UART, receiver and, for the
    legacy profile, its native firmware subprocess; nothing is inherited by a later session;
  * Stop: signal -> bounded join -> terminate the subprocess (QUIT, terminate, kill) -> bounded re-join. If the
    worker is still alive the session stays current in ``retiring`` and Stop raises ``CommsStopTimeout``;
  * every packet record, error and published message carries its session id; the broadcast cache is written only
    through a generation + session guarded commit; lifecycle transitions invalidate it before returning.

Time domains (never subtracted from each other):
  vt_us     virtual comms timeline (UART + firmware). It advances by EXACTLY one send period per transmission
            tick, so results are deterministic for a given config and seed.
  host_ns   host monotonic clock (perf_counter_ns) for pacing, IPC duration and rates.
Continuous mode paces ticks against host time at ``send_hz``. Single-send mode performs one tick per request. The
firmware only runs during ticks, so its virtual time advances one period per tick in both modes.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import deque
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import v1
from .native_host import NativeFirmwareHost, NativeHostError, find_executable
from .receivers import EXPERIMENTAL_LABEL, NATIVE_LABEL, Experimental24Receiver, NativeLegacyReceiver
from .states import PROFILES, StateSource, patch_count, validate_states
from .uart import UartConfig, VirtualUart

log = logging.getLogger(__name__)
HISTORY = 200
RATE_WINDOW_S = 2.0


class CommsStopTimeout(RuntimeError):
    pass


class CommsUnavailable(RuntimeError):
    pass


class CommsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)
    revision: int = 0
    profile: Literal["legacy16", "experimental24"] = "legacy16"
    send_hz: float = Field(20.0, ge=0.5, le=60.0, description="Reference sender: 20 Hz (SEND_INTERVAL 0.05 s)")
    pattern: Literal["manual", "fill", "sequential", "checkerboard", "single", "moving", "random"] = "sequential"
    state: int = Field(10, description="State used by fill/checkerboard/single/moving")
    patch: int = Field(0, ge=0, le=23)
    seed: int = Field(1, ge=0, le=2**31)
    manual_states: Optional[list[int]] = None
    uart: UartConfig = UartConfig()

    @model_validator(mode="after")
    def _check(self):
        if self.state not in v1.LEGACY_VALID_STATES:
            raise ValueError(f"state must be one of {list(v1.LEGACY_VALID_STATES)}")
        if self.patch >= patch_count(self.profile):
            raise ValueError(f"patch must be < {patch_count(self.profile)} for {self.profile}")
        if self.manual_states is not None:
            validate_states(self.manual_states, self.profile)
        if self.pattern == "manual" and self.manual_states is None:
            raise ValueError("manual pattern requires manual_states")
        return self

    def source_params(self) -> dict:
        return {"state": self.state, "patch": self.patch, "seed": self.seed, "manual": self.manual_states}


RESTART_FIELDS = {"profile", "uart"}  # changing these requires a new session (wire timing / receiver identity)


class CommsSession:
    def __init__(self, cfg: CommsConfig):
        self.id = uuid.uuid4().hex
        self.cfg = cfg
        self.state = "running"  # running | stopping | retiring | stopped | error
        self.error: Optional[str] = None
        self.lock = threading.Lock()  # session data (records, counters, snapshots)
        self.op_lock = threading.Lock()  # serialises ticks (single sends and continuous worker)
        self.stop_evt = threading.Event()
        self.continuous = False
        self.worker: Optional[threading.Thread] = None
        self.source = StateSource(cfg.profile, cfg.pattern, **cfg.source_params())
        self.uart = VirtualUart(cfg.uart)
        self.host: Optional[NativeFirmwareHost] = None
        self.receiver: Any = None
        self.vt_us = 0
        self.packet_seq = 0
        self.wire_id = 0
        self.history: deque[dict] = deque(maxlen=HISTORY)
        self.counts = {"generated": 0, "transmitted": 0, "dropped": 0, "overflow": 0, "accepted": 0, "rejected": 0,
                       "incomplete": 0, "bytes": 0}
        self.tx_host_ns: deque[int] = deque(maxlen=4096)
        self.last_accepted_seq: Optional[int] = None
        self.last_output: Optional[dict] = None
        self.started_ns = time.perf_counter_ns()


class CommsEngine:
    def __init__(self, join_timeout_s: float = 4.0, ipc_timeout_s: float = 2.0):
        self.join_timeout_s, self.ipc_timeout_s = join_timeout_s, ipc_timeout_s
        self._lifecycle = threading.Lock()
        self._requested = CommsConfig()
        self._session: Optional[CommsSession] = None
        self._last: Optional[CommsSession] = None
        self._last_error: Optional[str] = None
        self.epoch_wall = time.time()
        self._pub_lock = threading.Lock()
        self._gen = 0
        self._seq = 0
        self._message: tuple[int, str] = (0, "")
        self._pub_stop = threading.Event()
        self._test_hooks: dict = {}
        self._publisher = threading.Thread(target=self._publish_loop, name="comms-publisher", daemon=True)
        self._publisher.start()

    # ------------------------------------------------------------------ status
    @property
    def config(self) -> CommsConfig:
        return self._requested

    @property
    def session(self) -> Optional[CommsSession]:
        return self._session

    def native_status(self) -> dict:
        exe, why = find_executable()
        return {"available": exe is not None, "reason": why, "label": NATIVE_LABEL}

    def _hook(self, name):
        h = self._test_hooks.get(name)
        if h:
            h()

    # ------------------------------------------------------------------ lifecycle
    def _locked(self):
        if not self._lifecycle.acquire(timeout=10.0):
            raise RuntimeError("comms engine busy")
        return _Release(self._lifecycle)

    def start(self) -> CommsSession:
        with self._locked():
            if self._session is not None:
                if self._session.state == "retiring":
                    raise CommsStopTimeout("previous comms session is still retiring")
                raise RuntimeError("comms session already running")
            cfg = self._requested
            s = CommsSession(cfg)
            try:
                if cfg.profile == "legacy16":
                    exe, why = find_executable()
                    if exe is None:
                        raise CommsUnavailable(why)
                    s.host = NativeFirmwareHost(exe, owner=s.id, timeout_s=self.ipc_timeout_s)
                    s.host.start()
                    s.receiver = NativeLegacyReceiver(s.host)
                else:
                    s.receiver = Experimental24Receiver()
            except Exception as e:
                if s.host is not None:
                    s.host.close()  # partial startup never leaves a child behind
                self._last_error = f"comms start failed: {e}"
                raise
            self._session = s
            self._last_error = None
            self._invalidate()
            return s

    def stop(self) -> None:
        with self._locked():
            s = self._session
            if s is None:
                return
            self._end(s)

    def _end(self, s: CommsSession) -> None:
        with s.lock:
            if s.state not in ("retiring",):
                s.state = "stopping"
        s.stop_evt.set()
        self._invalidate()
        self._hook("comms_before_join")
        w = s.worker
        if w is not None:
            w.join(self.join_timeout_s)
        if s.host is not None:
            s.host.close()  # unblocks a worker stuck in IPC; bounded QUIT -> terminate -> kill
        if w is not None and w.is_alive():
            w.join(self.join_timeout_s)
        if (w is not None and w.is_alive()) or (s.host is not None and s.host.alive):
            with s.lock:
                s.state = "retiring"
                s.error = "comms worker or native host did not stop in time; session retiring"
            self._invalidate()
            raise CommsStopTimeout(s.error)
        if not s.op_lock.acquire(timeout=self.join_timeout_s):  # an in-flight single send must finish first
            with s.lock:
                s.state = "retiring"
                s.error = "a single-send tick did not finish in time; session retiring"
            self._invalidate()
            raise CommsStopTimeout(s.error)
        s.op_lock.release()
        with s.lock:
            s.state = "stopped"
        self._session = None
        self._last = s
        self._invalidate()

    def update_config(self, patch: dict) -> CommsConfig:
        with self._locked():
            base = self._requested.model_dump()
            for k, v in patch.items():
                if isinstance(v, dict) and isinstance(base.get(k), dict):
                    base[k] = {**base[k], **v}
                else:
                    base[k] = v
            base["revision"] = self._requested.revision + 1
            new = CommsConfig.model_validate(base)
            s = self._session
            if s is not None and s.state == "running":
                changed = {k for k in new.model_fields if k != "revision" and getattr(new, k) != getattr(s.cfg, k)}
                if changed & RESTART_FIELDS:
                    raise RuntimeError(f"stop the comms session to change {sorted(changed & RESTART_FIELDS)}")
                with s.op_lock:  # apply between ticks
                    s.cfg = new
                    s.source = StateSource(new.profile, new.pattern, **new.source_params())
                    s.source.next_id = s.packet_seq  # command ids stay unique within the session
            self._requested = new
            return new

    def set_continuous(self, on: bool) -> None:
        with self._locked():
            s = self._require_running()
            if on and not s.continuous:
                s.continuous = True
                s.worker = threading.Thread(target=self._continuous_loop, args=(s,), name=f"comms-tx-{s.id[:8]}", daemon=True)
                s.worker.start()
            elif not on and s.continuous:
                s.continuous = False
        if not on and s.worker is not None:
            s.worker.join(self.join_timeout_s)

    def send_once(self) -> dict:
        s = self._session
        if s is None or s.state != "running":
            raise RuntimeError("no running comms session")
        if s.continuous:
            raise RuntimeError("continuous transmission is active")
        return self._tick(s)

    def shutdown(self) -> None:
        try:
            self.stop()
        except Exception as e:
            log.error("comms shutdown: %s", e)
        self._pub_stop.set()
        self._publisher.join(self.join_timeout_s)

    def _require_running(self) -> CommsSession:
        s = self._session
        if s is None or s.state != "running":
            raise RuntimeError("no running comms session")
        return s

    # ------------------------------------------------------------------ transmission
    def _continuous_loop(self, s: CommsSession) -> None:
        next_t = time.perf_counter()
        while not s.stop_evt.is_set() and s.continuous:
            try:
                self._tick(s)
            except Exception:
                return  # _tick recorded the failure on the session
            next_t += 1.0 / s.cfg.send_hz
            delay = next_t - time.perf_counter()
            if delay < -1.0:
                next_t = time.perf_counter()
            elif delay > 0 and s.stop_evt.wait(delay):
                return

    def _tick(self, s: CommsSession) -> dict:
        with s.op_lock:
            if s.stop_evt.is_set() or s.state != "running":
                raise RuntimeError("comms session is stopping")
            cfg = s.cfg
            period_us = int(round(1e6 / cfg.send_hz))
            cmd = s.source.next()
            seq, wire_id = s.packet_seq, s.wire_id
            s.packet_seq += 1
            s.wire_id = (s.wire_id + 1) & 0xFFFF
            raw = v1.raw_frame(wire_id, list(cmd.states))
            wire = v1.cobs_frame(raw)
            t_enq = s.vt_us
            host_ns = time.perf_counter_ns()
            tx = s.uart.enqueue(seq, wire, t_enq)
            rec = {
                "session_id": s.id, "config_revision": cfg.revision, "command_id": cmd.command_id, "packet_seq": seq,
                "source_type": cmd.source_type, "source_frame": cmd.source_frame, "receiver_profile": cfg.profile,
                "wire_frame_id": wire_id, "patch_count": len(cmd.states), "states": list(cmd.states),
                "raw_hex": raw.hex(), "packed_hex": raw[4:-1].hex(), "crc": raw[-1], "wire_hex": wire.hex(),
                "transmitted_hex": tx.wire.hex() if not tx.dropped else "", "wire_bytes": len(wire),
                "serialization_us": round(v1.serialization_us(len(tx.wire), cfg.uart.baud,
                                                              cfg.uart.bits_per_byte), 3),
                "vt_enqueue_us": t_enq, "vt_tx_start_us": tx.start_us, "vt_rx_complete_us": tx.end_us,
                "host_enqueue_ns": host_ns - s.started_ns, "fault": tx.fault, "fault_detail": tx.fault_detail,
                "result": None, "reason": None, "reason_basis": None, "decoded_frame_id": None, "decoded_states": None,
                "output_vt_us": None, "ipc_ms": None,
            }
            try:
                if tx.dropped:
                    rec["result"] = "overflow" if tx.overflow else "dropped"
                    if s.host is not None:  # firmware time still advances one period
                        s.receiver.run_until(t_enq + period_us)
                elif s.host is not None:
                    self._hook("comms_before_ipc")
                    t0 = time.perf_counter()
                    verdicts = s.receiver.deliver(tx.wire, tx.start_us, s.uart.cfg.byte_us, tx.end_us)
                    out = s.receiver.run_until(max(t_enq + period_us, int(tx.end_us) + 1))
                    rec["ipc_ms"] = round((time.perf_counter() - t0) * 1000, 3)
                    self._classify(rec, verdicts, cmd.states, out)
                    rec["output_vt_us"] = out["now_us"]
                else:
                    verdicts = s.receiver.deliver(tx.wire, tx.end_us)
                    self._classify(rec, verdicts, cmd.states, None)
            except NativeHostError as e:
                rec["result"] = "native_host_failed"
                rec["reason"] = str(e)
                with s.lock:
                    s.state, s.error = "error", f"native firmware host failed: {e}"
                    self._record(s, rec, host_ns)
                raise
            s.vt_us = t_enq + period_us
            with s.lock:
                self._record(s, rec, host_ns)
            return rec

    @staticmethod
    def _classify(rec: dict, verdicts: list, states, native_out: Optional[dict]):
        if not verdicts:
            rec["result"], rec["reason"] = "incomplete", "no frame delimiter received yet"
            rec["reason_basis"] = "host_inferred" if native_out is not None else "receiver"
            return
        v = verdicts[-1]
        rec["reason_basis"] = v.reason_basis
        if v.decoded is not None and v.decoded.frame_id is not None:
            rec["decoded_frame_id"] = v.decoded.frame_id
        if v.accepted:
            rec["decoded_states"] = list(v.decoded.states)
        if native_out is None:
            rec["result"] = "accepted" if v.accepted else "rejected"
            rec["reason"] = v.reason
            return
        # native: compare with what the FIRMWARE actually holds (observable), host diagnosis labelled as inferred
        exp_depth = [{0: 25, 1: 60, 2: 100}[x & 3] for x in states]
        exp_blink = [x >> 2 for x in states]
        holds = native_out["depth"] == exp_depth and native_out["blink"] == exp_blink
        if v.accepted:
            rec["result"] = "accepted" if holds else "accepted_not_observed"
            rec["reason"] = None if holds else "host decoder accepted, firmware state does not match"
            if holds:
                rec["reason_basis"] = "firmware_observed"  # verified against the firmware's own depth/blink arrays
        else:
            rec["result"] = "rejected"
            rec["reason"] = v.reason

    def _record(self, s: CommsSession, rec: dict, host_ns: int):
        c = s.counts
        c["generated"] += 1
        r = rec["result"]
        if r in ("dropped",):
            c["dropped"] += 1
        elif r == "overflow":
            c["overflow"] += 1
        else:
            c["transmitted"] += 1
            c["bytes"] += len(bytes.fromhex(rec["transmitted_hex"])) if rec["transmitted_hex"] else 0
        if r in ("accepted",):
            c["accepted"] += 1
            s.last_accepted_seq = rec["packet_seq"]
        elif r in ("rejected", "accepted_not_observed"):
            c["rejected"] += 1
        elif r == "incomplete":
            c["incomplete"] += 1
        s.tx_host_ns.append(host_ns)
        s.history.append(rec)
        snap = s.receiver.snapshot() if s.receiver is not None else None
        if snap is not None:
            s.last_output = {"packet_seq": rec["packet_seq"], **snap}

    # ------------------------------------------------------------------ snapshot + publication
    def snapshot(self, s: Optional[CommsSession] = None, history: int = 40) -> dict:
        s = s if s is not None else (self._session or self._last)
        nat = self.native_status()
        base = {"requested_config": self._requested.model_dump(), "native": nat, "epoch_wall_time": self.epoch_wall,
                "labels": {"legacy16": NATIVE_LABEL, "experimental24": EXPERIMENTAL_LABEL}}
        if s is None:
            return {**base, "session": None, "state": "error" if self._last_error else "idle", "error": self._last_error}
        with s.lock:
            now = time.perf_counter_ns()
            win = [t for t in s.tx_host_ns if now - t <= RATE_WINDOW_S * 1e9]
            ipc = sorted(s.host.ipc_ms) if s.host is not None else []
            current = s is self._session
            return {
                **base,
                "session": {"id": s.id, "config": s.cfg.model_dump(), "continuous": s.continuous,
                            "vt_us": s.vt_us, "packet_seq_next": s.packet_seq, "wire_id_next": s.wire_id,
                            "rows": PROFILES[s.cfg.profile][0], "cols": PROFILES[s.cfg.profile][1],
                            "label": NATIVE_LABEL if s.cfg.profile == "legacy16" else EXPERIMENTAL_LABEL},
                "state": s.state if current else "idle", "error": s.error,
                "counts": dict(s.counts), "uart_faults": dict(s.uart.counts),
                "fifo_bytes": s.uart.fifo_occupancy(s.vt_us), "fifo_capacity": s.uart.cfg.fifo_bytes,
                "tx_rate_hz_host": round((len(win) - 1) / ((win[-1] - win[0]) / 1e9), 3) if len(win) > 1 and win[-1] > win[0] else None,
                "rate_window_s": RATE_WINDOW_S,
                "native_host": None if s.host is None else {
                    "alive": s.host.alive, "failed": s.host.failed, "requests": s.host.requests, "exit": s.host.exit_info,
                    "ipc_ms_p50": ipc[len(ipc) // 2] if ipc else None, "ipc_ms_p95": ipc[int(len(ipc) * 0.95)] if ipc else None},
                "last_accepted_seq": s.last_accepted_seq,
                "output": s.last_output if current else None,  # never present an old session's output as current
                "packets": [_summary(r) for r in list(s.history)[-history:]][::-1],
            }

    def packet(self, session_id: str, seq: int) -> Optional[dict]:
        for s in (self._session, self._last):
            if s is not None and s.id == session_id:
                with s.lock:
                    for r in s.history:
                        if r["packet_seq"] == seq:
                            return dict(r)
        return None

    def _invalidate(self):
        with self._pub_lock:
            self._gen += 1
            self._commit_locked(self.snapshot(self._session) if self._session else self.snapshot(None))

    def _commit_locked(self, snap: dict):
        self._seq += 1
        snap = {**snap, "type": "comms", "seq": self._seq, "generation": self._gen}
        self._message = (self._seq, json.dumps(snap))

    def publish_once(self) -> bool:
        with self._pub_lock:
            gen, s = self._gen, self._session
        snap = self.snapshot(s) if s is not None else self.snapshot(None)
        with self._pub_lock:
            if gen != self._gen or self._session is not s:
                return False  # obsolete: a lifecycle transition happened meanwhile
            self._commit_locked(snap)
            return True

    def latest_message(self) -> tuple[int, str]:
        with self._pub_lock:
            return self._message

    def _publish_loop(self):
        while not self._pub_stop.wait(0.1):
            try:
                self.publish_once()
            except Exception:
                log.exception("comms publisher failed")


def _summary(r: dict) -> dict:
    return {k: r[k] for k in ("session_id", "packet_seq", "wire_frame_id", "command_id", "vt_enqueue_us", "wire_bytes",
                              "receiver_profile", "result", "fault", "reason", "reason_basis")}


class _Release:
    def __init__(self, lock):
        self.lock = lock

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.lock.release()
