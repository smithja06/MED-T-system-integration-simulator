"""Phase 5B: host-side container experiment controller (runs on the HOST, never inside the application container).

Docker control stays outside the workload: containers are created, stopped and removed with the ``docker`` CLI, and
external resource samples come from the Docker Engine API (``/containers/{id}/stats?one-shot=true``) over the local
engine endpoint (Windows named pipe or Unix socket). The Docker socket is NEVER mounted into a container.

Record layers (never interchangeable):
  * requested profile     what the experiment asked for (``PROFILES`` or a validated custom profile);
  * docker_configured     ``docker inspect`` HostConfig (what Docker was told);
  * kernel_observed       the container's cgroup v2 files (what the kernel enforces), read once at start through
                          ``docker exec cat`` and again by the workload itself at its start and end;
  * verification          per-limit checks; any mismatch makes the run ``resource_limits_not_applied`` (refused).

Resource measurements (cgroup v2, whole container): CPU time deltas (``cpu.stat usage_usec`` via the stats API),
throttled periods/time, ``memory.current`` (includes page cache, see ``docs/container-profiles.md``), the
``memory.stat`` breakdown (anon / file), ``memory.peak`` and ``memory.events`` (oom, oom_kill, max, high) as read by the
workload inside, pids. Process-level figures (the workload's own RSS and CPU) are kept separately in the workload
result. Whole-host / Docker VM figures are context only.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import platform
import secrets
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from pathlib import Path
from typing import Optional

import psutil

from . import cgroup

RECORD_SCHEMA = "medt-sim/container-experiment/1"
IMAGE = os.environ.get("MEDT_SIM_IMAGE_TAG", "medt-sim:local")
PIPE_OPEN_ATTEMPTS = 8  # bounded retry of a busy Docker named pipe (~0.7 s in total)
MAX_LIMIT_COMBINATIONS = 32  # distinct sampled limit combinations kept per run (then one "overflow" bucket)
RESULT_WAIT_S = 30.0  # bounded wait for the lab's saved result after a launcher cancel / deadline (Mode A)
MAX_SAMPLES = 21_600  # 6 h at 1 Hz
MiB = 1024 * 1024

# Engineering experiment profiles. NOT measured hardware equivalence: a CPU quota on an x86-64 desktop does not
# reproduce Cortex-A72 speed, and a memory limit is a ceiling, not the CM4 memory architecture.
PROFILES: dict[str, dict] = {
    "desktop": {"cpus": None, "memory_mib": None, "label": "Desktop baseline (no extra container limit; the "
                                                          "Docker VM limits still apply)"},
    "cm4_ceiling": {"cpus": 4.0, "memory_mib": 1024, "label": "CM4-inspired ceiling (4 CPU, 1024 MiB)"},
    "cm4_budget": {"cpus": 4.0, "memory_mib": 768, "label": "CM4 application budget (4 CPU, 768 MiB)"},
    "reduced": {"cpus": 2.0, "memory_mib": 512, "label": "Reduced-resource stress (2 CPU, 512 MiB)"},
    "severe": {"cpus": 1.0, "memory_mib": 256, "label": "Severe stress (1 CPU, 256 MiB)"},
}


def resolve_profile(name: str, cpus: Optional[float] = None, memory_mib: Optional[int] = None,
                    cpuset: Optional[str] = None, vm: Optional[dict] = None) -> dict:
    """A named profile, or ``custom`` with validated values. Affinity (cpuset) is separate from the CPU quota."""
    if name == "custom":
        if cpus is None and memory_mib is None:
            raise ValueError("custom profile needs --cpus and/or --memory-mib")
        p = {"cpus": cpus, "memory_mib": memory_mib, "label": f"Custom ({cpus} CPU, {memory_mib} MiB)"}
    elif name in PROFILES:
        if cpus is not None or memory_mib is not None:
            raise ValueError("--cpus/--memory-mib only with --profile custom")
        p = dict(PROFILES[name])
    else:
        raise ValueError(f"unknown profile {name!r}; available {sorted(PROFILES)} or custom")
    vm = vm or {}
    if p["cpus"] is not None:
        if not 0.1 <= p["cpus"] <= (vm.get("NCPU") or 1024):
            raise ValueError(f"cpus {p['cpus']} outside 0.1..{vm.get('NCPU')} (Docker VM CPUs)")
    if p["memory_mib"] is not None:
        if not 64 <= p["memory_mib"] <= (vm.get("MemTotal") or 1 << 50) / MiB:
            raise ValueError(f"memory {p['memory_mib']} MiB outside 64..Docker VM memory")
    p.update(name=name, cpuset=cpuset, swap="disabled" if p["memory_mib"] is not None else "docker_default")
    return p


def run_flags(p: dict) -> list[str]:
    f = []
    if p["cpus"] is not None:
        f += ["--cpus", f"{p['cpus']:g}"]
    if p["memory_mib"] is not None:  # memory-swap == memory: swap disabled for the container
        f += ["--memory", f"{p['memory_mib']}m", "--memory-swap", f"{p['memory_mib']}m"]
    if p.get("cpuset"):
        f += ["--cpuset-cpus", p["cpuset"]]
    return f


# ------------------------------------------------------------------------------------------------ engine API
class DockerAPI:
    """Minimal read-only Docker Engine API client (GET only) over the local endpoint of the current context."""

    def __init__(self, endpoint: Optional[str] = None):
        if endpoint is None:
            r = subprocess.run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                               capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
            endpoint = r.stdout.strip() or ("npipe:////./pipe/docker_engine" if os.name == "nt"
                                            else "unix:///var/run/docker.sock")
        self.endpoint = endpoint
        # A Windows named pipe serves one client per instance: concurrent opens from this process (the monitor
        # thread and the controller) fail with EINVAL / "pipe busy". Serialize our requests and retry the open
        # (bounded) when another process (the Docker CLI) holds the instance. GET requests are idempotent.
        self._lock = threading.Lock()

    def _open_pipe(self, path: str):
        for attempt in range(PIPE_OPEN_ATTEMPTS):
            try:
                return open(path, "r+b", buffering=0)
            except OSError:
                if attempt == PIPE_OPEN_ATTEMPTS - 1:
                    raise
                time.sleep(0.02 * (attempt + 1))

    def _raw(self, req: bytes) -> bytes:
        ep = self.endpoint
        if ep.startswith("npipe://"):
            with self._lock:
                return self._raw_pipe(ep, req)
        return self._raw_other(ep, req)

    def _raw_pipe(self, ep: str, req: bytes) -> bytes:
        f = self._open_pipe("//" + ep[len("npipe:////"):] if ep.startswith("npipe:////") else ep[len("npipe:"):])
        try:
            f.write(req)
            buf = b""
            while (c := f.read(65536)):
                buf += c
            return buf
        finally:
            f.close()

    def _raw_other(self, ep: str, req: bytes) -> bytes:
        if ep.startswith("unix://"):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(30)
            try:
                s.connect(ep[len("unix://"):])
                s.sendall(req)
                buf = b""
                while (c := s.recv(65536)):
                    buf += c
                return buf
            finally:
                s.close()
        raise RuntimeError(f"unsupported Docker endpoint {ep!r}")

    def get(self, path: str):
        buf = self._raw(f"GET {path} HTTP/1.1\r\nHost: docker\r\nConnection: close\r\n\r\n".encode())
        head, _, body = buf.partition(b"\r\n\r\n")
        status = int(head.split(b" ", 2)[1])
        if b"transfer-encoding: chunked" in head.lower():
            out = b""
            while body:
                n, _, rest = body.partition(b"\r\n")
                size = int(n.split(b";")[0], 16)
                if size == 0:
                    break
                out += rest[:size]
                body = rest[size + 2:]
            body = out
        if status >= 400:
            raise RuntimeError(f"docker API {path}: HTTP {status}: {body[:200]!r}")
        return json.loads(body) if body.strip() else None


def docker(*args: str, timeout: float = 60, check: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, env=env,
                       stdin=subprocess.DEVNULL)  # never inherit stdin (ADR-0017: the launcher may be reading it)
    if check and r.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:3])} failed ({r.returncode}): {r.stderr.strip()[:400]}")
    return r


def environment(api: DockerAPI) -> dict:
    info, ver = api.get("/info"), api.get("/version")
    from ..telemetry import _cpu_name
    vm = psutil.virtual_memory()
    return {
        "docker": {"server_version": ver.get("Version"), "api_version": ver.get("ApiVersion"),
                   "os": info.get("OperatingSystem"), "kernel": info.get("KernelVersion"),
                   "architecture": info.get("Architecture"), "cgroup_version": info.get("CgroupVersion"),
                   "cgroup_driver": info.get("CgroupDriver"), "vm_cpus": info.get("NCPU"),
                   "vm_memory_bytes": info.get("MemTotal"), "swap_limit_support": info.get("SwapLimit"),
                   "memory_limit_support": info.get("MemoryLimit"), "cpu_cfs_quota_support": info.get("CPUCfsQuota"),
                   "cpuset_support": info.get("CPUSet"), "pids_limit_support": info.get("PidsLimit"),
                   "endpoint": api.endpoint, "backend": "WSL2" if "WSL2" in str(info.get("KernelVersion")) else None},
        "host": {"platform": platform.platform(), "cpu": _cpu_name(), "logical_cpus": psutil.cpu_count(),
                 "physical_cores": psutil.cpu_count(logical=False), "memory_bytes": vm.total,
                 "memory_available_bytes_at_start": vm.available},
        "note": "Desktop / Docker VM context. Not a Raspberry Pi CM4 and not a CM4 performance model.",
    }


# ------------------------------------------------------------------------------------------------ verification
def verify(p: dict, inspect: dict, kernel: Optional[dict]) -> dict:
    h = inspect["HostConfig"]
    checks = []

    def check(name, requested, docker_value, kernel_value, ok, note=None):
        checks.append({"limit": name, "requested": requested, "docker_configured": docker_value,
                       "kernel_observed": kernel_value, "ok": ok, **({"note": note} if note else {})})

    lim = (kernel or {}).get("limits") or {}
    cpu = lim.get("cpu")
    if kernel is None:
        check("kernel", None, None, None, False, "kernel cgroup files unavailable: limits not verified")
    else:
        if p["cpus"] is None:
            check("cpu", None, h.get("NanoCpus") or None, cpu and cpu["cpu_equivalents"],
                  bool(cpu) and cpu["quota_us"] is None and not h.get("NanoCpus"))
        else:
            eq = cpu and cpu["cpu_equivalents"]
            check("cpu", p["cpus"], (h.get("NanoCpus") or 0) / 1e9, eq,
                  bool(eq) and abs(eq - p["cpus"]) < 1e-3 and abs((h.get("NanoCpus") or 0) / 1e9 - p["cpus"]) < 1e-3)
        mm = lim.get("memory_max_bytes")
        if p["memory_mib"] is None:
            check("memory", None, h.get("Memory") or None, mm, mm is None and not h.get("Memory"))
            check("swap", "docker_default", h.get("MemorySwap"), lim.get("memory_swap_max_bytes"), True,
                  "no memory limit: swap policy of the Docker VM applies")
        else:
            want = p["memory_mib"] * MiB
            check("memory", want, h.get("Memory"), mm, mm == want and h.get("Memory") == want)
            sw = lim.get("memory_swap_max_bytes")
            check("swap", 0, (h.get("MemorySwap") or 0) - (h.get("Memory") or 0), sw, sw == 0,
                  None if sw is not None else "memory.swap.max unavailable: swap not verified")
        if p.get("cpuset"):
            check("cpuset", p["cpuset"], h.get("CpusetCpus"), lim.get("cpuset_effective"),
                  lim.get("cpuset_effective") == p["cpuset"] and h.get("CpusetCpus") == p["cpuset"])
    return {"valid": all(c["ok"] for c in checks), "checks": checks,
            "cpu_affinity_note": "a CPU quota limits CPU time, not which or how many cores run threads; "
                                 "cpuset (affinity) is only applied when requested"}


def _observed(kernel: Optional[dict]) -> bool:
    """A usable kernel reading: taken inside a cgroup, with the CPU and memory limit files actually readable."""
    if not kernel or kernel.get("source") is None or not kernel.get("limits"):
        return False
    missing = set(kernel["limits"].get("unavailable") or [])
    return not ({"cpu.max", "memory.max"} & missing)


def verify_sampled(p: dict, seen: list[dict]) -> Optional[dict]:
    """Limits sampled DURING the run by the external collector, checked like any other reading.

    Compared only where the semantics match the request: Docker's configured CPU quota and memory limit, and the
    memory ceiling the kernel reports through stats (only when a memory limit was requested: without one, stats
    report the VM's memory, not a limit). The CPU quota is not in the stats, so its kernel value is not sampled.
    Returns None when nothing was sampled. A mismatch in ANY sampled combination is a mismatch for the run.
    """
    seen = [e for e in seen if "samples" in e]
    if not seen:
        return None
    want_mem = p["memory_mib"] * MiB if p.get("memory_mib") is not None else None
    bad, checks_ok = [], None
    for e in seen:
        if "mem_limit" not in e:  # the overflow bucket: too many distinct combinations is itself not a stable limit
            bad.append({"limit": "sampled_limits", "requested": None, "docker_configured": None,
                        "kernel_observed": None, "ok": False, "note": "more than "
                        f"{MAX_LIMIT_COMBINATIONS} distinct limit combinations sampled during the run"})
            continue
        nano, mem, ceiling = e.get("cfg_nano_cpus"), e.get("cfg_memory"), e.get("mem_limit")
        checks = []  # only values that were actually observed; a missing value is never a disagreement
        if nano is not None:
            cpu_cfg = nano / 1e9 or None
            checks.append({"limit": "cpu", "requested": p.get("cpus"), "docker_configured": cpu_cfg,
                           "kernel_observed": None, "ok": abs((cpu_cfg or 0) - (p.get("cpus") or 0)) < 1e-3,
                           "note": "CPU quota sampled from Docker's configuration; the kernel quota is not in the "
                                   "stats"})
        if mem is not None or (want_mem is not None and ceiling is not None):
            ok = True
            if mem is not None:
                ok = (mem or None) == want_mem
            if want_mem is not None and ceiling is not None:
                ok = ok and ceiling == want_mem
            checks.append({"limit": "memory", "requested": want_mem, "docker_configured": mem or None if mem
                           is not None else None, "kernel_observed": ceiling if want_mem is not None else None,
                           "ok": ok, **({} if want_mem is not None else {
                               "note": "no memory limit requested: the stats ceiling is the VM's memory and is "
                                       "not compared"})})
        swap = e.get("cfg_memory_swap")
        if want_mem is not None and mem is not None and swap is not None:  # swap disabled = MemorySwap == Memory
            checks.append({"limit": "swap", "requested": 0, "docker_configured": swap - mem, "kernel_observed": None,
                           "ok": swap == mem, "note": "swap sampled from Docker's configuration only"})
        if not checks:
            continue
        for c in checks:
            c.update(first_daemon_t=e.get("first_daemon_t"), last_daemon_t=e.get("last_daemon_t"),
                     samples=e.get("samples"))
        if all(c["ok"] for c in checks):
            checks_ok = checks_ok or checks
        else:
            bad.extend(c for c in checks if not c["ok"])
    return {"valid": not bad, "checks": bad or checks_ok or [],
            "combinations": len(seen), "samples": sum(e["samples"] for e in seen)}


def verify_observations(p: dict, observations: list[tuple[str, dict, Optional[dict]]],
                        sampled: Optional[dict] = None) -> dict:
    """One verification policy for EVERY piece of kernel evidence (controller reads and the workload's own reads).

    ``observations``: (source, Docker HostConfig at that time, cgroup reading or None). State:
    * ``mismatch``: at least one available reading disagrees with the request (or Docker's configuration),
      including limits sampled DURING the run (``sampled``, Phase 5B.2): a later restore cannot erase it;
    * ``verified``: at least one kernel reading is available and every available reading matches;
    * ``unavailable``: no reading at all (never presented as verified).
    """
    per = []
    for source, host_config, kernel in observations:
        if not _observed(kernel):
            per.append({"source": source, "available": False})
            continue
        v = verify(p, {"HostConfig": host_config or {}}, kernel)
        per.append({"source": source, "available": True, "valid": v["valid"], "checks": v["checks"]})
    if sampled is not None:
        per.append({"source": "sampled_during_run", "available": True, "valid": sampled["valid"],
                    "checks": sampled["checks"], "combinations": sampled["combinations"],
                    "samples": sampled["samples"]})
    avail = [o for o in per if o["available"]]
    bad = [o for o in avail if not o["valid"]]
    # sampled limits can INVALIDATE a run but never verify it alone: verification needs a full kernel reading
    kernel = [o for o in avail if o["source"] != "sampled_during_run"]
    state = "mismatch" if bad else "verified" if kernel else "unavailable"
    decisive = bad[0] if bad else (kernel[0] if kernel else None)
    checks = decisive["checks"] if decisive else [
        {"limit": "kernel", "requested": None, "docker_configured": None, "kernel_observed": None, "ok": False,
         "note": "no kernel cgroup reading was available: limits not verified"}]
    return {"valid": state == "verified", "state": state, "decisive_source": decisive and decisive["source"],
            "checks": checks, "observations": per,
            "cpu_affinity_note": "a CPU quota limits CPU time, not which or how many cores run threads; "
                                 "cpuset (affinity) is only applied when requested"}


def read_kernel(cid: str) -> Optional[dict]:
    files = ("cgroup.controllers",) + cgroup.LIMIT_FILES + ("memory.peak", "memory.events", "cpu.stat")
    script = "; ".join(f"echo '@@{n}'; cat /sys/fs/cgroup/{n} 2>/dev/null" for n in files)
    r = docker("exec", cid, "sh", "-c", script, timeout=20, check=False)
    if r.returncode != 0 or "@@cpu.max" not in r.stdout:
        return None
    parts, cur = {}, None
    for line in r.stdout.splitlines():
        if line.startswith("@@"):
            cur = line[2:]
            parts[cur] = ""
        elif cur:
            parts[cur] += line + "\n"
    out = cgroup.parse({k: (v if v.strip() else None) for k, v in parts.items()})
    out["source"] = "docker exec cat /sys/fs/cgroup/* (container cgroup namespace)"
    return out


# ------------------------------------------------------------------------------------------------ monitoring
def _ts(s: str) -> float:
    """RFC 3339 with nanoseconds (Docker daemon clock) -> epoch seconds (microsecond resolution)."""
    s = s.rstrip("Z")
    if "." in s:
        a, b = s.split(".", 1)
        s = f"{a}.{(b + '000000')[:6]}"
    return _dt.datetime.fromisoformat(s).replace(tzinfo=_dt.timezone.utc).timestamp()


class Monitor(threading.Thread):
    """External sampler: one stats request per interval; bounded; never inside the container."""

    def __init__(self, api: DockerAPI, cid: str, interval_s: float = 1.0):
        super().__init__(daemon=True, name="container-monitor")
        self.api, self.cid, self.interval = api, cid, interval_s
        self.samples: deque[dict] = deque(maxlen=MAX_SAMPLES)
        self.dropped = 0
        self.errors: list[str] = []
        self.stop_evt = threading.Event()
        # Phase 5B.2: every distinct resource-limit combination seen during the run, with first/last time and count.
        # Bounded, and independent of the bounded sample deque, so evicted samples cannot erase a mismatch.
        self.limits_seen: dict = {}

    def sample(self) -> Optional[dict]:
        s = self.api.get(f"/containers/{self.cid}/stats?stream=false&one-shot=true")
        if not s or not s.get("read") or s["read"].startswith("0001"):
            return None
        c, m = s["cpu_stats"], s.get("memory_stats") or {}
        st = m.get("stats") or {}
        th = c.get("throttling_data") or {}
        return {"daemon_t": _ts(s["read"]), "host_wall": time.time(),
                "cpu_total_ns": c["cpu_usage"]["total_usage"],
                "cpu_user_ns": c["cpu_usage"].get("usage_in_usermode"),
                "cpu_kernel_ns": c["cpu_usage"].get("usage_in_kernelmode"),
                "periods": th.get("periods"), "throttled_periods": th.get("throttled_periods"),
                "throttled_time_ns": th.get("throttled_time"),
                "mem_current": m.get("usage"), "mem_limit": m.get("limit"), "anon": st.get("anon"),
                "file": st.get("file"), "inactive_file": st.get("inactive_file"),
                "kernel": (st.get("kernel_stack") or 0) + (st.get("slab") or 0),
                "pids": (s.get("pids_stats") or {}).get("current"), **self._limits_now(m)}

    def _limits_now(self, m: dict) -> dict:
        """Limits in force at this sample: Docker's configured CPU/memory (inspect) and the memory CEILING the stats
        report from the kernel cgroup (``memory_stats.limit``; memory USAGE is never a limit)."""
        try:
            h = (self.api.get(f"/containers/{self.cid}/json") or {}).get("HostConfig") or {}
        except Exception:  # noqa: BLE001 - container may be gone; the stats part of the sample is still valid
            h = {}
        return {"cfg_nano_cpus": h.get("NanoCpus"), "cfg_memory": h.get("Memory"),
                "cfg_memory_swap": h.get("MemorySwap")}

    def _tally(self, x: dict) -> None:
        key = (x.get("mem_limit"), x.get("cfg_nano_cpus"), x.get("cfg_memory"), x.get("cfg_memory_swap"))
        e = self.limits_seen.get(key)
        if e is None:
            if len(self.limits_seen) >= MAX_LIMIT_COMBINATIONS:
                key = ("overflow",)
                e = self.limits_seen.setdefault(key, {"first_daemon_t": x["daemon_t"], "samples": 0})
            else:
                e = self.limits_seen[key] = {"mem_limit": key[0], "cfg_nano_cpus": key[1], "cfg_memory": key[2],
                                             "cfg_memory_swap": key[3], "first_daemon_t": x["daemon_t"],
                                             "samples": 0}
        e["samples"] += 1
        e["last_daemon_t"] = x["daemon_t"]

    def run(self):
        while not self.stop_evt.is_set():
            t0 = time.monotonic()
            try:
                x = self.sample()
                if x is not None:
                    self._tally(x)
                    if len(self.samples) == self.samples.maxlen:
                        self.dropped += 1
                    self.samples.append(x)
            except Exception as e:  # the container may have exited between checks
                if len(self.errors) < 20:
                    self.errors.append(f"{type(e).__name__}: {str(e)[:160]}")
            self.stop_evt.wait(max(0.0, self.interval - (time.monotonic() - t0)))


def summarize(samples: list[dict], cpus: Optional[float], t0: Optional[float] = None, t1: Optional[float] = None,
              key: str = "daemon_t") -> Optional[dict]:
    """Delta-based summary over the samples whose ``key`` time lies in [t0, t1] (all when None)."""
    xs = [s for s in samples if (t0 is None or s[key] >= t0) and (t1 is None or s[key] <= t1)]
    if len(xs) < 2:
        return {"samples": len(xs), "note": "fewer than two samples in the interval: no rates"}
    a, b = xs[0], xs[-1]
    el = b["daemon_t"] - a["daemon_t"]
    cpu_s = (b["cpu_total_ns"] - a["cpu_total_ns"]) / 1e9
    eq = cpu_s / el if el > 0 else None
    out = {"samples": len(xs), "elapsed_s": round(el, 3), "clock": "Docker daemon (stats 'read' timestamps)",
           "cpu_s": round(cpu_s, 3), "cpu_equivalents": round(eq, 3) if eq is not None else None,
           "cpu_fraction_of_quota": round(eq / cpus, 4) if (eq is not None and cpus) else None}
    if a.get("periods") is not None and b.get("periods") is not None:
        dp = b["periods"] - a["periods"]
        dt = b["throttled_periods"] - a["throttled_periods"]
        out.update(periods=dp, throttled_periods=dt, throttled_fraction=round(dt / dp, 4) if dp else None,
                   throttled_time_s=round((b["throttled_time_ns"] - a["throttled_time_ns"]) / 1e9, 3))
    mem = [s["mem_current"] for s in xs if s.get("mem_current") is not None]
    anon = [s["anon"] for s in xs if s.get("anon") is not None]
    if mem:
        out.update(memory_current_max_mib=round(max(mem) / MiB, 2), memory_current_mean_mib=round(sum(mem) / len(mem) / MiB, 2))
    if anon:
        out["anon_max_mib"] = round(max(anon) / MiB, 2)
    pids = [s["pids"] for s in xs if s.get("pids") is not None]
    if pids:
        out["pids_max"] = max(pids)
    return out


def phase_times(cid: str) -> dict:
    """MEDT_PHASE markers from ``docker logs -t`` (daemon clock)."""
    r = docker("logs", "-t", cid, timeout=30, check=False)
    out = {}
    for line in (r.stdout + "\n" + r.stderr).splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "MEDT_PHASE":
            try:
                out.setdefault(parts[2], _ts(parts[0]))
            except ValueError:
                pass
    return out


def log_tail(cid: str, n: int = 40) -> list[str]:
    r = docker("logs", "--tail", str(n), cid, timeout=30, check=False)
    return [ln[:300] for ln in (r.stdout + r.stderr).splitlines()[-n:]]


def oom_events(api: DockerAPI, cid: str, since: float, until: float) -> int:
    f = json.dumps({"container": [cid], "event": ["oom"]})
    try:
        raw = api._raw(f"GET /events?since={int(since)}&until={int(until) + 1}&filters={urllib.request.quote(f)} "
                       f"HTTP/1.1\r\nHost: docker\r\nConnection: close\r\n\r\n".encode())
    except Exception:
        return -1
    return raw.count(b'"oom"')


# ------------------------------------------------------------------------------------------------ outcome
def classify(*, state: dict, result: Optional[dict], requested_stop: Optional[str], kernel_end: Optional[dict],
             oom_event_count: int, exit_code_applies: bool = True,
             no_result_note: Optional[str] = None) -> tuple[str, Optional[str], dict]:
    """Outcome from corroborated evidence.

    * The workload's own result decides first: a workload that wrote a completed result and exited 0 is
      ``completed`` even if another process in the container was OOM-killed (Docker's ``OOMKilled`` is a
      container-level flag in cgroup v2); the kill is kept as evidence and a resource flag.
    * ``oom_killed`` only when the workload did NOT produce a result AND the exit is SIGKILL (137) AND an OOM kill is
      corroborated (Docker OOMKilled or an ``oom`` event). An exit code alone is never called OOM.
    * A saved result wins over the launcher's own stop request: a failure saved before or during cancellation stays
      ``failed`` (with its diagnostic); only a result that acknowledged the cancel is ``cancelled``. A deadline stop
      that the workload recorded as cancelled is ``incomplete``.
    * Without a result: controller-requested stops are ``cancelled`` (user) or ``incomplete`` (deadline); a failed
      workload is never ``completed``.
    * ``exit_code_applies`` is False for the complete simulator, which the controller always stops itself.
    """
    ev = (kernel_end or {}).get("counters", {}).get("memory_events") or {}
    code = state.get("ExitCode")
    oom_corroborated = bool(state.get("OOMKilled")) or (oom_event_count or 0) > 0
    evidence = {"exit_code": code, "docker_oom_killed": state.get("OOMKilled"),
                "docker_oom_events": oom_event_count, "memory_events_end": ev or None, "error": state.get("Error") or None,
                "requested_stop": requested_stop, "oom_corroborated": oom_corroborated}
    if result is not None:
        # Phase 5B.1: the saved workload result is AUTHORITATIVE. A launcher cancel never turns a committed
        # outcome (completed, or an operational failure) into a cancellation; the workload itself decides whether
        # it acknowledged the cancel (Phase 5A policy, unchanged).
        st = result.get("status")
        rr = result.get("reason")
        if requested_stop == "timeout" and st in (None, "cancelled"):
            return "incomplete", "controller deadline reached; workload stopped" + (f" ({rr})" if rr else ""), evidence
        if st == "completed":
            if exit_code_applies and code not in (0, None):
                return "failed", f"workload reported completed but exited {code}", evidence
            note = ("completed; a process inside the container was OOM-killed (see evidence)"
                    if oom_corroborated or ev.get("oom_kill") else None)
            return "completed", note, evidence
        if st in ("failed", "incomplete", "cancelled"):
            return st, rr or f"workload {st}", evidence
        return "failed", rr or f"workload exit {code} with unrecognised status {st!r}", evidence
    if requested_stop == "cancel":
        return "cancelled", ("cancelled by the controller; no workload result was found"
                             + (f" ({no_result_note})" if no_result_note else "")), evidence
    if code == 137 and oom_corroborated:
        return "oom_killed", (f"workload OOM-killed before writing a result (exit 137, Docker OOMKilled="
                              f"{state.get('OOMKilled')}, oom events={oom_event_count})"), evidence
    if requested_stop == "timeout":
        return "incomplete", "controller deadline reached before the workload wrote a result", evidence
    if code == 137:
        return "unexpected_exit", "killed (SIGKILL, exit 137) without OOM evidence and without a result", evidence
    return "unexpected_exit", f"container exited with code {code} without a workload result", evidence


# ------------------------------------------------------------------------------------------------ runner
def _workload_progress(d: Path) -> Optional[dict]:
    """ADR-0017: the embedded workload's own progress file (frames processed, phase), written once per second."""
    try:
        return json.loads((d / "progress.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def sample_usage(samples: list[dict]) -> Optional[dict]:
    """The latest external sample as usage figures (CPU from the last two samples' counter difference)."""
    if not samples:
        return None
    b = samples[-1]
    out = {"daemon_t": b.get("daemon_t"), "memory_mib": round(b["mem_current"] / MiB, 2) if b.get("mem_current")
           else None, "cpu_equivalents": None, "throttled_fraction": None}
    if len(samples) >= 2:
        a = samples[-2]
        dt = (b.get("daemon_t") or 0) - (a.get("daemon_t") or 0)
        if dt > 0 and b.get("cpu_total_ns") is not None and a.get("cpu_total_ns") is not None:
            out["cpu_equivalents"] = round((b["cpu_total_ns"] - a["cpu_total_ns"]) / 1e9 / dt, 3)
        dp = (b.get("periods") or 0) - (a.get("periods") or 0)
        if dp > 0:
            out["throttled_fraction"] = round(((b.get("throttled_periods") or 0) - (a.get("throttled_periods") or 0))
                                              / dp, 4)
    return out


class ContainerRun:
    """One constrained container experiment. Bounded: a deadline, then ``docker stop``, then ``docker rm -f``."""

    def __init__(self, *, workload: str, profile: dict, out_root: Path, name: str, spec: dict,
                 media_dir: Optional[Path] = None, image: str = IMAGE, interval_s: float = 1.0,
                 deadline_s: float = 1200.0, platform_: Optional[str] = None, api: Optional[DockerAPI] = None,
                 progress=None):
        assert workload in ("embedded_workload", "complete_simulator", "limit_check", "truncation_endurance",
                            "deployment_runner")
        self.workload, self.profile, self.name, self.spec = workload, profile, name, spec
        self.image, self.interval, self.deadline_s, self.platform = image, interval_s, deadline_s, platform_
        self.media_dir = media_dir
        self.api = api or DockerAPI()
        self.id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.dir = Path(out_root) / self.id
        self.cancel_evt = threading.Event()
        self.cid: Optional[str] = None
        self.eid: Optional[str] = None
        self.retrieval: dict = {"checked": [], "method": None}
        self.progress = progress  # ADR-0017: optional callable(dict); never raises into the run
        self._t0 = time.monotonic()

    def _emit(self, phase: str, **kw) -> None:
        if self.progress is None:
            return
        try:
            self.progress({"phase": phase, "id": self.id, "elapsed_s": round(time.monotonic() - self._t0, 2), **kw})
        except Exception:  # noqa: BLE001 - progress reporting must never change the experiment
            pass

    def _base_flags(self) -> list[str]:
        f = ["--name", f"medt-exp-{self.id}", "--label", f"medt-sim.experiment={self.id}",
             "--read-only", "--tmpfs", "/tmp:size=64m", "--cap-drop", "ALL",
             "--security-opt", "no-new-privileges:true", "--pids-limit", "512", "--init",
             "-v", f"{self.dir.resolve()}:/data/out"]
        if self.media_dir is not None:
            f += ["-v", f"{Path(self.media_dir).resolve()}:/data/media:ro"]
        if self.platform:
            f += ["--platform", self.platform]
        return f + run_flags(self.profile)

    def start(self) -> list[str]:
        self.dir.mkdir(parents=True, exist_ok=False)
        os.chmod(self.dir, 0o777)  # the container's non-root user writes results here (local, gitignored)
        if self.workload == "embedded_workload":
            (self.dir / "spec.json").write_text(json.dumps(self.spec, indent=1), encoding="utf-8")
            cmd = ["--network", "none", self.image, "python", "-m", "medt_sim.perf.embedded",
                   "--spec", "/data/out/spec.json", "--out", "/data/out/result.json"]
        elif self.workload == "limit_check":
            cmd = ["--network", "none", self.image, "python", "-m", "medt_sim.perf.limitcheck",
                   *self.spec["args"], "--out", "/data/out/result.json"]
        elif self.workload == "truncation_endurance":  # deliberately faulted; separate from algorithm benchmarks
            cmd = ["--network", "none", self.image, "python", "-m", "medt_sim.perf.endurance",
                   *self.spec["args"], "--out", "/data/out/result.json"]
        elif self.workload == "deployment_runner":  # Phase 6A: V1 bytes leave through a LOOPBACK-published port
            hw = []
            if self.spec.get("hardware"):
                (self.dir / "hardware.json").write_text(json.dumps(self.spec["hardware"]["config"], indent=1),
                                                         encoding="utf-8")
                hw = ["--hardware-config", "/data/out/hardware.json"]
            p = int(self.spec["port"])
            cmd = ["-p", f"127.0.0.1:{p}:{p}", self.image, "python", "-m", "medt_sim.hardware.deploy",
                   *self.spec["args"], *hw, "--out", "/data/out/result.json"]
        else:
            self.token = secrets.token_urlsafe(24)
            self.port = self.spec.get("port", 18765)
            (self.dir / "sim").mkdir()
            os.chmod(self.dir / "sim", 0o777)
            if self.spec.get("hardware"):  # Phase 6A: activated by the simulator at process start
                (self.dir / "hardware.json").write_text(json.dumps(self.spec["hardware"]["config"], indent=1),
                                                         encoding="utf-8")
            hw_env = ["-e", "MEDT_SIM_HARDWARE_CONFIG=/data/out/hardware.json"] if self.spec.get("hardware") else []
            cmd = [*hw_env, "-p", f"127.0.0.1:{self.port}:8765", "-e", f"MEDT_SIM_TOKEN={self.token}",
                   "-e", f"MEDT_SIM_DEV_ORIGINS=http://127.0.0.1:{self.port},http://localhost:{self.port}",
                   "-e", "MEDT_SIM_RESULTS_DIR=/data/out/sim", self.image]
        return ["run", "-d", *self._base_flags(), *cmd]

    # ------------------------------------------------------------------ simulator (Mode A) helpers
    def _http(self, method: str, path: str, body: Optional[dict] = None, timeout: float = 10.0):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-MEDT-Token": self.token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def _drive_simulator(self, t_end: float) -> tuple[Optional[dict], dict]:
        win: dict = {}
        while time.monotonic() < t_end:
            try:
                if self._http("GET", "/api/health").get("ok"):
                    break
            except (urllib.error.URLError, ConnectionError, OSError):
                pass
            time.sleep(0.25)
        else:
            raise TimeoutError("simulator did not become healthy")
        try:
            eid = self._http("POST", "/api/experiments/run", {"runs": [self.spec["run"]]})["queued"][0]
        except urllib.error.HTTPError as e:
            if not 400 <= e.code < 500:
                raise
            # Phase 6A.1: the simulator REFUSED the run (e.g. a --run override contradicting the hardware
            # configuration). Its refusal is the authoritative outcome: failed, with the API's reason (nothing ran).
            try:
                body = json.loads(e.read() or b"{}")  # the API's {"error": code, "detail": ...}
            except ValueError:
                body = {}
            msg = f"{body.get('error')}: {str(body.get('detail'))[:400]}" if isinstance(body, dict) else str(body)
            self.retrieval["checked"].append("POST /api/experiments/run (rejected)")
            return {"status": "failed", "rejected": True,
                    "reason": f"run rejected by the simulator (HTTP {e.code}): {msg}"}, win
        self.eid = eid
        while time.monotonic() < t_end and not self.cancel_evt.is_set():
            a = self._http("GET", "/api/experiments")["active"]
            ph = a["phase"] if a else None
            now = time.time()
            if ph == "measuring" and "measure_start_host" not in win:
                win["measure_start_host"] = now
            if ph != "measuring" and "measure_start_host" in win and "measure_end_host" not in win:
                win["measure_end_host"] = now
            if a is None or a.get("id") != eid:
                try:
                    res = self._http("GET", f"/api/experiments/{eid}")
                    if res.get("status"):
                        return res, win
                except urllib.error.HTTPError:
                    pass
            time.sleep(0.1)
        # Cancelled or out of time: ask the lab to stop, then WAIT (bounded) for the result it saves. The lab decides
        # the outcome (an observed operational failure is preserved as failed; Phase 5A policy).
        why = "launcher cancel" if self.cancel_evt.is_set() else "launcher deadline"
        try:
            self._http("POST", "/api/experiments/cancel")
            self.retrieval["cancel_posted"] = why
        except Exception as e:
            self.retrieval["cancel_error"] = f"{type(e).__name__}: {str(e)[:200]}"
        wait_end = time.monotonic() + RESULT_WAIT_S
        self.retrieval["checked"].append(f"GET /api/experiments/{eid} (bounded {RESULT_WAIT_S:.0f} s after {why})")
        while time.monotonic() < wait_end:
            try:
                a = self._http("GET", "/api/experiments")["active"]
                if a is None or a.get("id") != eid:
                    res = self._http("GET", f"/api/experiments/{eid}")
                    if res.get("status"):
                        self.retrieval["method"] = "http_after_stop_request"
                        return res, win
            except (urllib.error.URLError, ConnectionError, OSError, ValueError):
                pass
            time.sleep(0.2)
        return None, win

    def _result_file(self) -> Optional[dict]:
        """Fallback after the container stopped: the lab's own saved result on the mounted results directory."""
        sim = self.dir / "sim"
        eid = getattr(self, "eid", None)
        if eid:
            cands = [sim / f"{eid}.json"]
        else:
            cands = sorted(sim.glob("exp-*.json"))
            if len(cands) > 1:
                self.retrieval["checked"].append(f"{len(cands)} result files without a known experiment id: ambiguous")
                return None
        for f in cands:
            self.retrieval["checked"].append(f"results file sim/{f.name}")
            if f.is_file():
                try:
                    res = json.loads(f.read_text(encoding="utf-8"))
                except ValueError as e:
                    self.retrieval["file_error"] = f"unreadable: {e}"
                    return None
                if res.get("status"):
                    self.retrieval["method"] = "results_file"
                    return res
        return None

    # ------------------------------------------------------------------ main
    def run(self) -> dict:
        api = self.api
        rec: dict = {"schema": RECORD_SCHEMA, "id": self.id, "name": self.name, "workload": self.workload,
                     "requested_profile": self.profile, "image": self.image, "spec": self.spec,
                     "hardware": (self.spec or {}).get("hardware"),  # Phase 6A: nominal + requested
                     "created_wall": time.time(), "software_commit": _git_commit()}
        rec["environment"] = environment(api)
        args = self.start()
        self._emit("starting", dir=str(self.dir))
        rec["docker_run_args"] = [a if not a.startswith("MEDT_SIM_TOKEN=") else "MEDT_SIM_TOKEN=<redacted>"
                                  for a in args]
        t_start = time.time()
        requested_stop = None
        mon = None
        result = None
        sim_window: dict = {}
        try:
            self.cid = docker(*args, timeout=120).stdout.strip()
            mon = Monitor(api, self.cid, self.interval)
            mon.start()
            kernel = read_kernel(self.cid)
            insp = api.get(f"/containers/{self.cid}/json")
            rec["container"] = {"id": self.cid, "image_id": insp["Image"], "platform": insp.get("Platform"),
                                "image_architecture": api.get(f"/images/{insp['Image']}/json").get("Architecture"),
                                "privileged": insp["HostConfig"].get("Privileged"),
                                "cap_drop": insp["HostConfig"].get("CapDrop"),
                                "readonly_rootfs": insp["HostConfig"].get("ReadonlyRootfs"),
                                "network_mode": insp["HostConfig"].get("NetworkMode"),
                                "port_bindings": insp["HostConfig"].get("PortBindings"),
                                "mounts": [{"destination": m.get("Destination"), "rw": m.get("RW")}
                                           for m in insp.get("Mounts", [])],
                                "docker_socket_mounted": any("docker.sock" in str(m.get("Source"))
                                                             for m in insp.get("Mounts", []))}
            h = insp["HostConfig"]
            rec["docker_configured"] = {k: h.get(k) for k in ("NanoCpus", "CpuQuota", "CpuPeriod", "CpusetCpus",
                                                               "Memory", "MemorySwap", "MemoryReservation",
                                                               "PidsLimit", "OomKillDisable")}
            rec["kernel_observed_start"] = kernel
            ver = verify(self.profile, insp, kernel)
            if not _observed(kernel):  # exited before exec, or unreadable: decided later from every reading
                ver["deferred"] = True
            rec["verification"] = ver
            self._emit("limits_checked", valid=ver.get("valid"), deferred=bool(ver.get("deferred")),
                       checks=ver.get("checks"))
            if not ver["valid"] and not ver.get("deferred"):
                requested_stop = "limits_not_applied"
                docker("stop", "-t", "5", self.cid, timeout=60, check=False)
            else:
                t_end = time.monotonic() + self.deadline_s
                if self.workload == "complete_simulator":
                    try:
                        result, sim_window = self._drive_simulator(t_end)
                        if result is not None and self.retrieval["method"] is None:
                            self.retrieval["method"] = "http"
                        if self.retrieval.get("cancel_posted") or result is None:
                            requested_stop = "cancel" if self.cancel_evt.is_set() else "timeout"
                        rec["kernel_observed_end"] = read_kernel(self.cid)  # memory.peak / events before Stop
                    finally:
                        docker("stop", "-t", "20", self.cid, timeout=90, check=False)
                else:
                    last_emit = 0.0
                    while True:
                        st = api.get(f"/containers/{self.cid}/json")["State"]
                        if not st.get("Running"):
                            break
                        if time.monotonic() - last_emit >= 1.0:
                            last_emit = time.monotonic()
                            self._emit("running", workload=_workload_progress(self.dir),
                                       usage=sample_usage(list(mon.samples)[-2:]))
                        if self.cancel_evt.is_set() and requested_stop is None:
                            requested_stop = "cancel"
                            docker("stop", "-t", "20", self.cid, timeout=90, check=False)
                        elif time.monotonic() > t_end and requested_stop is None:
                            requested_stop = "timeout"
                            docker("stop", "-t", "20", self.cid, timeout=90, check=False)
                        time.sleep(0.25)
        except Exception as e:
            rec["controller_error"] = f"{type(e).__name__}: {str(e)[:400]}"
        finally:
            self._emit("collecting")
            if mon is not None:
                mon.stop_evt.set()
                mon.join(5)
            if self.cid:
                try:
                    docker("stop", "-t", "20", self.cid, timeout=90, check=False)
                    insp = api.get(f"/containers/{self.cid}/json")
                    h_end = insp.get("HostConfig") or {}
                    rec["docker_configured_end"] = {k: h_end.get(k) for k in (
                        "NanoCpus", "CpuQuota", "CpuPeriod", "CpusetCpus", "Memory", "MemorySwap",
                        "MemoryReservation", "PidsLimit", "OomKillDisable")}
                    rec["termination"] = {k: insp["State"].get(k) for k in ("Status", "ExitCode", "OOMKilled",
                                                                            "Error", "StartedAt", "FinishedAt")}
                    rec["phases_daemon_t"] = phase_times(self.cid)
                    rec["log_tail"] = log_tail(self.cid)
                    rec["oom_events"] = oom_events(api, self.cid, t_start - 5, time.time())
                finally:
                    rm = docker("rm", "-f", self.cid, timeout=60, check=False)
                    gone = docker("ps", "-a", "-q", "--filter", f"id={self.cid}", check=False).stdout.strip() == ""
                    rec["cleanup"] = {"removed": rm.returncode == 0 and gone}
        # workload result (written by the container, if it got that far); never claim "no result" without looking
        if self.workload == "complete_simulator":
            if result is None and rec.get("docker_configured") is not None:
                result = self._result_file()
        else:
            result_path = self.dir / "result.json"
            self.retrieval["checked"].append("results file result.json")
            if result_path.is_file():
                try:
                    result = json.loads(result_path.read_text(encoding="utf-8"))
                    self.retrieval["method"] = "results_file"
                except ValueError as e:
                    rec["result_error"] = f"unreadable workload result: {e}"
        self.retrieval["found"] = result is not None
        if result is None:
            self.retrieval["note"] = ("no authoritative workload result was available; the outcome is the launcher's "
                                      "own classification from container evidence (samples, exit state, logs kept)")
        rec["workload_result"] = result
        rec["workload_status"] = (result or {}).get("status")
        rec["workload_result_retrieval"] = self.retrieval
        rec["launcher"] = {"requested_stop": requested_stop, "cancel_requested": self.cancel_evt.is_set()}
        kernel_end = rec.get("kernel_observed_end") if self.workload == "complete_simulator" else             ((result or {}).get("cgroup_end") if result else None)
        if "verification" in rec:  # the SAME policy for every reading: controller start/end and the workload's own
            hc0, hc1 = rec.get("docker_configured") or {}, rec.get("docker_configured_end") or rec.get(
                "docker_configured") or {}
            obs = [("controller_start", hc0, rec.get("kernel_observed_start"))]
            if result is not None and "cgroup_start" in result:
                obs.append(("workload_start", hc0, result.get("cgroup_start")))
            if result is not None and "cgroup_end" in result:
                obs.append(("workload_end", hc1, result.get("cgroup_end")))
            if self.workload == "complete_simulator":
                obs.append(("controller_end", hc1, rec.get("kernel_observed_end")))
            seen = list(mon.limits_seen.values()) if mon else []
            rec["limits_sampled"] = {"combinations": seen, "note": (
                "limits sampled by the external collector at each stats sample (Docker configuration + the stats "
                "memory ceiling); a change that starts and ends entirely between two samples cannot be detected")}
            rec["verification"] = verify_observations(self.profile, obs, verify_sampled(self.profile, seen))
        samples = list(mon.samples) if mon else []
        cpus = self.profile.get("cpus")
        ph = rec.get("phases_daemon_t") or {}
        rec["resources"] = {
            "sampling": {"interval_s": self.interval, "samples": len(samples), "dropped": mon.dropped if mon else 0,
                         "errors": mon.errors if mon else [], "source": "Docker Engine API stats (one-shot), "
                         "outside the container"},
            "lifetime": summarize(samples, cpus),
            "measurement_window": (summarize(samples, cpus, ph.get("measure_start"), ph.get("measure_end"))
                                   if "measure_start" in ph and "measure_end" in ph else
                                   summarize(samples, cpus, sim_window.get("measure_start_host"),
                                             sim_window.get("measure_end_host"), key="host_wall")
                                   if sim_window.get("measure_end_host") else None),
            "window_alignment": ("workload MEDT_PHASE markers (docker logs -t, daemon clock)" if "measure_start" in ph
                                 else "host polling of the experiment phase (±0.1 s + sample interval)"
                                 if sim_window.get("measure_end_host") else None),
            "kernel_end": kernel_end,
            "memory_peak_mib_kernel": round(kernel_end["counters"]["memory_peak_bytes"] / MiB, 2)
            if kernel_end and kernel_end["counters"].get("memory_peak_bytes") else None,
            "samples": samples[-MAX_SAMPLES:],
        }
        vstate = (rec.get("verification") or {}).get("state", "unavailable")
        if requested_stop == "limits_not_applied" or vstate == "mismatch":
            v = rec["verification"]
            status, reason, evidence = "resource_limits_not_applied", (
                f"requested limits not enforced ({v.get('decisive_source')}): " + "; ".join(
                    f"{c['limit']}: requested {c['requested']}, docker {c['docker_configured']}, "
                    f"kernel {c['kernel_observed']}" for c in v["checks"] if not c["ok"])
                + (f"; workload outcome kept for diagnosis: {rec['workload_status']}" if rec.get("workload_status")
                   else "")), {}
        elif rec.get("controller_error") and result is None and not rec.get("termination"):
            status, reason, evidence = "failed", rec["controller_error"], {}
        else:
            status, reason, evidence = classify(
                state=rec.get("termination") or {}, result=result, requested_stop=requested_stop,
                kernel_end=kernel_end, oom_event_count=rec.get("oom_events", 0),
                exit_code_applies=self.workload != "complete_simulator",
                no_result_note="checked: " + ", ".join(self.retrieval["checked"]) if self.retrieval["checked"] else None)
            if status == "completed" and vstate != "verified":
                status, reason = "incomplete", ("workload completed but its resource limits could not be verified "
                                                "(no kernel cgroup reading): not a valid constrained trial")
        w = rec["resources"]["measurement_window"] or {}
        flags = []
        if w.get("throttled_periods"):
            flags.append("cpu_throttled")
        mev = ((kernel_end or {}).get("counters") or {}).get("memory_events") or {}
        if mev.get("max") or mev.get("high"):
            flags.append("memory_pressure")
        if mev.get("oom_kill") or status == "oom_killed":
            flags.append("oom_kill")
        if vstate == "mismatch":
            flags.append("limits_mismatch")
        elif vstate != "verified":
            flags.append("limits_unverified")
        rec.update(status=status, reason=reason, termination_evidence=evidence, resource_flags=flags,
                   finished_wall=time.time())
        tmp = self.dir / "record.tmp"
        tmp.write_text(json.dumps(rec, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, self.dir / "record.json")
        self._emit("finished", status=status, reason=reason)
        return rec


def _git_commit() -> Optional[str]:
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10,
                           cwd=Path(__file__).resolve().parents[3], stdin=subprocess.DEVNULL)
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], capture_output=True,
                               text=True, timeout=10, cwd=Path(__file__).resolve().parents[3],
                               stdin=subprocess.DEVNULL).stdout.strip()
        return r.stdout.strip() + ("-dirty" if dirty else "") if r.returncode == 0 else None
    except Exception:
        return None


class LocalRun:
    """The embedded workload as a plain HOST process (no container): the native-desktop baseline of Group A.

    No container limits exist, so there is no limit verification and no cgroup monitoring; the record carries the
    workload's own process measurements and the host context, labelled ``execution: local_desktop``."""

    def __init__(self, *, out_root: Path, name: str, spec: dict, python: Optional[str] = None, progress=None):
        self.name, self.spec = name, spec
        self.python = python or os.environ.get("MEDT_SIM_PYTHON") or "python"
        self.id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.dir = Path(out_root) / self.id
        self.cancel_evt = threading.Event()  # ADR-0017: the workload is asked to stop (its own cancel semantics)
        self.progress = progress
        self._t0 = time.monotonic()

    _emit = ContainerRun._emit

    def run(self) -> dict:
        import sys
        self.dir.mkdir(parents=True, exist_ok=False)
        (self.dir / "spec.json").write_text(json.dumps(self.spec, indent=1), encoding="utf-8")
        root = Path(__file__).resolve().parents[3]
        env = {**os.environ, "PYTHONPATH": str(root / "backend"), "MEDT_SIM_COMMIT": _git_commit() or "unknown"}
        t0 = time.time()
        self._emit("starting", dir=str(self.dir))
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        log = open(self.dir / "workload.log", "w+", encoding="utf-8", errors="replace")
        proc = subprocess.Popen([sys.executable, "-m", "medt_sim.perf.embedded", "--spec", str(self.dir / "spec.json"),
                                 "--out", str(self.dir / "result.json"), "--cancel-stdin"], stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=log, env=env, **kw)
        limit = time.monotonic() + float(self.spec.get("max_duration_s", 900)) + 120
        cancel_sent = False
        last_emit = 0.0
        while proc.poll() is None:
            if (self.cancel_evt.is_set() or time.monotonic() > limit) and not cancel_sent:
                cancel_sent = True  # the workload's own cancel (stdin, read even if sent during start-up): it stops
                try:                # and still writes its result
                    proc.stdin.write(b"cancel\n")
                    proc.stdin.close()
                except OSError:
                    pass
            elif cancel_sent and time.monotonic() > limit + 60:
                proc.kill()
            if time.monotonic() - last_emit >= 1.0:
                last_emit = time.monotonic()
                self._emit("running", workload=_workload_progress(self.dir), usage=None)
            time.sleep(0.2)
        self._emit("collecting")
        log.seek(0)

        class p:  # the completed process, as subprocess.run returned it before
            returncode = proc.returncode
            stderr = log.read()
        log.close()
        result = None
        f = self.dir / "result.json"
        if f.is_file():
            result = json.loads(f.read_text(encoding="utf-8"))
        st = result.get("status") if result else None
        status = st if st in ("completed", "failed", "incomplete", "cancelled") else "unexpected_exit"
        reason = (result or {}).get("reason") if result else f"workload exited {p.returncode} without a result"
        try:
            env_rec = environment(DockerAPI())
        except Exception:
            env_rec = {"host": {"platform": platform.platform(), "logical_cpus": psutil.cpu_count(),
                                "memory_bytes": psutil.virtual_memory().total}, "docker": None}
        rec = {"schema": RECORD_SCHEMA, "id": self.id, "name": self.name, "workload": "embedded_workload",
               "execution": "local_desktop", "requested_profile": {"name": "local_desktop", "cpus": None,
                                                                   "memory_mib": None, "label": "Local desktop process "
                                                                   "(no container, no limits)"},
               "spec": self.spec, "software_commit": _git_commit(), "created_wall": t0, "environment": env_rec,
               "container": {"image_architecture": platform.machine().lower().replace("x86_64", "amd64")},
               "verification": {"valid": None, "checks": [], "note": "no container: nothing to verify"},
               "workload_result": result, "status": status, "reason": reason,
               "termination": {"ExitCode": p.returncode}, "log_tail": (p.stderr or "").splitlines()[-20:],
               "resources": {"measurement_window": None, "lifetime": None, "memory_peak_mib_kernel": None,
                             "note": "no container cgroup: process-level measurements are in workload_result"},
               "resource_flags": [], "finished_wall": time.time(),
               "launcher": {"cancel_requested": self.cancel_evt.is_set()}}
        (self.dir / "record.json").write_text(json.dumps(rec, indent=1, default=str), encoding="utf-8")
        self._emit("finished", status=status, reason=reason)
        return rec
