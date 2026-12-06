"""Phase 5B: constrained-run results in the Performance Laboratory (read, summarize, compare, import, export).

Records are written by the host-side controller (``scripts/medt_container.py``) to ``results/constrained/<id>/
record.json`` (``MEDT_SIM_CONSTRAINED_DIR``). The simulator only READS them, plus imported records (validated JSON
uploads, stored under ``imported/``). It never controls Docker: there is no container-launch API.

A summary row keeps the workload boundary, resource profile, platform, input, instrumentation and execution mode
next to every figure, so a complete-simulator container and an isolated embedded-workload benchmark are never shown
as equivalent. ``compare`` reports every difference that makes figures non-comparable.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Optional

from .container import RECORD_SCHEMA

MAX_IMPORT_BYTES = 16 * 1024 * 1024
MAX_RECORDS = 500
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
WORKLOAD_LABELS = {"embedded_workload": "Isolated embedded workload (CM4-intended boundary)",
                   "complete_simulator": "Complete simulator container",
                   "limit_check": "Resource-limit verification workload",
                   "truncation_endurance": "Sustained-truncation fault experiment (deliberately faulted)"}


def constrained_dir() -> Path:
    env = os.environ.get("MEDT_SIM_CONSTRAINED_DIR")
    return Path(env).resolve() if env else (Path(__file__).resolve().parents[3] / "results" / "constrained")


def _g(d, *path, default=None):
    for p in path:
        if not isinstance(d, dict):
            return default
        d = d.get(p)
    return default if d is None else d


def summarize(rec: dict) -> dict:
    w = rec.get("workload_result") or {}
    prof = rec.get("requested_profile") or {}
    res = rec.get("resources") or {}
    win = res.get("measurement_window") or {}
    kind = rec.get("workload")
    row = {"id": rec.get("id"), "name": rec.get("name"), "created_wall": rec.get("created_wall"),
           "status": rec.get("status"), "reason": rec.get("reason"), "imported": bool(rec.get("_imported")),
           "workload": kind, "workload_label": WORKLOAD_LABELS.get(kind, kind),
           "execution": rec.get("execution", "container"),
           "frame_log": bool(w.get("frame_log")),  # ADR-0017: a per-frame record exists for this run
           "profile": prof.get("name"), "profile_label": prof.get("label"),
           **_limits(rec),
           "architecture": _g(rec, "container", "image_architecture"),
           "emulated": _emulated(rec),
           "platform": _g(rec, "environment", "docker", "os"), "software_commit": rec.get("software_commit"),
           "image_id": (_g(rec, "container", "image_id") or "")[:19] or None,
           "flags": rec.get("resource_flags") or [],
           "workload_status": rec.get("workload_status", w.get("status") if w else None),
           "cpu_equivalents": win.get("cpu_equivalents"), "cpu_fraction_of_quota": win.get("cpu_fraction_of_quota"),
           "throttled_fraction": win.get("throttled_fraction"), "throttled_time_s": win.get("throttled_time_s"),
           "memory_current_max_mib": win.get("memory_current_max_mib"), "anon_max_mib": win.get("anon_max_mib"),
           "memory_peak_mib_kernel": res.get("memory_peak_mib_kernel"),
           "window_alignment": res.get("window_alignment"), "window_samples": win.get("samples")}
    if kind == "embedded_workload":
        sp = w.get("spec") or rec.get("spec") or {}
        rates = _g(w, "window", "rates") or {}
        lat = w.get("latency_ms") or {}
        row.update(benchmark_mode=sp.get("mode"), instrumentation=sp.get("instrumentation"),
                   receiver_profile=sp.get("profile"), process_width=sp.get("process_width"),
                   compensation=sp.get("compensation"), cv_threads=sp.get("cv_threads"),
                   opencv_threads=_g(w, "environment", "opencv_threads"),
                   input=_input_label(w.get("input")),
                   fps=rates.get("completed_fps_acquisition_inclusive", rates.get("completed_fps")),
                   processing_only_fps=rates.get("processing_only_fps"), input_fps=rates.get("input_fps"),
                   superseded_fraction=rates.get("superseded_fraction"),
                   latency_p50_ms=_g(lat, "total_ms", "p50"), latency_p95_ms=_g(lat, "total_ms", "p95"),
                   latency_label="embedded per-frame total (pipeline + classify + export + V1 encode)",
                   frames=_g(w, "counts", "completed"), packets=_g(w, "counts", "packets_prepared"),
                   packets_valid=_g(w, "packets", "verification", "valid"),
                   process_cpu_equivalents=_g(w, "window", "cpu", "cpu_equivalents_used"),
                   process_rss_peak_mb=_g(w, "process", "rss_peak_sampled_mb"),
                   config_id=_g(w, "resolved_config", "classifier_id"))
    elif kind == "complete_simulator":
        sp = w.get("spec") or {}
        m = w.get("measurement") or {}
        rates = m.get("rates") or {}
        tot = _g(m, "stats", "total") or {}
        row.update(benchmark_mode=sp.get("playback", "realtime"), instrumentation=sp.get("instrumentation"),
                   receiver_profile=sp.get("profile"), process_width=sp.get("process_width"),
                   compensation=sp.get("compensation"), cv_threads=None,
                   opencv_threads=_g(w, "environment", "opencv_threads"),
                   input=_input_label(w.get("input")) or (f"synthetic {sp.get('synthetic', {}).get('scene')}"
                                                          if sp.get("source_kind") == "synthetic" else sp.get("video")),
                   fps=rates.get("processing_fps"), processing_only_fps=None, input_fps=rates.get("capture_fps"),
                   superseded_fraction=None, latency_p50_ms=tot.get("p50"), latency_p95_ms=tot.get("p95"),
                   latency_label="vision pipeline total only (the simulator also runs comms, receiver, ERM, API)",
                   frames=m.get("frames_processed"), packets=_g(m, "counters", "comms", "generated"),
                   packets_valid=_g(m, "counters", "comms", "accepted"),
                   process_cpu_equivalents=_g(m, "resources", "cpu_from_cpu_times", "backend_cpu_equivalents"),
                   process_rss_peak_mb=_g(m, "resources", "sampled", "rss_mb_peak"), config_id=None)
    else:
        row.update(benchmark_mode=None, instrumentation=None, receiver_profile=None, process_width=None,
                   compensation=None, input=None, fps=None, latency_p50_ms=None, latency_p95_ms=None,
                   check=w.get("check"), check_result={k: w.get(k) for k in (
                       "cpu_equivalents", "nr_throttled", "throttled_s", "child_killed_by_sigkill",
                       "last_reported_mib", "memory_events_delta") if k in w})
    row["valid_constrained_trial"] = row["status"] == "completed" and row["verification_state"] in (
        "verified", "not_applicable")
    return row


MiB = 1024 * 1024


def verification_state(rec: dict) -> str:
    """verified | mismatch | unavailable | not_applicable (local desktop). Records written before Phase 5B.1 have no
    ``state``: derived from their checks (a kernel value that disagrees = mismatch; no kernel value = unavailable)."""
    if rec.get("execution") == "local_desktop":
        return "not_applicable"
    v = rec.get("verification") or {}
    if v.get("state") in ("verified", "mismatch", "unavailable"):
        return v["state"]
    if v.get("valid") is True:
        return "verified"
    checks = v.get("checks") or []
    if any(not c.get("ok") and c.get("limit") != "kernel" and c.get("kernel_observed") is not None for c in checks):
        return "mismatch"
    return "unavailable"


def _limits(rec: dict) -> dict:
    """Requested, Docker-configured and kernel-observed limits, kept apart. ``None`` = no limit (with the matching
    ``*_known`` flag True) or unknown (``*_known`` False). Kernel values are only *effective* when verified."""
    prof = rec.get("requested_profile") or {}
    state = verification_state(rec)
    out = {"requested_cpus": prof.get("cpus"), "requested_memory_mib": prof.get("memory_mib"),
           "cpuset": prof.get("cpuset"), "verification_state": state,
           "limits_verified": None if state == "not_applicable" else state == "verified",
           "docker_limits_known": False, "docker_cpus": None, "docker_memory_mib": None,
           "kernel_limits_known": False, "kernel_cpus": None, "kernel_memory_mib": None,
           "verification_source": _g(rec, "verification", "decisive_source")}
    dc = rec.get("docker_configured_end") or rec.get("docker_configured")
    if isinstance(dc, dict) and state != "not_applicable":
        out["docker_limits_known"] = True
        out["docker_cpus"] = (dc.get("NanoCpus") or 0) / 1e9 or None
        out["docker_memory_mib"] = round(dc["Memory"] / MiB, 2) if dc.get("Memory") else None
    checks = {c.get("limit"): c for c in (_g(rec, "verification", "checks") or [])}
    sampled = _g(rec, "verification", "decisive_source") == "sampled_during_run"
    if state == "mismatch" and ("cpu" in checks or "memory" in checks):
        # the Docker values that go with the deciding evidence (a later restore must not hide them)
        if "cpu" in checks:
            out["docker_cpus"] = checks["cpu"].get("docker_configured") or None
        if "memory" in checks:
            dm = checks["memory"].get("docker_configured")
            out["docker_memory_mib"] = round(dm / MiB, 2) if isinstance(dm, (int, float)) and dm else None
        out["docker_limits_known"] = True
    if state in ("verified", "mismatch") and ("cpu" in checks or "memory" in checks):
        out["kernel_limits_known"] = True
        out["kernel_cpus"] = _g(checks, "cpu", "kernel_observed")
        km = _g(checks, "memory", "kernel_observed")
        out["kernel_memory_mib"] = round(km / MiB, 2) if isinstance(km, (int, float)) else None
    # a value that was not observed is not "no limit" (sampled CPU quota: Docker's configuration only)
    out["kernel_cpus_observed"] = out["kernel_limits_known"] and not (sampled or "cpu" not in checks)
    out["kernel_memory_observed"] = out["kernel_limits_known"] and "memory" in checks
    return out


_ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def _emulated(rec: dict) -> bool:
    """Image architecture differs from the Docker engine's (names normalized: x86_64 = amd64, aarch64 = arm64)."""
    img, eng = _g(rec, "container", "image_architecture"), _g(rec, "environment", "docker", "architecture")
    if img is None or eng is None or rec.get("execution") == "local_desktop":
        return False
    return _ARCH.get(str(img).lower(), img) != _ARCH.get(str(eng).lower(), eng)


