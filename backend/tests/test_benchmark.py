"""The benchmark runner produces a self-consistent report from measured events (PERF-01)."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_benchmark_runner_report_is_consistent(tmp_path):
    out = tmp_path / "report.json"
    ev = tmp_path / "events.jsonl"
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "benchmark.py"), "--source", "synthetic", "--duration", "2.5",
                        "--warmup-s", "0.5", "--out", str(out), "--events-out", str(ev), "--no-publisher-images"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    rep = json.loads(out.read_text())
    a = rep["session_accounting"]
    assert a["captured"] == a["completed"] + a["superseded"] + a["discarded"] + a["failed"] + a["queued"] + a["in_flight"]
    tp = rep["throughput"]
    assert 1.5 < rep["window"]["duration_s"] < 3.5
    # duration_s is rounded to 4 dp in the report, so recompute with a tolerance
    assert abs(tp["capture_fps"] - tp["captured"] / rep["window"]["duration_s"]) < 0.01
    assert rep["latency_ms_after_warmup"]["total"]["n"] == tp["completed"]
    assert rep["measurement_class"] == "desktop_measured" and rep["host"]["opencv"]
    lines = ev.read_text().splitlines()
    assert any(json.loads(x)["ev"] == "completed" for x in lines)
