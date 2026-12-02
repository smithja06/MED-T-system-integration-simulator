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
        try:
            threading.Thread(target=self._read_stdout, name=f"fw-stdout-{self.owner[:8]}", daemon=True).start()
            threading.Thread(target=self._read_stderr, name=f"fw-stderr-{self.owner[:8]}", daemon=True).start()
        except Exception as e:
            raise NativeHostError(f"host-side IPC initialisation failed: {e}") from e

    def handshake(self) -> dict:
        """Stage 2: the bounded startup handshake (``timeout_s``). Any failure raises NativeHostError."""
        try:
            reply = self._wait_reply()  # bounded; reports child exit (EOF) and timeout
        except NativeHostError:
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

    def _read_stdout(self):
        proc = self.proc
        try:
            for line in proc.stdout:
                line = line[:MAX_LINE_CHARS]
                try:
                    self._replies.put(line, timeout=self.timeout_s)
                except queue.Full:  # nobody is consuming: drop (the waiting request will time out truthfully)
                    pass
        except (ValueError, OSError):  # the pipe was closed by close() after the child exited
            pass
        try:
            self._replies.put(None, timeout=self.timeout_s)  # EOF marker
        except queue.Full:
            pass

    def _read_stderr(self):
        try:
            for line in self.proc.stderr:
                self._stderr.append(line.rstrip()[:500])
        except (ValueError, OSError):
            pass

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
        return json.loads(line)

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

    @property
    def released(self) -> bool:
        """True only when the child has exited AND every IPC stream is verifiably closed."""
        return self.process_exited and all(self.pipe_state().values())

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
        self.cleanup_errors.extend(errors)
        return self.exit_info

    def stderr_tail(self) -> list[str]:
        return list(self._stderr)