def _input_label(inp) -> Optional[str]:
    if not isinstance(inp, dict):
        return None
    if inp.get("kind") == "synthetic":
        s = inp.get("settings") or {}
        return (f"synthetic {s.get('scene')} {s.get('width')}x{s.get('height')}@{s.get('fps')} "
                f"seed {s.get('seed')}")
    if inp.get("kind") == "video":
        return f"video {inp.get('file')} sha256 {str(inp.get('sha256'))[:12]}"
    return inp.get("kind")


COMPARE_KEYS = [("workload", "workload boundary"), ("execution", "execution environment"), ("benchmark_mode", "execution mode"), ("profile", "resource profile"),
                ("architecture", "platform architecture"), ("emulated", "emulation"), ("input", "input"),
                ("instrumentation", "instrumentation mode"), ("receiver_profile", "receiver profile"),
                ("process_width", "processing width"), ("compensation", "motion compensation"),
                ("cv_threads", "OpenCV thread setting"), ("verification_state", "limit verification")]


def compare(recs: list[dict]) -> dict:
    rows = [summarize(r) for r in recs]
    diffs = []
    for k, label in COMPARE_KEYS:
        vals = {json.dumps(r.get(k)) for r in rows}
        if len(vals) > 1:
            diffs.append({"field": k, "label": label, "values": {r["id"]: r.get(k) for r in rows}})
    warnings = []
    if len({r["workload"] for r in rows}) > 1:
        warnings.append("Different workload boundaries: the complete simulator container also runs comms, the "
                        "receiver, ERM model, API and telemetry; the embedded workload runs only the CM4-intended "
                        "pipeline. Total CPU and FPS are not the same work; compare stage measurements instead.")
    if len({r.get("benchmark_mode") for r in rows}) > 1:
        warnings.append("Real-time results are source-limited; throughput results are not a camera input rate.")
    mism = [r["name"] for r in rows if r.get("verification_state") == "mismatch"]
    unver = [r["name"] for r in rows if r.get("verification_state") == "unavailable"]
    if mism:
        warnings.append("Resource limits MISMATCHED (kernel/Docker differ from the request): " + ", ".join(mism)
                        + ". Not valid constrained trials: their figures are diagnostic only.")
    if unver:
        warnings.append("Resource limits could not be verified: " + ", ".join(unver)
                        + ". Not verified constrained trials: their figures are diagnostic only.")
    if any(r.get("status") != "completed" for r in rows):
        warnings.append("At least one run did not complete; its figures are partial evidence.")
    if any(r.get("emulated") for r in rows):
        warnings.append("Emulated-architecture timing is not native performance (and never CM4 performance).")
    warnings.append("Desktop/container measurements only: no figure here is physical Raspberry Pi CM4 performance.")
    return {"rows": rows, "differences": diffs, "warnings": warnings,
            "diagnostic_only": [r["id"] for r in rows if not r.get("valid_constrained_trial")]}


