"""Session-owned communications runtime (SIMULATOR-SPECIFIC). Phase 3, remediated in Phase 3.1.

``CommsEngine`` runs one ``CommsSession`` at a time, independent of the vision engine (no camera is needed).
It follows the established contracts (ADR-0011/0013, Phase 2.2/2.3):
  * a lifecycle lock (start / stop / config / continuous / shutdown) that workers never take;
  * every Start creates a fresh session (uuid4) that OWNS its state source, virtual UART, receiver, continuous
    transmission workers and, for the legacy profile, its native firmware subprocess; nothing is inherited;
  * Stop: signal -> bounded join of every worker -> terminate the subprocess (QUIT, terminate, kill) -> bounded
    re-join. If anything is still alive the session stays current in ``retiring`` and Stop raises
    ``CommsStopTimeout``;
  * every packet record, error and published message carries its session id; the broadcast cache is written only
    through a generation + session guarded commit; lifecycle transitions invalidate it before returning.

Time domains (never subtracted from each other):
  vt_us     virtual comms timeline (UART + firmware). Each tick advances it by EXACTLY one send period, so results
            are deterministic for a given config and seed.
  host_ns   host monotonic clock (perf_counter_ns) for pacing, IPC duration and rates.

Delivery event model (Phase 3.1, B-02). A tick covering (vt, vt + period]:
  1. generated   the state source produces a command; the V1 frame is built        (send ticks only)
  2. enqueued    the virtual UART schedules it (or drops it / rejects it on overflow)
  3. the UART is advanced to the tick horizon; ONLY bytes whose exact arrival time <= horizon reach the receiver
     -> a packet is "transmitting" once any byte has arrived and "delivered" when its last byte has arrived
  4. decoded / accepted / rejected
       experimental24: at the exact arrival time of the delimiter byte (Python receiver)
       legacy16:       when the FIRMWARE has consumed the delimiter byte (fed - rx_pending after the run window);
                       the accept/reject reason is host-inferred; the time is the firmware clock at the end of the
                       window ("by"), which may exceed the tick horizon by part of one loop()
  5. applied     experimental24: the receiver's state is updated at decode time
                 legacy16: the firmware's own depth/blink arrays equal the frame's states at the end of the window
                 (``firmware_observed``); an accepted frame overwritten by a later frame in the same window is
                 accepted but not observable.
Packets never reach a receiver because they were generated or enqueued; a delayed packet stays queued until its
bytes arrive. ``advance_once`` runs a tick without generating a packet so single-send users can let time pass.

Continuous workers (Phase 3.1/3.2, B-03): each worker has its own id and cancellation token, checked under the tick
lock before any packet is generated. Lifecycle: STARTING -> RUNNING -> RETIRING -> EXITED, or STARTING ->
START_FAILED. Ownership is authoritative until the THREAD has terminated: the worker body only records that it has
finished (``body_done``); it never removes itself. Only lifecycle operations (On, Off, Stop, send/advance checks)
reap workers, and only after ``Thread.is_alive()`` is False for a thread that was actually started. Startup is
transactional: a ``Thread.start()`` failure leaves no registered worker (START_FAILED is recorded as a diagnostic)
and a never-started thread is never joined.

Stop is staged so no single failure skips later cleanup: (1) mark stopping and cancel every worker; (2) bounded
join of started threads only, each isolated in try/except; (3) reap confirmed-terminated workers, keep live ones;
(4) only if no owned worker is alive AND the tick lock (held by every IPC) is acquired, close the native host, so
it is never closed underneath an active IPC; (5) the final state comes from the resources actually remaining:
anything still alive -> ``retiring`` + ``CommsStopTimeout`` (Stop can be retried), otherwise ``stopped``.

Phase 3.9 (recoverable transport accounting, unique packet outcomes, coherent snapshots):
  * Identities. Transmitted packet: (session id, packet_seq). Delivery event: (session id, UART event seq), one per
    delivered byte, never the 16-bit wire frame id. Receiver (decoder) event: one per delimiter or overflow the
    receiver processes, attributed to the packet that delivered that byte. Packet outcome: ONE terminal summary per
    packet (``result``), distinct from its receiver events.
  * Transport transaction. Under the session lock: the UART advances (every event is retained in the UART's journal
    until acknowledged), ``vt_us`` becomes the horizon, and ``_account_transport`` commits the journal from the
    session's cursor ``accounted`` (next uncommitted event seq), one event at a time (each event's plain assignments,
    then the cursor), and acknowledges the committed prefix. A failure therefore leaves a consistent prefix and the
    rest still owned by the journal; reconciliation resumes from the cursor (no loss, no duplicate).
  * Accounting failure policy: the retained batch is reconciled exactly once immediately; the session then enters
    ``error`` (no further Send/Advance), delivered packets without a receiver outcome become ``receiver_unresolved``
    (the receiver was never given those bytes) and ``CommsAccountingError`` is raised. If reconciliation also fails,
    the events stay outstanding (``transport_events_outstanding``) and Stop retries reconciliation before classifying
    packets; a packet whose delivery is known (accounted, or a journaled last byte) is never ``not_delivered``.
  * Receiver outcomes (both profiles): every decoder verdict is kept in the packet's ``receiver_events`` (bounded);
    the packet-level outcome is planned per packet and committed once: the FIRST outcome is terminal, except that an
    acceptance supersedes an earlier rejection of the same packet (the rejection stays in ``receiver_events`` and
    the rejected counter is corrected, so each packet is in at most one terminal counter). The primary ``reason`` is
    the first rejection's. A transport ``incomplete`` frame is a terminal outcome only if no receiver outcome exists;
    otherwise ``frame_incomplete`` records it.
  * Snapshots: every UART mutation happens under the session lock, so a status snapshot sees whole transactions
    only (no FIFO/accounting state of a half-done step). Returned data are deep copies (packets, output, records).

Phase 3.10 (one transaction model; see docs/native-firmware-host.md section 12 for the full inventory):
  * Startup promotion. The reader's EOF callback records ``host_failure`` whatever the session state. Start promotes
    the provisional session to ``running`` in ONE session-lock section that first re-checks every startup condition
    (no recorded host failure, host not failed, process alive, stdout reader alive). A failure observed before
    that point makes Start roll back (never a running session with a dead host); one after it moves the running
    session to ``error``. The lock is never held across IPC.
  * Delivery accounting. The authoritative transport state is ONE immutable ``TransportLedger`` (event cursor,
    delivered bytes, delivered packets and the per-packet transport facts not yet projected onto packet records).
    A batch is PREPARED purely from the journal (validated, contiguous from the cursor) and COMMITTED by a single
    reference assignment (``s.ledger = new``): an event is therefore either uncommitted or committed exactly once,
    and the cursor can never disagree with the counters. Afterwards (all idempotent): the facts are projected onto
    packet records (stage, ``vt_delivered_us``, ``frame_incomplete``, in-flight release) and the counters are set
    from the ledger; then the committed prefix is acknowledged in the UART journal. Reconciliation re-runs the same
    steps: committed events are skipped by the cursor, projection and acknowledgement are re-applied harmlessly.
  * Retirement. Physical release (workers, process, pipes, readers) is distinct from accounting reconciliation. If
    delivery events (or unprojected facts) remain after the physical release, the session stays CURRENT in
    ``unreconciled``: Start is refused (``CommsAccountingOutstanding``), ``packet()`` keeps working, every Stop
    retries reconciliation (also when nothing physical is left), and the session is retired (``stopped``) only
    when nothing is outstanding. Shutdown reports physical release, outstanding obligations and retirement separately.
  * Enqueue publication. Sequence allocation, the UART enqueue and the packet record / counter commit happen in ONE
    session-lock section; allocation stays local until the commit. A failure before the commit rolls the UART and
    the state source back (no orphaned FIFO bytes, no consumed sequence numbers) and the send fails, session intact.
  * Packet stage. ``stage`` is the furthest point reached and never regresses (queued < transmitting < delivered <
    decoded < applied); the transport dimension is ``vt_delivered_us`` / ``frame_incomplete``, the receiver
    dimension is ``receiver_events`` / ``result``. A transport-incomplete frame becomes a terminal ``incomplete``
    outcome through the SAME outcome planner as decoder verdicts, ordered by delivery event.
  * Mixed-frame provenance. Every decoder event records the transmitted packets whose bytes formed its frame
    (``sources``) and ``mixed``; a packet outcome from a mixed frame carries ``frame_provenance: "mixed"`` and says
    so in its reason: it is not an independent decode of that packet. (Sources come from transport byte provenance;
    legacy16 decoder events stay host-inferred.)
  * Bounded frame provenance (Phase 5B, TD-13). A frame's sources are a ``FrameSources`` summary: the first and
    last ``FRAME_SOURCE_KEEP`` packet sequences, the EXACT number of distinct packets and an explicit truncation
    flag. Under sustained truncation an open frame may span thousands of packets; memory stays bounded, ``mixed``
    is still decided by the exact total, and a truncated list says so (``sources_total``/``sources_truncated``,
    ``frame_sources_total``/``frame_sources_truncated``) instead of silently dropping identities.
"""
from __future__ import annotations

