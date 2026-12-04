"""Python bridge to the native firmware host subprocess (SIMULATOR-SPECIFIC).

The subprocess executes the UNMODIFIED production LED sketch against the mock HAL (native/host_main.cpp). The
line-based host IPC is NOT the MED-T UART wire protocol. UART bytes travel inside ``RX`` requests with their
virtual arrival times.

Lifecycle (one instance per comms session; never shared or reused):
  start()  spawn + wait for the "ready" line (bounded); any failure cleans up the child and raises NativeHostError
  request() one request -> one reply, bounded by ``timeout_s``; a timeout or child exit marks the host FAILED
  close()  QUIT -> bounded wait -> terminate -> bounded wait -> kill, then close stdin/stdout/stderr independently;
           never raises, idempotent and retryable; ``released`` is True only when the process has exited AND all
           three pipes are verifiably closed (Phase 3.3)
stdout is drained by a reader thread into a bounded queue; stderr into a bounded tail, so the child can never block
on a full pipe and memory stays bounded.

IPC reply contract (Phase 3.6; internal simulator protocol, NOT the MED-T UART format):
  * every ordinary request is sent as "@<id> <OP> ..." with a per-host, strictly increasing id; the host echoes
    "id":<id> in its reply. A reply is accepted only if it is a JSON OBJECT whose id equals the pending request's id
    and, when ok, whose "cmd" is the operation's reply type, with exactly the documented fields and value types
    (``REPLY_SCHEMAS``). The startup "ready" line has no id and is accepted only by the handshake.
  * any violation (non-object JSON, missing/extra/ill-typed field, wrong cardinality, non-finite number, wrong
    operation, wrong/missing/stale id, malformed JSON, timeout, EOF) raises NativeProtocolError / NativeHostError and
    marks the host FAILED: the request is rejected and every later request is refused (fail closed). Alignment is
    never "recovered" by discarding lines. Ownership of the process, pipes and readers is unaffected; close() and the
    session's ownership-aware Stop retire a failed host exactly like a healthy one.
  * an ok:false reply that carries the right id is correlated: it rejects only that request (the host stays usable).

Semantic validation (Phase 3.7). Every accepted reply must also be consistent with what the host KNOWS, tracked in
``_FwModel`` and committed only after a reply passes every check:
  * firmware clock: the mock advances time only in delayMicroseconds, and loop() is exactly 4 rows x 1000 us
    (LOOP_US = 4000). RUN <until> is an ABSOLUTE virtual time: if until > now, loop() runs while now < until, so the
    reply must satisfy  until <= now_us < until + LOOP_US,  window_us == now_us - previous now, 1 <= loops;
    if until <= now, nothing runs (now unchanged, loops 0, window 0). Time never moves backward.
  * receive queue: the host knows every queued byte's arrival time (RX/RXV parameters; RX/RXV replies must report
    exactly n queued and the new pending count). The sketch reads Serial at the start of loop() and after every row,
    the last read happening at the reply's now_us, and stops at the first byte that has not arrived. So after a RUN
    with loops >= 1 the firmware has consumed EXACTLY the longest FIFO prefix with arrival <= now_us; with loops 0,
    nothing. rx_pending must equal that, so no byte can be consumed before its arrival (and no packet "applied" early).
  * outputs: depth in {0,25,60,100}, blink in {0,1,2} (depth 0 only before any packet, then blink 0); depth/blink,
    input_index and discarding can change only if bytes were consumed; led_on in [0, 0.25] (each LED is lit only
    while its row is HIGH: 1000 of every 4000 us); event counters are cumulative with exactly 16 PCA writes and
    20..24 GPIO writes per loop and no further setPWMFreq; trace entries are time-ordered inside the window.
  * STATE runs nothing: it must repeat the last confirmed state (time, pending, outputs, window, events, trace).
Numeric validation is total: types are checked before any conversion (bool is never a number, ints are compared
with exact bounds, floats must be finite); any exception raised while validating fails the host closed.
Trust boundary: these checks reject structurally valid but impossible replies; a child that fabricates an entirely
self-consistent execution history is outside the threat model. Nothing here proves firmware execution.

Phase 3.8 (exact invariants):
  * exact clock: RUN from confirmed time t0 to horizon h runs N = max(0, ceil((h - t0) / LOOP_US)) loops (integer
    arithmetic) and must report now_us = t0 + N*LOOP_US, window_us = N*LOOP_US, loops = N, Δpca = 16N,
    Δgpio in [20N, 24N], Δfreq = 0. The setup() event baseline (gpio 4, pca 4, freq 1) is known at the handshake.
  * FIFO with byte values: the host keeps (arrival, value) for every queued byte and replays the sketch's
    receiveDepthData() bookkeeping over the consumed prefix (0x00: applyPacket() only if not discarding; then index 0,
    discard false; other bytes: store while inputIndex < 14, else discard). That predicts input_index and
    discarding exactly, and whether applyPacket() can have changed the decoded state (a delimiter while not
    discarding with inputIndex == 14). Without such a delimiter, depth and blink must be unchanged. A consumed
    delimiter is necessary for a new application, not proof that the firmware accepted the frame.
  * reply boundary: lines are read with a bound (MAX_REPLY_CHARS) in strict UTF-8; an oversized line is drained in
    bounded chunks and reported as oversized; any decoding failure (malformed JSON, RecursionError, numeric limits,
    undecodable text) fails the host closed, like every later validation stage.
  * confirmed state is held in immutable tuples; replies returned to callers never alias it.

Phase 3.9 (complete framing and EOF):
  * a reply is a FRAME only once its terminator has been read. stdout is a text stream with universal newlines, so
    LF and CRLF both terminate a line (the terminator is normalised to "\n" before the reader sees it). A line that
    ends WITHOUT a terminator can only be the tail of the stream (readline stops early only at EOF): it is published
    as a TRUNCATED marker and fails the host closed, however valid its JSON content is. EOF never completes a frame.
  * MAX_REPLY_CHARS bounds the frame CONTENT (terminator excluded). When an open line exceeds it, the OVERSIZE marker
    is published immediately (the pending request fails at once, not at its timeout); the rest of that line is then
    discarded in bounded chunks by the reader, which still owns the stream until EOF.
  * EOF: (1) a complete reply followed by EOF is a genuinely completed operation and is accepted; (2) an incomplete
    reply followed by EOF is TRUNCATED (failure); (3) EOF while idle and (4) EOF during cleanup are distinguished by
    ``_closing``: an unexpected EOF (not during close()) marks the host FAILED at once (no further reply is possible)
    and calls ``on_unexpected_eof(why)`` so the owner stops advertising a healthy host; EOF during close() is normal.

Phase 3.11 (failure state vs promotion): ``failed`` is written under ``health_lock`` (the reader's EOF record
included), and the owner's promotion decision reads it under the same lock (session.lock -> health_lock). A failure
recorded before the decision prevents promotion; one recorded after it is delivered by ``on_unexpected_eof``, which is
always invoked with no host lock held, and moves the already-running session to error.

Phase 3.10 (ACTUAL terminators): universal-newline translation is gone from the reply path, because it turned a lone
CR (e.g. the first half of a CRLF followed by EOF) into a complete line. The stdout text wrapper is reconfigured with
``newline="\n"`` before the reader starts: lines then end ONLY at LF and come back UNTRANSLATED (a CRLF stays "\r\n",
a lone CR stays inside the line). Encoding (strict UTF-8), stdin and stderr are exactly as before. The framer:
  * a frame is complete only when its LF has been read: ``<content>\n`` or ``<content>\r\n`` (the CR is part of the
    terminator only when IMMEDIATELY followed by that LF). Nothing else terminates a frame;
  * a CR anywhere else inside the content (a lone CR, CR followed by another character) is a framing violation:
    the BARE_CR marker fails the request closed; a CR, or anything else, followed by EOF is TRUNCATED;
  * ``MAX_REPLY_CHARS`` bounds the content (terminator excluded); each read is bounded by ``MAX_REPLY_CHARS + 2``
    characters (content + CRLF), so the exact maximum with either terminator is accepted and one character more is
    OVERSIZE (reported immediately, the rest of the line discarded in bounded chunks);
  * the reader publishes the validated CONTENT (terminator removed); JSON decoding and every later validation stage
    are unchanged. Undecodable bytes still raise in the strict decoder: UNDECODABLE, and the reader ends.
"""
from __future__ import annotations

