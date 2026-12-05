"""End-to-end smoke test of an installation (standard library only; run with the project venv's Python).

    python scripts/smoke_test.py            # Windows: .venv\\Scripts\\python scripts\\smoke_test.py

Starts the simulator on a free loopback port with the legacy16 example configuration, checks the API and the built UI,
runs a short synthetic integrated session (the native legacy16 receiver if it is built, otherwise experimental24),
stops it, shuts the server down gracefully, and runs the headless tools against software-only targets (loop://, a
capture file, --target none). Writes nothing outside a temporary directory; opens no physical port. Exit 0 = passed.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "s" * 32
failures: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail != "" else ""), flush=True)
    if not ok:
        failures.append(name)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="medt-smoke-"))
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "backend"), "MEDT_SIM_TOKEN": TOKEN,
           "MEDT_SIM_RESULTS_DIR": str(tmp / "experiments"), "MEDT_SIM_HARDWARE_DIR": str(tmp / "hardware")}

    def call(method: str, path: str, raw: bool = False):
        r = urllib.request.Request(base + path, method=method, headers={"X-MEDT-Token": TOKEN},
                                   data=b"" if method == "POST" else None)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                body = resp.read()
                return resp.status, body if raw else json.loads(body or b"null")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace")[:200]
        except OSError as e:
            return None, str(e)

    native = (ROOT / "build" / "native" / ("medt_fw_host.exe" if os.name == "nt" else "medt_fw_host")).is_file()
    cfg = "02_legacy16_led_virtual.json" if native else "01_desktop_experimental24.json"
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
    log = open(tmp / "server.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "medt_sim", "--port", str(port), "--hardware-config",
                             str(ROOT / "examples" / "hardware" / cfg)], cwd=ROOT, env=env, stdout=log,
                            stderr=subprocess.STDOUT, **kw)
    try:
        health = None
        for _ in range(120):
            st, health = call("GET", "/api/health")
            if st == 200:
                break
            time.sleep(0.5)
        check("server starts", st == 200, health)
        st, html = call("GET", "/", raw=True)
        check("UI is served", st == 200 and b"id=\"root\"" in (html if isinstance(html, bytes) else b""),
              "build it: cd frontend && npm ci && npm run build" if st != 200 else "")
        check("native legacy16 receiver", True, "built" if native else "not built (optional; using experimental24)")
        st, _ = call("POST", "/api/integrated/start")
        check("integrated session starts", st == 200, st)
        time.sleep(5)
        st, snap = call("GET", "/api/integrated/status")
        counts = (snap.get("comms") or {}).get("counts", {}) if isinstance(snap, dict) else {}
        check("packets accepted and applied by the receiver",
              counts.get("accepted", 0) > 0 and counts.get("applied", 0) > 0 and counts.get("rejected", 1) == 0,
              {k: counts.get(k) for k in ("generated", "accepted", "applied", "rejected")})
        st, _ = call("POST", "/api/integrated/stop")
        check("integrated session stops", st == 200, st)
    finally:
        proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
        try:
            proc.wait(30)
            stopped = True
        except subprocess.TimeoutExpired:
            proc.kill()
            stopped = False
        log.close()
        text = (tmp / "server.log").read_text(errors="replace")
        check("graceful shutdown", stopped and "Application shutdown complete" in text)

    def tool(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", *args], cwd=ROOT, env=env, capture_output=True, text=True,
                              timeout=120)

    r = tool("medt_sim.hardware.transport", "send-test", "--target", "serial:loop://", "--profile", "legacy16",
             "--count", "3", "--arm")
    out = r.stdout[r.stdout.find("{"):] if "{" in r.stdout else "{}"
    c = json.loads(out).get("counts", {}) if out.strip() else {}
    check("serial loop:// send-test", r.returncode == 0 and c.get("written_packets") == 3 and c.get("bytes_written") == 45,
          {k: c.get(k) for k in ("written_packets", "bytes_written")})
    cap = tmp / "cap.v1"
    r = tool("medt_sim.hardware.deploy", "--profile", "legacy16", "--target", f"file:{cap}", "--arm",
             "--duration-s", "3", "--out", str(tmp / "cap.json"))
    res = json.loads((tmp / "cap.json").read_text()) if (tmp / "cap.json").exists() else {}
    t = res.get("transport", {}).get("counts", {})
    check("headless runner: V1 capture", r.returncode == 0 and t.get("written_packets", 0) > 0 and
          cap.stat().st_size == t.get("bytes_written"), {"packets": t.get("written_packets"),
                                                         "bytes": t.get("bytes_written")})
    r = tool("medt_sim.hardware.deploy", "--profile", "legacy16", "--target", "none", "--duration-s", "2",
             "--out", str(tmp / "none.json"))
    res = json.loads((tmp / "none.json").read_text()) if (tmp / "none.json").exists() else {}
    check("headless runner: compute-only", r.returncode == 0 and res.get("deployment", {}).get("overall") == "completed",
          res.get("deployment", {}).get("overall"))
    r = tool("medt_sim.hardware.deploy", "--profile", "legacy16", "--target", "none", "--arm", "--duration-s", "1")
    check("dry run cannot be armed", r.returncode == 2, r.returncode)

    print(f"\n{'smoke test passed' if not failures else 'FAILED: ' + ', '.join(failures)} (scratch: {tmp})")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
