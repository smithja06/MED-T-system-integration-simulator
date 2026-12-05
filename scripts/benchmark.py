"""Reproducible engine benchmark (PERF-01). Runs the real engine in-process (no HTTP, no browser).

Everything reported comes from the engine's own event stream, captured through ``Engine(event_sink=...)``:

* Common-window throughput: capture, completion and unique-publication counts over ONE window [t0, t1]
  after warm-up, divided by the same duration.
* Session accounting: the engine's disjoint counters (captured = completed + superseded + discarded + failed
  + queued + in_flight) read after Stop.
* Stage latency: p50/p95/p99/max per stage over completed frames after warm-up, taken from the per-frame
  stage_ms of each completed frame (not from the dashboard's rolling window).
* Metadata: host, OS, Python, OpenCV and its thread count, numpy, git commit, full configuration.

Window (PERF-01B): every count uses ONE interval ``(t0, t1]`` in engine monotonic ns:
  t0 = session_start (the ``session_start`` event logged when the session's workers are launched) + warm-up
  t1 = session_end   (the ``session_end`` event logged when Stop completes)
The benchmark's own post-launch clock is NOT used. ``--warmup-s`` (default 1.0) is excluded from throughput and
latency summaries. It stays included in session accounting, which always covers the whole session.

Event timestamps used per count:
  captured   -> ``captured.t_ns``
  completed  -> ``completed.end_ns``
  superseded -> ``superseded.t_ns``
  published  -> ``published.t_ns``: the FIRST cache commit of each distinct (session, frame). Repeated broadcast
                commits of the same frame are logged as ``republished`` and reported separately (Phase 2.3).
                Neither is WebSocket delivery or browser rendering.

Examples:
    python scripts/benchmark.py --source synthetic --duration 20
    python scripts/benchmark.py --source video --video IMG_4228.MOV --playback realtime --duration 8 --compensation homography_orb
    python scripts/benchmark.py --source video --video IMG_4228.MOV --playback every_frame --frames 242 --grid 4x4
    python scripts/benchmark.py --source synthetic --duration 10 --cv-threads 1 --events-out bench_events.jsonl

The output is JSON on stdout (or ``--out``). No results are fabricated. If a metric could not be measured it is
null. Video files are only read from the media directory (``media/`` or ``MEDT_SIM_MEDIA_DIR``), which is not
committed to Git.
"""
from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from medt_sim.engine import Engine  # noqa: E402
from medt_sim.telemetry import provenance  # noqa: E402


def git_commit() -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
        dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"], capture_output=True, text=True, timeout=5)
        return out.stdout.strip() + ("-dirty" if dirty.stdout.strip() else "") if out.returncode == 0 else None
    except OSError:
        return None


