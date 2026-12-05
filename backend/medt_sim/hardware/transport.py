"""Phase 6A V1 packet transport boundary (SIMULATOR-SPECIFIC; carries the EXISTING V1 bytes unchanged).

    python -m medt_sim.hardware.transport list-ports
    python -m medt_sim.hardware.transport send-test --target serial:COM5 --profile legacy16 --count 10 --arm

Evidence levels are kept apart and never promoted:
  intended   a classification produced wire states            (not this module)
  encoded    V1 bytes exist (raw + CRC + COBS)                   (not this module)
  offered    the bytes were handed to this transport
  queued     accepted into the bounded send queue (armed, compatible)
  written    the sender's OS call reported N bytes written (``bytes_written``)
  received / accepted / applied   ONLY a receiver can say this. V1 has no acknowledgment: a successful serial write
             never proves that a physical ESP32 decoded, accepted or applied a packet.

Lifecycle: ``connect`` (exclusive claim of the endpoint; NOTHING is sent) -> ``arm`` (explicit; only now are actuator
packets written) -> ``disarm`` -> ``disconnect`` (bounded join of the writer, close, release). Endpoints are never
probed by transmitting. A packet whose patch count differs from the configured receiver's is refused, never resized.
Disconnecting does NOT stop a physical receiver that retains its last command.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import socket
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Optional

from ..comms import v1

QUEUE_MAX = 64
_claims: dict[str, str] = {}
_claims_lock = threading.Lock()


class TransportError(RuntimeError):
    pass


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds")


def claim(key: str, owner: str) -> None:
    with _claims_lock:
        if key in _claims and _claims[key] != owner:
            raise TransportError(f"{key} is already owned by {_claims[key]} (one owner per endpoint)")
        _claims[key] = owner


def release(key: str, owner: str) -> None:
    with _claims_lock:
        if _claims.get(key) == owner:
            del _claims[key]


def claims() -> dict:
    with _claims_lock:
        return dict(_claims)


# ------------------------------------------------------------------------------------------------ sinks
class Sink:
    kind = "none"
    physical = False
    key = "none"

    def open(self) -> None: ...

    def write(self, data: bytes) -> int:
        return 0

    def close(self) -> None: ...

    def describe(self) -> dict:
        return {"kind": self.kind, "physical": self.physical, "endpoint": self.key}


class NullSink(Sink):
    """Dry run: nothing leaves the process (counts only)."""
    kind = "dry_run"


# Phase 6A.2: explicit, conservative capability policy for pyserial URL handlers (pyserial.readthedocs.io,
# "URL Handlers"). A URL scheme alone never makes an endpoint non-physical. Only these schemes are supported:
#   loop://    in-process loopback, no device behind it                   -> virtual test endpoint (non-physical)
#   socket://  raw TCP; the documented TD-38 TCP class (a bridge re-applies the policy at its port) -> non-physical
#   spy://     a logging WRAPPER around another port, normally a real device -> PHYSICAL (always; never inspected)
# Every other handler (rfc2217://, hwgrep://, alt://, cp2110://, unknown or third-party schemes, anything pyserial
# would treat as a URL) is refused before anything is opened: fail closed.
SERIAL_URL_SCHEMES = {
    "loop": ("serial_loopback_test_endpoint", False),
    "socket": ("serial_url_tcp_endpoint", False),
    "spy": ("serial_spy_wrapped_device", True),
}


def serial_scheme(port: str) -> Optional[str]:
    """The scheme pyserial's ``serial_for_url`` would dispatch on (case-insensitive), or None for a device path."""
    return port.split("://", 1)[0].lower() if "://" in port else None


