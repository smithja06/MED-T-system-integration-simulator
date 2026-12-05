"""Installation check for the desktop simulator (standard library only: runs before anything is installed).

    python scripts/doctor.py            # human-readable; exit 1 if something REQUIRED is missing
    python scripts/doctor.py --json

Checks the Python version, the pinned runtime packages (requirements.txt), OpenCV's DIS optical flow, the built
frontend, Node/npm (only needed to build the frontend), the native legacy16 firmware host and a C++ compiler
(optional), Docker (optional), the media/results directories and whether the default port is free. It never installs
anything, opens no serial port and sends nothing. On a Raspberry Pi use the deployment preflight instead:
``python -m medt_sim.hardware.preflight --smoke`` (docs/raspberry-pi.md).
"""
from __future__ import annotations

import argparse
import importlib.metadata as md
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VALIDATED_PY = (3, 14)
MODULES = {"fastapi": "fastapi", "uvicorn": "uvicorn", "pydantic": "pydantic", "numpy": "numpy",
           "opencv-python-headless": "cv2", "psutil": "psutil", "pyserial": "serial"}


def _run(cmd: list[str], timeout: float = 8.0) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, str(e)


def _pins() -> dict[str, str]:
    pins = {}
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Za-z0-9_.\-]+)(\[[^\]]*\])?==([^\s#]+)", line.strip())
        if m:
            pins[m.group(1).lower()] = m.group(3)
    return pins


def checks() -> list[dict]:
    out: list[dict] = []

    def add(name, status, detail, fix=None, required=True):
        out.append({"check": name, "status": status, "detail": detail, "fix": fix, "required": required})

    v = sys.version_info
    if v < (3, 12):
        add("python", "fail", f"{sys.version.split()[0]} < 3.12", "install Python 3.14 (validated 3.14.2)")
    else:
        add("python", "ok" if v[:2] == VALIDATED_PY else "warn", f"{sys.version.split()[0]} ({sys.executable})",
            None if v[:2] == VALIDATED_PY else "works from 3.12, but only 3.14.2 has been validated")
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    add("virtual environment", "ok" if in_venv else "warn", sys.prefix,
        None if in_venv else "run with the project venv: .venv/Scripts/python (Windows) or .venv/bin/python",
        required=False)

    pins = _pins()
    for dist, mod in MODULES.items():
        if importlib.util.find_spec(mod) is None:
            add(f"package {dist}", "fail", "not installed",
                "run scripts/setup_windows.ps1 or scripts/setup_linux.sh "
                "(or: pip install -r requirements.txt -c constraints.txt)")
            continue
        try:
            have = md.version(dist)
        except md.PackageNotFoundError:
            have = "?"
        want = pins.get(dist.lower())
        add(f"package {dist}", "ok" if want in (None, have) else "warn", f"{have}" + (f" (pinned {want})" if want else ""),
            None if want in (None, have) else "differs from the validated pin; reinstall with -c constraints.txt")
    if importlib.util.find_spec("cv2") is not None:
        try:
            import cv2
            ok = hasattr(cv2, "DISOpticalFlow_create")
            add("OpenCV DIS optical flow", "ok" if ok else "fail", cv2.__version__,
                None if ok else "this OpenCV build lacks DIS; install opencv-python-headless")
        except Exception as e:  # broken binary wheel
            add("OpenCV import", "fail", f"{type(e).__name__}: {e}", "reinstall opencv-python-headless")

    dist = ROOT / "frontend" / "dist" / "index.html"
    add("frontend build", "ok" if dist.is_file() else "fail", str(dist.relative_to(ROOT)),
        None if dist.is_file() else "cd frontend && npm ci && npm run build")
    node = shutil.which("node")
    if node:
        rc, ver = _run([node, "--version"])
        add("node", "ok" if ver.startswith("v24.") else "warn", ver,
            None if ver.startswith("v24.") else "validated with Node 24.13; needs ^22.13 || ^24 || >=26",
            required=False)
    else:
        add("node", "warn" if dist.is_file() else "fail", "not found",
            "install Node.js 24 LTS to build or test the frontend (not needed at runtime once frontend/dist exists)",
            required=not dist.is_file())

    exe = os.environ.get("MEDT_SIM_FW_HOST") or str(
        ROOT / "build" / "native" / ("medt_fw_host.exe" if os.name == "nt" else "medt_fw_host"))
    cxx = os.environ.get("MEDT_SIM_CXX", "g++")
    have_cxx = shutil.which(cxx) is not None
    add("native legacy16 firmware host", "ok" if Path(exe).is_file() else "warn", exe,
        None if Path(exe).is_file() else
        ("build it: python scripts/build_native.py" if have_cxx else
         f"no C++ compiler ({cxx}); without it the native legacy16 receiver is reported unavailable "
         "(everything else works). See docs/native-firmware-host.md"), required=False)

    docker = shutil.which("docker")
    if docker:
        rc, ver = _run([docker, "version", "--format", "{{.Server.Version}}"])
        add("docker (optional)", "ok" if rc == 0 else "warn", ver if rc == 0 else "CLI found, daemon not reachable",
            None if rc == 0 else "start Docker Desktop to use containers / constrained experiments", required=False)
    else:
        add("docker (optional)", "warn", "not found", "only needed for containers and constrained experiments",
            required=False)

    media = Path(os.environ.get("MEDT_SIM_MEDIA_DIR", ROOT / "media"))
    vids = [p.name for p in media.glob("*") if p.suffix.lower() in (".mp4", ".mov", ".avi", ".mkv")] \
        if media.is_dir() else []
    add("media directory", "ok", f"{media} ({len(vids)} video file(s))",
        None if vids else "optional: put recordings in media/ to use video input (never committed)", required=False)
    port = int(os.environ.get("MEDT_SIM_PORT", "8765"))
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            add(f"port {port}", "ok", "free", required=False)
        except OSError:
            add(f"port {port}", "warn", "in use (another simulator instance?)",
                "stop the other instance or start with a different --port", required=False)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python scripts/doctor.py")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = checks()
    bad = [c for c in res if c["status"] == "fail" and c["required"]]
    if a.json:
        print(json.dumps({"ok": not bad, "checks": res}, indent=1))
    else:
        mark = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}
        for c in res:
            print(f"[{mark[c['status']]}] {c['check']}: {c['detail']}")
            if c["fix"] and c["status"] != "ok":
                print(f"        -> {c['fix']}")
        print("\nready to run the simulator" if not bad else f"\n{len(bad)} required item(s) missing (see FAIL above)")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