import json
import math
import os
import queue
import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_EXE = ROOT / "build" / "native" / ("medt_fw_host.exe" if os.name == "nt" else "medt_fw_host")
MAX_REPLY_QUEUE = 64
MAX_REPLY_CHARS = 16384  # largest valid reply is < 3 KB (16-element arrays, at most 32 trace entries); 5x headroom
_OVERSIZE = object()  # reader markers (never valid replies)
_UNDECODABLE = object()
_TRUNCATED = object()  # Phase 3.9: EOF before the frame terminator
_BARE_CR = object()  # Phase 3.10: a CR inside a frame that is not the first half of its CRLF terminator
_READ_LIMIT = MAX_REPLY_CHARS + 2  # content + CRLF: one bounded read can always hold a maximal complete frame
_STDOUT_NEWLINE = "\n"  # Phase 3.10: lines end only at LF; terminators come back untranslated


class NativeHostError(RuntimeError):
    pass


class NativeProtocolError(NativeHostError):
    """The IPC stream can no longer be trusted (invalid or uncorrelated reply). The host is failed closed."""


N_LED = 16
_OPS = {"RX": "rx", "RXV": "rxv", "RUN": "run", "STATE": "state"}  # request op -> reply "cmd"


INT64_MAX = 2**63 - 1
SETUP_EVENTS = {"gpio": 4, "pca": 4, "freq": 1}  # sketch setup(): 4x digitalWrite(LOW), 4x setPin, 1x setPWMFreq
LOOP_US = 4000  # sketch loop(): 4 rows x delayMicroseconds(1000); the mock advances time only in delays
LED_ON_MAX = 0.25 + 1e-6  # an LED is lit only while its row is HIGH (1000 us of each 4000 us loop); %.6f rounding
ENCODED_PACKET_SIZE = 14  # sketch inputBuffer for 16 patches
DEPTH_VALUES = frozenset({0, 25, 60, 100})  # 0 = never set (globals are zero); else depthIntensity[]
BLINK_VALUES = frozenset({0, 1, 2})