class SerialSink(Sink):
    """pyserial. A device path / COM port is a PHYSICAL serial endpoint. pyserial URLs are classified by the explicit
    allowlist above (``SERIAL_URL_SCHEMES``); unsupported handlers are refused."""

    def __init__(self, port: str, baud: int = 115200, write_timeout_s: float = 0.2):
        self.port, self.baud, self.write_timeout_s = port, baud, write_timeout_s
        scheme = serial_scheme(port)
        self.url = scheme is not None
        if scheme is None:
            self.kind, self.physical = "serial", True
        elif scheme in SERIAL_URL_SCHEMES:
            self.kind, self.physical = SERIAL_URL_SCHEMES[scheme]
        else:
            raise TransportError(f"unsupported serial URL handler {scheme + '://'!r}: only a device path, loop://, "
                                 "socket:// and spy:// (treated as physical) are supported")
        self.key = f"serial:{port}"
        self.ser = None

    def open(self) -> None:
        try:
            import serial  # pyserial (maintained; requirements.txt)
        except ImportError as e:
            raise TransportError("pyserial is not installed (pip install pyserial)") from e
        try:
            if self.url:
                self.ser = serial.serial_for_url(self.port, baudrate=self.baud, timeout=0,
                                                 write_timeout=self.write_timeout_s)
            else:
                kw = {"exclusive": True} if sys.platform != "win32" else {}  # Windows COM ports are exclusive
                self.ser = serial.Serial(self.port, self.baud, timeout=0, write_timeout=self.write_timeout_s, **kw)
        except (serial.SerialException, OSError, ValueError) as e:
            raise TransportError(f"cannot open {self.port}: {e}") from e

    def write(self, data: bytes) -> int:
        import serial
        try:
            n = self.ser.write(data)
            return len(data) if n is None else int(n)
        except serial.SerialTimeoutException as e:
            raise TimeoutError(f"write timeout after {self.write_timeout_s} s") from e
        except (serial.SerialException, OSError) as e:
            raise TransportError(f"serial write failed: {e}") from e

    def close(self) -> None:
        if self.ser is not None:
            try:
                self.ser.close()
            finally:
                self.ser = None

    def describe(self) -> dict:
        return {**super().describe(), "port": self.port, "baud": self.baud, "write_timeout_s": self.write_timeout_s}


class TcpConnectSink(Sink):
    """Raw V1 bytes over TCP to a listening bridge or virtual receiver endpoint (bench use)."""
    kind = "tcp_connect"

    def __init__(self, host: str, port: int, timeout_s: float = 2.0):
        self.host, self.port, self.timeout_s = host, port, timeout_s
        self.key = f"tcp:{host}:{port}"
        self.sock: Optional[socket.socket] = None

    def open(self) -> None:
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout_s)
            self.sock.settimeout(self.timeout_s)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError as e:
            raise TransportError(f"cannot connect to {self.host}:{self.port}: {e}") from e

    def write(self, data: bytes) -> int:
        try:
            self.sock.sendall(data)
            return len(data)
        except socket.timeout as e:
            raise TimeoutError("tcp send timeout") from e
        except OSError as e:
            raise TransportError(f"tcp send failed: {e}") from e

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None


class TcpListenSink(Sink):
    """Listens for ONE peer (e.g. the host-side serial bridge connecting into a container on a loopback-published
    port). Packets written while no peer is connected are counted as ``no_peer`` and dropped (never buffered)."""
    kind = "tcp_listen"

    def __init__(self, bind: str, port: int, timeout_s: float = 2.0):
        self.bind, self.port, self.timeout_s = bind, port, timeout_s
        self.key = f"tcp-listen:{bind}:{port}"
        self.srv: Optional[socket.socket] = None
        self.peer: Optional[socket.socket] = None
        self.peer_addr = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread: Optional[threading.Thread] = None

    def open(self) -> None:
        try:
            self.srv = socket.create_server((self.bind, self.port))
            self.srv.settimeout(0.2)
        except OSError as e:
            raise TransportError(f"cannot listen on {self.bind}:{self.port}: {e}") from e
        self.thread = threading.Thread(target=self._accept, name="medt-tcp-accept", daemon=True)
        self.thread.start()

    def _accept(self) -> None:
        while not self.stop.is_set():
            try:
                s, addr = self.srv.accept()
            except (socket.timeout, OSError):
                continue
            s.settimeout(self.timeout_s)
            with self.lock:
                if self.peer is not None:
                    s.close()  # exclusive: one peer
                    continue
                self.peer, self.peer_addr = s, addr

    def write(self, data: bytes) -> int:
        with self.lock:
            peer = self.peer
        if peer is None:
            raise ConnectionError("no_peer")
        try:
            peer.sendall(data)
            return len(data)
        except OSError as e:
            with self.lock:
                self.peer = None
            peer.close()
            raise ConnectionError(f"peer lost: {e}") from e

    def close(self) -> None:
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=2)
        with self.lock:
            if self.peer is not None:
                self.peer.close()
                self.peer = None
        if self.srv is not None:
            self.srv.close()
            self.srv = None

    def describe(self) -> dict:
        with self.lock:
            return {**super().describe(), "peer": f"{self.peer_addr[0]}:{self.peer_addr[1]}" if self.peer else None}


