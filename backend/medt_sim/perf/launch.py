"""Constrained runs started from the dashboard (ADR-0017).

The simulator never talks to Docker. It starts the host launcher ``scripts/medt_container.py embedded`` as a child
process, with an argument list built only from a validated ``LaunchSpec`` (no shell, no free-form Docker argument),
and follows it through ``MEDT_PROGRESS`` lines on the launcher's stdout. ``cancel`` on the launcher's stdin, or end
of input (this server stopped), cancels the run; the launcher stops and removes the container as before (ADR-0015).

Rules enforced here:

- off unless the operator enabled it (``--allow-container-launch``), and never inside a container;
- one run at a time; the run holds the coordinator's experiment ownership from admission until the launcher exits,
  so standalone and integrated sessions, Laboratory experiments and hardware activation are refused meanwhile (host
  load would distort the constrained measurement);
- runs always use the per-frame record (``frame_log``) and a 0.25 s external sampling interval.
"""
from __future__ import annotations

import collections
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..sources import list_media, media_dir

ROOT = Path(__file__).resolve().parents[3]
LAUNCHER = ROOT / "scripts" / "medt_container.py"
EXAMPLES = ROOT / "examples" / "hardware"
IMAGE = os.environ.get("MEDT_SIM_IMAGE_TAG", "medt-sim:local")
FRAME_LOG_LABEL = "medt-sim.frame-log"
SAMPLING_INTERVAL_S = 0.25
FRAME_LOG_MAX_S = 600.0
PROFILE_CHOICES = ("cm4_ceiling", "cm4_budget", "reduced", "severe", "desktop", "custom")
TERMINAL = ("finished", "failed_to_start")


class LaunchDisabled(RuntimeError):
    pass


class LaunchBusy(RuntimeError):
    pass