def pct(values: list[float]) -> dict | None:
    if not values:
        return None
    a = np.asarray(values)
    p50, p95, p99 = np.percentile(a, [50, 95, 99])
    return {"n": len(values), "mean": round(float(a.mean()), 4), "p50": round(float(p50), 4),
            "p95": round(float(p95), 4), "p99": round(float(p99), 4), "max": round(float(a.max()), 4)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--source", choices=["synthetic", "video"], default="synthetic")
    ap.add_argument("--video", help="file name inside the media directory")
    ap.add_argument("--scene", default="global_translation")
    ap.add_argument("--synthetic-fps", type=float, default=30.0, help="synthetic source frame rate")
    ap.add_argument("--preview-fps", type=float, default=10.0, help="publisher rate")
    ap.add_argument("--playback", choices=["realtime", "every_frame"], default="realtime")
    ap.add_argument("--duration", type=float, default=10.0, help="seconds to run (ignored with --frames)")
    ap.add_argument("--frames", type=int, help="stop after this many completed frames (every_frame benchmarks)")
    ap.add_argument("--width", type=int, default=320, help="processing width")
    ap.add_argument("--grid", choices=["6x4", "4x4"], default="6x4")
    ap.add_argument("--compensation", choices=["none", "homography_orb"], default="none")
    ap.add_argument("--preset", choices=["ultrafast", "fast", "medium"], default="ultrafast")
    ap.add_argument("--cv-threads", type=int, help="cv2.setNumThreads (default: OpenCV's choice)")
    ap.add_argument("--warmup-s", type=float, default=1.0)
    ap.add_argument("--no-publisher-images", action="store_true", help="disable JPEG preview encoding")
    ap.add_argument("--events-out", help="write the raw event log as JSONL (bounded by --max-events)")
    ap.add_argument("--max-events", type=int, default=200_000)
    ap.add_argument("--out", help="write the JSON report here instead of stdout")
    args = ap.parse_args()

    if args.cv_threads is not None:
        from medt_sim import cvthreads
        got = cvthreads.apply(args.cv_threads)  # 1 = sequential; same meaning on every OpenCV parallel framework
        if got != args.cv_threads:
            print(f"warning: requested {args.cv_threads} OpenCV threads, applied {got}"
                  + (f" ({cvthreads.limitation(args.cv_threads)})" if cvthreads.limitation(args.cv_threads) else ""),
                  file=sys.stderr)
    events: list[dict] = []
    lock = threading.Lock()

    def sink(ev: dict) -> None:
        with lock:
            if len(events) < args.max_events:
                events.append(ev)

    engine = Engine(event_sink=sink)
    src = {"kind": args.source, "playback": args.playback}
    if args.source == "video":
        if not args.video:
            ap.error("--video is required with --source video")
        src["video"] = {"file": args.video, "loop": args.frames is None}
    else:
        src["synthetic"] = {"scene": args.scene, "fps": args.synthetic_fps}
    engine.update_config({"source": src, "grid": {"mode": args.grid}, "flow": {"preset": args.preset},
                          "compensation": {"mode": args.compensation},
                          "preprocessing": {"process_width": args.width},
                          "visualization": {"send_images": not args.no_publisher_images,
                                            "preview_fps": args.preview_fps}})
    engine.start()
    try:
        if args.frames:
            while engine.processed < args.frames and engine.state in ("running", "paused"):
                time.sleep(0.01)
        else:
            time.sleep(args.duration)
    finally:
        sess = engine.session
        engine.stop()
    t_end = engine.clock()
    acct = engine.performance().accounting
    engine.shutdown()

    sid = sess.id if sess else None
    evs = [e for e in events if e.get("session") == sid]
    session_start = next(e["t_ns"] for e in evs if e["ev"] == "session_start")
    session_end = max((e["t_ns"] for e in evs if e["ev"] == "session_end"), default=t_end)
    w0 = session_start + int(args.warmup_s * 1e9)
    w1 = session_end
    dur = max(0.0, (w1 - w0) / 1e9)
    cap = [e for e in evs if e["ev"] == "captured" and w0 < e["t_ns"] <= w1]
    done = [e for e in evs if e["ev"] == "completed" and w0 < e["end_ns"] <= w1]
    sup = [e for e in evs if e["ev"] == "superseded" and w0 < e["t_ns"] <= w1]
    pub = [e for e in evs if e["ev"] == "published" and w0 < e["t_ns"] <= w1]
    repub = [e for e in evs if e["ev"] == "republished" and w0 < e["t_ns"] <= w1]
    assert len({e["frame_id"] for e in pub}) == len(pub), "unique publication emitted twice for one frame"
    stages: dict[str, list[float]] = {}
    for e in done:
        for k, v in e["stage_ms"].items():
            stages.setdefault(k, []).append(v)
    age = [(e["start_ns"] - e["capture_ns"]) / 1e6 for e in done]
    rate = (lambda n: round(n / dur, 3)) if dur > 0.5 else (lambda n: None)
    assert all(w0 < e["t_ns"] <= w1 for e in pub)
    prov = provenance()
    report = {
        "tool": "scripts/benchmark.py",
        "measurement_class": "desktop_measured",
        "note": "Host measurement. Not Raspberry Pi CM4 performance. Pipeline time is not end-to-end latency.",
        "git_commit": git_commit(),
        "host": prov.model_dump(),
        "numpy": np.__version__,
        "opencv_threads_effective": cv2.getNumThreads(),
        "platform": platform.platform(),
        "args": vars(args),
        "session_id": sid,
        "window": {"start_offset_s": args.warmup_s, "duration_s": round(dur, 6),
                   "start_ns": w0, "end_ns": w1, "session_start_ns": session_start, "session_end_ns": session_end,
                   "definition": "(session_start + warmup, session_end] from logged session events; the same "
                                 "window for every count"},
        "throughput": {"captured": len(cap), "completed": len(done), "superseded": len(sup),
                       "published_unique": len(pub), "republished_commits": len(repub),
                       "capture_fps": rate(len(cap)), "processing_fps": rate(len(done)),
                       "superseded_per_s": rate(len(sup)), "publish_fps": rate(len(pub))},
        "session_accounting": acct.model_dump() if acct else None,
        "latency_ms_after_warmup": {k: pct(v) for k, v in stages.items()},
        "frame_age_at_processing_ms_after_warmup": pct(age),
        "events_recorded": len(evs),
        "events_truncated": len(events) >= args.max_events,
    }
    if args.events_out:
        with open(args.events_out, "w", encoding="utf-8") as f:
            for e in evs:
                f.write(json.dumps(e) + "\n")
    text = json.dumps(report, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
