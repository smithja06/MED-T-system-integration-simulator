"""Phase 6A headless deployment runner: the PRODUCTION pipeline in real time, writing actual V1 bytes to a transport.

    python -m medt_sim.hardware.deploy --target serial:/dev/ttyUSB0 --profile legacy16 --duration-s 60 --arm
    python -m medt_sim.hardware.deploy --hardware-config hw.json --target tcp:192.168.1.20:9750 --arm
    python -m medt_sim.hardware.deploy --target file:capture.v1 --source video --video clip.mp4 --arm   # replay capture

Reuses the Mode B ``Workload`` in ``realtime`` mode (source -> preprocessing -> Canny + DIS -> aggregation ->
normalization -> classification -> export -> V1). Nothing is re-implemented. Prepared packets go to a send scheduler
with the comms runtime's semantics (each tick at ``send_hz`` sends the newest actionable packet once if it is new;
superseded packets are counted, nothing is re-sent as fresh), then to the transport boundary (``transport.py``).

Safety: without ``--arm`` the transport is connected but nothing is sent. Motor output profiles on a physical
receiver also need ``--i-have-verified-output-shutdown`` (an independently verified output-disable path). There is
no V1 "all off" packet, legacy state 0 is not off, and stopping this runner does not stop a receiver that keeps its
last command. No dashboard, native firmware host or Docker is needed on the device.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from .transport import SHUTDOWN_ACK_FLAG, ArmRefused, PacketTransport, TransportError, arm_admission, parse_target

SCHEMA = "medt-sim/deployment-run/1"


class SendScheduler:
    """Latest-valid send ticks (the comms runtime's policy) in front of the transport."""

    def __init__(self, transport: PacketTransport, send_hz: float):
        self.tr, self.period = transport, 1.0 / send_hz
        self.lock = threading.Lock()
        self.pending: Optional[bytes] = None
        self.counts = {"prepared": 0, "superseded_unsent": 0, "ticks": 0, "sent_to_transport": 0, "no_new_packet_ticks": 0}
        self.dispositions: dict[str, int] = {}
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="medt-send-ticks", daemon=True)

    def __call__(self, wire: bytes, frame_id: int) -> None:
        with self.lock:
            self.counts["prepared"] += 1
            if self.pending is not None:
                self.counts["superseded_unsent"] += 1
            self.pending = wire

    def _run(self) -> None:
        nxt = time.perf_counter()
        while not self.stop.is_set():
            nxt += self.period
            self.stop.wait(max(0.0, nxt - time.perf_counter()))
            with self.lock:
                wire, self.pending = self.pending, None
                self.counts["ticks"] += 1
                if wire is None:
                    self.counts["no_new_packet_ticks"] += 1
                    continue
                self.counts["sent_to_transport"] += 1
            d = self.tr.offer(wire)
            with self.lock:
                self.dispositions[d] = self.dispositions.get(d, 0) + 1

    def start(self) -> None:
        self.thread.start()

    def close(self) -> dict:
        self.stop.set()
        if self.thread.ident is not None:  # never started when arming was refused
            self.thread.join(timeout=2)
        with self.lock:
            return {**self.counts, "dispositions": dict(self.dispositions), "send_hz": 1.0 / self.period}


def detect() -> dict:
    """Lightweight identity of the executing device (full checks: ``python -m medt_sim.hardware.preflight``)."""
    model = None
    for p in ("/proc/device-tree/model", "/sys/firmware/devicetree/base/model"):
        try:
            model = Path(p).read_bytes().rstrip(b"\x00").decode(errors="replace")
            break
        except OSError:
            continue
    return {"machine": platform.machine(), "platform": platform.platform(), "python": platform.python_version(),
            "raspberry_pi_model": model, "in_container": Path("/.dockerenv").exists()}