class LaunchSpec(BaseModel):
    """What the dashboard may ask for. Every value becomes one launcher argument after validation."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field("ui-run", pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$")
    target: Literal["profile", "hardware", "local"] = "profile"
    profile: Literal[PROFILE_CHOICES] = "cm4_budget"  # type: ignore[valid-type]
    cpus: Optional[float] = Field(None, ge=0.1, le=64)
    memory_mib: Optional[int] = Field(None, ge=64, le=65536)
    hardware: Optional[str] = Field(None, pattern=r"^(saved|example):[A-Za-z0-9][A-Za-z0-9._-]{0,80}$",
                                    description="'saved:<file>' (Hardware workspace) or 'example:<file>' "
                                                "(examples/hardware)")
    receiver_profile: Literal["experimental24", "legacy16"] = "experimental24"
    mode: Literal["realtime", "throughput"] = "realtime"
    source: Literal["synthetic", "video"] = "synthetic"
    scene: Literal["uniform", "static_shapes", "translating_object", "global_translation"] = "global_translation"
    width: int = Field(640, ge=64, le=1920)
    height: int = Field(480, ge=64, le=1920)
    fps: float = Field(30.0, gt=0, le=120)
    speed_px_per_frame: float = Field(2.0, ge=-64, le=64)
    seed: int = Field(1234, ge=0, le=2**31 - 1)
    video: Optional[str] = Field(None, max_length=200)
    process_width: int = Field(320, ge=64, le=1920)
    warmup_s: float = Field(2.0, ge=0, le=60)
    measure_s: float = Field(30.0, gt=0, le=FRAME_LOG_MAX_S)
    warmup_frames: int = Field(30, ge=0, le=1000)
    measure_frames: int = Field(600, ge=2, le=18_000)

    @model_validator(mode="after")
    def _check(self):
        if self.target == "profile" and self.profile == "custom" and self.cpus is None and self.memory_mib is None:
            raise ValueError("a custom profile needs cpus and/or memory_mib")
        if self.target == "profile" and self.profile != "custom" and (self.cpus is not None or
                                                                       self.memory_mib is not None):
            raise ValueError("cpus/memory_mib apply only to the custom profile")
        if self.target == "hardware" and not self.hardware:
            raise ValueError("target 'hardware' needs a hardware configuration")
        if self.source == "video":
            if not self.video:
                raise ValueError("source 'video' needs a video from the media folder")
            if self.video not in list_media():
                raise ValueError(f"video {self.video!r} is not in the media folder")
        return self


def _num(v: float) -> str:
    return f"{v:g}" if isinstance(v, float) else str(int(v))


BOARD_ORDER = {"cm4": 0, "cm5": 1, "pi_zero": 2, "pi_zero_2_w": 3, "custom": 4}
BOARD_SHORT = {"cm4": "CM4", "cm5": "CM5", "pi_zero_2_w": "Pi Zero 2 W", "pi_zero": "Pi Zero", "custom": "Custom"}


def _ram(mib: int) -> str:
    return f"{mib // 1024} GB" if mib >= 1024 and mib % 1024 == 0 else f"{mib} MB"


def _hw_option(cfg, ident: str, source: str) -> dict:
    """One dropdown entry: what the board is (nominal) and the limits the run will enforce (requested budget)."""
    d = cfg.docker_profile()
    board = BOARD_SHORT.get(cfg.module, cfg.module)
    return {"id": ident, "source": source, "name": cfg.name, "module": cfg.module,
            "board": cfg.spec.name if cfg.custom is None else cfg.custom.name,
            "ram_mib": cfg.ram_mib, "cpus": d["cpus"], "memory_mib": d["memory_mib"],
            "cv_threads": cfg.resources.cv_threads, "receiver_profile": cfg.tactile_profile,
            "label": f"{board} {_ram(cfg.ram_mib)}" + (f" · {cfg.name}" if source == "saved" else "")}


def hardware_options(hardware_mgr) -> list[dict]:
    """The shipped Docker examples (every CM4 and CM5 RAM size, Pi Zero, Pi Zero 2 W) and the user's saved
    configurations, with the limits the launcher will derive from each (ADR-0017). Examples first, by board and RAM."""
    from ..hardware.profiles import HardwareConfig
    ex = []
    for p in sorted(EXAMPLES.glob("*.json")):
        try:
            cfg = HardwareConfig.model_validate_json(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if cfg.compute_mode == "docker":
            ex.append(_hw_option(cfg, f"example:{p.stem}", "example"))
    ex.sort(key=lambda o: (BOARD_ORDER.get(o["module"], 9), o["ram_mib"], o["cpus"]))
    saved = []
    if hardware_mgr is not None:
        for s in hardware_mgr.saved():
            if not s.get("valid"):
                continue
            try:
                cfg = HardwareConfig.model_validate(hardware_mgr.load(s["file"]))
            except Exception:  # noqa: BLE001 - an unreadable file is simply not offered
                continue
            saved.append(_hw_option(cfg, f"saved:{s['file']}", "saved"))
    return ex + saved


class LaunchManager:
    def __init__(self, integration, hardware_mgr, out_root: Path, *, enabled: bool, in_container: bool,
                 launcher: Path = LAUNCHER, python: str = sys.executable, image: str = IMAGE):
        self.integration, self.hardware = integration, hardware_mgr
        self.out_root = Path(out_root)
        self.enabled, self.in_container = enabled, in_container
        self.launcher, self.python, self.image = Path(launcher), python, image
        self.lock = threading.Lock()
        self.proc: Optional[subprocess.Popen] = None
        self.owner: Optional[str] = None
        self.state: dict = {"state": "idle"}
        self.usage: collections.deque = collections.deque(maxlen=900)  # live chart (~15 min at 1 Hz)
        self.stderr: collections.deque = collections.deque(maxlen=40)
        self._threads: list[threading.Thread] = []

    # ------------------------------------------------------------------ availability
    def disabled_reason(self) -> Optional[str]:
        if self.in_container:
            return "constrained runs cannot be started from inside a container (no Docker access by design)"
        if not self.enabled:
            return ("starting constrained runs from the dashboard is off; start the simulator with "
                    "--allow-container-launch (ADR-0017), or use scripts/medt_container.py in a terminal")
        if not self.launcher.is_file():
            return f"launcher not found: {self.launcher}"
        return None

    def options(self) -> dict:
        return {"profiles": list(PROFILE_CHOICES), "hardware": hardware_options(self.hardware),
                "media": list_media(), "image": self.image, "sampling_interval_s": SAMPLING_INTERVAL_S,
                "frame_log_max_s": FRAME_LOG_MAX_S,
                "limits": {"measure_s": FRAME_LOG_MAX_S, "measure_frames": 18_000, "warmup_s": 60}}

    def snapshot(self) -> dict:
        with self.lock:
            st = dict(self.state)
        return {"enabled": self.disabled_reason() is None, "disabled_reason": self.disabled_reason(), "run": st,
                "usage": list(self.usage), "log_tail": list(self.stderr) if st.get("state") in TERMINAL else []}

    def active_run(self) -> tuple[bool, Optional[str]]:
        """(a launch is in progress, the id of its run if already known)."""
        with self.lock:
            st = self.state.get("state")
            return st not in TERMINAL and st != "idle", self.state.get("id")

    def preflight(self) -> dict:
        """Docker reachable, image present and recent enough (frame-log label), VM size. Read-only."""
        from .container import DockerAPI
        out: dict = {"docker": None, "image": None, "ok": False, "problems": []}
        try:
            api = DockerAPI()
            info = api.get("/info")
            out["docker"] = {"reachable": True, "server_version": info.get("ServerVersion"),
                             "vm_cpus": info.get("NCPU"), "vm_memory_mib": round((info.get("MemTotal") or 0) / 2**20)}
        except Exception as e:  # noqa: BLE001 - reported, never raised
            out["docker"] = {"reachable": False, "error": str(e)[:200]}
            out["problems"].append("Docker is not reachable: start Docker Desktop (or use a local run)")
            return out
        try:
            img = api.get(f"/images/{self.image}/json")
            labels = (img.get("Config") or {}).get("Labels") or {}
            out["image"] = {"tag": self.image, "present": True, "created": img.get("Created"),
                            "revision": labels.get("org.opencontainers.image.revision"),
                            "frame_log": labels.get(FRAME_LOG_LABEL) == "1"}
            if not out["image"]["frame_log"]:
                out["problems"].append(f"image {self.image} predates per-frame recording; rebuild it: "
                                       f"docker build --target runtime -t {self.image} .")
        except Exception:  # noqa: BLE001
            out["image"] = {"tag": self.image, "present": False}
            out["problems"].append(f"image {self.image} not found; build it: "
                                   f"docker build --target runtime -t {self.image} .")
        out["ok"] = not out["problems"]
        return out

    # ------------------------------------------------------------------ argument list
    def _hardware_path(self, ref: str) -> Path:
        kind, _, name = ref.partition(":")
        if kind == "saved":
            self.hardware.load(name)  # validates (raises FileNotFoundError / ValidationError)
            return self.hardware._path(name)
        p = EXAMPLES / f"{name}.json"
        if not p.is_file() or p.parent.resolve() != EXAMPLES.resolve():
            raise FileNotFoundError(ref)
        return p

    def argv(self, spec: LaunchSpec) -> list[str]:
        """The launcher command line. Built only from validated values; every option uses the '--opt=value' form."""
        a = [self.python, str(self.launcher), "embedded", f"--name={spec.name}", f"--out-root={self.out_root}",
             "--progress-json", "--control-stdin", f"--interval={SAMPLING_INTERVAL_S:g}",
             f"--media-dir={media_dir()}", f"--image={self.image}", "--frame-log=true",
             f"--frame-log-max-s={FRAME_LOG_MAX_S:g}", f"--mode={spec.mode}", f"--source={spec.source}",
             f"--process-width={spec.process_width}"]
        if spec.target == "local":
            a.append("--local")
        elif spec.target == "profile":
            a.append(f"--profile={spec.profile}")
            if spec.cpus is not None:
                a.append(f"--cpus={spec.cpus:g}")
            if spec.memory_mib is not None:
                a.append(f"--memory-mib={spec.memory_mib}")
        if spec.target == "hardware":
            a.append(f"--hardware-config={self._hardware_path(spec.hardware)}")  # derives limits and receiver
        else:
            a.append(f"--receiver-profile={spec.receiver_profile}")
        if spec.source == "synthetic":
            a += [f"--scene={spec.scene}", f"--width={spec.width}", f"--height={spec.height}", f"--fps={spec.fps:g}",
                  f"--speed-px-per-frame={spec.speed_px_per_frame:g}", f"--seed={spec.seed}"]
        else:
            a.append(f"--video={spec.video}")
        if spec.mode == "realtime":
            cap = spec.warmup_s + spec.measure_s + 60
            a += [f"--warmup-s={spec.warmup_s:g}", f"--measure-s={spec.measure_s:g}"]
        else:
            cap = 900.0
            a += [f"--warmup-frames={spec.warmup_frames}", f"--measure-frames={spec.measure_frames}"]
        a += [f"--max-duration-s={cap:g}", f"--deadline-s={cap + 300:g}"]
        return a

    # ------------------------------------------------------------------ lifecycle
    def launch(self, data: dict) -> dict:
        why = self.disabled_reason()
        if why:
            raise LaunchDisabled(why)
        spec = LaunchSpec.model_validate(data)
        argv = self.argv(spec)
        with self.lock:
            if self.state.get("state") in ("starting", "running", "cancelling"):
                raise LaunchBusy(f"constrained run {self.state.get('name')!r} is {self.state['state']}")
            owner = f"constrained run {spec.name}"

            def precheck():  # under the operation gate: nothing else may be using the engines
                why = self.hardware.busy_reason() if self.hardware is not None else None
                if why:
                    raise LaunchBusy(f"{why}; stop it before starting a constrained run")
            self.integration.acquire_experiment(owner, precheck=precheck)
            self.owner = owner
            self.usage.clear()
            self.stderr.clear()
            self.state = {"state": "starting", "name": spec.name, "spec": spec.model_dump(), "target": spec.target,
                          "started_wall": time.time(), "phase": "starting", "id": None, "workload": None,
                          "result": None, "cancel_requested": False}
            env = {**os.environ, "PYTHONPATH": str(ROOT / "backend"), "PYTHONUNBUFFERED": "1"}
            try:
                self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.PIPE, cwd=str(ROOT), env=env, text=True,
                                             encoding="utf-8", errors="replace", bufsize=1)
            except OSError as e:
                self.state.update(state="failed_to_start", phase="failed_to_start", error=str(e)[:300])
                self._release()
                raise
            self._threads = [threading.Thread(target=self._read_stdout, name="launch-stdout", daemon=True),
                             threading.Thread(target=self._read_stderr, name="launch-stderr", daemon=True)]
            for t in self._threads:
                t.start()
        return self.snapshot()

    def _release(self) -> None:
        if self.owner is not None:
            self.integration.release_experiment(self.owner)
            self.owner = None

    def _read_stderr(self) -> None:
        proc = self.proc
        for line in proc.stderr:
            line = line.rstrip()
            if line and not line.startswith("MEDT_PHASE"):
                self.stderr.append(line[:300])

    def _read_stdout(self) -> None:
        proc = self.proc
        for line in proc.stdout:
            if not line.startswith("MEDT_PROGRESS "):
                continue
            try:
                ev = json.loads(line[len("MEDT_PROGRESS "):])
            except ValueError:
                continue
            with self.lock:
                st = self.state
                st["phase"] = ev.get("phase")
                st["id"] = ev.get("id") or st.get("id")
                st["elapsed_s"] = ev.get("elapsed_s")
                if st["state"] == "starting":
                    st["state"] = "running"
                if ev.get("phase") == "limits_checked":
                    st["limits"] = {"valid": ev.get("valid"), "deferred": ev.get("deferred"),
                                    "checks": ev.get("checks")}
                if ev.get("phase") == "running":
                    st["workload"] = ev.get("workload")
                    u = ev.get("usage")
                    if u:
                        st["usage"] = u
                    self.usage.append({"elapsed_s": ev.get("elapsed_s"), **(u or {}),
                                       "frames": (ev.get("workload") or {}).get("frames")})
                if ev.get("phase") == "finished":
                    st["result"] = {"status": ev.get("status"), "reason": ev.get("reason"), "id": ev.get("id")}
        code = proc.wait()
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(5)
        with self.lock:
            st = self.state
            if st.get("result") is None:
                st["result"] = {"status": "launcher_failed", "id": st.get("id"),
                                "reason": f"the launcher exited ({code}) before writing a record"
                                          + (f": {self.stderr[-1]}" if self.stderr else "")}
            st.update(state="finished", phase="finished", exit_code=code, finished_wall=time.time())
            self._release()

    def cancel(self) -> dict:
        with self.lock:
            if self.state.get("state") not in ("starting", "running") or self.proc is None:
                raise LaunchBusy("no constrained run is running")
            self.state["state"] = "cancelling"
            self.state["cancel_requested"] = True
            try:
                self.proc.stdin.write("cancel\n")
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass
        return self.snapshot()

    def shutdown(self, timeout_s: float = 90.0) -> None:
        """Server shutdown: cancel and wait (bounded) so the launcher removes its container before we exit. If the
        server dies instead, the launcher sees end of input on stdin and cancels on its own."""
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.stdin.write("cancel\n")
            proc.stdin.flush()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout_s)
        except subprocess.TimeoutExpired:
            pass