def _int_in(v, lo: int, hi: int) -> bool:
    """Exact integer check: bool is not an int; arbitrary-size JSON integers are compared, never converted."""
    return type(v) is int and lo <= v <= hi


def _nonneg_int(v) -> bool:
    return _int_in(v, 0, INT64_MAX)


def _fraction(v, hi: float) -> bool:
    if type(v) is float:
        return math.isfinite(v) and 0.0 <= v <= hi
    return type(v) is int and 0 <= v <= hi  # exact int/float comparison: no overflow for huge ints


def _int_list(n, allowed):
    return lambda v: type(v) is list and len(v) == n and all(type(x) is int and x in allowed for x in v)


def _fraction_list(n):
    return lambda v: type(v) is list and len(v) == n and all(_fraction(x, LED_ON_MAX) for x in v)


def _events(v) -> bool:
    return type(v) is dict and set(v) == {"gpio", "pca", "freq"} and all(_nonneg_int(x) for x in v.values())


_TAIL_KINDS = {"g": (0, 63, 0, 1), "p": (0, 15, 0, 4095), "f": (-1, -1, 0, 1_000_000)}  # ch lo/hi, value lo/hi


def _tail_entry(e) -> bool:
    if type(e) is not list or len(e) != 4 or not _nonneg_int(e[0]) or type(e[1]) is not str:
        return False
    lim = _TAIL_KINDS.get(e[1])
    return lim is not None and _int_in(e[2], lim[0], lim[1]) and _int_in(e[3], lim[2], lim[3])


def _tail(v) -> bool:
    return type(v) is list and len(v) <= 32 and all(_tail_entry(e) for e in v)


class _FwModel:
    """What the host knows about the firmware, updated only from validated replies (Phase 3.7)."""
    __slots__ = ("now", "pending", "depth", "blink", "window", "led_on", "events", "tail", "input_index",
                 "discarding")

    def __init__(self, now: int):
        # every field is immutable (tuples / ints); replies returned to callers never alias the confirmed state
        self.now, self.pending = now, ()  # ((arrival_us, byte), ...) queued in the firmware, FIFO
        self.depth, self.blink = (0,) * N_LED, (0,) * N_LED  # sketch globals are zero-initialised
        self.window, self.led_on, self.tail = 0, (0.0,) * N_LED, ()  # window reset after setup()
        self.events = tuple(sorted(SETUP_EVENTS.items()))  # setup()'s writes: a deterministic baseline
        self.input_index, self.discarding = 0, False

    def copy(self) -> "_FwModel":
        m = _FwModel.__new__(_FwModel)
        for k in self.__slots__:
            setattr(m, k, getattr(self, k))
        return m


def _parse_rx(line: str):
    """((arrival_us, byte), ...) the C++ host will queue for an RX/RXV request, or None if it cannot be modelled."""
    parts = line.split()
    try:
        if parts[0] == "RXV":
            data, ts = bytes.fromhex(parts[1]), [int(t) for t in parts[2:]]
            if len(ts) != len(data) or any(t < 0 for t in ts):
                return None
            return tuple(zip(ts, data))
        t0, bu, data = int(parts[1]), float(parts[2]), bytes.fromhex(parts[3])  # same text the C++ host parses
        if t0 < 0 or len(parts) != 4 or not math.isfinite(bu) or bu < 0:
            return None
        return tuple((t0 + int((i + 1) * bu + 0.5), b) for i, b in enumerate(data))  # C++: (uint64)((i+1)*bu + 0.5)
    except (ValueError, IndexError):
        return None


def _replay_parser(index: int, discarding: bool, data) -> tuple[int, bool, bool]:
    """The sketch's receiveDepthData() bookkeeping (not the decoder) over consumed bytes. Returns
    (input_index, discarding, apply_possible): apply_possible is True if applyPacket() reached past its first guard
    (a 0x00 while not discarding with inputIndex == ENCODED_PACKET_SIZE), the only way the decoded state can change."""
    apply_possible = False
    for b in data:
        if b == 0:
            if not discarding and index == ENCODED_PACKET_SIZE:
                apply_possible = True
            index, discarding = 0, False
        elif not discarding:
            if index < ENCODED_PACKET_SIZE:
                index += 1
            else:
                discarding = True
    return index, discarding, apply_possible


_COMMON = {"ok": lambda v: v is True, "cmd": lambda v: type(v) is str, "id": _nonneg_int}
_STATE = {**_COMMON, "now_us": _nonneg_int, "window_us": _nonneg_int, "loops": _nonneg_int,
          "depth": _int_list(N_LED, DEPTH_VALUES), "blink": _int_list(N_LED, BLINK_VALUES),
          "led_on": _fraction_list(N_LED), "events": _events, "rx_pending": _nonneg_int,
          "input_index": lambda v: _int_in(v, 0, ENCODED_PACKET_SIZE), "discarding": lambda v: type(v) is bool,
          "tail": _tail}