CSV_FIELDS = ["id", "name", "status", "workload_status", "valid_constrained_trial", "workload", "execution",
              "benchmark_mode", "profile", "requested_cpus", "requested_memory_mib", "docker_cpus", "docker_memory_mib",
              "kernel_cpus", "kernel_cpus_observed", "kernel_memory_mib", "verification_state",
              "verification_source", "limits_verified",
              "architecture", "emulated", "input", "instrumentation", "receiver_profile", "process_width",
              "compensation", "cv_threads", "opencv_threads", "fps", "processing_only_fps", "input_fps",
              "superseded_fraction", "latency_p50_ms", "latency_p95_ms", "frames", "packets", "cpu_equivalents",
              "cpu_fraction_of_quota", "throttled_fraction", "throttled_time_s", "memory_current_max_mib",
              "anon_max_mib", "memory_peak_mib_kernel", "process_cpu_equivalents", "process_rss_peak_mb", "flags",
              "software_commit", "image_id", "reason"]


def export_csv(recs: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in recs:
        row = summarize(r)
        row["flags"] = ";".join(row.get("flags") or [])
        w.writerow(row)
    return buf.getvalue()


class ConstrainedStore:
    def __init__(self, directory: Optional[Path] = None):
        self.dir = Path(directory) if directory else constrained_dir()

    def _files(self) -> list[Path]:
        if not self.dir.is_dir():
            return []
        fs = list(self.dir.glob("*/record.json")) + list(self.dir.glob("imported/*/record.json"))
        return sorted(fs, key=lambda p: p.stat().st_mtime, reverse=True)[:MAX_RECORDS]

    def _load(self, f: Path) -> Optional[dict]:
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(r, dict) or r.get("schema") != RECORD_SCHEMA:
            return None
        r["_imported"] = f.parent.parent.name == "imported"
        return r

    def summaries(self) -> list[dict]:
        out = []
        for f in self._files():
            r = self._load(f)
            if r is not None:
                row = summarize(r)
                # "frames" is offered only while the saved per-frame record is on disk (it is kept across restarts
                # in the run's directory; a record whose frames file was removed is listed without it)
                row["frame_log"] = row["frame_log"] and (f.parent / "frames.jsonl.gz").is_file()
                out.append(row)
        return out

    def run_dir(self, rid: str) -> Optional[Path]:
        """ADR-0017: the directory holding a run's record (and its frames.jsonl.gz, if any)."""
        if not _ID.match(rid or ""):
            return None
        for d in (self.dir / rid, self.dir / "imported" / rid):
            if (d / "record.json").is_file():
                return d
        return None

    def delete(self, rid: str) -> bool:
        """Delete one run: its whole directory (record, result, frames, logs). Only a directory directly inside the
        results folder (or its ``imported`` folder) that holds a record is removed; links are refused. False if the
        run does not exist."""
        d = self.run_dir(rid)
        if d is None:
            return False
        root = self.dir.resolve()
        if d.is_symlink() or d.resolve().parent not in (root, root / "imported"):
            raise ValueError("refusing to delete a run directory outside the results folder")
        shutil.rmtree(d)
        return True

    def get(self, rid: str) -> Optional[dict]:
        if not _ID.match(rid or ""):
            return None
        for f in (self.dir / rid / "record.json", self.dir / "imported" / rid / "record.json"):
            if f.is_file():
                return self._load(f)
        return None

    def import_record(self, body: bytes) -> dict:
        if len(body) > MAX_IMPORT_BYTES:
            raise ValueError(f"record larger than {MAX_IMPORT_BYTES} bytes")
        r = json.loads(body)
        if not isinstance(r, dict) or r.get("schema") != RECORD_SCHEMA:
            raise ValueError(f"not a {RECORD_SCHEMA} record")
        for k in ("id", "workload", "requested_profile", "status"):
            if k not in r:
                raise ValueError(f"record has no {k!r}")
        rid = str(r["id"])
        if not _ID.match(rid):
            raise ValueError("invalid record id")
        if self.get(rid) is not None:
            rid = f"{rid}-imp{uuid.uuid4().hex[:4]}"
            r["id"] = rid
        d = self.dir / "imported" / rid
        d.mkdir(parents=True, exist_ok=False)
        (d / "record.json").write_text(json.dumps(r, indent=1), encoding="utf-8")
        return {"imported": rid}
