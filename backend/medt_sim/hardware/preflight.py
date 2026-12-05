"""Phase 6A hardware preflight: what is this device, and can it run the production pipeline?

    python -m medt_sim.hardware.preflight                    # human-readable report
    python -m medt_sim.hardware.preflight --json --smoke     # + a short real pipeline run on this device
    python -m medt_sim.hardware.preflight --config hw.json   # compare with a saved hardware configuration

Standard library only until the dependency checks (it must run on a fresh Raspberry Pi OS install). Nothing is sent
to any serial device; devices are only listed. Exit code 0 = every REQUIRED check passed.
"""
from __future__ import annotations

import argparse
import glob
import importlib
import json
import os
import platform
import sys
import time
from pathlib import Path

MIN_PYTHON = (3, 11)
MODEL_MATCH = {"pi_zero_2_w": "Zero 2 W", "pi_zero": "Zero", "cm4": "Compute Module 4", "cm5": "Compute Module 5"}


def _read(p: str):
    try:
        return Path(p).read_bytes().rstrip(b"\x00").decode(errors="replace").strip()
    except OSError:
        return None


def _os_release() -> dict:
    out = {}
    for line in (_read("/etc/os-release") or "").splitlines():
        k, _, v = line.partition("=")
        out[k] = v.strip('"')
    return out


def _meminfo() -> dict:
    out = {}
    for line in (_read("/proc/meminfo") or "").splitlines():
        k, _, v = line.partition(":")
        if v.strip().endswith("kB"):
            out[k] = int(v.split()[0]) // 1024
    return out


def device() -> dict:
    model = _read("/proc/device-tree/model") or _read("/sys/firmware/devicetree/base/model")
    osr = _os_release()
    mem = _meminfo()
    cpuinfo = _read("/proc/cpuinfo") or ""
    cpu_model = next((ln.split(":", 1)[1].strip() for ln in cpuinfo.splitlines()
                      if ln.lower().startswith(("model name", "cpu part"))), None)
    return {"raspberry_pi_model": model, "machine": platform.machine(), "cpu": cpu_model or platform.processor(),
            "logical_cpus": os.cpu_count(), "os": osr.get("PRETTY_NAME") or platform.platform(),
            "os_codename": osr.get("VERSION_CODENAME"), "kernel": platform.release(),
            "python": platform.python_version(), "userland_bits": 64 if sys.maxsize > 2**32 else 32,
            "mem_total_mib": mem.get("MemTotal"), "mem_available_mib": mem.get("MemAvailable"),
            "swap_total_mib": mem.get("SwapTotal")}


def classify(dev: dict) -> dict:
    m = dev["machine"]
    if m in ("armv6l",):
        return {"class": "armv6", "pipeline": "unverified",
                "note": "Original Pi Zero / Zero W (ARMv6). No ARMv6 OpenCV wheel exists on PyPI; system packages "
                        "(apt python3-opencv) may work. Real-time vision is NOT promised: use the reduced bench "
                        "workflow (serial test, replay, synthetic input) if the smoke test is too slow."}
    if m in ("armv7l",):
        return {"class": "arm32", "pipeline": "unverified",
                "note": "32-bit ARM userland: PyPI wheels are limited; prefer 64-bit Raspberry Pi OS on ARMv8 boards."}
    if m in ("aarch64", "arm64"):
        return {"class": "arm64", "pipeline": "expected",
                "note": "64-bit ARM: the same pinned dependencies as the container image are expected to install. "
                        "Physical performance must be measured on the device."}
    return {"class": m or "unknown", "pipeline": "expected", "note": "Not a Raspberry Pi architecture (desktop)."}


def deps() -> list[dict]:
    out = []
    for mod, required, why in (("numpy", True, "arrays"), ("cv2", True, "Canny, DIS optical flow"),
                               ("pydantic", True, "contracts (v2 required)"), ("psutil", True, "process metrics"),
                               ("serial", False, "physical serial transport (pyserial)"),
                               ("fastapi", False, "dashboard only (not needed for the headless runner)")):
        r = {"module": mod, "required": required, "purpose": why}
        try:
            m = importlib.import_module(mod)
            r["version"] = getattr(m, "__version__", getattr(m, "VERSION", None))
            r["ok"] = True
            if mod == "pydantic" and not str(r["version"]).startswith("2"):
                r.update(ok=False, error="pydantic 2.x is required")
            if mod == "cv2":
                try:
                    m.DISOpticalFlow_create(0)
                    r["dis_optical_flow"] = True
                except Exception as e:
                    r.update(ok=False, dis_optical_flow=False, error=f"DIS optical flow unavailable: {e}")
        except Exception as e:
            r.update(ok=False, error=f"{type(e).__name__}: {e}")
        out.append(r)
    return out


def serial_devices() -> dict:
    found = sorted(set(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*") +
                       [p for p in ("/dev/serial0", "/dev/serial1", "/dev/ttyAMA0", "/dev/ttyS0") if os.path.exists(p)]))
    listed = []
    try:
        from serial.tools import list_ports
        listed = [{"device": p.device, "description": p.description, "hwid": p.hwid} for p in list_ports.comports()]
    except Exception:
        pass
    return {"device_paths": found, "pyserial_ports": listed,
            "note": "Listed only; nothing was opened or sent. USB ESP32 boards usually appear as /dev/ttyUSB0 "
                    "(CP210x/CH340) or /dev/ttyACM0 (native USB); GPIO UART is /dev/serial0 when enabled."}


