"""Build the native firmware host (Phase 3).

Usage:  python scripts/build_native.py [--cxx g++]

* Verifies that the vendored production sketch is byte-identical to its pinned SHA-256 (refuses to build otherwise).
* Compiles backend/medt_sim/comms/native/host_main.cpp + mock HAL + UNMODIFIED sketch with a C++14 compiler.
* Writes build/native/medt_fw_host[.exe] and build/native/build_info.json (compiler, flags, sketch hash).
Compiler: MEDT_SIM_CXX env var, --cxx, or g++ on PATH. Validated: MinGW g++ 6.3.0 (Windows 11).
Exit code 0 on success; compiler output is printed on failure.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "backend" / "medt_sim" / "comms" / "native"
SKETCH = NATIVE / "vendored" / "ESP32_CodeForHeatmap.cpp"
MANIFEST = NATIVE / "vendored" / "PROVENANCE.json"
OUT_DIR = ROOT / "build" / "native"
EXE = OUT_DIR / ("medt_fw_host.exe" if os.name == "nt" else "medt_fw_host")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cxx", default=os.environ.get("MEDT_SIM_CXX", "g++"))
    args = ap.parse_args()
    expected = json.loads(MANIFEST.read_text(encoding="utf-8"))["sha256"]
    actual = hashlib.sha256(SKETCH.read_bytes()).hexdigest()
    if actual != expected:
        print(f"REFUSING TO BUILD: vendored sketch sha256 {actual} != pinned {expected}", file=sys.stderr)
        return 2
    cxx = shutil.which(args.cxx)
    if not cxx:
        print(f"C++ compiler {args.cxx!r} not found (install MinGW-w64/MSYS2 g++ or set MEDT_SIM_CXX)", file=sys.stderr)
        return 3
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    sketch_rel = os.path.relpath(SKETCH, NATIVE / "mock").replace("\\", "/")
    flags = ["-std=c++14", "-O2", "-Wall", f"-I{NATIVE / 'mock'}", f'-DMEDT_SKETCH="{sketch_rel}"']
    if os.name == "nt":
        flags.append("-static")  # no MinGW runtime DLL lookup at run time
    cmd = [cxx, *flags, str(NATIVE / "host_main.cpp"), "-o", str(EXE)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("native build FAILED:\n" + r.stdout + r.stderr, file=sys.stderr)
        return 1
    version = subprocess.run([cxx, "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    info = {"executable": str(EXE.relative_to(ROOT)), "compiler": version, "flags": flags,
            "sketch_sha256": actual, "warnings": (r.stdout + r.stderr).strip()}
    (OUT_DIR / "build_info.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    print(f"built {EXE.relative_to(ROOT)} with {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