import contextlib
import copy
import json
import logging
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import v1
from .native_host import NativeFirmwareHost, NativeHostError, find_executable
from .receivers import EXPERIMENTAL_LABEL, NATIVE_LABEL, Experimental24Receiver, NativeLegacyReceiver
from .states import PROFILES, StateSource, patch_count, validate_states
from .uart import UartConfig, VirtualUart

log = logging.getLogger(__name__)
HISTORY = 200
MAX_RX_EVENTS = 16  # receiver events kept per packet record (a 19-byte frame yields at most 10 delimiters)
RATE_WINDOW_S = 2.0
INTENSITY = {0: 25, 1: 60, 2: 100}
ENCODE_HISTORY = 4096  # Phase 5A: bounded encode-duration history per comms session
RX_APPLIED_LOG = 4096
FRAME_SOURCE_KEEP = 8  # TD-13: first and last N packet identities retained per frame (exact total always kept)


class FrameSources:
    """Bounded provenance of one receiver frame (TD-13): the packets whose bytes entered it, in delivery order.

    Keeps the first and last ``FRAME_SOURCE_KEEP`` distinct packet sequences and the exact count of distinct
    packets (``total``). ``ids()`` is the retained identities; ``truncated`` says identities in the middle were not
    retained. Packets' bytes arrive contiguously in delivery order, so a packet already in the frame is always the
    most recent one (the duplicate check is exact)."""

    __slots__ = ("head", "tail", "total")

    def __init__(self, head=(), tail=(), total: int = 0):
        self.head = list(head)
        self.tail = deque(tail, maxlen=FRAME_SOURCE_KEEP)
        self.total = total

    def copy(self) -> "FrameSources":
        return FrameSources(self.head, self.tail, self.total)

    def last(self):
        return self.tail[-1] if self.tail else (self.head[-1] if self.head else None)

    def add(self, seq: int) -> None:
        if self.total and self.last() == seq:
            return
        self.total += 1
        if len(self.head) < FRAME_SOURCE_KEEP:
            self.head.append(seq)
        else:
            self.tail.append(seq)

    def ids(self) -> list:
        return self.head + list(self.tail)

    @property
    def truncated(self) -> bool:
        return self.total > len(self.head) + len(self.tail)

    @property
    def omitted(self) -> int:
        return self.total - len(self.head) - len(self.tail)

    def __len__(self) -> int:
        return self.total

    def __iter__(self):
        return iter(self.ids())

    def __eq__(self, other) -> bool:
        if isinstance(other, FrameSources):
            return (self.head, list(self.tail), self.total) == (other.head, list(other.tail), other.total)
        return not self.truncated and self.ids() == list(other)

    def describe(self) -> str:
        if not self.truncated:
            return str(self.ids())
        return (f"[{', '.join(map(str, self.head))}, ... {self.omitted} more ..., "
                f"{', '.join(map(str, self.tail))}] ({self.total} packets)")  # Phase 4B: receiver-applied events retained for the integration coordinator


class CommsStopTimeout(RuntimeError):
    pass


class CommsUnavailable(RuntimeError):
    pass


class CommsBusy(RuntimeError):
    """A previous worker or tick still owns the session's transmission path."""


class CommsWorkerStartFailed(RuntimeError):
    """Thread.start() failed; no worker was registered as running."""


class CommsStartRollbackIncomplete(CommsStopTimeout):
    """Startup failed AND its rollback could not release every acquired resource. The provisional session keeps
    owning them (state ``start_failed``); Stop retries the cleanup and Start is refused until it succeeds."""


class CommsAccountingError(RuntimeError):
    """Phase 3.9: committing genuine UART delivery events to the session's accounting failed (see the docstring)."""


class CommsAccountingOutstanding(RuntimeError):
    """Phase 3.10: the session's physical resources are released but it still owns delivery events that are not yet
    accounted. It stays current (``unreconciled``); Start is refused and Stop retries reconciliation."""


class CommsCancelled(RuntimeError):
    """The worker's token was cancelled before the tick started (no packet generated)."""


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


STARTING, RUNNING, RETIRING, EXITED, START_FAILED = "starting", "running", "retiring", "exited", "start_failed"


@dataclass
class TxWorker:
    """One continuous-transmission worker. Owned by exactly one session; never reused.

    ``state`` is changed only under ``session.lock``. ``started`` is True only after ``Thread.start()`` returned.
    ``body_done`` is set by the worker when its loop has finished; it does NOT release ownership."""
    id: int
    token: threading.Event = field(default_factory=threading.Event)
    thread: Optional[threading.Thread] = None
    state: str = STARTING
    started: bool = False
    body_done: bool = False
    error: Optional[str] = None

    @property
    def alive(self) -> bool:
        """Thread-level truth: a started thread that has not terminated."""
        return self.started and self.thread is not None and self.thread.is_alive()


@dataclass(frozen=True)
class TransportLedger:
    """Phase 3.10: the AUTHORITATIVE transport-accounting state of one session, replaced as a whole (one reference
    assignment is the commit point). ``unprojected``: (packet_seq, vt_delivered_us or None, frame_incomplete) facts
    committed here but not yet projected onto packet records (projection is idempotent)."""
    accounted: int = 0  # next UART delivery-event seq to commit (every earlier event is committed exactly once)
    bytes_delivered: int = 0
    packets_delivered: int = 0
    unprojected: tuple = ()


STAGE_RANK = {"queued": 0, "transmitting": 1, "delivered": 2, "decoded": 3, "applied": 4}  # others are terminal


def _raise_stage(rec: dict, stage: str) -> None:
    """Phase 3.10: the packet stage only moves forward (a later transport fact never erases a receiver stage)."""
    cur = rec.get("stage")
    if cur in STAGE_RANK and STAGE_RANK[stage] > STAGE_RANK[cur]:
        rec["stage"] = stage


def _new_counts() -> dict:
    return {"generated": 0, "enqueued": 0, "dropped": 0, "overflow": 0, "bytes_enqueued": 0,
            "delivered": 0, "bytes_delivered": 0, "accepted": 0, "rejected": 0, "incomplete": 0, "applied": 0,
            "not_observed": 0, "failed": 0, "abandoned": 0, "unresolved": 0, "no_command": 0}


class CommsSession:
    def __init__(self, cfg: CommsConfig):
        self.id = uuid.uuid4().hex
        self.cfg = cfg
        # starting | running | start_failed | stopping | retiring | unreconciled | stopped | error
        self.state = "starting"
        self.host_failure: Optional[str] = None  # Phase 3.10: the reader's EOF report, whatever the state
        self.startup_error: Optional[str] = None
        self.error: Optional[str] = None
        self.lock = threading.Lock()  # session data (records, counters, snapshots)
        self.op_lock = threading.Lock()  # serialises ticks (single sends, advances and the continuous worker)
        self.stop_evt = threading.Event()
        self.workers: list[TxWorker] = []  # authoritative ownership: every worker whose thread is not confirmed dead
        self.worker_seq = 0
        self.worker_log: deque[dict] = deque(maxlen=32)  # reaped / failed workers (diagnostics)
        self.off_seq = 0  # identity of Off operations (each Off reports only on the workers it cancelled)
        self.cleanup_errors: list[str] = []
        self.source = StateSource(cfg.profile, cfg.pattern, **cfg.source_params())
        self.uart = VirtualUart(cfg.uart)
        self.host: Optional[NativeFirmwareHost] = None
        self.receiver: Any = None
        self.vt_us = 0
        self.ticks = 0
        self.packet_seq = 0
        self.wire_id = 0
        self.history: deque[dict] = deque(maxlen=HISTORY)
        self.in_flight: dict[int, dict] = {}  # packet_seq -> record not yet delivered (queued / transmitting)
        # native: (global byte index, Arrival, host verdict or None = transport-incomplete marker, frame sources)
        self.awaiting: list[tuple[int, Any, Any, Any]] = []
        self.rx_frame_sources = FrameSources()  # Phase 3.10 / TD-13: packets whose bytes are in the open frame
        self.records: dict[int, dict] = {}  # packet_seq -> record still referenced by in_flight / awaiting
        self.counts = _new_counts()
        self.ledger = TransportLedger()  # Phase 3.10: authoritative transport accounting (one immutable value)
        self.tx_host_ns: deque[int] = deque(maxlen=4096)
        self.last_accepted_seq: Optional[int] = None
        self.last_applied_seq: Optional[int] = None
        self.last_output: Optional[dict] = None
        self.started_ns = time.perf_counter_ns()
        # Phase 4B (integration; inert for the standalone workspace):
        self.valid_nibbles: tuple = v1.LEGACY_VALID_STATES  # what the encoder accepts (receiver contract)
        self.no_command_reason: Optional[str] = None  # why the last tick produced no packet (source had none)
        # receiver-APPLIED events in commit order: {"index", "packet_seq", "wire_frame_id", "vt_applied_us", "states",
        # "basis", "frame_provenance", "source_frame"}. Bounded; ``rx_applied_total`` numbers them for consumers.
        self.rx_applied: deque[dict] = deque(maxlen=RX_APPLIED_LOG)
        self.rx_applied_total = 0
        # Phase 5A: wall-clock V1 encode durations (raw_frame + COBS), (perf_counter_ns, ms, seq); bounded, observation
        # only. Phase 5A.1: ``encode_count`` numbers every recorded encode (seq = 1, 2, ...), so a consumer can detect
        # entries that left the bounded history before it read them. Both change only under ``lock``.
        self.encode_ms: deque[tuple[int, float, int]] = deque(maxlen=ENCODE_HISTORY)
        self.encode_count = 0
        self.rx_settled_us = 0  # every receiver outcome up to this virtual time is committed (end of a tick)

    def record_encode(self, t_end_ns: int, ms: float) -> None:
        """Record one V1 + COBS encode (caller holds ``lock``)."""
        self.encode_count += 1
        self.encode_ms.append((t_end_ns, ms, self.encode_count))

    @property
    def accounted(self) -> int:
        """Next UART delivery-event seq to commit (from the authoritative ledger)."""
        return self.ledger.accounted

    @property
    def continuous(self) -> bool:
        return any(w.state in (STARTING, RUNNING) and not w.body_done for w in self.workers)


