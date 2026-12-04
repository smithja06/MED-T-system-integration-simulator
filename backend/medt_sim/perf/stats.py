"""Phase 5A: bounded statistical summaries and the metric definitions used by the Performance Laboratory.

Percentile convention: linear interpolation between closest ranks (numpy ``method="linear"``, Hyndman & Fan type 7).
Standard deviation: sample standard deviation (ddof=1); unavailable for fewer than 2 samples.
Empty input is UNAVAILABLE (every statistic ``None`` and ``count`` 0), never a zero-duration measurement.

Bounded memory: ``Reservoir`` keeps at most ``capacity`` values (Vitter's Algorithm R, seeded). While fewer values
than ``capacity`` were offered the summary is exact; beyond that it is computed from a uniform random sample and is
labelled ``approximate`` (``offered`` keeps the true count).
"""
from __future__ import annotations

import math
import random
import threading
from typing import Iterable, Optional

import numpy as np

PERCENTILE_METHOD = "linear interpolation between closest ranks (numpy 'linear', Hyndman-Fan type 7)"
STD_METHOD = "sample standard deviation (ddof=1); unavailable below 2 samples"
RESERVOIR_CAPACITY = 5000


def _r(x) -> Optional[float]:
    return None if x is None else round(float(x), 4)


def summarize(values: Iterable[float], unit: str) -> dict:
    """count, min, max, mean, p50, p95, p99, std for finite values; unavailable values are dropped (not zeroed)."""
    a = np.asarray([v for v in values if v is not None and math.isfinite(v)], dtype=np.float64)
    if a.size == 0:
        return {"unit": unit, "count": 0, "min": None, "max": None, "mean": None, "p50": None, "p95": None,
                "p99": None, "std": None}
    p50, p95, p99 = np.percentile(a, [50, 95, 99], method="linear")
    return {"unit": unit, "count": int(a.size), "min": _r(a.min()), "max": _r(a.max()), "mean": _r(a.mean()),
            "p50": _r(p50), "p95": _r(p95), "p99": _r(p99), "std": _r(a.std(ddof=1)) if a.size > 1 else None}


class Reservoir:
    """Bounded uniform sample of a stream (thread-safe)."""

    def __init__(self, unit: str, capacity: int = RESERVOIR_CAPACITY, seed: int = 0):
        self.unit, self.capacity = unit, capacity
        self.offered = 0
        self.values: list[float] = []
        self._rng = random.Random(seed)
        self._lock = threading.Lock()

    def add(self, v: Optional[float]) -> None:
        if v is None or not math.isfinite(v):
            return
        with self._lock:
            self.offered += 1
            if len(self.values) < self.capacity:
                self.values.append(float(v))
            else:
                j = self._rng.randrange(self.offered)
                if j < self.capacity:
                    self.values[j] = float(v)

    def summary(self) -> dict:
        with self._lock:
            vals, offered = list(self.values), self.offered
        out = summarize(vals, self.unit)
        out["offered"] = offered
        out["approximate"] = offered > len(vals)
        return out


# ------------------------------------------------------------------------------------------- metric definitions
# Every reported metric: what it measures, its clock, where it starts and ends, the unit and how it is aggregated.
WALL = "wall clock: time.perf_counter_ns (monotonic, host)"
VIRT = "comms virtual time (starts at 0 per comms session; advances one send period per tick)"

