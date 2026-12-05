"""Phase 6A host-side byte bridges (bench tools; run on the HOST, never inside the application container).

Serial bridge (Docker compute -> physical ESP32; Docker Desktop on Windows cannot pass USB serial through)::

    python -m medt_sim.hardware.bridge serial --connect 127.0.0.1:9750 --serial COM5 --profile legacy16 --arm

  The containerised deployment runner listens on a loopback-published port (``tcp-listen``); this bridge connects to
  it and forwards the EXACT bytes to the serial port. Frames are only split at the V1 delimiter (0x00) for bounded
  buffering and the patch-count check; nothing is decoded and re-encoded. The serial port is owned exclusively.

  Phase 6A.1: the bridge arms through the shared physical-output admission policy (``transport.arm_admission``),
  whatever its producer did: 24-patch (motor-capable) frames on a physical port need ``--i-have-verified-output-shutdown``
  as well as ``--arm`` (refusal: exit 3, nothing written). ``--replay capture.v1`` writes a captured stream to the port
  under the same policy (labelled replay, not live integration; paced by ``--replay-hz``).

Virtual receiver endpoint (physical Pi compute -> the existing virtual receiver on a desktop)::

    python -m medt_sim.hardware.bridge receiver --listen 127.0.0.1:9750 --profile legacy16
    python -m medt_sim.hardware.bridge receiver --replay capture.v1 --profile experimental24     # REPLAY, labelled

  Bytes from one TCP peer feed the existing receivers: ``Experimental24Receiver`` (Python) or the native legacy
  firmware host (the unchanged sketch). Receiver time is WALL-CLOCK arrival time at this endpoint (bench bridge), not
  the virtual UART model of the integrated runtime. Use ``--bind-lan`` explicitly to listen beyond loopback.
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from ..comms import v1
from .transport import SHUTDOWN_ACK_FLAG, ArmRefused, PacketTransport, TransportError, parse_target

MAX_FRAME = 64  # bytes without a delimiter before the partial frame is discarded (V1 frames are <= 19 bytes)


class FrameSplitter:
    """Splits a byte stream at 0x00 WITHOUT decoding; bounded."""

    def __init__(self, max_frame: int = MAX_FRAME):
        self.buf = bytearray()
        self.max = max_frame
        self.overflows = 0

    def feed(self, data: bytes) -> list[bytes]:
        out = []
        for b in data:
            self.buf.append(b)
            if b == 0:
                out.append(bytes(self.buf))
                self.buf.clear()
            elif len(self.buf) > self.max:
                self.buf.clear()
                self.overflows += 1
        return out


def _peer(connect: Optional[str], listen: Optional[str], stop: threading.Event, timeout_s: float = 30.0):
    if connect:
        host, _, port = connect.rpartition(":")
        end = time.monotonic() + timeout_s
        while not stop.is_set():
            try:
                s = socket.create_connection((host, int(port)), timeout=2)
                return s, f"{host}:{port}"
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.5)
        return None, None
    host, _, port = listen.rpartition(":")
    srv = socket.create_server((host, int(port)))
    srv.settimeout(0.5)
    print(f"[bridge] listening on {host}:{port}", file=sys.stderr, flush=True)
    try:
        while not stop.is_set():
            try:
                s, addr = srv.accept()
                return s, f"{addr[0]}:{addr[1]}"
            except socket.timeout:
                continue
    finally:
        srv.close()
    return None, None


def run_serial(a, stop: threading.Event) -> dict:
    """Forward V1 bytes to a serial port. The bridge does not trust the producer: it arms through the same shared
    admission policy as every other entry point (motor-capable 24-patch frames on a physical port need the explicit
    shutdown acknowledgement), and every frame is checked against the declared patch count. The reported transport
    status is always the final one (after disarm and disconnect)."""
    expected = 16 if a.profile == "legacy16" else 24
    tr = PacketTransport(parse_target(f"serial:{a.serial}", a.baud), expected, owner="bridge")
    tr.connect()
    split = FrameSplitter()
    rx = {"bytes_in": 0, "frames_in": 0, "peer": None}
    out: dict = {}
    try:
        if a.arm:
            try:
                tr.arm(True if getattr(a, "shutdown_ok", False) else None)
            except ArmRefused as e:
                out["refused"] = str(e)
        else:
            print("[bridge] serial connected but NOT armed: frames are counted, not written (add --arm)",
                  file=sys.stderr)
        if "refused" not in out:
            if getattr(a, "replay", None):
                _replay_to_serial(a, stop, tr, split, rx)
            else:
                _forward_peer(a, stop, tr, split, rx)
    finally:
        tr.disarm()
        st = tr.disconnect()
    rx["overflows"] = split.overflows
    return {**out, "rx": rx, "transport": st}


def _replay_to_serial(a, stop, tr, split, rx) -> None:
    """A captured V1 byte stream (labelled replay) to the serial port, under the same admission policy."""
    rx["peer"] = f"replay:{a.replay}"
    rx["mode"] = "replay (NOT live integration)"
    gap = 1.0 / a.replay_hz if getattr(a, "replay_hz", 0) else 0.0
    for frame in split.feed(Path(a.replay).read_bytes()):
        if stop.is_set():
            break
        rx["frames_in"] += 1
        rx["bytes_in"] += len(frame)
        tr.offer(frame)
        tr.flush(1.0)
        if gap:
            time.sleep(gap)
    tr.flush(1.0)


def _forward_peer(a, stop, tr, split, rx) -> None:
    sock, rx["peer"] = _peer(a.connect, a.listen, stop)
    if sock is None:
        return
    sock.settimeout(0.5)
    print(f"[bridge] peer {rx['peer']} -> {a.serial}", file=sys.stderr, flush=True)
    end = time.monotonic() + a.duration_s if a.duration_s else None
    retry_until = time.monotonic() + 30.0
    rx["reconnects"] = 0
    while not stop.is_set() and (end is None or time.monotonic() < end):
        try:
            data = sock.recv(4096)
        except socket.timeout:
            continue
        if not data:
            # A port proxy (Docker Desktop) accepts before the container listens and then closes: when the peer
            # closes before sending anything, reconnect (bounded) instead of ending the session.
            if a.connect and rx["bytes_in"] == 0 and time.monotonic() < retry_until:
                sock.close()
                time.sleep(0.5)
                sock, rx["peer"] = _peer(a.connect, None, stop, max(1.0, retry_until - time.monotonic()))
                if sock is None:
                    return
                sock.settimeout(0.5)
                rx["reconnects"] += 1
                continue
            break
        rx["bytes_in"] += len(data)
        for frame in split.feed(data):
            rx["frames_in"] += 1
            tr.offer(frame)  # the exact received bytes
        if tr.state == "failed":
            break
    sock.close()
    tr.flush(1.0)


class VirtualReceiver:
    """Wraps the EXISTING receivers for wall-clock bench delivery."""

    def __init__(self, profile: str):
        self.profile = profile
        self.t0 = time.perf_counter_ns()
        self.counts = {"bytes": 0, "frames_accepted": 0, "frames_rejected": 0}
        self.reasons: dict[str, int] = {}
        self.host = None
        if profile == "experimental24":
            from ..comms.receivers import Experimental24Receiver
            self.rx = Experimental24Receiver()
        else:
            from ..comms.native_host import NativeFirmwareHost, find_executable
            from ..comms.receivers import NativeLegacyReceiver
            exe, why = find_executable()
            if exe is None:
                raise RuntimeError(f"native firmware host unavailable: {why} (python scripts/build_native.py)")
            self.host = NativeFirmwareHost(exe, owner="bench-endpoint")
            self.host.start()
            self.rx = NativeLegacyReceiver(self.host)

    def now_us(self) -> int:
        return (time.perf_counter_ns() - self.t0) // 1000

    def feed(self, data: bytes) -> None:
        t = self.now_us()
        self.counts["bytes"] += len(data)
        if self.profile == "experimental24":
            verdicts = self.rx.deliver(data, t)
        else:
            byte_us = v1.serialization_us(1, 115200)
            verdicts = self.rx.deliver(data, t, byte_us, t + byte_us * len(data))
            self.rx.run_until(int(t + byte_us * len(data)) + 1000)
        for vd in verdicts:
            self.counts["frames_accepted" if vd.accepted else "frames_rejected"] += 1
            if not vd.accepted:
                self.reasons[vd.reason or "?"] = self.reasons.get(vd.reason or "?", 0) + 1

    def snapshot(self) -> dict:
        snap = self.rx.snapshot()
        basis = "receiver (exact)" if self.profile == "experimental24" else \
            "firmware-observed state; rejection reasons host-inferred"
        return {"profile": self.profile, "counts": dict(self.counts), "rejections": dict(self.reasons),
                "evidence": basis, "state": {k: snap[k] for k in ("states", "depth", "blink", "led_on") if snap and k in snap}}

    def close(self) -> None:
        if self.host is not None:
            self.host.close()


def run_receiver(a, stop: threading.Event) -> dict:
    vr = VirtualReceiver(a.profile)
    try:
        if a.replay:
            data = Path(a.replay).read_bytes()
            for frame in FrameSplitter().feed(data):
                vr.feed(frame)
            return {"mode": "replay (NOT live integration)", "source": a.replay, "receiver": vr.snapshot()}
        sock, peer = _peer(None, a.listen, stop)
        if sock is None:
            return {"mode": "live bench endpoint", "peer": None, "receiver": vr.snapshot()}
        sock.settimeout(0.5)
        last = time.monotonic()
        while not stop.is_set():
            try:
                data = sock.recv(4096)
            except socket.timeout:
                data = b""
            else:
                if not data:
                    break
            if data:
                vr.feed(data)
            if time.monotonic() - last >= a.report_s:
                last = time.monotonic()
                print(json.dumps(vr.snapshot()), file=sys.stderr, flush=True)
        sock.close()
        return {"mode": "live bench endpoint (wall-clock arrival, not the virtual UART)", "peer": peer,
                "receiver": vr.snapshot()}
    finally:
        vr.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m medt_sim.hardware.bridge")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serial", help="TCP peer (or a capture file) -> physical serial port (verbatim bytes)")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--connect", help="HOST:PORT of a tcp-listen deployment runner (e.g. a container)")
    g.add_argument("--listen", help="BIND:PORT to accept one runner (loopback unless --bind-lan)")
    g.add_argument("--replay", help="captured V1 byte stream to write to the serial port (labelled replay)")
    s.add_argument("--replay-hz", type=float, default=20.0, help="replay frame rate (0 = as fast as possible)")
    s.add_argument(SHUTDOWN_ACK_FLAG, dest="shutdown_ok", action="store_true",
                   help="required with --arm for 24-patch (motor-capable) frames on a physical serial port")
    s.add_argument("--serial", required=True)
    s.add_argument("--baud", type=int, default=115200)
    s.add_argument("--profile", choices=["legacy16", "experimental24"], default="legacy16")
    s.add_argument("--arm", action="store_true")
    s.add_argument("--duration-s", type=float, default=0, help="0 = until the peer disconnects or Ctrl+C")
    s.add_argument("--bind-lan", action="store_true")
    r = sub.add_parser("receiver", help="TCP peer (or a capture file) -> the existing virtual receiver")
    r.add_argument("--listen", default="127.0.0.1:9750")
    r.add_argument("--replay", help="captured V1 byte stream (file: target of the deployment runner)")
    r.add_argument("--profile", choices=["legacy16", "experimental24"], default="legacy16")
    r.add_argument("--report-s", type=float, default=2.0)
    r.add_argument("--bind-lan", action="store_true")
    a = ap.parse_args(argv)
    listen = getattr(a, "listen", None)
    if listen and not a.bind_lan and listen.rpartition(":")[0] not in ("127.0.0.1", "localhost", "::1"):
        ap.error("listening beyond loopback needs --bind-lan (the bench network must be trusted)")
    stop = threading.Event()
    try:
        out = run_serial(a, stop) if a.cmd == "serial" else run_receiver(a, stop)
    except KeyboardInterrupt:
        stop.set()
        out = {"interrupted": True}
    except (TransportError, OSError, RuntimeError) as e:
        out = {"error": str(e)}
    print(json.dumps(out, indent=1, default=str))
    return 1 if "error" in out else 3 if "refused" in out else 0


if __name__ == "__main__":
    sys.exit(main())