_RX = {**_COMMON, "queued": _nonneg_int, "rx_pending": _nonneg_int}
REPLY_SCHEMAS = {"rx": _RX, "rxv": _RX, "run": _STATE, "state": _STATE}
_ERROR = {"ok": lambda v: v is False, "error": lambda v: type(v) is str, "id": _nonneg_int}
_READY = {"ok": lambda v: v is True, "cmd": lambda v: v == "ready", "num_led": lambda v: _int_in(v, N_LED, N_LED),
          "rows": lambda v: _int_in(v, 4, 4), "cols": lambda v: _int_in(v, 4, 4), "now_us": _nonneg_int}


def _shape_errors(obj: dict, schema: dict) -> list[str]:
    errs = [f"missing {k}" for k in schema if k not in obj]
    errs += [f"unexpected field {k}" for k in obj if k not in schema]
    errs += [f"invalid {k}" for k, check in schema.items() if k in obj and not check(obj[k])]
    return errs


def find_executable() -> tuple[Optional[Path], Optional[str]]:
    """(path, None) if available, else (None, reason). Only these two locations are ever used (no user paths)."""
    env = os.environ.get("MEDT_SIM_FW_HOST")
    p = Path(env) if env else DEFAULT_EXE
    if not p.is_file():
        return None, f"native firmware host not built ({p.name} missing): run python scripts/build_native.py"
    return p, None


class _Reader:
    """One host-side IPC reader thread (Phase 3.5). Registered BEFORE Thread.start(); ``started`` only after start()
    returned; ``body_done`` is set by the reader itself and never releases ownership; termination is confirmed only
    by Thread.is_alive() being False for a started thread (same model as the comms continuous workers)."""
    __slots__ = ("stream", "thread", "started", "body_done", "error")

    def __init__(self, stream: str, thread: threading.Thread):
        self.stream, self.thread = stream, thread
        self.started, self.body_done, self.error = False, False, None

    @property
    def alive(self) -> bool:
        return self.started and self.thread.is_alive()

    @property
    def state(self) -> str:
        if not self.started:
            return "start_failed" if self.error else "registered"
        if self.thread.is_alive():
            return "retiring" if self.body_done else "running"
        return "terminated"


