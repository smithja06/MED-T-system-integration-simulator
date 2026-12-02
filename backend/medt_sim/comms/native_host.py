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
"""
from __future__ import annotations

import json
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
            self.readers[stream] = rec  # registered (owned) before start
            try:
                rec.thread.start()
            except Exception as e:
                rec.error = f"{type(e).__name__}: {e}"
                raise NativeHostError(f"host-side IPC initialisation failed ({stream} reader): {e}") from e
            rec.started = True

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
        if not isinstance(reply, dict) or not reply.get("ok") or reply.get("cmd") != "ready":
            self.failed = "invalid startup handshake"
            raise NativeHostError(f"{self.failed}: {str(reply)[:120]}")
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

    def _wait_reply(self) -> dict:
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
        import time
        with self._lock:
            if self.failed:
                raise NativeHostError(self.failed)
            if not self.alive:
                self.failed = f"native host not running (code {self.proc.poll() if self.proc else None})"
                raise NativeHostError(self.failed)
            t0 = time.perf_counter()
            try:
                self.proc.stdin.write(line + "\n")
                self.proc.stdin.flush()
            except OSError as e:
                self.failed = f"IPC write failed: {e}"
                raise NativeHostError(self.failed) from e
            reply = self._wait_reply()
            self.ipc_ms.append((time.perf_counter() - t0) * 1000)
            self.requests += 1
            if not reply.get("ok"):
                raise NativeHostError(f"native host rejected request: {reply.get('error')}")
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
        return {name: r.state for name, r in self.readers.items()}

    def alive_readers(self) -> list[str]:
        return [name for name, r in self.readers.items() if r.alive]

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
            for name, r in self.readers.items():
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