def cameras() -> dict:
    return {"video_devices": sorted(glob.glob("/dev/video*")),
            "note": "Presence only. A CSI camera may need libcamera / a V4L2 compatibility layer; the headless runner "
                    "also accepts synthetic or recorded-video input."}


def smoke(frames: int = 20) -> dict:
    """A short REAL run of the production pipeline on this device (throughput mode, synthetic input)."""
    try:
        from ..perf.embedded import EmbeddedSpec, Workload
        t = time.perf_counter()
        res = Workload(EmbeddedSpec(mode="throughput", warmup_frames=2, measure_frames=frames, trace_frames=0,
                                    instrumentation="reduced", packets_keep=8)).run()
        lat = (res.get("latency_ms") or {}).get("total_ms") or {}
        return {"ok": res.get("status") == "completed", "status": res.get("status"), "reason": res.get("reason"),
                "frames": (res.get("counts") or {}).get("completed"), "total_ms_mean": lat.get("mean"),
                "total_ms_p95": lat.get("p95"), "wall_s": round(time.perf_counter() - t, 2),
                "packets_decoded_valid": "{valid}/{checked}".format(**((res.get("packets") or {}).get("verification")
                                                                     or {"valid": 0, "checked": 0})),
                "note": "Measured on THIS device (640x480 synthetic -> 320 processed, experimental24)."}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def compare(cfg_path: str, dev: dict) -> dict:
    try:
        from .profiles import HardwareConfig
        cfg = HardwareConfig.model_validate_json(Path(cfg_path).read_text(encoding="utf-8"))
    except Exception as e:
        return {"ok": False, "error": f"configuration invalid: {e}"}
    model = dev.get("raspberry_pi_model") or ""
    want = MODEL_MATCH.get(cfg.module)
    match = None if want is None else (want in model and not (cfg.module == "pi_zero" and "Zero 2" in model))
    return {"ok": True, "requested_module": cfg.module, "detected_model": model or None, "module_matches": match,
            "nominal_ram_mib": cfg.ram_mib, "detected_mem_total_mib": dev.get("mem_total_mib"),
            "nominal_cores": cfg.cores, "detected_logical_cpus": dev.get("logical_cpus"),
            "requested_app_memory_mib": cfg.app_memory_mib, "requested_cv_threads": cfg.resources.cv_threads,
            "note": "Requested configuration vs detected device; nothing is enforced by this check."}


def report(args) -> dict:
    dev = device()
    py_ok = sys.version_info[:2] >= MIN_PYTHON
    d = deps()
    rep = {"schema": "medt-sim/preflight/1", "device": dev, "class": classify(dev),
           "python_ok": py_ok, "python_required": ".".join(map(str, MIN_PYTHON)) + "+",
           "dependencies": d, "serial": serial_devices(), "camera": cameras()}
    if args.config:
        rep["configuration"] = compare(args.config, dev)
    required_ok = py_ok and all(x["ok"] for x in d if x["required"])
    if args.smoke and required_ok:
        rep["smoke"] = smoke(args.smoke_frames)
        required_ok = required_ok and rep["smoke"]["ok"]
    rep["ok"] = required_ok
    return rep


def human(rep: dict) -> str:
    d, c = rep["device"], rep["class"]
    lines = [f"Device: {d['raspberry_pi_model'] or 'not a Raspberry Pi (no device-tree model)'}",
             f"  machine {d['machine']} ({d['userland_bits']}-bit userland), {d['logical_cpus']} logical CPUs, "
             f"memory {d['mem_total_mib']} MiB total / {d['mem_available_mib']} MiB available",
             f"  OS {d['os']} (kernel {d['kernel']}), Python {d['python']} "
             f"[{'ok' if rep['python_ok'] else 'TOO OLD, need ' + rep['python_required']}]",
             f"Class: {c['class']} - pipeline {c['pipeline']}. {c['note']}", "Dependencies:"]
    for x in rep["dependencies"]:
        tag = "ok" if x["ok"] else ("MISSING (required)" if x["required"] else "missing (optional)")
        lines.append(f"  {x['module']:<9} {tag:<20} {x.get('version') or ''} {x.get('error') or ''}")
    s = rep["serial"]
    lines.append(f"Serial devices: {', '.join(s['device_paths'] + [p['device'] for p in s['pyserial_ports']]) or 'none'}")
    lines.append(f"Cameras: {', '.join(rep['camera']['video_devices']) or 'none'}")
    if "configuration" in rep:
        lines.append(f"Configuration: {json.dumps(rep['configuration'])}")
    if "smoke" in rep:
        lines.append(f"Smoke run: {json.dumps(rep['smoke'])}")
    lines.append("RESULT: " + ("ready (required checks passed)" if rep["ok"] else "NOT ready (see above)"))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m medt_sim.hardware.preflight")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--smoke", action="store_true", help="run the real pipeline on a few synthetic frames")
    ap.add_argument("--smoke-frames", type=int, default=20)
    ap.add_argument("--config", help="saved HardwareConfig JSON to compare with this device")
    a = ap.parse_args(argv)
    rep = report(a)
    print(json.dumps(rep, indent=1, default=str) if a.json else human(rep))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