def build(a) -> tuple:
    from ..perf.embedded import EmbeddedSpec
    from .profiles import FIRMWARE, HardwareConfig
    hw = HardwareConfig.model_validate_json(Path(a.hardware_config).read_text(encoding="utf-8")) \
        if a.hardware_config else None
    profile = hw.tactile_profile if hw else a.profile
    if hw and a.profile and a.profile != profile:
        raise SystemExit(f"--profile {a.profile} contradicts the hardware configuration's output ({profile})")
    profile = profile or "legacy16"
    expected = 16 if profile == "legacy16" else 24
    if hw and hw.receiver_mode == "physical_esp32" and FIRMWARE[hw.receiver_firmware]["patches"] != expected:
        raise SystemExit("receiver firmware and output profile disagree on the patch count")
    spec = EmbeddedSpec(name=a.name, mode="realtime", profile=profile, strategy=a.strategy, source=a.source,
                        video=a.video, webcam_device=a.webcam_device, scene=a.scene, width=a.width, height=a.height,
                        fps=a.fps, warmup_s=0, measure_s=a.duration_s, max_duration_s=a.duration_s + 30,
                        cv_threads=(hw.resources.cv_threads if hw else None) or a.cv_threads,
                        instrumentation="reduced", trace_frames=0, packets_keep=16,
                        hardware={"config": hw.model_dump(mode="json"), **hw.describe()} if hw else None)
    return hw, spec, expected


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m medt_sim.hardware.deploy", description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", required=True, help="serial:PORT | tcp:HOST:PORT | tcp-listen:BIND:PORT | file:PATH | none")
    ap.add_argument("--hardware-config", help="saved HardwareConfig JSON (profile, threads, receiver firmware)")
    ap.add_argument("--profile", choices=["legacy16", "experimental24"], default=None)
    ap.add_argument("--strategy", default="combined_table",
                    choices=["combined_table", "combined_weighted", "edge_only", "motion_only"])
    ap.add_argument("--source", choices=["synthetic", "video", "webcam"], default="synthetic")
    ap.add_argument("--video", help="file name in MEDT_SIM_MEDIA_DIR (source video)")
    ap.add_argument("--webcam-device", type=int, default=0)
    ap.add_argument("--scene", default="translating_object",
                    choices=["uniform", "static_shapes", "translating_object", "global_translation"])
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--fps", type=float, default=30.0)
    ap.add_argument("--duration-s", type=float, default=60.0, help="bounded run (max 3600 s; restart for longer)")
    ap.add_argument("--send-hz", type=float, default=20.0, help="send ticks (the comms runtime default, 20 Hz)")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--cv-threads", type=int, default=None)
    ap.add_argument("--name", default="deployment")
    ap.add_argument("--arm", action="store_true", help="transmit actuator packets (otherwise connect only)")
    ap.add_argument("--i-have-verified-output-shutdown", dest="shutdown_ok", action="store_true",
                    help="required to arm a motor output profile on a physical receiver")
    ap.add_argument("--wait-peer-s", type=float, default=30.0,
                    help="tcp-listen targets: wait up to this long for the peer before the workload starts (0 = no)")
    ap.add_argument("--out", help="write the JSON result here")
    a = ap.parse_args(argv)
    if not 0 < a.duration_s <= 3600 or not 0.5 <= a.send_hz <= 60:
        ap.error("--duration-s must be in (0, 3600] and --send-hz in [0.5, 60]")
    from ..perf.embedded import CancelSignal, Workload, _watch_signal_receipt
    if a.arm and a.target in ("none", "dry-run"):  # Phase 6A.2: contradictory; rejected before anything runs
        ap.error("--target none is a compute-only dry run and cannot be armed: nothing would be written. Drop --arm "
                 "for a compute-only run, or choose a real target (serial:, tcp:, tcp-listen:, file:)")
    hw, spec, expected = build(a)
    try:
        sink = parse_target(a.target, hw.serial.baud if hw else a.baud, hw.serial.write_timeout_s if hw else 0.2)
    except (TransportError, ValueError) as e:  # e.g. an unsupported serial URL handler: refused, nothing opened
        ap.error(str(e))
    output_profile = hw.output if hw else None  # profile-only: the policy classifies by patch count (24 = motors)
    ack = True if a.shutdown_ok else None
    if a.arm:
        try:  # the shared policy, checked before anything is opened (PacketTransport.arm applies it again)
            arm_admission(sink, expected, output_profile, ack)
        except ArmRefused as e:
            ap.error(f"{e} (see docs/physical-deployment.md, safety)")
    tr = PacketTransport(sink, expected, owner=f"deploy:{os.getpid()}", output_profile=output_profile)
    result: dict = {"schema": SCHEMA, "target": a.target, "armed_requested": a.arm, "device": detect(),
                    "safety": ["V1 has no acknowledgment: bytes written are not proof of reception or application",
                               "no V1 all-off packet exists; legacy state 0 is not off",
                               "stopping this runner does not stop a receiver that keeps its last command"]}
    try:
        tr.connect()
    except TransportError as e:
        result.update(status="failed", reason=f"transport: {e}", transport=tr.status(),
                      deployment={"compute": None, "transport": "connection_failed", "overall": "failed",
                                  "reason": f"transport: {e}"})
        _write(a.out, result)
        return 1
    sched = SendScheduler(tr, a.send_hz)
    cancel = CancelSignal()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: cancel.set())
    _watch_signal_receipt(cancel)
    try:
        if getattr(tr.sink, "kind", None) == "tcp_listen" and a.wait_peer_s > 0:
            # a listening runner (e.g. in a container) waits for its bridge before the workload starts, so start-up
            # packets are not dropped as no_peer; bounded, and cancellable
            end = time.monotonic() + a.wait_peer_s
            while tr.sink.peer is None and not cancel.is_set() and time.monotonic() < end:
                time.sleep(0.05)
            result["peer_wait"] = {"waited_s": round(a.wait_peer_s - max(0.0, end - time.monotonic()), 2),
                                   "peer": tr.sink.describe().get("peer")}
            print(f"[deploy] peer: {result['peer_wait']['peer'] or 'none (packets will count as no_peer)'}",
                  file=sys.stderr, flush=True)
        if a.arm:
            result["arm_admission"] = tr.arm(ack)  # the shared policy again, at the transport (refusal: nothing runs)
        else:
            print("[deploy] connected but NOT armed: nothing will be sent (add --arm)", file=sys.stderr)
        sched.start()
        res = Workload(spec, cancel, sink=sched).run()
    except ArmRefused as e:
        res = {"status": "failed", "reason": f"arming refused: {e}"}
    finally:
        sched_report = sched.close()
        tr.flush(1.0)  # packets already queued while armed are written, then output is disarmed
        tr.disarm()
        status = tr.disconnect()
    res.pop("trace", None)
    dep = outcome(res, status, a.arm, sched_report)
    result.update(status=dep["overall"], reason=dep["reason"], deployment=dep, workload=res, scheduler=sched_report,
                  transport=status, hardware=spec.hardware,
                  # top-level copies for the Phase 5B container controller's limit verification
                  cgroup_start=res.get("cgroup_start"), cgroup_end=res.get("cgroup_end"))
    _write(a.out, result)
    c = status["counts"]
    print(f"[deploy] {dep['overall']} (compute {dep['compute']}, transport {dep['transport']}): "
          f"prepared={sched_report['prepared']} offered={c['offered']} "
          f"written={c['written_packets']} ({c['bytes_written']} B) errors={c['write_errors']} "
          f"timeouts={c['write_timeouts']} refused_incompatible={c['refused_incompatible']} "
          f"state={status['state']} error={status['error']}", file=sys.stderr)
    return 0 if dep["overall"] in ("completed", "cancelled") else 1


