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
MAX_LINE_CHARS = 1 << 16


class NativeHostError(RuntimeError):
    pass


class NativeProtocolError(NativeHostError):
    """The IPC stream can no longer be trusted (invalid or uncorrelated reply). The host is failed closed."""


N_LED = 16
_OPS = {"RX": "rx", "RXV": "rxv", "RUN": "run", "STATE": "state"}  # request op -> reply "cmd"


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)) and math.isfinite(v)


def _nonneg_int(v) -> bool:
    return _is_int(v) and v >= 0


def _int_list(n):
    return lambda v: isinstance(v, list) and len(v) == n and all(_is_int(x) for x in v)


def _fraction_list(n):
    return lambda v: isinstance(v, list) and len(v) == n and all(_is_num(x) and 0.0 <= x <= 1.0 for x in v)


def _events(v) -> bool:
    return isinstance(v, dict) and set(v) == {"gpio", "pca", "freq"} and all(_nonneg_int(x) for x in v.values())


def _tail(v) -> bool:
    return isinstance(v, list) and len(v) <= 32 and all(
        isinstance(e, list) and len(e) == 4 and _nonneg_int(e[0]) and isinstance(e[1], str) and len(e[1]) == 1
        and _is_int(e[2]) and _is_int(e[3]) for e in v)


_COMMON = {"ok": lambda v: v is True, "cmd": lambda v: isinstance(v, str), "id": _nonneg_int}
_STATE = {**_COMMON, "now_us": _nonneg_int, "window_us": _nonneg_int, "loops": _nonneg_int,
          "depth": _int_list(N_LED), "blink": _int_list(N_LED), "led_on": _fraction_list(N_LED), "events": _events,
          "rx_pending": _nonneg_int, "input_index": _nonneg_int, "discarding": lambda v: isinstance(v, bool),
          "tail": _tail}
_RX = {**_COMMON, "queued": _nonneg_int, "rx_pending": _nonneg_int}
REPLY_SCHEMAS = {"rx": _RX, "rxv": _RX, "run": _STATE, "state": _STATE}
_ERROR = {"ok": lambda v: v is False, "error": lambda v: isinstance(v, str), "id": _nonneg_int}
_READY = {"ok": lambda v: v is True, "cmd": lambda v: v == "ready", "num_led": lambda v: v == N_LED,
          "rows": lambda v: v == 4, "cols": lambda v: v == 4, "now_us": _nonneg_int}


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
        self.failed: Optional[str] = None
        self.ready: Optional[dict] = None
        self.exit_info: Optional[str] = None
        self.requests = 0
        self.ipc_ms: deque[float] = deque(maxlen=256)
        self.cleanup_errors: list[str] = []  # every failure seen by close(), in order (diagnostic)
        self.readers: dict[str, _Reader] = {}  # Phase 3.5: owned until each STARTED thread has actually terminated
        self._readers_lock = threading.Lock()  # Phase 3.6: registration and snapshots never race (never held across IO)
        self._next_id = 0  # Phase 3.6: request ids are scoped to this host instance
        self._closing = threading.Event()  # readers stop blocking on the reply queue once cleanup begins
        self.test_hooks: dict = {}  # tests only: "reader_before_exit"(stream) runs in the reader just before it ends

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
                                    stderr=subprocess.PIPE, text=True, bufsize=1, creationflags=flags)
        except OSError as e:  # nothing was acquired
            raise NativeHostError(f"could not start native host: {type(e).__name__}") from e
        self.proc = proc  # ownership of the child and its three pipes is established before anything else can fail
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
        if not isinstance(reply, dict) or _shape_errors(reply, _READY):
            detail = "not a JSON object" if not isinstance(reply, dict) else ", ".join(_shape_errors(reply, _READY))
            self.failed = "invalid startup handshake"
            raise NativeProtocolError(f"{self.failed} ({detail}): {str(reply)[:120]}")
        self.ready = reply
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
        try:
            for line in self.proc.stdout:
                self._publish(line[:MAX_LINE_CHARS])
        except (ValueError, OSError):  # the pipe was closed by close() after the child exited
            pass
        except Exception as e:  # never lets cleanup be bypassed: recorded, the thread still ends
            rec.error = f"{type(e).__name__}: {e}"
        finally:
            rec.body_done = True
            self._publish(None)  # EOF marker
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
        try:
            return json.loads(line)
        except ValueError as e:  # a malformed reply desynchronises request/reply pairing: fail the host truthfully
            self.failed = f"malformed native reply ({type(e).__name__})"
            raise NativeHostError(self.failed) from e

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
            return self._validate(op, rid, reply)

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