_WIN_DEVICES = {"con", "prn", "aux", "nul", "conin$", "conout$"}


def _device_namespace(path: str) -> bool:
    """Names that address a device NAMESPACE rather than a file, whether or not anything exists there yet: POSIX /dev,
    the Windows device namespaces (backslash-backslash-dot and backslash-backslash-question-mark prefixes) and
    reserved Windows device names (COMn, LPTn, CON, NUL, ...)."""
    import re
    norm = path.replace("\\", "/")
    if norm.startswith(("//./", "//?/", "/dev/")):
        return True
    stem = Path(norm).name.split(".")[0].lower().rstrip(":")
    return stem in _WIN_DEVICES or re.fullmatch(r"(com|lpt)\d+", stem) is not None


def _kind(mode: int) -> str:
    import stat
    for test, name in ((stat.S_ISLNK, "symbolic link"), (stat.S_ISDIR, "directory"), (stat.S_ISCHR, "character device"),
                       (stat.S_ISBLK, "block device"), (stat.S_ISFIFO, "named pipe"), (stat.S_ISSOCK, "socket")):
        if test(mode):
            return name
    return "non-regular file"


def admit_capture_path(path: str):
    """Phase 6A.3: THE regular-file admission policy for capture targets (validation only; never opens anything).

    The target is normalised ONCE to an absolute path; that exact string is what is validated and later opened
    (``open_capture``), so validation and opening share one path semantics (``relative/``, ``relative/.``,
    ``a/../b`` and ``.//x//`` all become one name). Returns (absolute path, lstat result or None when it does not
    exist). Refused: device namespaces; symbolic links (refused altogether, also dangling ones); directories,
    character/block devices, named pipes, sockets; and ANY validation error other than "does not exist" (e.g.
    ENOTDIR, ELOOP, EACCES): an ambiguous target is refused, never assumed absent. Nothing is opened, so an invalid
    target is never truncated, created or (for a serial device) reset."""
    import errno
    import os
    import stat
    if not path:
        raise TransportError("empty file target")
    if _device_namespace(path):
        raise TransportError(f"file target {path!r} is a device, not a capture file; use serial:{path} (physical "
                             "arming policy) instead")
    absolute = os.path.abspath(path)
    try:
        st = os.lstat(absolute)
    except OSError as e:
        if e.errno != errno.ENOENT:
            raise TransportError(f"file target {path!r} cannot be validated ({e.strerror or e}); refused") from e
        # absent: admissible only as a new file in an EXISTING directory (a missing-looking path below a regular file
        # or a missing directory is refused, not assumed creatable); it may only be created exclusively by open_capture
        try:
            parent = os.stat(os.path.dirname(absolute))
        except OSError as pe:
            raise TransportError(f"file target {path!r}: its directory cannot be validated ({pe.strerror or pe}); "
                                 "refused") from pe
        if not stat.S_ISDIR(parent.st_mode):
            raise TransportError(f"file target {path!r}: its parent is not a directory; refused")
        return absolute, None
    if not stat.S_ISREG(st.st_mode):
        raise TransportError(f"file target {path!r} is a {_kind(st.st_mode)}, not a regular file; capture targets "
                             "must be regular files (symbolic links are refused)")
    return absolute, st


