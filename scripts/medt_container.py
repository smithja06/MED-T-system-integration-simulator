"""Phase 5B host-side launcher for constrained container experiments (fixed profiles; no general Docker API).

Run on the HOST (Windows or Linux) with the Docker CLI available. Never mounts the Docker socket into a container.

    python scripts/medt_container.py env
    python scripts/medt_container.py verify --profile severe            # CPU throttling + memory-limit demonstration
    python scripts/medt_container.py embedded --profile cm4_budget --mode throughput --measure-frames 600
    python scripts/medt_container.py embedded --profile reduced --mode realtime --measure-s 20 --process-width 640
    python scripts/medt_container.py simulator --profile cm4_ceiling --measure-s 20      # Mode A (complete simulator)
    python scripts/medt_container.py endurance --profile severe --receiver-profile legacy16 --packets 20000
    python scripts/medt_container.py embedded --profile custom --cpus 3 --memory-mib 600 --name trial
    python scripts/medt_container.py embedded --local --mode throughput          # native desktop baseline

Phase 6A (hardware configurations; limits derived from the saved HardwareConfig and verified as before):

    python scripts/medt_container.py embedded --hardware-config hw.json --mode throughput --measure-frames 600
    python scripts/medt_container.py simulator --hardware-config hw.json --measure-s 20
    python scripts/medt_container.py deploy --hardware-config hw.json --port 9750 --duration-s 60 [--arm]
        (then on the host: python -m medt_sim.hardware.bridge serial --connect 127.0.0.1:9750 --serial COM5 --arm)

ADR-0017 (the dashboard starts this launcher for embedded runs; also usable by hand):

    python scripts/medt_container.py embedded --profile cm4_budget --frame-log true --interval 0.25 --progress-json

    --progress-json   one "MEDT_PROGRESS {json}" line per phase change and per second while running (stdout)
    --control-stdin   a "cancel" line, or end of input, cancels the run (the container is stopped and removed)
    --out-root DIR    where run directories are created (default results/constrained)

Results: results/constrained/<id>/record.json (gitignored). Load them in the Performance Laboratory
("Constrained runs"). Exit code 0 when the experiment record was written (whatever the experiment outcome).
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
import typing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from medt_sim.perf import container as C  # noqa: E402
from medt_sim.perf.embedded import EmbeddedSpec  # noqa: E402
from medt_sim.hardware.profiles import HardwareConfig  # noqa: E402

OUT = ROOT / "results" / "constrained"


def _hardware(a) -> "HardwareConfig | None":
    if not getattr(a, "hardware_config", None):
        return None
    return HardwareConfig.model_validate_json(Path(a.hardware_config).read_text(encoding="utf-8"))


def _profile(a, api, hw=None):
    vm = api.get("/info")
    if hw is None:
        return C.resolve_profile(a.profile, a.cpus, a.memory_mib, a.cpuset, vm)
    if a.profile != "desktop" or a.cpus is not None or a.memory_mib is not None or a.cpuset:
        raise SystemExit("--hardware-config defines the limits: do not combine it with --profile/--cpus/--memory-mib/"
                         "--cpuset")
    if hw.resources.swap != "disabled":
        raise SystemExit("constrained runs disable swap (verified); the configuration asks for swap 'host_default'")
    d = hw.docker_profile()
    p = C.resolve_profile("custom", d["cpus"], d["memory_mib"], d["cpuset"], vm)
    p["label"] = f"{hw.name} [hardware {hw.config_id()}] ({d['cpus']:g} CPU quota, {d['memory_mib']} MiB budget)"
    p["hardware_config_id"] = hw.config_id()
    return p


def _spec_value(field: str, val: str):
    """A command-line value for an EmbeddedSpec field. Text fields (video file name, scene, ...) stay text even when
    they look like numbers (a video named '2024clip.mp4'); other fields are parsed as JSON literals."""
    ann = EmbeddedSpec.model_fields[field].annotation
    if ann is str or str in typing.get_args(ann) or typing.get_origin(ann) is typing.Literal:
        return val
    return json.loads(val) if val[:1] in "0123456789-[{" or val in ("true", "false", "null") else val


def _hw_block(hw) -> dict:
    return {"config": hw.model_dump(mode="json"), **hw.describe(),
            "note": "Nominal module and requested budget; the verified limits are in this record. A CPU quota on "
                    "this host does not reproduce the module's processor speed."}


def _progress_printer(enabled: bool):
    if not enabled:
        return None

    def emit(ev: dict) -> None:
        print("MEDT_PROGRESS " + json.dumps(ev, default=str), flush=True)
    return emit


def _control_stdin(cancel_evt) -> None:
    """ADR-0017: the parent controls the run over stdin: 'cancel', or end of input (the parent exited), cancels."""
    def watch():
        for line in sys.stdin:
            if line.strip() == "cancel":
                break
        print("[controller] cancel requested on stdin", file=sys.stderr, flush=True)
        cancel_evt.set()
    threading.Thread(target=watch, name="control-stdin", daemon=True).start()


def _run(r, control_stdin: bool = False) -> dict:
    def on_int(*_):
        print("[controller] cancelling (docker stop) ...", file=sys.stderr)
        r.cancel_evt.set()
    signal.signal(signal.SIGINT, on_int)
    if control_stdin:
        _control_stdin(r.cancel_evt)
    if isinstance(r, C.LocalRun):
        return r.run()
    rec = r.run()
    v = rec.get("verification") or {}
    w = (rec.get("resources") or {}).get("measurement_window") or {}
    print(json.dumps({"id": rec["id"], "status": rec["status"], "reason": rec["reason"],
                      "limits_verified": v.get("valid"), "flags": rec["resource_flags"],
                      "window": {k: w.get(k) for k in ("cpu_equivalents", "cpu_fraction_of_quota", "throttled_fraction",
                                                       "memory_current_max_mib", "anon_max_mib")},
                      "memory_peak_mib_kernel": rec["resources"]["memory_peak_mib_kernel"],
                      "cleanup": rec.get("cleanup"), "record": str(r.dir / "record.json")}, indent=1))
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="medt_container", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("env")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--profile", default="desktop", help=f"{sorted(C.PROFILES)} or custom")
    common.add_argument("--cpus", type=float)
    common.add_argument("--memory-mib", type=int)
    common.add_argument("--cpuset", help="optional CPU affinity (distinct from the CPU quota)")
    common.add_argument("--image", default=C.IMAGE)
    common.add_argument("--platform", help="e.g. linux/arm64 (emulated on x86-64 hosts)")
    common.add_argument("--name", default=None)
    common.add_argument("--interval", type=float, default=1.0, help="external sampling interval (s)")
    common.add_argument("--deadline-s", type=float, default=1200.0)
    common.add_argument("--media-dir", default=str(ROOT / "media"))
    common.add_argument("--hardware-config", help="Phase 6A: saved HardwareConfig JSON (derives the limits)")
    common.add_argument("--out-root", default=str(OUT), help="directory for run directories (ADR-0017)")
    common.add_argument("--progress-json", action="store_true", help="ADR-0017: MEDT_PROGRESS lines on stdout")
    common.add_argument("--control-stdin", action="store_true", help="ADR-0017: 'cancel' or EOF on stdin cancels")
    v = sub.add_parser("verify", parents=[common])
    v.add_argument("--which", choices=["cpu", "memory", "both"], default="both")
    e = sub.add_parser("embedded", parents=[common])
    e.add_argument("--local", action="store_true", help="run as a host process (native desktop baseline, no container)")
    for k, f in EmbeddedSpec.model_fields.items():
        if k not in ("name", "hardware"):  # the spec's receiver "profile" is --receiver-profile (--profile is the RESOURCE profile)
            opt = "--receiver-profile" if k == "profile" else "--" + k.replace("_", "-")
            e.add_argument(opt, dest="spec_" + k, default=None)
    en = sub.add_parser("endurance", parents=[common], help="bounded sustained-truncation fault experiment (TD-13)")
    en.add_argument("--receiver-profile", default="experimental24", choices=["experimental24", "legacy16"])
    en.add_argument("--packets", type=int, default=20000)
    s = sub.add_parser("simulator", parents=[common])
    s.add_argument("--run", default="{}", help="Performance Laboratory run spec (JSON) for /api/experiments/run")
    s.add_argument("--measure-s", type=float, default=20.0)
    s.add_argument("--warmup-s", type=float, default=3.0)
    s.add_argument("--port", type=int, default=18765)
    dp = sub.add_parser("deploy", parents=[common], help="Phase 6A: headless deployment runner in a container")
    dp.add_argument("--port", type=int, default=9750, help="published on 127.0.0.1 only")
    dp.add_argument("--duration-s", type=float, default=60.0)
    dp.add_argument("--source", choices=["synthetic", "video"], default="synthetic")
    dp.add_argument("--video")
    dp.add_argument("--arm", action="store_true")
    a = ap.parse_args(argv)
    local = a.cmd == "embedded" and a.local
    api = None if local else C.DockerAPI()  # a local run needs no Docker (not even the CLI)
    if a.cmd == "env":
        print(json.dumps(C.environment(api), indent=1))
        return 0
    hw = _hardware(a)
    out_root = Path(a.out_root)
    progress = _progress_printer(a.progress_json)
    prof = None if local else _profile(a, api, hw)  # a local run has no container limits (and needs no Docker)
    media = Path(a.media_dir) if Path(a.media_dir).is_dir() else None
    kw = dict(profile=prof, out_root=out_root, media_dir=media, image=a.image, interval_s=a.interval,
              deadline_s=a.deadline_s, platform_=a.platform, api=api, progress=progress)
    if a.cmd == "verify":
        checks = ["cpu", "memory"] if a.which == "both" else [a.which]
        for ch in checks:
            args = (["cpu", "--workers", str(max(2, int((prof["cpus"] or 2) * 2))), "--seconds", "6"] if ch == "cpu"
                    else ["memory", "--step-mib", "16", "--max-mib", str(min(4096, 2 * (prof["memory_mib"] or 512)))])
            _run(C.ContainerRun(workload="limit_check", name=a.name or f"verify-{ch}-{a.profile}",
                                spec={"args": args}, **{**kw, "interval_s": min(a.interval, 0.25)}))
        return 0
    if a.cmd == "embedded":
        d = {"name": a.name or (f"embedded-{hw.name}" if hw else f"embedded-{a.profile}")}
        for k in EmbeddedSpec.model_fields:
            val = getattr(a, "spec_" + k, None)
            if val is not None:
                d[k] = _spec_value(k, val)
        if hw is not None:
            if d.get("profile", hw.tactile_profile) != hw.tactile_profile:
                raise SystemExit(f"--receiver-profile contradicts the configuration's output ({hw.tactile_profile})")
            d["profile"] = hw.tactile_profile
            if d.get("cv_threads") is None and hw.resources.cv_threads is not None:
                d["cv_threads"] = hw.resources.cv_threads
            d["hardware"] = _hw_block(hw)
        spec = EmbeddedSpec.model_validate(d).model_dump()
        if a.local:
            if a.media_dir:
                os.environ["MEDT_SIM_MEDIA_DIR"] = str(Path(a.media_dir).resolve())
            rec = _run(C.LocalRun(out_root=out_root, name=spec["name"], spec=spec, progress=progress), a.control_stdin)
            rates = ((rec.get("workload_result") or {}).get("window") or {}).get("rates")
            print(json.dumps({"id": rec["id"], "status": rec["status"], "reason": rec["reason"], "rates": rates}, indent=1))
            return 0
        _run(C.ContainerRun(workload="embedded_workload", name=spec["name"], spec=spec, **kw), a.control_stdin)
        return 0
    if a.cmd == "endurance":
        args = ["--profile", a.receiver_profile, "--packets", str(a.packets), "--checkpoints", "20"]
        _run(C.ContainerRun(workload="truncation_endurance", name=a.name or f"endurance-{a.receiver_profile}-{a.profile}",
                            spec={"args": args}, **kw))
        return 0
    if a.cmd == "deploy":
        args = ["--target", f"tcp-listen:0.0.0.0:{a.port}", "--duration-s", str(a.duration_s), "--source", a.source]
        if a.video:
            args += ["--video", a.video]
        if a.arm:
            args.append("--arm")
        spec = {"args": args, "port": a.port, "hardware": _hw_block(hw) if hw else None}
        _run(C.ContainerRun(workload="deployment_runner", name=a.name or "deploy", spec=spec, **kw))
        return 0
    run = {"name": a.name or (f"simulator-{hw.name}" if hw else f"simulator-{a.profile}"), "warmup_s": a.warmup_s,
           "measure_s": a.measure_s, **json.loads(a.run)}
    spec = {"run": run, "port": a.port}
    if hw is not None:
        spec["hardware"] = _hw_block(hw)
    _run(C.ContainerRun(workload="complete_simulator", name=run["name"], spec=spec, **kw))
    return 0


if __name__ == "__main__":
    sys.exit(main())
