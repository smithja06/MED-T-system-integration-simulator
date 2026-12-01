"""Python bridge to the native firmware host subprocess (SIMULATOR-SPECIFIC).

The subprocess executes the UNMODIFIED production LED sketch against the mock HAL (native/host_main.cpp). The
line-based host IPC is NOT the MED-T UART wire protocol. UART bytes travel inside ``RX`` requests with their
virtual arrival times.

Lifecycle (one instance per comms session; never shared or reused):
  start()  spawn + wait for the "ready" line (bounded); any failure cleans up the child and raises NativeHostError
  request() one request -> one reply, bounded by ``timeout_s``; a timeout or child exit marks the host FAILED
  close()  QUIT -> bounded wait -> terminate -> bounded wait -> kill; idempotent; reports how it ended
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
    def __init__(self, exe: Path, owner: str, timeout_s: float = 2.0):
        self.exe, self.owner, self.timeout_s = exe, owner, timeout_s
        self.proc: Optional[subprocess.Popen] = None
        self._replies: "queue.Queue[Optional[str]]" = queue.Queue(MAX_REPLY_QUEUE)
        self._stderr: deque[str] = deque(maxlen=50)
        self._lock = threading.Lock()
        self.failed: Optional[str] = None
        self.ready: Optional[dict] = None
        self.exit_info: Optional[str] = None
        self.requests = 0
        self.ipc_ms: deque[float] = deque(maxlen=256)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> dict:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            self.proc = subprocess.Popen([str(self.exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True, bufsize=1, creationflags=flags)
        except OSError as e:
            raise NativeHostError(f"could not start native host: {e}") from e
        threading.Thread(target=self._read_stdout, name=f"fw-stdout-{self.owner[:8]}", daemon=True).start()
        threading.Thread(target=self._read_stderr, name=f"fw-stderr-{self.owner[:8]}", daemon=True).start()
        try:
            self.ready = self._wait_reply()
            if not self.ready.get("ok") or self.ready.get("cmd") != "ready":
                raise NativeHostError(f"unexpected startup reply: {self.ready}")
        except NativeHostError:
            self.close()
            raise
        return self.ready

    def _read_stdout(self):
        proc = self.proc
        for line in proc.stdout:
            line = line[:MAX_LINE_CHARS]
            try:
                self._replies.put(line, timeout=self.timeout_s)
            except queue.Full:  # nobody is consuming: drop (the waiting request will time out truthfully)
                pass
        self._replies.put(None)  # EOF marker

    def _read_stderr(self):
        for line in self.proc.stderr:
            self._stderr.append(line.rstrip()[:500])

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

    def close(self, grace_s: float = 1.0) -> str:
        """Bounded shutdown; returns how the child ended. Never leaves a running child behind."""
        p = self.proc
        if p is None:
            return "never started"
        if p.poll() is None:
            try:
                p.stdin.write("QUIT\n")
                p.stdin.flush()
            except OSError:
                pass
            try:
                p.wait(grace_s)
                self.exit_info = "quit"
            except subprocess.TimeoutExpired:
                p.terminate()
                try:
                    p.wait(grace_s)
                    self.exit_info = "terminated"
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(grace_s)
                    self.exit_info = "killed"
        else:
            self.exit_info = self.exit_info or f"exited (code {p.returncode})"
        for s in (p.stdin, p.stdout, p.stderr):
            try:
                s.close()
            except Exception:
                pass
        return self.exit_info

    def stderr_tail(self) -> list[str]:
        return list(self._stderr)