def outcome(res: dict, status: dict, armed: bool, sched: dict) -> dict:
    """Phase 6A.1: the deployment outcome from the COMPUTE outcome (the Mode B workload's own terminal outcome,
    unchanged) and the TRANSPORT outcome (sender-side write evidence only; no receiver confirmation exists).

    * not armed (incl. ``--target none``): an explicit compute-only run; nothing was required to be transmitted;
    * armed: delivery to the selected transport is required. It failed if the transport reported an error (no peer,
      write error / timeout, device lost) or nothing was written although packets were sent to it.
    Overall = the compute outcome unless delivery failed, in which case the deployment failed (a completed
    computation is not a successful deployment when its packets did not leave)."""
    compute = res.get("status")
    c = status["counts"]
    sent = sched.get("sent_to_transport", 0)
    if not armed:
        tr_out, tr_reason = "not_required (compute-only: not armed)", None
    elif status.get("error") or c["write_errors"] or c["write_timeouts"] or c.get("short_writes"):
        tr_out = "failed"
        tr_reason = (f"transport: {status.get('error') or 'write errors'} (written {c['written_packets']} of {sent} "
                     f"sent; no_peer {c['no_peer']}, errors {c['write_errors']}, timeouts {c['write_timeouts']})")
    elif c["written_packets"] == 0 and sent > 0:
        tr_out, tr_reason = "failed", "transport: no packet was written although packets were sent to it"
    else:
        tr_out, tr_reason = "written (sender side only; no receiver acknowledgment exists)", None
    if tr_out == "failed" and compute in ("completed", "cancelled", "incomplete"):
        overall, reason = "failed", tr_reason
    else:
        overall, reason = compute, res.get("reason") or tr_reason
    return {"compute": compute, "transport": tr_out, "overall": overall, "reason": reason}


def _write(out: Optional[str], result: dict) -> None:
    text = json.dumps(result, indent=1, default=str)
    if out:
        tmp = Path(out).with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, out)
    else:
        print(text)


if __name__ == "__main__":
    sys.exit(main())