class CommsEngine:
    def __init__(self, join_timeout_s: float = 4.0, ipc_timeout_s: float = 2.0, close_grace_s: float = 1.0):
        self.join_timeout_s, self.ipc_timeout_s, self.close_grace_s = join_timeout_s, ipc_timeout_s, close_grace_s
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
        # Phase 6A transport boundary: an optional non-blocking tap that receives every ENCODED V1 frame after its
        # enqueue commit (the bytes as generated, before virtual-UART fault injection). Used to mirror packets to a
        # physical transport; it never changes this runtime's accounting or virtual receiver.
        self.packet_tap = None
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

    def _hook(self, name, *args):
        h = self._test_hooks.get(name)
        if h:
            h(*args)

    # ------------------------------------------------------------------ lifecycle
    def _locked(self):
        if not self._lifecycle.acquire(timeout=10.0):
            raise CommsBusy("comms engine busy")
        return _Release(self._lifecycle)

    def start(self, source_factory=None, valid_nibbles=None) -> CommsSession:
        """Transactional start (Phase 3.4). The provisional session becomes the engine's current session BEFORE any
        resource is acquired, so every acquired resource always has a reachable owner. On failure the SAME cleanup
        contract as Stop is applied (host.close() + host.released); if anything stays unreleased the session stays
        current in ``start_failed`` (Start refused, Stop retries), otherwise it is cleared and Start is allowed."""
        with self._locked():
            if self._session is not None:
                cur = self._session
                if cur.state == "unreconciled":
                    with cur.lock:
                        n = self._outstanding_events(cur)
                    raise CommsAccountingOutstanding(
                        f"previous comms session {cur.id[:8]} has released its resources but still owns {n} "
                        "unaccounted delivery event(s); Stop to retry its reconciliation before starting a new session")
                if cur.state in ("retiring", "start_failed", "stopping"):
                    raise CommsStopTimeout(f"previous comms session is {cur.state} and still owns unreleased "
                                           "resources; Stop to retry its cleanup")
                raise RuntimeError("comms session already running")
            cfg = self._requested
            if valid_nibbles is not None and cfg.profile != "experimental24":
                raise ValueError("a receiver nibble set can only be pinned for the experimental receiver; the legacy "
                                 "firmware accepts exactly its nine states")
            s = CommsSession(cfg)
            if source_factory is not None:  # Phase 4B: the integration coordinator's classifier-backed source
                s.source = source_factory(s)
            if valid_nibbles is not None:
                s.valid_nibbles = tuple(sorted(set(valid_nibbles)))
            self._session = s  # provisional ownership: reachable by Stop/shutdown from here on
            self._invalidate()
            try:
                if cfg.profile == "legacy16":
                    exe, why = find_executable()
                    if exe is None:
                        raise CommsUnavailable(why)
                    s.host = NativeFirmwareHost(exe, owner=s.id, timeout_s=self.ipc_timeout_s,
                                                close_grace_s=self.close_grace_s)
                    s.host.on_unexpected_eof = lambda why, s=s: self._host_eof(s, why)
                    s.host.launch()
                    self._hook("comms_before_handshake", s)
                    s.host.handshake()
                    s.receiver = NativeLegacyReceiver(s.host)
                else:
                    s.receiver = Experimental24Receiver(s.valid_nibbles)
                self._hook("comms_before_promotion", s)
                # Phase 3.10/3.11: the promotion transaction. session.lock (the EOF callback takes it too) and then
                # the host's health_lock (under which the reader records its failure): the checks and the state
                # change are one decision that a native failure is either fully before or fully after.
                with s.lock, (s.host.health_lock if s.host is not None else contextlib.nullcontext()):
                    why = self._startup_failure(s)
                    if why is None:
                        s.state = "running"
                if why is not None:
                    raise NativeHostError(f"native firmware host failed before the session became operational: {why}")
            except Exception as e:
                self._rollback_start(s, e)
                raise  # unreachable: _rollback_start always raises
            self._hook("comms_after_promotion", s)
            self._last_error = None
            self._invalidate()
            return s

    @staticmethod
    def _host_eof(s: CommsSession, why: str) -> None:
        """Phase 3.9/3.10 (reader thread): the native host's output ended outside cleanup. The failure is RECORDED
        whatever the session state, so a Start that has not promoted the session yet sees it (Phase 3.10); a running
        session moves to ``error`` at once. Completed operations stay committed."""
        with s.lock:
            s.host_failure = s.host_failure or why
            if s.state == "running":
                s.state, s.error = "error", f"native firmware host failed: {why}"

    @staticmethod
    def _startup_failure(s: CommsSession) -> Optional[str]:
        """Phase 3.10/3.11: every condition a session needs to become operational, checked at the promotion boundary
        (under s.lock AND the host's health_lock). None = healthy."""
        h = s.host
        if h is None:
            return None
        if s.host_failure:
            return s.host_failure
        return h.health_failure_locked()

    def _rollback_start(self, s: CommsSession, cause: Exception) -> None:
        """Release a failed startup with the verified Phase 3.3 contract. Always raises."""
        s.startup_error = f"{type(cause).__name__}: {cause}"
        if s.host is not None and not s.host.released:
            n0 = len(s.host.cleanup_errors)
            try:
                s.host.close()  # never raises; retries only what is still owned
            except Exception as e:  # defensive: must not lose ownership
                s.cleanup_errors.append(f"native host close failed: {e}")
            s.cleanup_errors.extend(f"native host: {x}" for x in s.host.cleanup_errors[n0:])
        if s.host is None or s.host.released:
            with s.lock:
                s.state = "stopped"
            self._session = None  # fully released: nothing left to own (the previous _last session is kept)
            self._last_error = f"comms start failed: {cause}"
            self._invalidate()
            raise cause
        outstanding = self._outstanding(s)
        with s.lock:
            s.state = "start_failed"
            s.error = (f"start failed: {cause}; rollback incomplete: {outstanding}; "
                       "the session still owns these resources; Stop retries cleanup")
        self._invalidate()
        raise CommsStartRollbackIncomplete(s.error) from cause

    @staticmethod
    def _outstanding(s: CommsSession) -> str:
        parts = []
        if s.host is not None:
            if not s.host.process_exited:
                parts.append("native process alive")
            open_pipes = [n for n, closed in s.host.pipe_state().items() if not closed]
            if open_pipes:
                parts.append(f"IPC stream(s) {open_pipes} open")
            readers = s.host.alive_readers()
            if readers:
                parts.append(f"native reader thread(s) {readers} alive")
        alive = [w.id for w in s.workers if w.alive]
        if alive:
            parts.append(f"worker(s) {alive} alive")
        n_out, n_proj = CommsEngine._outstanding_events(s), len(s.ledger.unprojected)
        if n_out:
            parts.append(f"{n_out} delivery event(s) not yet accounted")
        if n_proj:
            parts.append(f"{n_proj} committed transport fact(s) not yet projected onto packet records")
        return ", ".join(parts) or "none"

    @staticmethod
    def _outstanding_events(s: CommsSession) -> int:
        """Phase 3.10: genuine delivery events the session still owns but has not committed to its ledger."""
        return sum(1 for a in s.uart.unacknowledged() if a.seq >= s.ledger.accounted)

    @staticmethod
    def _physically_released(s: CommsSession) -> bool:
        return (s.host is None or s.host.released) and not any(w.alive for w in s.workers)

    def stop(self) -> None:
        with self._locked():
            s = self._session
            if s is None:
                return
            self._end(s)

    def _end(self, s: CommsSession) -> None:
        """Staged, failure-isolated Stop (see module docstring). Called under the lifecycle lock; every wait is bounded."""
        errors: list[str] = []
        # 1. stopping: no new ticks (stop_evt) and no new workers (state != running); cancel every owned worker
        with s.lock:
            if s.state not in ("retiring", "start_failed"):
                s.state = "stopping"
            workers = list(s.workers)
            for w in workers:
                if w.state in (STARTING, RUNNING):
                    w.state = RETIRING
                w.token.set()
        s.stop_evt.set()
        self._invalidate()
        self._hook("comms_before_join")
        # 2. bounded joins of STARTED threads only; one failure never prevents the others
        for w in workers:
            if not w.started:
                continue
            try:
                self._hook("comms_worker_join")
                w.thread.join(self.join_timeout_s)
            except Exception as e:
                errors.append(f"worker {w.id} join failed: {e}")
        # 3. confirm termination at thread level; live workers stay owned
        self._reap(s)
        with s.lock:
            alive = [w.id for w in s.workers if w.alive]
        # 4. native host: only when nothing can be inside IPC (no live worker, tick lock held)
        tick_busy = False
        cleaned = False
        if not alive:
            if s.op_lock.acquire(timeout=self.join_timeout_s):
                try:
                    if s.host is not None and not s.host.released:
                        n0 = len(s.host.cleanup_errors)
                        try:
                            s.host.close()  # never raises; retries only what is still owned
                        except Exception as e:  # defensive: an unexpected raise must not lose ownership
                            errors.append(f"native host close failed: {e}")
                        errors.extend(f"native host: {x}" for x in s.host.cleanup_errors[n0:])
                    with s.lock:
                        # Phase 3.9/3.10: retained delivery obligations are committed before classification. This
                        # runs on EVERY Stop, including a retry after the physical resources are already released.
                        if s.uart.unacknowledged() or s.ledger.unprojected:
                            try:
                                self._account_transport(s)
                            except Exception as e:
                                errors.append(f"transport accounting reconciliation failed ({type(e).__name__}: {e}); "
                                              f"{self._outstanding_events(s)} delivery event(s) remain outstanding")
                        self._abandon_pending(s, "session stopped before delivery")
                    cleaned = True
                finally:
                    s.op_lock.release()
            else:
                tick_busy = True
        host_alive = s.host is not None and s.host.alive
        # Phase 3.3: the host is released only when the child exited AND stdin/stdout/stderr are verifiably closed
        host_unreleased = s.host is not None and not s.host.released
        # 5. final state from the resources actually remaining
        retire = bool(alive or tick_busy or host_alive or host_unreleased or not cleaned)
        with s.lock:
            s.cleanup_errors.extend(errors)
            if retire:
                reasons = []
                if alive:
                    reasons.append(f"continuous worker(s) {alive} still alive (native host left open for them)")
                if tick_busy:
                    reasons.append("a transmission tick did not finish in time (native host left open)")
                if host_alive and cleaned:
                    reasons.append("native host did not terminate")
                elif host_unreleased and cleaned:
                    still = [n for n, closed in s.host.pipe_state().items() if not closed]
                    if still:
                        reasons.append(f"native IPC stream(s) {still} still open (owned; retry Stop)")
                    readers = s.host.alive_readers()
                    if readers:
                        reasons.append(f"native reader thread(s) {readers} still alive (owned; retry Stop)")
                s.state = "start_failed" if s.startup_error else "retiring"
                s.error = ("; ".join(reasons + errors) + "; session retiring, retry Stop"
                           + (f" (startup failed: {s.startup_error})" if s.startup_error else ""))
        if retire:  # decided from remaining resources, never from a previous attempt's state
            self._invalidate()
            raise CommsStopTimeout(s.error)
        with s.lock:  # Phase 3.10: physical release alone does not retire a session that owns unaccounted events
            n_out, n_proj = self._outstanding_events(s), len(s.ledger.unprojected)
            if n_out or n_proj:
                s.state = "unreconciled"
                s.error = (f"physical resources released, but transport accounting is incomplete ({n_out} delivery "
                           f"event(s) not yet accounted, {n_proj} fact(s) not yet projected); the session stays "
                           "current and owns them; retry Stop to reconcile (Start is refused until then)"
                           + (f"; last error: {errors[-1]}" if errors else ""))
        if n_out or n_proj:
            self._invalidate()
            raise CommsAccountingOutstanding(s.error)
        with s.lock:
            s.state = "stopped"
            if errors:
                s.error = "stopped with cleanup errors: " + "; ".join(errors)
        self._session = None
        self._last = s
        self._invalidate()

    def _reap(self, s: CommsSession) -> list[int]:
        """Release ownership of workers whose thread is CONFIRMED terminated (or never started). Never blocks."""
        reaped = []
        with s.lock:
            for w in list(s.workers):
                if w.state == START_FAILED or (w.started and not w.thread.is_alive()):
                    if w.state != START_FAILED:
                        w.state = EXITED
                    s.workers.remove(w)
                    s.worker_log.append({"id": w.id, "state": w.state, "error": w.error})
                    reaped.append(w.id)
        return reaped

    def update_config(self, patch: dict) -> CommsConfig:
        with self._locked():
            base = self._requested.model_dump()
            for k, v in patch.items():
                if isinstance(v, dict) and isinstance(base.get(k), dict):
                    base[k] = {**base[k], **v}
                else:
                    base[k] = v
            base["revision"] = self._requested.revision + 1
            # TD-03: a profile change discards a retained manual array of the wrong size unless the patch supplies
            # one or the resulting pattern is manual (then validation reports the mismatch explicitly).
            ms = base.get("manual_states")
            if ("profile" in patch and "manual_states" not in patch and base.get("pattern") != "manual"
                    and ms is not None and len(ms) != patch_count(base["profile"])):
                base["manual_states"] = None
            new = CommsConfig.model_validate(base)
            s = self._session
            if s is not None and s.state == "running":
                changed = {k for k in new.model_fields if k != "revision" and getattr(new, k) != getattr(s.cfg, k)}
                if changed & RESTART_FIELDS:
                    raise RuntimeError(f"stop the comms session to change {sorted(changed & RESTART_FIELDS)}")
                # apply between ticks; never wait unboundedly on a tick that may be blocked in native IPC
                if not s.op_lock.acquire(timeout=self.join_timeout_s):
                    raise CommsBusy("a transmission tick is in progress; try again")
                try:
                    s.cfg = new
                    s.source = StateSource(new.profile, new.pattern, **new.source_params())
                    s.source.next_id = s.packet_seq  # command ids stay unique within the session
                finally:
                    s.op_lock.release()
            self._requested = new
            return new

    def set_continuous(self, on: bool) -> None:
        """Idempotent. On: exactly one worker, started transactionally; refused while any previous worker's thread
        is alive. Off: cancel and wait (bounded); a thread still alive stays owned (RETIRING) and Off reports it."""
        with self._locked():
            s = self._session
            if s is None:
                if on:
                    raise RuntimeError("no running comms session")
                return
            self._reap(s)
            if on:
                if s.state != "running":
                    raise RuntimeError("no running comms session")
                with s.lock:
                    owned = list(s.workers)
                if any(w.state in (STARTING, RUNNING) and w.alive and not w.body_done for w in owned):
                    return  # already transmitting
                if owned:
                    w0 = owned[0]
                    raise CommsBusy(f"continuous worker {w0.id} is still {w0.state} (thread alive); try again when it has exited")
                self._start_worker(s)
                self._invalidate()
                return
            # Phase 3.3: this Off operation's targets are fixed HERE (identity + references). Its outcome depends only
            # on these workers; a replacement started by a later On is never cancelled, joined or reported by it.
            with s.lock:
                s.off_seq += 1
                op = s.off_seq
                targets = list(s.workers)
                for w in targets:
                    if w.state in (STARTING, RUNNING):
                        w.state = RETIRING
                    w.token.set()
            self._invalidate()
        # bounded waits outside the lifecycle lock (a worker may be inside native IPC, which has its own timeout)
        for w in targets:
            if w.started:
                w.thread.join(self.join_timeout_s)
        self._reap(s)
        stuck = [w.id for w in targets if w.alive]  # thread-level truth for THIS operation's targets only
        self._invalidate()
        if stuck:
            raise CommsStopTimeout(f"Off #{op}: continuous worker(s) {stuck} did not retire within "
                                   f"{self.join_timeout_s} s; still owned by the session (retiring)")

    def _start_worker(self, s: CommsSession) -> TxWorker:
        """Transactional start: register STARTING, start the thread, then RUNNING; on failure START_FAILED and the
        worker is not left registered (nothing to own: the thread never ran)."""
        with s.lock:
            s.worker_seq += 1
            w = TxWorker(s.worker_seq)
            w.thread = threading.Thread(target=self._continuous_loop, args=(s, w),
                                        name=f"comms-tx-{s.id[:8]}-{w.id}", daemon=True)
            s.workers.append(w)
        try:
            w.thread.start()
        except Exception as e:
            with s.lock:
                w.state, w.error = START_FAILED, f"thread start failed: {e}"
                w.token.set()
                if w in s.workers:
                    s.workers.remove(w)
                s.worker_log.append({"id": w.id, "state": w.state, "error": w.error})
            self._invalidate()
            raise CommsWorkerStartFailed(f"continuous worker {w.id} could not start: {e}") from e
        with s.lock:
            w.started = True
            if w.state == STARTING:  # a concurrent cancellation may already have moved it to RETIRING
                w.state = RUNNING
        return w

    def send_once(self) -> dict:
        s = self._require_idle_transmission()
        return self._tick(s, generate=True)

    def advance_once(self) -> dict:
        """Let one send period of virtual time pass without generating a packet (delivers what arrives)."""
        s = self._require_idle_transmission()
        self._tick(s, generate=False)
        return {"session_id": s.id, "vt_us": s.vt_us}

    def shutdown(self) -> dict:
        """Application shutdown: the same ownership-aware Stop. Returns whether everything was released; never
        claims success while the session still owns a resource (it stays reachable for a later retry)."""
        error = None
        try:
            self.stop()
        except Exception as e:
            error = str(e)
            log.error("comms shutdown: cleanup incomplete: %s", e)
        self._pub_stop.set()
        self._publisher.join(self.join_timeout_s)
        s = self._session
        retired = s is None
        if retired:
            return {"released": True, "retired": True, "accounting_outstanding": 0, "error": error,
                    "outstanding": None}
        with s.lock:  # Phase 3.10: physical release, accounting obligations and retirement are reported separately
            n_out = self._outstanding_events(s)
        return {"released": self._physically_released(s), "retired": False, "accounting_outstanding": n_out,
                "error": error, "outstanding": self._outstanding(s)}

    def _require_running(self) -> CommsSession:
        s = self._session
        if s is None or s.state != "running":
            raise RuntimeError("no running comms session")
        return s

    def _require_idle_transmission(self) -> CommsSession:
        s = self._require_running()
        self._reap(s)
        with s.lock:
            if s.workers:
                raise CommsBusy("continuous transmission is active or still retiring")
        return s

    # ------------------------------------------------------------------ transmission
    def _continuous_loop(self, s: CommsSession, w: TxWorker) -> None:
        next_t = time.perf_counter()
        try:
            while not w.token.is_set():
                try:
                    self._tick(s, token=w.token)
                except CommsCancelled:
                    break
                except Exception as e:  # _tick recorded the failure on the session
                    w.error = str(e)
                    break
                next_t += 1.0 / s.cfg.send_hz
                delay = next_t - time.perf_counter()
                if delay < -1.0:
                    next_t = time.perf_counter()
                elif delay > 0 and w.token.wait(delay):
                    break
        finally:
            # Record completion only. Ownership is released by _reap once the THREAD is confirmed terminated.
            with s.lock:
                w.body_done = True
                if w.state in (STARTING, RUNNING):
                    w.state = RETIRING
            self._hook("comms_worker_exit")

    def _tick(self, s: CommsSession, token: Optional[threading.Event] = None, generate: bool = True) -> Optional[dict]:
        with s.op_lock:
            if token is not None and token.is_set():
                raise CommsCancelled("worker cancelled")
            if s.stop_evt.is_set() or s.state != "running":
                raise RuntimeError("comms session is stopping")
            cfg = s.cfg
            period_us = int(round(1e6 / cfg.send_hz))
            t0 = s.vt_us
            horizon = t0 + period_us
            host_ns = time.perf_counter_ns()
            rec = self._generate(s, cfg, t0, host_ns) if generate else None
            # Phase 3.9: the transport transaction (UART advance + vt_us + exactly-once accounting), or an explicit
            # CommsAccountingError with the session in error and the delivery events still owned.
            arrivals = self._advance_transport(s, horizon)
            self._hook("comms_after_transport")
            try:
                sources, open_after = self._frame_sources(s, arrivals)  # pure: transport byte provenance
                if s.host is not None:
                    self._hook("comms_before_ipc")
                    base = s.receiver.fed
                    ipc0 = time.perf_counter()
                    verdicts = s.receiver.feed(arrivals, cfg.uart.baud)
                    out = s.receiver.run_until(horizon)
                    ipc_ms = round((time.perf_counter() - ipc0) * 1000, 3)
                    with s.lock:
                        new = [(idx, a, v, sources.get(a.seq)) for idx, a, v in verdicts]
                        new += [(base + i, a, None, None) for i, a in enumerate(arrivals) if a.last and a.value != 0]
                        s.awaiting = sorted(s.awaiting + new, key=lambda x: x[0])  # delivery order
                        s.rx_frame_sources = open_after
                        self._resolve_native(s, out, horizon)
                        if rec is not None:
                            rec["ipc_ms"] = ipc_ms
                else:
                    verdicts = s.receiver.feed(arrivals, cfg.uart.baud)
                    with s.lock:
                        s.rx_frame_sources = open_after
                        self._resolve_experimental_batch(s, verdicts, arrivals, sources)
            except Exception as e:
                # Phase 3.7: nothing from the failed operation has been committed (validation precedes commit).
                # Genuine virtual-transport events are kept; every unresolved receiver outcome becomes an explicit
                # failure (never a firmware acceptance, rejection or application). Any non-protocol exception here
                # fails the host closed too, so the request/reply channel can never be reused.
                if not isinstance(e, NativeHostError):
                    if s.host is not None and not s.host.failed:
                        s.host.failed = f"receiver processing failure: {type(e).__name__}: {e}"
                    e = NativeHostError(f"receiver processing failure: {type(e).__name__}: {e}")
                with s.lock:  # transport was committed once above; it is never replayed here
                    s.counts["failed"] += 1
                    s.state, s.error = "error", f"native firmware host failed: {e}"
                    outcome = "native_host_failed" if s.host is not None else "receiver_failed"
                    for r in list(s.records.values()):
                        if r["result"] is None and r["frame_incomplete"]:  # a transport fact: needs no receiver
                            self._set_incomplete(s, r)
                        elif r["result"] is None:
                            r["result"], r["reason"], r["applied"] = outcome, str(e), None
                            r["receiver_time_basis"] = None  # stage keeps the genuine transport stage reached
                    s.in_flight.clear()
                    s.awaiting.clear()
                    s.records.clear()
                raise e
            with s.lock:
                for seq, r in list(s.records.items()):  # release finished records (verdicts attached first)
                    if r["result"] is not None:
                        self._maybe_release(s, r)
                self._update_in_flight(s, horizon)
                s.ticks += 1
                s.rx_settled_us = horizon  # Phase 4B: every receiver outcome up to here is committed
                snap = s.receiver.snapshot() if s.receiver is not None else None
                if snap is not None:  # an owned copy: never aliases receiver or IPC reply objects
                    s.last_output = copy.deepcopy({"vt_us": horizon, "last_applied_seq": s.last_applied_seq, **snap})
                return copy.deepcopy(rec) if rec is not None else None

    def _advance_transport(self, s: CommsSession, horizon: int) -> list:
        """Phase 3.9 transport transaction, entirely under the session lock (snapshots never see half of it)."""
        with s.lock:
            arrivals = s.uart.advance(horizon)  # every event stays in the UART journal until acknowledged
            s.vt_us = horizon  # virtual transport time has genuinely advanced, whatever happens next
            try:
                self._account_transport(s)
                return arrivals
            except Exception as e:
                first = e
            try:  # reconcile the retained batch exactly once (committed events are skipped by the cursor)
                self._account_transport(s)
                reconcile = "the retained delivery events were reconciled exactly once"
            except Exception as e2:
                reconcile = (f"reconciliation failed ({type(e2).__name__}: {e2}); {self._outstanding_events(s)} "
                             "delivery event(s) remain outstanding and owned (Stop retries)")
            s.counts["failed"] += 1
            why = f"transport accounting failed ({type(first).__name__}: {first})"
            confirmed = self._ledger_deliveries(s)  # Phase 3.11: committed deliveries whose projection is pending
            for q, r in s.records.items():
                if r["result"] is None and (r["vt_delivered_us"] is not None or q in confirmed):
                    if r["frame_incomplete"] or confirmed.get(q):  # delivered, never given to a receiver
                        self._set_incomplete(s, r)
                        continue
                    r["result"], r["applied"] = "receiver_unresolved", None
                    r["reason"] = f"{why}; the receiver was not given these bytes"
                    s.counts["unresolved"] += 1
            s.state, s.error = "error", f"{why}; {reconcile}; session halted"
            err = s.error
        raise CommsAccountingError(err) from first

    def _account_transport(self, s: CommsSession) -> int:
        """Phase 3.10 delivery-accounting transaction (under s.lock). Idempotent, so reconciliation is the same call:
        (1) prepare + commit every journaled event not yet committed (one ledger assignment), (2) project the ledger
        onto packet records and counters, (3) acknowledge the committed prefix in the UART journal."""
        self._hook("acct_before_prepare")
        pending = [a for a in s.uart.unacknowledged() if a.seq >= s.ledger.accounted]
        if pending:
            self._on_arrivals(s, pending)
        self._hook("acct_after_commit")
        self._project_transport(s)
        self._hook("acct_before_ack")
        s.uart.acknowledge(s.ledger.accounted)  # only events the ledger has committed
        self._hook("acct_after_ack")
        return len(pending)

    def _on_arrivals(self, s: CommsSession, arrivals: list) -> None:
        """Commit delivery events: prepare the new ledger (pure; any failure leaves nothing committed), then ONE
        reference assignment commits the cursor, the counters and the packet facts together."""
        todo = [a for a in arrivals if a.seq >= s.ledger.accounted]  # already-committed events are skipped
        new = self._prepare_transport(s, todo)
        self._hook("acct_before_commit")
        s.ledger = new  # THE COMMIT POINT

    def _prepare_transport(self, s: CommsSession, todo: list) -> TransportLedger:
        """Pure: validate the events (contiguous from the cursor) and build the next ledger. Mutates nothing."""
        cur = s.ledger
        facts: dict[int, list] = {}  # packet_seq -> [vt_delivered_us or None, frame_incomplete]
        for k, a in enumerate(todo):
            if a.seq != cur.accounted + k:
                raise ValueError(f"delivery event {a.seq} out of order (expected {cur.accounted + k})")
            self._hook("acct_prepare_event", a)
            f = facts.setdefault(a.packet_seq, [None, False])
            if a.last:
                f[0], f[1] = a.at_us, a.value != 0  # a frame that ends without its delimiter (truncated / corrupted)
        return TransportLedger(accounted=cur.accounted + len(todo), bytes_delivered=cur.bytes_delivered + len(todo),
                               packets_delivered=cur.packets_delivered + sum(1 for a in todo if a.last),
                               unprojected=cur.unprojected + tuple((q, f[0], f[1]) for q, f in facts.items()))

    def _project_transport(self, s: CommsSession) -> None:
        """Idempotent projection of committed transport facts onto packet records and counters (under s.lock).
        Re-running it (after a failure anywhere) sets the same values again; nothing is counted here."""
        led = s.ledger
        for seq, at_us, incomplete in led.unprojected:
            self._hook("acct_project", seq)
            rec = self._record(s, seq)
            if rec is None:  # evicted from the bounded history: the ledger still counts it
                continue
            _raise_stage(rec, "transmitting")
            if at_us is not None:
                rec["vt_delivered_us"] = at_us
                _raise_stage(rec, "delivered")
                if incomplete:
                    rec["frame_incomplete"] = True
                s.in_flight.pop(seq, None)
        s.counts["bytes_delivered"], s.counts["delivered"] = led.bytes_delivered, led.packets_delivered
        if led.unprojected and s.ledger is led:
            s.ledger = replace(led, unprojected=())

    @staticmethod
    def _record(s: CommsSession, seq: int) -> Optional[dict]:
        rec = s.records.get(seq)
        if rec is None:
            rec = next((r for r in reversed(s.history) if r["packet_seq"] == seq), None)
        return rec

    @staticmethod
    def _set_incomplete(s: CommsSession, r: dict) -> None:
        r["result"], r["reason"] = "incomplete", "frame ended without a 0x00 delimiter; its bytes merge into the next frame"
        r["reason_basis"] = "host_inferred" if s.host is not None else "receiver"
        s.counts["incomplete"] += 1

    def _generate(self, s: CommsSession, cfg: CommsConfig, t_enq: int, host_ns: int) -> dict:
        """Phase 3.10 enqueue transaction. Sequence allocation, UART enqueue and record / counter commit happen in
        ONE session-lock section (a snapshot sees all of it or none of it). Allocation stays local until the commit;
        a failure before the commit rolls the UART and the state source back and the send fails, session intact."""
        source_cp = copy.deepcopy(s.source)
        try:
            cmd = s.source.next()
            if cmd is None:  # Phase 4B: the source has no new command (e.g. no new actionable classification)
                with s.lock:
                    s.counts["no_command"] += 1
                    s.no_command_reason = getattr(s.source, "last_reason", None)
                return None
            with s.lock:
                self._hook("enq_before_alloc")
                seq, wire_id = s.packet_seq, s.wire_id  # allocated; published only at the commit below
                self._hook("enq_after_alloc")
                t_enc = time.perf_counter_ns()
                raw = v1.raw_frame(wire_id, list(cmd.states), valid=s.valid_nibbles)
                wire = v1.cobs_frame(raw)
                t_enc_end = time.perf_counter_ns()
                s.record_encode(t_enc_end, (t_enc_end - t_enc) / 1e6)
                uart_cp = s.uart.checkpoint()
                try:
                    self._hook("enq_before_uart")
                    tx = s.uart.enqueue(seq, wire, t_enq)
                    self._hook("enq_after_uart")
                    rec = {
                        "session_id": s.id, "config_revision": cfg.revision, "command_id": cmd.command_id,
                        "packet_seq": seq, "source_type": cmd.source_type, "source_frame": cmd.source_frame,
                        "receiver_profile": cfg.profile, "wire_frame_id": wire_id, "patch_count": len(cmd.states),
                        "states": list(cmd.states), "raw_hex": raw.hex(), "packed_hex": raw[4:-1].hex(),
                        "crc": raw[-1], "wire_hex": wire.hex(),
                        "transmitted_hex": tx.wire.hex() if not tx.dropped else "", "wire_bytes": len(wire),
                        "serialization_us": round(v1.serialization_us(len(tx.wire), cfg.uart.baud,
                                                                      cfg.uart.bits_per_byte), 3),
                        "delivery_delay_us": cfg.uart.delivery_delay_us,
                        "vt_enqueue_us": t_enq, "vt_tx_start_us": tx.start_us, "vt_rx_complete_us": tx.end_us,
                        "vt_delivered_us": None, "vt_receiver_us": None, "receiver_time_basis": None,
                        "vt_applied_us": None, "host_enqueue_ns": host_ns - s.started_ns, "fault": tx.fault,
                        "fault_detail": tx.fault_detail, "stage": "queued", "result": None, "reason": None,
                        "reason_basis": None, "applied": None, "decoded_frame_id": None, "decoded_states": None,
                        "ipc_ms": None, "receiver_events": [], "receiver_events_dropped": 0, "frame_incomplete": False,
                        "frame_provenance": None, "frame_sources": None,
                    }
                    deltas = {"generated": 1}
                    if tx.dropped:
                        rec["stage"] = rec["result"] = "overflow" if tx.overflow else "dropped"
                        deltas["overflow" if tx.overflow else "dropped"] = 1
                    else:
                        deltas["enqueued"], deltas["bytes_enqueued"] = 1, len(tx.wire)
                    self._hook("enq_prepare_counts", deltas)
                    self._hook("enq_before_commit")
                except BaseException:
                    s.uart.rollback(uart_cp)  # no orphaned FIFO bytes, fault RNG and wire schedule restored
                    raise
                # ---- commit: the publication boundary (plain assignments under the same lock)
                s.packet_seq, s.wire_id = seq + 1, (wire_id + 1) & 0xFFFF
                for k, n in deltas.items():
                    s.counts[k] += n
                if not tx.dropped:
                    s.in_flight[seq] = rec
                    s.records[seq] = rec
                s.tx_host_ns.append(host_ns)
                s.history.append(rec)
            tap = self.packet_tap
            if tap is not None:
                try:
                    tap(wire, rec)
                except Exception:  # a transport problem never fails the virtual send (it is recorded there)
                    log.exception("packet tap failed")
            return rec
        except BaseException:
            s.source = source_cp  # the command was never sent: the source state is restored too
            raise

    # --------------------------------------------------------------- event resolution (called under s.lock)
    def _maybe_release(self, s: CommsSession, rec: dict) -> None:
        seq = rec["packet_seq"]
        if seq in s.in_flight or any(x[1].packet_seq == seq for x in s.awaiting):
            return
        s.records.pop(seq, None)

    @staticmethod
    def _frame_sources(s: CommsSession, arrivals: list) -> tuple[dict, "FrameSources"]:
        """Phase 3.10 (pure): transport byte provenance of every receiver frame. Both receivers end a frame exactly
        at a 0x00 byte (StreamDeframer), so the packets whose bytes entered the open frame since the previous 0x00
        are known per delimiter. Returns ({delimiter event seq: FrameSources}, still-open FrameSources). TD-13: each
        summary is bounded (FrameSources) whatever the number of packets in the frame."""
        open_ = s.rx_frame_sources.copy()
        out = {}
        for a in arrivals:
            open_.add(a.packet_seq)
            if a.value == 0:
                out[a.seq] = open_
                open_ = FrameSources()
        return out, open_

    @staticmethod
    def _rx_event(a, v, at_us, sources=None) -> dict:
        """One receiver (decoder) event: the verdict for one delimiter / overflow byte, attributed to its packet, with
        the packets whose bytes formed the frame (Phase 3.10)."""
        return {"delivery_event": a.seq, "byte_index": a.index, "accepted": v.accepted, "reason": v.reason,
                "basis": v.reason_basis, "at_us": at_us,
                "decoded_frame_id": v.decoded.frame_id if v.decoded is not None else None,
                "sources": list(sources) if sources else None, "mixed": bool(sources and len(sources) > 1),
                **({"sources_total": len(sources), "sources_truncated": True}
                   if isinstance(sources, FrameSources) and sources.truncated else {})}

    @staticmethod
    def _provenance(upd: dict, sources) -> None:
        """Phase 3.10: a verdict over a frame that mixed several packets' bytes is not an independent decode of the
        terminating packet; the packet outcome says so (the decoder evidence itself is kept unchanged)."""
        if not sources:
            return
        upd["frame_sources"] = list(sources)
        upd["frame_provenance"] = "mixed" if len(sources) > 1 else "single"
        if isinstance(sources, FrameSources) and sources.truncated:  # TD-13: bounded, and says so
            upd["frame_sources_total"] = len(sources)
            upd["frame_sources_truncated"] = True
        if len(sources) > 1:
            desc = sources.describe() if isinstance(sources, FrameSources) else str(list(sources))
            note = (f"mixed frame: bytes of packets {desc}; not an independent decode of this packet")
            upd["reason"] = f"{upd['reason']} [{note}]" if upd.get("reason") else note

    def _incomplete_proposal(self, s: CommsSession, rec: dict):
        upd = {"result": "incomplete", "reason": "frame ended without a 0x00 delimiter; its bytes merge into the next frame",
               "reason_basis": "host_inferred" if s.host is not None else "receiver"}
        return (rec, upd, "incomplete", {"incomplete": 1}, False, False, None)

    def _plan_outcomes(self, s: CommsSession, proposals: list):
        """Phase 3.9: merge per-verdict proposals into ONE packet-level outcome per packet (see the module docstring).
        proposals: [(rec, upd, kind, counts, accepted_seq, applied_seq, event)] in delivery order. No mutation."""
        self._hook("rx_plan", proposals)
        shadow: dict[int, Optional[str]] = {}
        commits, deltas = [], {}
        last_acc, last_app = s.last_accepted_seq, s.last_applied_seq
        for rec, upd, kind, counts, acc, app, event in proposals:
            seq = rec["packet_seq"]
            cur = shadow.get(seq, rec["result"])
            take = cur is None or (cur == "rejected" and kind == "accepted")
            if take:
                if cur == "rejected":  # an acceptance supersedes this packet's earlier rejection: one terminal count
                    deltas["rejected"] = deltas.get("rejected", 0) - 1
                for k, n in counts.items():
                    deltas[k] = deltas.get(k, 0) + n
                shadow[seq] = upd["result"]
                last_acc = seq if acc else last_acc
                last_app = seq if app else last_app
            commits.append((rec, upd if take else None, event))
        return commits, deltas, last_acc, last_app

    def _commit_outcomes(self, s: CommsSession, commits, deltas, last_acc, last_app) -> None:
        for rec, upd, event in commits:  # plain assignments only
            if upd is not None:
                upd = dict(upd)
                stage = upd.pop("stage", None)
                rec.update(upd)
                if stage is not None:
                    _raise_stage(rec, stage)  # never regresses (Phase 3.10)
            if upd is not None and upd.get("applied") is True and rec.get("decoded_states") is not None:
                # Phase 4B: a receiver-applied command, in commit (= receiver application) order
                s.rx_applied.append({"index": s.rx_applied_total, "packet_seq": rec["packet_seq"],
                                     "wire_frame_id": rec["wire_frame_id"], "vt_applied_us": rec["vt_applied_us"],
                                     "vt_enqueue_us": rec["vt_enqueue_us"], "vt_delivered_us": rec["vt_delivered_us"],
                                     "states": list(rec["decoded_states"]), "basis": rec.get("reason_basis"),
                                     "frame_provenance": rec.get("frame_provenance"),
                                     "source_frame": copy.deepcopy(rec.get("source_frame"))})
                s.rx_applied_total += 1
            if event is None:  # a transport-incomplete marker carries no decoder event
                continue
            if len(rec["receiver_events"]) < MAX_RX_EVENTS:
                rec["receiver_events"].append(event)
            else:
                rec["receiver_events_dropped"] += 1
        for k, n in deltas.items():
            s.counts[k] += n
        s.last_accepted_seq, s.last_applied_seq = last_acc, last_app

    def _resolve_experimental_batch(self, s: CommsSession, verdicts, arrivals=(), sources=None) -> None:
        """Plan every experimental-receiver outcome first (one per packet), then commit them together. Decoder
        verdicts and transport-incomplete markers are planned in delivery-event order (Phase 3.10)."""
        sources = sources or {}
        items = [(a.seq, 0, a, v) for a, v in verdicts]
        items += [(a.seq, 1, a, None) for a in arrivals if a.last and a.value != 0]
        items.sort(key=lambda x: (x[0], x[1]))
        self._hook("rx_before_plan")
        proposals = []
        for _, _, a, v in items:
            rec = s.records.get(a.packet_seq)
            if rec is None:
                continue
            if v is None:
                proposals.append(self._incomplete_proposal(s, rec))
                continue
            srcs = sources.get(a.seq)
            upd = {"reason_basis": v.reason_basis, "vt_receiver_us": v.complete_at_us,
                   "receiver_time_basis": "exact_delimiter_arrival"}
            if v.decoded is not None and v.decoded.frame_id is not None:
                upd["decoded_frame_id"] = v.decoded.frame_id
            if v.accepted:
                upd.update(decoded_states=list(v.decoded.states), result="accepted", reason=None, stage="applied",
                           applied=True, vt_applied_us=v.complete_at_us)
                self._provenance(upd, srcs)
                proposals.append((rec, upd, "accepted", {"accepted": 1, "applied": 1}, True, True,
                                  self._rx_event(a, v, v.complete_at_us, srcs)))
            else:
                upd.update(result="rejected", reason=v.reason, stage="decoded", applied=False)
                self._provenance(upd, srcs)
                proposals.append((rec, upd, "rejected", {"rejected": 1}, False, False,
                                  self._rx_event(a, v, v.complete_at_us, srcs)))
        commits, deltas, last_acc, last_app = self._plan_outcomes(s, proposals)
        self._commit_outcomes(s, commits, deltas, last_acc, last_app)
        for rec, _, _ in commits:
            self._maybe_release(s, rec)

    def _resolve_native(self, s: CommsSession, out: dict, horizon: int) -> None:
        # The firmware's clock ends the window at out["now_us"] >= horizon (RUN finishes the loop() in progress).
        # Consumption and application are only known to have happened BY that firmware time. ``out`` has passed
        # the host's structural and semantic validation. Every outcome is PLANNED first (one per packet, Phase 3.9)
        # and committed afterwards. Verdicts are host-inferred; only "applied" is a firmware observation.
        fw_now = out["now_us"]
        consumed = s.receiver.consumed
        ready = [x for x in s.awaiting if x[0] < consumed]
        self._hook("rx_before_plan")
        last_acc = max((i for i, x in enumerate(ready) if x[2] is not None and x[2].accepted), default=None)
        proposals = []
        for i, (_, a, v, srcs) in enumerate(ready):
            rec = s.records.get(a.packet_seq)
            if rec is None:
                continue
            if v is None:  # transport-incomplete marker, resolved in delivery order once the firmware consumed it
                proposals.append(self._incomplete_proposal(s, rec))
                continue
            upd = {"vt_receiver_us": fw_now, "receiver_time_basis": "firmware_consumed_by_window_end",
                   "reason_basis": v.reason_basis}
            if v.decoded is not None and v.decoded.frame_id is not None:
                upd["decoded_frame_id"] = v.decoded.frame_id
            event = self._rx_event(a, v, fw_now, srcs)
            if not v.accepted:
                upd.update(result="rejected", reason=v.reason, stage="decoded", applied=False)
                self._provenance(upd, srcs)
                proposals.append((rec, upd, "rejected", {"rejected": 1}, False, False, event))
                continue
            upd["decoded_states"] = list(v.decoded.states)
            if i == last_acc:
                states = v.decoded.states
                holds = (out["depth"] == [INTENSITY[x & 3] for x in states] and out["blink"] == [x >> 2 for x in states])
                if holds:
                    upd.update(result="accepted", reason=None, stage="applied", applied=True,
                               reason_basis="firmware_observed", vt_applied_us=fw_now)
                    proposals.append((rec, upd, "accepted", {"accepted": 1, "applied": 1}, True, True, event))
                else:
                    upd.update(result="accepted_not_observed", stage="decoded", applied=False,
                               reason="host decoder accepted, firmware state does not match")
                    proposals.append((rec, upd, "accepted", {"accepted": 1, "not_observed": 1}, True, False, event))
            else:
                upd.update(result="accepted", stage="decoded", applied=None,
                           reason="overwritten by a later accepted frame in the same firmware window (not observable)")
                proposals.append((rec, upd, "accepted", {"accepted": 1, "not_observed": 1}, True, False, event))
            self._provenance(proposals[-1][1], srcs)
        commits, deltas, last_accepted, last_applied = self._plan_outcomes(s, proposals)
        # ---- commit (plain assignments only)
        s.awaiting = [x for x in s.awaiting if x[0] >= consumed]
        self._commit_outcomes(s, commits, deltas, last_accepted, last_applied)
        for rec, _, _ in commits:
            self._maybe_release(s, rec)

    def _update_in_flight(self, s: CommsSession, horizon: int) -> None:
        for r in s.uart.pending():
            rec = s.in_flight.get(r.packet_seq)
            if rec is not None and rec["stage"] == "queued" and r.delivered > 0:
                rec["stage"] = "transmitting"

    @staticmethod
    def _ledger_deliveries(s: CommsSession) -> dict:
        """Phase 3.11: packet_seq -> frame_incomplete for every delivery the AUTHORITATIVE ledger has committed but not
        yet projected onto its packet record. These are genuine deliveries even while the record does not show them."""
        return {q: inc for q, at, inc in s.ledger.unprojected if at is not None}

    def _abandon_pending(self, s: CommsSession, why: str) -> None:
        """Classify packets left without an outcome at Stop. A packet whose delivery is KNOWN is never called
        not_delivered: projected onto its record, committed in the ledger but not yet projected (Phase 3.11: the
        ledger takes precedence over an incomplete projection), or its last byte is an outstanding journaled event
        (Phase 3.9). A packet whose frame is known to be transport-incomplete gets that outcome (it needs no
        receiver); every other delivered packet is receiver_unresolved (no receiver evidence is fabricated). Records
        stay reachable through the history, so a later reconciliation projects the timestamps and stages onto them."""
        journaled_last = {a.packet_seq for a in s.uart.unacknowledged() if a.last and a.seq >= s.ledger.accounted}
        confirmed = self._ledger_deliveries(s)
        for seq, rec in list(s.records.items()):
            if rec["result"] is not None:
                continue
            if rec["frame_incomplete"] or confirmed.get(seq):
                self._set_incomplete(s, rec)
            elif rec["vt_delivered_us"] is not None or seq in confirmed or seq in journaled_last:
                rec["result"], rec["applied"] = "receiver_unresolved", None
                rec["reason"] = "delivered; the session ended before a receiver outcome was established"
                s.counts["unresolved"] += 1
            else:
                rec["result"], rec["stage"], rec["reason"] = "not_delivered", "abandoned", why
                s.counts["abandoned"] += 1
        s.in_flight.clear()
        s.awaiting.clear()
        s.records.clear()

    # ------------------------------------------------------------------ snapshot + publication
    def snapshot(self, s: Optional[CommsSession] = None, history: int = 40) -> dict:
        s = s if s is not None else (self._session or self._last)
        nat = self.native_status()
        base = {"requested_config": self._requested.model_dump(), "native": nat, "epoch_wall_time": self.epoch_wall,
                "labels": {"legacy16": NATIVE_LABEL, "experimental24": EXPERIMENTAL_LABEL}}
        if s is None:
            return {**base, "session": None, "state": "error" if self._last_error else "idle", "error": self._last_error,
                    "start_permitted": True}
        with s.lock:
            now = time.perf_counter_ns()
            win = [t for t in s.tx_host_ns if now - t <= RATE_WINDOW_S * 1e9]
            ipc = sorted(s.host.ipc_ms) if s.host is not None else []
            current = s is self._session
            workers = [{"id": w.id, "state": w.state, "alive": w.alive, "started": w.started,
                        "body_done": w.body_done, "error": w.error} for w in s.workers]
            outstanding_events = self._outstanding_events(s)
            led = s.ledger
            return {
                **base,
                "session": {"id": s.id, "config": s.cfg.model_dump(), "continuous": s.continuous,
                            "workers": workers, "worker_log": [dict(x) for x in list(s.worker_log)[-8:]],
                            "cleanup_errors": list(s.cleanup_errors)[-8:], "vt_us": s.vt_us, "ticks": s.ticks,
                            "packet_seq_next": s.packet_seq, "wire_id_next": s.wire_id,
                            "rows": PROFILES[s.cfg.profile][0], "cols": PROFILES[s.cfg.profile][1],
                            "label": NATIVE_LABEL if s.cfg.profile == "legacy16" else EXPERIMENTAL_LABEL},
                "state": s.state if current else "idle", "error": s.error,
                "startup_error": s.startup_error, "outstanding": self._outstanding(s) if current else None,
                "start_permitted": not current,
                # transport totals always come from the authoritative ledger (Phase 3.10)
                "counts": {**s.counts, "bytes_delivered": led.bytes_delivered, "delivered": led.packets_delivered},
                "in_flight": len(s.in_flight), "awaiting_receiver": len({x[1].packet_seq for x in s.awaiting}),
                "transport_events_accounted": led.accounted, "transport_events_outstanding": outstanding_events,
                "transport_events_unacknowledged": len(s.uart.unacknowledged()),
                "transport_projection_pending": len(led.unprojected),
                "accounting_complete": outstanding_events == 0 and not led.unprojected,
                "uart_faults": dict(s.uart.counts),
                "fifo_bytes": s.uart.fifo_occupancy(s.vt_us), "fifo_capacity": s.uart.cfg.fifo_bytes,
                "tx_rate_hz_host": round((len(win) - 1) / ((win[-1] - win[0]) / 1e9), 3) if len(win) > 1 and win[-1] > win[0] else None,
                "rate_window_s": RATE_WINDOW_S,
                "native_host": None if s.host is None else {
                    "alive": s.host.alive, "failed": s.host.failed, "requests": s.host.requests, "exit": s.host.exit_info,
                    "released": s.host.released, "pipes_closed": s.host.pipe_state(),
                    "readers": s.host.reader_state(),
                    "ipc_ms_p50": ipc[len(ipc) // 2] if ipc else None, "ipc_ms_p95": ipc[int(len(ipc) * 0.95)] if ipc else None},
                "last_accepted_seq": s.last_accepted_seq,
                "last_applied_seq": s.last_applied_seq,
                # never present an old session's output, or the output of a failed receiver, as current
                "output": copy.deepcopy(s.last_output) if current and s.state == "running" else None,
                "packets": [_summary(r) for r in list(s.history)[-history:]][::-1],
            }

    def receiver_applied_since(self, s: CommsSession, index: int) -> tuple[list[dict], int, int, str]:
        """Phase 4B: receiver-applied events with index >= ``index`` (copies, commit order), the settled virtual
        horizon, the total number of applied events and the session state, read in ONE session-lock section. Events
        older than the bounded log are reported through the index gap (never fabricated)."""
        with s.lock:
            evs = [copy.deepcopy(e) for e in s.rx_applied if e["index"] >= index]
            return evs, s.rx_settled_us, s.rx_applied_total, s.state

    def packet(self, session_id: str, seq: int) -> Optional[dict]:
        for s in (self._session, self._last):
            if s is not None and s.id == session_id:
                with s.lock:
                    for r in s.history:
                        if r["packet_seq"] == seq:
                            return copy.deepcopy(r)  # never an alias of the stored historical record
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
                              "receiver_profile", "patch_count", "stage", "result", "fault", "reason", "reason_basis")}


class _Release:
    def __init__(self, lock):
        self.lock = lock

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.lock.release()