METRIC_DEFINITIONS: dict[str, dict] = {
    # vision, per processed frame (FeatureFrame.stage_ms)
    "acquire": {"what": "source frame acquisition (source.read(): decode / synthesis / camera grab)", "clock": WALL,
                "start": "before source.read()", "end": "after it returns", "unit": "ms", "per": "captured frame"},
    "preprocess": {"what": "rotation + resize + grayscale", "clock": WALL, "start": "pipeline stage start",
                   "end": "grayscale ready", "unit": "ms", "per": "processed frame"},
    "resize": {"what": "rotation (if any) + resize (sub-stage of preprocess)", "clock": WALL, "start": "input image",
               "end": "resized BGR", "unit": "ms", "per": "processed frame"},
    "grayscale": {"what": "BGR to grayscale (sub-stage of preprocess)", "clock": WALL, "start": "resized BGR",
                  "end": "grayscale", "unit": "ms", "per": "processed frame"},
    "edge_density": {"what": "Canny + per-patch edge density", "clock": WALL, "start": "grayscale",
                     "end": "patch densities", "unit": "ms", "per": "processed frame"},
    "canny": {"what": "cv2.Canny (sub-stage of edge_density)", "clock": WALL, "start": "grayscale",
              "end": "edge map", "unit": "ms", "per": "processed frame"},
    "edge_aggregation": {"what": "per-patch edge-density aggregation (sub-stage of edge_density)", "clock": WALL,
                         "start": "edge map", "end": "patch densities", "unit": "ms", "per": "processed frame"},
    "dis_flow": {"what": "DIS optical flow calc (frames with flow history only)", "clock": WALL,
                 "start": "flow calc call", "end": "flow field", "unit": "ms", "per": "frame with flow"},
    "flow_aggregation": {"what": "per-patch motion aggregation", "clock": WALL, "start": "flow field",
                         "end": "patch motion", "unit": "ms", "per": "frame with flow"},
    "motion_compensation": {"what": "optional ORB+RANSAC homography compensation (enabled and flow available)",
                            "clock": WALL, "start": "compensate call", "end": "residual aggregated", "unit": "ms",
                            "per": "frame with compensation"},
    "combined_strategy": {"what": "optional combined strategy extension", "clock": WALL, "start": "strategy call",
                          "end": "strategy output", "unit": "ms", "per": "frame with strategy"},
    "total": {"what": "complete per-frame vision processing (all stages above except acquire)", "clock": WALL,
              "start": "pipeline.process entry", "end": "FeatureFrame ready", "unit": "ms", "per": "processed frame"},
    "frame_age_at_processing": {"what": "capture timestamp to processing start (queueing in the latest-frame slot)",
                                "clock": WALL, "start": "capture timestamp", "end": "processing start", "unit": "ms",
                                "per": "processed frame"},
    "jpeg_encode": {"what": "JPEG preview encoding of all views for one publication", "clock": WALL,
                    "start": "encode start", "end": "base64 images ready", "unit": "ms", "per": "publication"},
    "publish_serialize": {"what": "live message build + JSON serialization", "clock": WALL,
                          "start": "message build", "end": "JSON text ready", "unit": "ms", "per": "publication"},
    # classification
    "classify": {"what": "normalization + classification (classify_feature_frame; normalization is not separable "
                         "without changing the tactile component)", "clock": WALL, "start": "classifier call",
                 "end": "TactileFrameResult", "unit": "ms", "per": "classified frame"},
    "export": {"what": "canonical whole-batch export (actionability check + wire states)", "clock": WALL,
               "start": "result ready", "end": "states or non-actionable reason", "unit": "ms",
               "per": "classified frame"},
    "classification_total": {"what": "classify + export", "clock": WALL, "start": "classifier call",
                             "end": "decision recorded", "unit": "ms", "per": "classified frame"},
    # communications (wall)
    "packet_encode": {"what": "V1 raw frame + COBS encoding", "clock": WALL, "start": "raw_frame call",
                      "end": "COBS frame", "unit": "ms", "per": "generated packet"},
    # virtual transport
    "virtual_transport": {"what": "UART enqueue to last byte delivered to the receiver (vt_delivered_us is the first "
                                  "INTEGER microsecond at which the byte is readable: rounded up, <= 1 us)", "clock": VIRT,
                          "start": "vt_enqueue_us", "end": "vt_delivered_us", "unit": "us",
                          "per": "receiver-applied packet"},
    "virtual_receiver": {"what": "delivery to receiver application, NATIVE legacy profile only: the host observation "
                                 "window (firmware_consumed_by_window_end), NOT physical firmware latency. Not reported "
                                 "for the experimental receiver, which applies at the exact delimiter arrival (= "
                                 "delivery; the difference to the rounded-up vt_delivered_us is quantization only)",
                         "clock": VIRT,
                         "start": "vt_delivered_us", "end": "vt_applied_us", "unit": "us",
                         "per": "receiver-applied packet"},
    "virtual_enqueue_to_applied": {"what": "UART enqueue to receiver application", "clock": VIRT,
                                   "start": "vt_enqueue_us", "end": "vt_applied_us", "unit": "us",
                                   "per": "receiver-applied packet"},
    # ERM simulation (wall)
    "motor_apply": {"what": "ErmArray.apply_wire_states for one receiver-authorized command", "clock": WALL,
                    "start": "call", "end": "return", "unit": "ms", "per": "motor application"},
    "motor_advance": {"what": "ErmArray.advance_to the settled receiver horizon", "clock": WALL, "start": "call",
                      "end": "return", "unit": "ms", "per": "coordinator poll with progress"},
}

RATE_DEFINITIONS = {
    "capture_fps": "captured frames / actual measurement seconds (wall)",
    "processing_fps": "processed (completed) frames / actual measurement seconds (wall)",
    "publish_fps": "unique (new-frame) publications / actual measurement seconds (wall); repeats excluded",
    "classification_hz": "classified frames / actual measurement seconds (wall)",
    "send_hz": "generated V1 packets / actual measurement seconds (wall)",
    "apply_hz": "receiver-authorized applications / actual measurement seconds (wall)",
}

CPU_CONVENTION = ("cpu_pct_one_cpu: percent of ONE logical CPU (psutil convention; can exceed 100 on several cores). "
                  "cpu_equivalents = cpu_pct_one_cpu / 100. cpu_pct_host = cpu_pct_one_cpu / logical CPUs "
                  "(share of total host capacity).")