def open_capture(path: str) -> tuple[int, str]:
    """Open a capture target admitted by ``admit_capture_path`` and prove the descriptor is the validated regular file
    BEFORE any byte is written. New files: O_CREAT|O_EXCL|O_NOFOLLOW (nothing else can be substituted in between).
    Existing files: append only (never truncated), O_NOFOLLOW|O_NONBLOCK|O_NOCTTY, then fstat must show a regular
    file with the same device/inode as validated."""
    import os
    import stat
    absolute, st = admit_capture_path(path)
    flags = (os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NOCTTY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    if st is None:
        flags |= os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(absolute, flags, 0o644)
    except FileExistsError as e:
        raise TransportError(f"file target {path!r} appeared while it was being validated; refused") from e
    except OSError as e:
        raise TransportError(f"cannot open {path!r}: {e.strerror or e}") from e
    try:
        fst = os.fstat(fd)
        same = st is None or (fst.st_dev, fst.st_ino) == (st.st_dev, st.st_ino)
        if not stat.S_ISREG(fst.st_mode) or not same:
            raise TransportError(f"file target {path!r}: the opened descriptor is not the validated regular file "
                                 f"({_kind(fst.st_mode) if not stat.S_ISREG(fst.st_mode) else 'replaced'}); refused")
    except BaseException:
        os.close(fd)
        raise
    return fd, absolute


class FileSink(Sink):
    """Captures the exact V1 byte stream for REPLAY (replay is not live integration). Phase 6A.3: regular files only,
    through ``admit_capture_path`` (at construction, so entry points refuse before running) and ``open_capture``
    (authoritative, descriptor-verified, at open)."""
    kind = "capture_file"

    def __init__(self, path: str):
        self.path, _ = admit_capture_path(path)
        self.key = f"file:{self.path}"
        self.fd: Optional[int] = None

    def open(self) -> None:
        self.fd, self.path = open_capture(self.path)  # the absolute path validated at construction

    def write(self, data: bytes) -> int:
        import os
        return os.write(self.fd, data)

    def close(self) -> None:
        import os
        if self.fd is not None:
            try:
                os.close(self.fd)
            finally:
                self.fd = None

    def describe(self) -> dict:
        return {**super().describe(), "path": self.path}


def parse_target(target: str, baud: int = 115200, write_timeout_s: float = 0.2) -> Sink:
    """serial:<port or pyserial URL> | tcp:<host>:<port> | tcp-listen:<bind>:<port> | file:<path> | none"""
    kind, _, rest = target.partition(":")
    if kind == "serial" and rest:
        return SerialSink(rest, baud, write_timeout_s)
    if kind in ("tcp", "tcp-listen"):
        host, _, port = rest.rpartition(":")
        if not host or not port.isdigit():
            raise ValueError(f"{kind} target needs <host>:<port>, got {rest!r}")
        return TcpConnectSink(host, int(port)) if kind == "tcp" else TcpListenSink(host, int(port))
    if kind == "file" and rest:
        return FileSink(rest)
    if target in ("none", "dry-run"):
        return NullSink()
    raise ValueError(f"unknown transport target {target!r} (serial:PORT | tcp:HOST:PORT | tcp-listen:BIND:PORT | "
                     "file:PATH | none)")


def patch_count(wire: bytes) -> Optional[int]:
    """Patch count from an encoded V1 frame (COBS + 0x00), or None if it cannot be parsed."""
    try:
        raw = v1.cobs_decode(wire[:-1] if wire.endswith(b"\x00") else wire)
        return raw[3] if len(raw) >= 4 else None
    except Exception:
        return None


# ------------------------------------------------------------------------------------------------ arming policy
class ArmRefused(TransportError):
    """Arming refused by the shared physical-output admission policy (nothing was or will be written)."""


SHUTDOWN_ACK_FLAG = "--i-have-verified-output-shutdown"
_OUTPUT_PATCHES = {"legacy_led": 16, "direct_erm": 24, "dual_pca9685": 24}


def arm_admission(sink: Sink, expected_patches: Optional[int], output_profile: Optional[str] = None,
                  shutdown_ack=None) -> dict:
    """Phase 6A.1: the ONE physical-output admission policy. Every supported entry point (the in-app API, send-test,
    the serial bridge and its replay, the deployment runner) arms through ``PacketTransport.arm``, which applies it.

    Output class, from the RESOLVED configuration (the configured output profile when known, else the patch count
    the transport carries, which every frame is checked against):
      * ``led``           legacy_led / 16-patch legacy V1: the legacy LED sketch is the only 16-patch receiver firmware;
      * ``motor_capable`` direct_erm / dual_pca9685 / any 24-patch V1 (every 24-patch receiver is treated as motors);
      * ``unknown``       anything else (no patch count, or a profile that contradicts it): FAIL CLOSED.
    On a physical endpoint (a real serial device, including a pseudo-terminal) a motor-capable output needs the
    user's explicit acknowledgement that an independent shutdown path was verified: exactly the boolean ``True``
    (strings, integers and null are rejected, never coerced). The acknowledgement is the user's statement, not an
    independent electrical verification. Non-physical endpoints (pyserial test URLs, TCP, files) carry no actuator
    themselves; a bridge forwarding to a physical port applies this policy again at its own serial transport."""
    if shutdown_ack is not None and type(shutdown_ack) is not bool:
        raise ArmRefused(f"invalid shutdown acknowledgement {shutdown_ack!r}: only the boolean true is accepted")
    if getattr(sink, "kind", None) == NullSink.kind:  # Phase 6A.2: nothing can be written, so arming is meaningless
        raise ArmRefused("the dry-run target ('none') has no transport and cannot be armed; run without --arm for a "
                         "compute-only run, or choose a real target")
    physical = bool(getattr(sink, "physical", False))
    if output_profile is not None:
        want = _OUTPUT_PATCHES.get(output_profile)
        if want is None or want != expected_patches:
            cls, basis = "unknown", (f"output profile {output_profile!r} does not match the transport's "
                                     f"{expected_patches}-patch frames")
        else:
            cls = "led" if output_profile == "legacy_led" else "motor_capable"
            basis = f"configured output profile {output_profile}"
    elif expected_patches == 16:
        cls, basis = "led", "16-patch legacy V1 (the legacy LED sketch is the only 16-patch receiver firmware)"
    elif expected_patches == 24:
        cls, basis = "motor_capable", "24-patch V1 (treated as a motor-capable receiver)"
    else:
        cls, basis = "unknown", "the transport has no fixed patch count"
    rec = {"output_class": cls, "basis": basis, "physical_endpoint": physical,
           "acknowledgement_required": physical and cls != "led",
           "output_shutdown_acknowledged_by_user": shutdown_ack is True,
           "note": "a user acknowledgement, not an independent electrical verification"}
    if not physical:
        return rec
    if cls == "unknown":
        raise ArmRefused(f"refusing to arm a physical endpoint: output capability cannot be determined ({basis})")
    if cls == "motor_capable" and shutdown_ack is not True:
        raise ArmRefused("refusing to arm a motor-capable output on a physical endpoint without the explicit "
                         f"shutdown-path acknowledgement ({SHUTDOWN_ACK_FLAG} / output_shutdown_verified=true); "
                         "prefer LEDs or a disconnected motor supply")
    return rec


# ------------------------------------------------------------------------------------------------ the boundary
class PacketTransport:
    def __init__(self, sink: Sink, expected_patches: Optional[int], owner: str = "transport",
                 queue_max: int = QUEUE_MAX, join_timeout_s: float = 3.0, output_profile: Optional[str] = None):
        self.sink, self.expected_patches, self.owner = sink, expected_patches, owner
        self.output_profile = output_profile
        self.arm_record: Optional[dict] = None
        self.state = "disconnected"  # disconnected | connected | armed | failed | closing
        self.error: Optional[str] = None
        self.q: deque = deque()
        self.queue_max = queue_max
        self.cv = threading.Condition()
        self.thread: Optional[threading.Thread] = None
        self.join_timeout_s = join_timeout_s
        self.connected_utc: Optional[str] = None
        self.armed_utc: Optional[str] = None
        self.counts = {"offered": 0, "refused_not_armed": 0, "refused_incompatible": 0, "queued": 0,
                       "dropped_queue_full": 0, "written_packets": 0, "bytes_written": 0, "write_timeouts": 0,
                       "write_errors": 0, "no_peer": 0, "short_writes": 0}
        self.last_write_utc: Optional[str] = None
        self.last_error_utc: Optional[str] = None
        self.write_ms_max = 0.0

    # --------------------------------------------------------------- lifecycle
    def connect(self) -> None:
        with self.cv:
            if self.state != "disconnected":
                raise TransportError(f"transport is {self.state}")
            claim(self.sink.key, self.owner)
            try:
                self.sink.open()
            except Exception as e:
                release(self.sink.key, self.owner)
                self.state, self.error, self.last_error_utc = "disconnected", str(e), _now_iso()
                raise
            self.state, self.error, self.connected_utc = "connected", None, _now_iso()
            self.thread = threading.Thread(target=self._writer, name="medt-transport-writer", daemon=True)
            self.thread.start()

    def arm(self, shutdown_ack=None) -> dict:
        """Arm through the shared admission policy (``arm_admission``); refusal leaves the transport connected and
        unarmed (nothing is written)."""
        with self.cv:
            if self.state != "connected":
                raise TransportError(f"cannot arm: transport is {self.state}")
            rec = arm_admission(self.sink, self.expected_patches, self.output_profile, shutdown_ack)
            self.state, self.armed_utc, self.arm_record = "armed", _now_iso(), rec
            return rec

    def disarm(self) -> None:
        with self.cv:
            if self.state == "armed":
                self.state = "connected"
            self.q.clear()  # nothing queued while armed is sent after disarm

    def disconnect(self) -> dict:
        with self.cv:
            if self.state == "disconnected":
                return self.status()
            self.state = "closing"
            self.q.clear()
            self.cv.notify_all()
        t = self.thread
        if t is not None:
            t.join(timeout=self.join_timeout_s)
        alive = t is not None and t.is_alive()
        try:
            self.sink.close()
        finally:
            release(self.sink.key, self.owner)
        with self.cv:
            self.state = "disconnected"
            self.thread = None
            if alive:
                self.error = "writer thread did not exit within the bound (sink closed underneath it)"
        return self.status()

    # --------------------------------------------------------------- data path
    def offer(self, wire: bytes) -> str:
        """Hand one encoded V1 frame to the transport. Returns the disposition (never blocks on I/O)."""
        with self.cv:
            self.counts["offered"] += 1
            if self.state != "armed":
                self.counts["refused_not_armed"] += 1
                return "refused_not_armed"
            n = patch_count(wire)
            if self.expected_patches is not None and n != self.expected_patches:
                self.counts["refused_incompatible"] += 1
                return "refused_incompatible"
            if len(self.q) >= self.queue_max:
                self.q.popleft()
                self.counts["dropped_queue_full"] += 1
            self.q.append(bytes(wire))
            self.counts["queued"] += 1
            self.cv.notify()
            return "queued"

    def flush(self, timeout_s: float = 2.0) -> bool:
        end = time.monotonic() + timeout_s
        with self.cv:
            while self.q and time.monotonic() < end and self.state in ("armed", "connected"):
                self.cv.wait(0.02)
            return not self.q

    def _writer(self) -> None:
        while True:
            with self.cv:
                while not self.q and self.state in ("connected", "armed"):
                    self.cv.wait(0.2)
                if self.state not in ("connected", "armed"):
                    return
                data = self.q.popleft()
                self.cv.notify_all()
            t0 = time.perf_counter()
            try:
                n = self.sink.write(data)
            except TimeoutError as e:
                self._err("write_timeouts", str(e))
                continue
            except ConnectionError as e:
                self._err("no_peer" if str(e) == "no_peer" else "write_errors", str(e), fail=False)
                continue
            except Exception as e:  # device gone: the connection failed; stop writing until reconnected
                self._err("write_errors", str(e), fail=True)
                return
            dt = (time.perf_counter() - t0) * 1e3
            n = max(0, int(n or 0))
            with self.cv:
                self.counts["bytes_written"] += n  # bytes the sink actually reported written
                if n == len(data):  # Phase 6A.2: a written PACKET is a complete, successful write only
                    self.counts["written_packets"] += 1
                    self.last_write_utc = _now_iso()
                else:
                    self.counts["short_writes"] += 1
                    self.error, self.last_error_utc = f"incomplete write: {n} of {len(data)} bytes", _now_iso()
                self.write_ms_max = max(self.write_ms_max, dt)

    def _err(self, key: str, msg: str, fail: bool = False) -> None:
        with self.cv:
            self.counts[key] += 1
            self.error, self.last_error_utc = msg, _now_iso()
            if fail and self.state in ("connected", "armed"):
                self.state = "failed"
                self.q.clear()

    def status(self) -> dict:
        with self.cv:
            return {"state": self.state, "error": self.error, "last_error_utc": self.last_error_utc,
                    "sink": self.sink.describe(), "expected_patches": self.expected_patches,
                    "output_profile": self.output_profile, "arm_admission": self.arm_record,
                    "connected_utc": self.connected_utc, "armed_utc": self.armed_utc,
                    "last_write_utc": self.last_write_utc, "queue_depth": len(self.q), "queue_max": self.queue_max,
                    "write_ms_max": round(self.write_ms_max, 3), "counts": dict(self.counts),
                    "evidence": "bytes_written = the sender's OS write calls. V1 has no acknowledgment: this is NOT "
                                "evidence that a receiver decoded, accepted or applied any packet."}


# ------------------------------------------------------------------------------------------------ CLI
def list_ports() -> list[dict]:
    """Enumerates serial devices WITHOUT opening them or sending anything."""
    try:
        from serial.tools import list_ports as lp
    except ImportError:
        return []
    return [{"device": p.device, "description": p.description, "hwid": p.hwid,
             "vid": p.vid, "pid": p.pid, "manufacturer": p.manufacturer} for p in lp.comports()]


def test_frames(profile: str, count: int) -> list[bytes]:
    """Bench test frames: every patch carries the same LEGACY-VALID state, cycling through the nine states. These are
    ordinary V1 frames (no special 'all off' packet exists; legacy state 0 is NOT off)."""
    n = 16 if profile == "legacy16" else 24
    out = []
    for k in range(count):
        s = v1.LEGACY_VALID_STATES[k % len(v1.LEGACY_VALID_STATES)]
        out.append(v1.build_packet(k & 0xFFFF, [s] * n))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m medt_sim.hardware.transport")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list-ports", help="list serial devices (nothing is opened or sent)")
    t = sub.add_parser("send-test", help="send a few V1 test frames (requires --arm)")
    t.add_argument("--target", required=True, help="serial:PORT | tcp:HOST:PORT | file:PATH | serial:loop://")
    t.add_argument("--profile", choices=["legacy16", "experimental24"], default="legacy16")
    t.add_argument("--baud", type=int, default=115200)
    t.add_argument("--count", type=int, default=9)
    t.add_argument("--interval-s", type=float, default=0.5)
    t.add_argument("--arm", action="store_true", help="actually transmit (without it nothing is sent)")
    t.add_argument(SHUTDOWN_ACK_FLAG, dest="shutdown_ok", action="store_true",
                   help="required with --arm for 24-patch (motor-capable) frames on a physical serial port")
    a = ap.parse_args(argv)
    if a.cmd == "list-ports":
        print(json.dumps(list_ports(), indent=1))
        return 0
    if not 1 <= a.count <= 1000:
        ap.error("--count must be 1..1000")
    try:
        sink = parse_target(a.target, a.baud)
    except (TransportError, ValueError) as e:  # e.g. an unsupported serial URL handler: refused, nothing opened
        print(json.dumps({"connected": False, "refused": str(e)}))
        return 3
    tr = PacketTransport(sink, 16 if a.profile == "legacy16" else 24, owner="send-test")
    try:
        tr.connect()
    except TransportError as e:
        print(json.dumps({"connected": False, "error": str(e)}))
        return 2
    try:
        if a.arm:
            try:
                tr.arm(True if a.shutdown_ok else None)
            except ArmRefused as e:
                st = tr.disconnect()
                print(json.dumps({**st, "refused": str(e)}, indent=1))
                return 3
        else:
            print("not armed: connected, nothing will be sent (add --arm)", file=sys.stderr)
        for f in test_frames(a.profile, a.count):
            print(f"{tr.offer(f):<20} {f.hex()}", file=sys.stderr)
            time.sleep(a.interval_s)
        tr.flush()
    finally:
        st = tr.disconnect()
    print(json.dumps(st, indent=1))
    return 0 if st["counts"]["write_errors"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