class NativeFirmwareHost:
    def __init__(self, exe: Path, owner: str, timeout_s: float = 2.0, close_grace_s: float = 1.0):
        self.exe, self.owner, self.timeout_s, self.close_grace_s = exe, owner, timeout_s, close_grace_s
        self.proc: Optional[subprocess.Popen] = None
        self._replies: "queue.Queue[Optional[str]]" = queue.Queue(MAX_REPLY_QUEUE)
        self._stderr: deque[str] = deque(maxlen=50)
        self._lock = threading.Lock()
        # Phase 3.11: the native FAILURE STATE and the owner's promotion decision share this lock. Lock order:
        # session.lock -> health_lock (never the reverse). It is held only for plain reads/assignments: no IO, no
        # callback, no other lock is ever acquired under it, so it cannot take part in a deadlock.
        self.health_lock = threading.Lock()
        self._failed: Optional[str] = None
        self.ready: Optional[dict] = None
        self.exit_info: Optional[str] = None
        self.requests = 0
        self.ipc_ms: deque[float] = deque(maxlen=256)
        self.cleanup_errors: list[str] = []  # every failure seen by close(), in order (diagnostic)
        self.readers: dict[str, _Reader] = {}  # Phase 3.5: owned until each STARTED thread has actually terminated
        self._readers_lock = threading.Lock()  # Phase 3.6: registration and snapshots never race (never held across IO)
        self._next_id = 0  # Phase 3.6: request ids are scoped to this host instance
        self._model: Optional[_FwModel] = None  # Phase 3.7: known firmware state, set by the handshake
        self._closing = threading.Event()  # readers stop blocking on the reply queue once cleanup begins
        self.test_hooks: dict = {}  # tests only: "reader_before_exit"(stream) runs in the reader just before it ends
        self.on_unexpected_eof = None  # Phase 3.9: owner callback(why), from the reader thread, never under its locks

    @property
    def failed(self) -> Optional[str]:
        return self._failed  # a single reference read (callable with or without health_lock held)

    @failed.setter
    def failed(self, why: Optional[str]) -> None:
        with self.health_lock:
            self._failed = why

    def health_failure_locked(self) -> Optional[str]:
        """Phase 3.11: why this host cannot become (or stay) operational; None = healthy. The caller HOLDS
        ``health_lock``: a failure the reader has recorded is therefore always seen, and one it has not recorded yet
        is recorded strictly after the caller's decision (its callback then reports it to the owner)."""
        if self._failed:
            return self._failed
        if not self.alive:
            return f"native process exited (code {self.proc.poll() if self.proc is not None else None})"
        rec = self.readers.get("stdout")
        if rec is None or not rec.alive or rec.body_done:  # body_done: the reader has already seen the stream end
            return "native stdout reader is not running"
        return None

    # ------------------------------------------------------------------ lifecycle
    # Phase 3.4: two-stage, transactional startup. Neither stage ever releases what it acquired: on failure the
    # resources stay on THIS object (self.proc, its pipes, the reader threads), which the caller already holds, and
    # the caller rolls back with close() and decides by ``released``. A failure can never make a child unreachable.
    def launch(self) -> None:
        """Stage 1: acquire the child process and start the host-side IPC readers."""
        if self.proc is not None:
            raise NativeHostError("native host already launched")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            proc = subprocess.Popen([str(self.exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="strict",
                                    bufsize=1, creationflags=flags)
        except OSError as e:  # nothing was acquired
            raise NativeHostError(f"could not start native host: {type(e).__name__}") from e
        self.proc = proc  # ownership of the child and its three pipes is established before anything else can fail
        try:  # Phase 3.10: keep the ACTUAL terminators (nothing has been read yet, so this is always permitted)
            proc.stdout.reconfigure(newline=_STDOUT_NEWLINE)
        except Exception as e:  # without exact framing the stream cannot be trusted: fail; the caller closes proc
            raise NativeHostError(f"host-side IPC initialisation failed (stdout framing): {e}") from e
        for stream, target in (("stdout", self._read_stdout), ("stderr", self._read_stderr)):
            rec = _Reader(stream, threading.Thread(target=target, name=f"fw-{stream}-{self.owner[:8]}", daemon=True))
            self._register_reader(stream, rec)  # registered (owned) before start
            try:
                rec.thread.start()
            except Exception as e:
                rec.error = f"{type(e).__name__}: {e}"
                raise NativeHostError(f"host-side IPC initialisation failed ({stream} reader): {e}") from e
            rec.started = True

    def _register_reader(self, stream: str, rec: _Reader) -> None:
        with self._readers_lock:
            self.readers[stream] = rec

    def _reader_snapshot(self) -> list:
        """Immutable copy of the reader registry (taken under the lock; never held across a join or IPC)."""
        with self._readers_lock:
            return list(self.readers.items())

    def _fail(self, why: str, cause: Optional[BaseException] = None) -> None:
        self.failed = why
        raise NativeProtocolError(why) from cause

    def handshake(self) -> dict:
        """Stage 2: the bounded startup handshake (``timeout_s``). Any failure raises NativeHostError."""
        try:
            reply = self._wait_reply()  # bounded; reports child exit (EOF), timeout and malformed replies
        except NativeHostError as e:
            if (self.failed or "").startswith("malformed native reply"):
                self.failed = "malformed startup handshake" + self.failed[len("malformed native reply"):]
                raise NativeHostError(self.failed) from e
            raise
        except Exception as e:  # e.g. malformed JSON
            self.failed = f"malformed startup handshake ({type(e).__name__})"
            raise NativeHostError(self.failed) from e
        try:
            errs = ["not a JSON object"] if type(reply) is not dict else _shape_errors(reply, _READY)
        except Exception as e:  # a validator must never escape: fail closed
            errs = [f"validator failure {type(e).__name__}"]
        if errs:
            self.failed = "invalid startup handshake"
            raise NativeProtocolError(f"{self.failed} ({', '.join(errs)}): {str(reply)[:120]}")
        self.ready = reply
        self._model = _FwModel(reply["now_us"])
        return reply

    def start(self) -> dict:
        """Standalone convenience (FW-01 tests): launch + handshake, closing on failure. The comms runtime calls
        launch()/handshake() itself so that a failed rollback stays owned by its session."""
        try:
            self.launch()
            return self.handshake()
        except NativeHostError:
            self.close()
            raise

    def _publish(self, item) -> None:
        """Bounded hand-off to the request path. While closing (no consumer any more) never wait: drop."""
        try:
            if self._closing.is_set():
                self._replies.put_nowait(item)
            else:
                self._replies.put(item, timeout=self.timeout_s)
        except queue.Full:  # nobody is consuming: drop (a waiting request times out truthfully)
            pass

    def _read_stdout(self):
        rec = self.readers["stdout"]
        end = "native host output ended unexpectedly (EOF)"  # the most specific reason the stream ended
        try:
            f = self.proc.stdout  # newline="\n": lines end only at LF, terminators untranslated (Phase 3.10)
            while True:  # bounded: never holds more than _READ_LIMIT characters of one line
                chunk = f.readline(_READ_LIMIT)
                if not chunk:
                    break  # EOF at a frame boundary
                if not chunk.endswith("\n"):
                    if len(chunk) < _READ_LIMIT:  # stopped short without LF: only at EOF (incl. a lone CR + EOF)
                        end = "malformed native reply (truncated: EOF before the message terminator)"
                        self._publish(_TRUNCATED)
                        continue  # the next readline returns "" (EOF)
                    self._publish(_OVERSIZE)  # over the bound with no terminator yet: report now, then discard
                    while chunk and not chunk.endswith("\n"):  # the rest of this line in bounded chunks
                        chunk = f.readline(_READ_LIMIT)
                    continue
                content = chunk[:-2] if chunk.endswith("\r\n") else chunk[:-1]  # LF or complete CRLF only
                if len(content) > MAX_REPLY_CHARS:
                    self._publish(_OVERSIZE)  # the line is already complete: nothing to discard
                    continue
                if "\r" in content:
                    self._publish(_BARE_CR)  # a CR that is not the first half of this frame's CRLF terminator
                    continue
                self._publish(content)  # a complete, validated frame (content only)
        except UnicodeDecodeError:
            end = "malformed native reply (not valid UTF-8)"
            self._publish(_UNDECODABLE)  # the stream can no longer be decoded: the host fails closed
        except (ValueError, OSError):  # the pipe was closed by close() after the child exited
            pass
        except Exception as e:  # never lets cleanup be bypassed: recorded, the thread still ends
            rec.error = f"{type(e).__name__}: {e}"
        finally:
            rec.body_done = True
            unexpected = not self._closing.is_set()
            with self.health_lock:  # Phase 3.11: recorded atomically w.r.t. the owner's promotion decision
                if unexpected and self._failed is None:  # no further reply can ever arrive: fail closed now
                    self._failed = end
                why = self._failed
            self._publish(None)  # EOF marker (wakes a pending request; earlier complete replies stay ahead of it)
            cb = self.on_unexpected_eof
            if unexpected and cb is not None:  # never under health_lock: the callback takes the session lock
                try:
                    cb(why)
                except Exception as e:  # the owner's callback must never break reader termination
                    rec.error = rec.error or f"EOF callback failed: {type(e).__name__}: {e}"
            hook = self.test_hooks.get("reader_before_exit")
            if hook:
                hook("stdout")

    def _read_stderr(self):
        rec = self.readers["stderr"]
        try:
            for line in self.proc.stderr:
                self._stderr.append(line.rstrip()[:500])  # bounded deque
        except (ValueError, OSError):
            pass
        except Exception as e:
            rec.error = f"{type(e).__name__}: {e}"
        finally:
            rec.body_done = True
            hook = self.test_hooks.get("reader_before_exit")
            if hook:
                hook("stderr")

    def _wait_reply(self):
        """Next reply line, JSON-decoded (any JSON value). Callers validate it (handshake / request)."""
        try:
            line = self._replies.get(timeout=self.timeout_s)
        except queue.Empty:
            self.failed = f"IPC timeout after {self.timeout_s:.1f}s"
            raise NativeHostError(self.failed)
        if line is None:
            code = self.proc.poll()
            self.failed = f"native host exited unexpectedly (code {code})"
            raise NativeHostError(self.failed)
        if line is _TRUNCATED:  # Phase 3.9: EOF inside a frame; never decoded, whatever its content
            self._fail("malformed native reply (truncated: EOF before the message terminator)")
        if line is _OVERSIZE:
            self._fail(f"malformed native reply (exceeds {MAX_REPLY_CHARS} characters)")
        if line is _UNDECODABLE:
            self._fail("malformed native reply (not valid UTF-8)")
        if line is _BARE_CR:  # Phase 3.10: a CR that does not belong to a complete CRLF terminator
            self._fail("malformed native reply (CR not followed by LF inside the message)")
        if len(line) > MAX_REPLY_CHARS:  # defence in depth: the reader already bounds every frame
            self._fail(f"malformed native reply (exceeds {MAX_REPLY_CHARS} characters)")
        try:
            return json.loads(line)
        except Exception as e:  # JSONDecodeError, RecursionError, numeric-limit ValueError, ...: fail closed
            self._fail(f"malformed native reply ({type(e).__name__}: {str(e)[:80]})", e)

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def request(self, line: str) -> dict:
        """One serialized, correlated request. Returns only a fully validated reply object (see the module docstring)."""
        import time
        op = line.split(" ", 1)[0]
        if op not in _OPS:
            raise ValueError(f"unsupported native host operation {op!r}")
        with self._lock:
            if self.failed:
                raise NativeHostError(self.failed)
            if not self.alive:
                self.failed = f"native host not running (code {self.proc.poll() if self.proc else None})"
                raise NativeHostError(self.failed)
            self._next_id += 1
            rid = self._next_id
            t0 = time.perf_counter()
            try:
                self.proc.stdin.write(f"@{rid} {line}\n")
                self.proc.stdin.flush()
            except (OSError, ValueError) as e:
                self.failed = f"IPC write failed: {e}"
                raise NativeHostError(self.failed) from e
            reply = self._wait_reply()  # timeout / EOF / malformed JSON already fail the host
            self.ipc_ms.append((time.perf_counter() - t0) * 1000)
            self.requests += 1
            try:
                reply = self._validate(op, rid, reply)  # structure + correlation (+ correlated rejection)
                model = self._semantics(op, line, reply)  # numeric domains + operation semantics (no mutation)
            except NativeHostError:
                raise  # protocol violations already failed the host; a correlated rejection leaves it usable
            except Exception as e:  # any unexpected validator exception: the channel can no longer be trusted
                self._fail(f"IPC validator failure in {op} request {rid}: {type(e).__name__}: {e}", e)
            self._model = model  # commit only after every check passed
            return reply

    def _validate(self, op: str, rid: int, reply) -> dict:
        where = f"{op} request {rid}"
        if not isinstance(reply, dict):
            self._fail(f"IPC protocol violation: {where} got a JSON {type(reply).__name__}, not an object")
        if "id" not in reply or not _nonneg_int(reply.get("id")):
            self._fail(f"IPC protocol violation: {where} got a reply without a valid request id")
        if reply["id"] != rid:
            self._fail(f"IPC protocol violation: {where} got the reply to request {reply['id']} (stale or foreign)")
        if reply.get("ok") is False and set(reply) <= set(_ERROR):
            errs = _shape_errors(reply, _ERROR)
            if errs:
                self._fail(f"IPC protocol violation: {where} error reply: {', '.join(errs)}")
            raise NativeHostError(f"native host rejected request: {reply['error']}")  # correlated: host stays usable
        if reply.get("cmd") != _OPS[op]:
            self._fail(f"IPC protocol violation: {where} got a {reply.get('cmd')!r} reply, expected {_OPS[op]!r}")
        errs = _shape_errors(reply, REPLY_SCHEMAS[_OPS[op]])
        if errs:
            self._fail(f"IPC protocol violation: {where} reply: {', '.join(errs[:6])}")
        return reply

    def _semantics(self, op: str, line: str, r: dict) -> _FwModel:
        """Exact operation semantics against the confirmed firmware model (Phase 3.7/3.8). Returns the NEW model and
        mutates nothing; the caller commits it only if this returns."""
        m = self._model
        if m is None:
            raise NativeProtocolError("no firmware model (handshake missing)")
        new = m.copy()
        bad = []
        if op in ("RX", "RXV"):
            items = _parse_rx(line)
            if items is None:
                bad.append("the host accepted a byte-delivery request that the host cannot model")
            else:
                if r["queued"] != len(items):
                    bad.append(f"queued {r['queued']} bytes, the request carried {len(items)}")
                if r["rx_pending"] != len(m.pending) + len(items):
                    bad.append(f"rx_pending {r['rx_pending']}, expected {len(m.pending) + len(items)}")
                new.pending = m.pending + items
        else:
            now, win, loops = r["now_us"], r["window_us"], r["loops"]
            depth, blink, led_on = tuple(r["depth"]), tuple(r["blink"]), tuple(r["led_on"])
            tail = tuple(tuple(e) for e in r["tail"])
            events = tuple(sorted(r["events"].items()))
            if op == "RUN":
                until = int(line.split()[1])
                n = max(0, -(-(until - m.now) // LOOP_US))  # exact integer ceil
                if (now, win, loops) != (m.now + n * LOOP_US, n * LOOP_US, n):
                    bad.append(f"RUN {until} from {m.now} us runs exactly {n} loop(s) and ends at "
                               f"{m.now + n * LOOP_US} us (window {n * LOOP_US}); reply: now {now}, window {win}, "
                               f"loops {loops}")
                consumed = 0
                if n >= 1:  # the last Serial read happens at the loop-ending time
                    end = m.now + n * LOOP_US
                    while consumed < len(m.pending) and m.pending[consumed][0] <= end:
                        consumed += 1
                if r["rx_pending"] != len(m.pending) - consumed:
                    bad.append(f"rx_pending {r['rx_pending']}, but exactly {consumed} of {len(m.pending)} queued "
                               "bytes can have been read")
                idx, disc, apply_possible = _replay_parser(m.input_index, m.discarding,
                                                           (b for _, b in m.pending[:consumed]))
                if (r["input_index"], r["discarding"]) != (idx, disc):
                    bad.append(f"parser state ({r['input_index']}, {r['discarding']}) is not what the consumed bytes "
                               f"produce ({idx}, {disc})")
                if not apply_possible and (depth != m.depth or blink != m.blink):
                    bad.append("decoded packet state changed without a consumed complete-frame delimiter")
                d = {k: v - dict(m.events)[k] for k, v in r["events"].items()}
                if d["freq"] != 0 or d["pca"] != 16 * n or not 20 * n <= d["gpio"] <= 24 * n:
                    bad.append(f"event counters {d} impossible for {n} loop(s)")
                if n >= 1 and not tail:
                    bad.append("no GPIO/PWM trace although loop() ran")
                new.pending = m.pending[consumed:]
            else:  # STATE runs nothing: it repeats the last confirmed state exactly
                same = (now == m.now and loops == 0 and win == m.window and r["rx_pending"] == len(m.pending)
                        and depth == m.depth and blink == m.blink and r["input_index"] == m.input_index
                        and r["discarding"] == m.discarding and led_on == m.led_on and tail == m.tail
                        and events == m.events)
                if not same:
                    bad.append("STATE differs from the last confirmed firmware state")
            if win == 0 and any(x != 0 for x in led_on):
                bad.append("LED drive reported for an empty window")
            ts = [e[0] for e in tail]
            if ts != sorted(ts) or any(not now - win <= t <= now for t in ts):
                bad.append("trace timestamps outside the window or out of order")
            if any(dv == 0 and bv != 0 for dv, bv in zip(depth, blink)):
                bad.append("an unset depth with a non-zero blink level")
            new.now, new.window, new.depth, new.blink, new.led_on = now, win, depth, blink, led_on
            new.events, new.tail = events, tail
            new.input_index, new.discarding = r["input_index"], r["discarding"]
        if bad:
            self._fail(f"IPC semantic violation: {op} reply: {'; '.join(bad[:4])}")
        return new

    # ------------------------------------------------------------------ commands
    def rx(self, t0_us: int, byte_us: float, data: bytes) -> dict:
        if not data:
            return {"ok": True, "queued": 0}
        return self.request(f"RX {int(t0_us)} {byte_us:.6f} {data.hex()}")

    def rx_at(self, data: bytes, arrivals_us: list[int]) -> dict:
        """Queue bytes with explicit integer arrival times (exact; computed by the virtual UART)."""
        if not data:
            return {"ok": True, "queued": 0}
        if len(arrivals_us) != len(data):
            raise ValueError("one arrival time per byte")
        return self.request(f"RXV {data.hex()} " + " ".join(str(int(t)) for t in arrivals_us))

    def run(self, until_us: int) -> dict:
        return self.request(f"RUN {int(until_us)}")

    def state(self) -> dict:
        return self.request("STATE")

    PIPES = ("stdin", "stdout", "stderr")

    def pipe_state(self) -> dict:
        """Actual state of each IPC stream (True = closed). A missing stream counts as closed."""
        p = self.proc
        if p is None:
            return {n: True for n in self.PIPES}
        return {n: (getattr(p, n) is None or bool(getattr(p, n).closed)) for n in self.PIPES}

    @property
    def process_exited(self) -> bool:
        """Authoritative process state (Popen.poll), independent of any wait() outcome."""
        return self.proc is None or self.proc.poll() is not None

    def reader_state(self) -> dict:
        return {name: r.state for name, r in self._reader_snapshot()}

    def alive_readers(self) -> list[str]:
        return [name for name, r in self._reader_snapshot() if r.alive]

    @property
    def released(self) -> bool:
        """Complete release (Phase 3.5): the child has exited (or was never acquired), every IPC stream is verifiably
        closed (or was never acquired), and every reader thread that was STARTED has actually terminated."""
        return self.process_exited and all(self.pipe_state().values()) and not self.alive_readers()

    def close(self, grace_s: Optional[float] = None) -> Optional[str]:
        """Release the native child and its IPC streams. Never raises; safe to call again (retry).

        Stage 1 (process): if running, QUIT -> bounded wait -> terminate -> bounded wait -> kill -> bounded wait.
          Every step is isolated: an exception (e.g. OSError from wait()) is recorded and escalation continues; the
          outcome is decided by Popen.poll(), never by whether wait() returned.
        Stage 2 (streams): only once the process has EXITED (never underneath a live child that may still be in
          IPC). stdin, stdout and stderr are each closed in their own try/except and then verified via ``.closed``.
          Streams that stay open remain owned here; a later close() retries only those (closed streams are left
          alone, nothing is recreated).
        Returns how the child ended; check ``released`` for the complete outcome and ``cleanup_errors`` for why."""
        grace_s = self.close_grace_s if grace_s is None else grace_s
        p = self.proc
        if p is None:
            return "never started"
        self._closing.set()  # from now on readers never block on the reply queue
        errors: list[str] = []
        if p.poll() is None:
            try:
                p.stdin.write("QUIT\n")
                p.stdin.flush()
            except (OSError, ValueError) as e:
                errors.append(f"QUIT write failed: {e}")
            for how, action in (("quit", None), ("terminated", p.terminate), ("killed", p.kill)):
                if p.poll() is not None:
                    break
                if action is not None:
                    try:
                        action()
                    except Exception as e:
                        errors.append(f"{how}: signal failed: {e}")
                try:
                    p.wait(grace_s)
                except subprocess.TimeoutExpired:
                    pass
                except Exception as e:  # e.g. OSError from wait(): record, then trust poll()
                    errors.append(f"wait after {how} raised {type(e).__name__}: {e}")
                if p.poll() is not None:
                    self.exit_info = how
                    break
        if p.poll() is not None:
            self.exit_info = self.exit_info or f"exited (code {p.returncode})"
            for name in self.PIPES:
                stream = getattr(p, name)
                if stream is None or stream.closed:
                    continue  # already released: never touched again
                try:
                    stream.close()
                except Exception as e:
                    errors.append(f"{name} close failed: {type(e).__name__}: {e}")
                if not stream.closed:
                    errors.append(f"{name} still open after close()")
        else:
            errors.append("native child still alive after QUIT/terminate/kill; IPC streams left open (owned)")
        # Stage 3 (reader threads): bounded joins of STARTED readers only, never the calling thread; a reader still
        # alive afterwards stays owned (released stays False) and a later close() joins it again.
        if p.poll() is not None:
            me = threading.current_thread()
            for name, r in self._reader_snapshot():
                if not r.started or r.thread is me:
                    continue
                if r.thread.is_alive():
                    r.thread.join(grace_s)
                if r.thread.is_alive():
                    errors.append(f"{name} reader thread still alive (owned; state {r.state})")
        self.cleanup_errors.extend(errors)
        return self.exit_info

    def stderr_tail(self) -> list[str]:
        return list(self._stderr)
