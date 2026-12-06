"""Phase 5B.3: the shared Mode B terminal-outcome policy (``embedded.Events``).

Two layers:
* the policy itself, over event orderings and ties (pure, no clock);
* both execution modes end to end on a VIRTUAL clock (real time plus explicit jumps), so a 'long OpenCV operation'
  takes deadline time without wall-clock sleeps and a cancel is received at an exact moment inside it.
"""
import threading
import time

import cv2
import numpy as np
import pytest

import medt_sim.perf.embedded as E
from medt_sim.perf.embedded import CancelSignal, EmbeddedSpec, Events, Workload

S = 1_000_000_000


# ---------------------------------------------------------------------------------------------- policy (pure)
def sel(*, success=None, end, cancel=None, input_end=None, failure=None, cap=1.0, received=True):
    ev = Events(0, cap)
    ev.success_ns, ev.processing_end_ns, ev.input_end_ns = success, end, input_end
    c = CancelSignal()
    if cancel is not None:
        c.set()
        c.received_ns = cancel if received else None
    return ev.select(c, failure=failure), ev


@pytest.mark.parametrize("kw, expected", [
    (dict(success=int(.5 * S), end=int(.5 * S)), "completed"),                       # success before the cap
    (dict(success=int(1.2 * S), end=int(1.2 * S)), "max_duration"),                  # final frame crosses the cap
    (dict(end=int(1.0 * S) + 1), "max_duration"),                                    # cap during warm-up / between
    (dict(cancel=int(.3 * S), end=int(.4 * S)), "cancelled"),                        # cancel, op ends before cap
    (dict(cancel=int(.3 * S), end=int(1.9 * S), success=int(1.9 * S)), "cancelled"),  # cancel, op ends after cap
    (dict(cancel=int(1.1 * S), end=int(1.3 * S)), "max_duration"),                   # cancel after the cap
    (dict(success=int(.5 * S), cancel=int(.6 * S), end=int(.5 * S)), "completed"),  # cancel after success
    (dict(input_end=int(.4 * S), end=int(.4 * S)), "input_ended"),                   # finite input
    (dict(input_end=int(.4 * S), cancel=int(.3 * S), end=int(.4 * S)), "cancelled"),
    (dict(input_end=int(1.2 * S), end=int(1.2 * S)), "max_duration"),                # input ends after the cap
])
def test_policy_orders_events_by_time(kw, expected):
    (status, kind), _ = sel(**kw)
    assert kind == expected and status == {"completed": "completed", "cancelled": "cancelled"}.get(kind, "incomplete")


def test_policy_ties_are_deterministic():
    D = S  # cap 1.0 s
    assert sel(success=D, end=D)[0][1] == "completed"                          # success AT the deadline: in budget
    assert sel(cancel=D, end=D + 5)[0][1] == "max_duration"                    # cancel AT the deadline: deadline
    assert sel(success=D // 2, cancel=D // 2, end=D // 2)[0][1] == "completed"  # success and cancel together
    assert sel(cancel=D // 2, input_end=D // 2, end=D // 2)[0][1] == "cancelled"
    assert sel(input_end=D, end=D + 1)[0][1] == "max_duration"


def test_policy_failure_and_cancel_basis():
    assert sel(cancel=1, end=2 * S, failure="boom")[0] == ("failed", "error")  # existing accepted semantics
    (_, kind), ev = sel(cancel=int(.3 * S), end=int(.4 * S), received=False)  # receipt unknown: never invented
    assert kind == "cancelled" and ev.cancel_ns == int(.4 * S) and ev.cancel_basis == "observed_at_processing_end"
    (_, kind), ev = sel(cancel=int(.3 * S), end=int(2 * S), received=False)
    assert kind == "max_duration"  # only the late observation is known: it cannot claim to precede the deadline


def test_cancel_signal_keeps_the_first_receipt(monkeypatch):
    t = iter([100, 200])
    monkeypatch.setattr(E, "_now", lambda: next(t))
    c = CancelSignal()
    c.set()
    c.set()
    assert c.is_set() and c.received_ns == 100


# ---------------------------------------------------------------------------------------------- both modes, virtual clock
class VClock:
    """perf_counter + an offset that the fake OpenCV operation advances; ``defer`` applies a jump at the 2nd clock
    read from now (used to put the deadline exactly BETWEEN two throughput frames)."""

    def __init__(self):
        self.off, self.deferred = 0, None

    def __call__(self):
        if self.deferred is not None:
            n, x = self.deferred
            self.deferred = None if n <= 1 else (n - 1, x)
            if n <= 1:
                self.off += x
        return time.perf_counter_ns() + self.off

    def advance(self, s):
        self.off += int(s * S)


@pytest.fixture
def clock(monkeypatch):
    c = VClock()
    monkeypatch.setattr(E, "_now", c)
    return c


def scripted(w, monkeypatch, clock, plan):
    """plan[k] = actions during the k-th frame operation: a float advances the clock (operation time), 'cancel'
    delivers a cancellation at that moment, 'between:x' jumps x s just AFTER the operation completes."""
    orig, n = w.compute, {"k": 0}

    def compute(*a, **kw):
        k, n["k"] = n["k"], n["k"] + 1
        for act in plan.get(k, [0.0]):
            if act == "cancel":
                w.cancel.set()
            elif isinstance(act, str) and act.startswith("between:"):
                clock.deferred = (2, int(float(act.split(":")[1]) * S))
            elif act == "fail":
                raise RuntimeError("opencv failed")
            elif callable(act):
                act()
            elif isinstance(act, str) and act.startswith("real:"):  # real time inside the operation (other threads run)
                time.sleep(float(act.split(":")[1]))
            else:
                clock.advance(act)
        return orig(*a, **kw)
    monkeypatch.setattr(w, "compute", compute)
    return w


TP = dict(mode="throughput", instrumentation="reduced")
RTS = dict(mode="realtime", fps=30.0, instrumentation="reduced")


def tp(monkeypatch, clock, plan, **kw):
    spec = {**TP, "warmup_frames": 0, "measure_frames": 3, "max_duration_s": 1.0, **kw}
    return scripted(Workload(EmbeddedSpec(**spec)), monkeypatch, clock, plan).run()


def rt(monkeypatch, clock, plan, **kw):
    spec = {**RTS, "warmup_s": 0.0, "measure_s": 0.4, "max_duration_s": 0.8, **kw}
    return scripted(Workload(EmbeddedSpec(**spec)), monkeypatch, clock, plan).run()


def ev(res):
    return res["duration"]["events_s"]


# --- throughput
def test_tp_normal_completion(monkeypatch, clock):
    r = tp(monkeypatch, clock, {0: [.1], 1: [.1], 2: [.1]})
    assert r["status"] == "completed" and r["duration"]["decisive_event"] == "completed"
    assert r["counts"]["completed"] == 3 and not r["duration"]["deadline_exceeded"]
    assert ev(r)["success"] == pytest.approx(.3, abs=.05)


def test_tp_final_frame_crosses_the_cap(monkeypatch, clock):
    r = tp(monkeypatch, clock, {0: [.4], 1: [.4], 2: [.4]})
    d = r["duration"]
    assert r["status"] == "incomplete" and d["decisive_event"] == "max_duration"
    assert d["frame_completed_after_deadline"] == 2 and r["counts"]["completed"] == 3  # truthful work count
    assert d["deadline_overshoot_s"] == pytest.approx(.2, abs=.05) and ev(r)["success"] > ev(r)["deadline"]
    assert r["window"]["elapsed_s"] == pytest.approx(1.2, abs=.05)


def test_tp_cap_during_warmup(monkeypatch, clock):
    r = tp(monkeypatch, clock, {0: [.4], 1: [.4], 2: [.4]}, warmup_frames=3)
    assert r["status"] == "incomplete" and "(warm-up) was in flight" in r["reason"] and r["window"] is None
    assert r["counts"]["completed"] == 0


def test_tp_cap_between_frames(monkeypatch, clock):
    r = tp(monkeypatch, clock, {0: [.2], 1: [.7, "between:.2"]}, measure_frames=5)
    d = r["duration"]
    assert r["status"] == "incomplete" and "(between frames)" in r["reason"]
    assert d["frame_completed_after_deadline"] is None and r["counts"]["completed"] == 2


def test_tp_cancel_before_cap_operation_ends_before_cap(monkeypatch, clock):
    r = tp(monkeypatch, clock, {0: [.1], 1: [.1, "cancel", .1]})
    assert r["status"] == "cancelled" and not r["duration"]["deadline_exceeded"] and r["counts"]["completed"] == 2
    assert ev(r)["cancel"] == pytest.approx(.2, abs=.05) and ev(r)["cancel_basis"] == "received"


def test_tp_cancel_before_cap_operation_ends_after_cap(monkeypatch, clock):
    # review reproduction: cancel received at ~0.46 s, the in-flight frame finishes after the 1.3 s cap
    r = tp(monkeypatch, clock, {0: [.46, "cancel", 1.0]}, measure_frames=2, max_duration_s=1.3)
    d = r["duration"]
    assert r["status"] == "cancelled" and d["decisive_event"] == "cancelled"  # was 'incomplete'
    assert d["deadline_exceeded"] and d["frame_completed_after_deadline"] == 0
    assert d["deadline_overshoot_s"] == pytest.approx(.16, abs=.05) and ev(r)["cancel"] < ev(r)["deadline"]
    assert "was in flight" in r["reason"]


def test_tp_cancel_after_cap_before_operation_ends(monkeypatch, clock):
    r = tp(monkeypatch, clock, {0: [1.1, "cancel", .2]})
    assert r["status"] == "incomplete" and r["duration"]["decisive_event"] == "max_duration"
    assert ev(r)["cancel"] > ev(r)["deadline"]


def test_tp_cancel_after_terminal_completion(monkeypatch, clock):
    w = scripted(Workload(EmbeddedSpec(**TP, warmup_frames=0, measure_frames=3, max_duration_s=1.0)), monkeypatch,
                 clock, {})
    real_phase = E.phase
    monkeypatch.setattr(E, "phase", lambda n: (n == "measure_end" and w.cancel.set(), real_phase(n)))
    r = w.run()  # cancel received after success, before terminal commitment
    assert r["status"] == "completed" and ev(r)["success"] < ev(r)["cancel"] <= ev(r)["terminal_commitment"]
    w.cancel.set()  # after commitment: nothing to rewrite
    assert r["status"] == "completed"


def short_input(monkeypatch, frames):
    orig = E._open_source

    def open_src(*a):
        src, n = orig(*a), {"k": 0}
        read = src.read

        def limited():
            n["k"] += 1
            return read() if n["k"] <= frames else None
        src.read = limited
        return src
    monkeypatch.setattr(E, "_open_source", open_src)


def test_tp_input_exhaustion(monkeypatch, clock):
    short_input(monkeypatch, 2)
    r = tp(monkeypatch, clock, {})
    assert r["status"] == "incomplete" and r["duration"]["decisive_event"] == "input_ended"
    assert "input exhausted after 2 of 3" in r["reason"]


def test_tp_failure_is_preserved(monkeypatch, clock):
    w = scripted(Workload(EmbeddedSpec(**TP, warmup_frames=0, measure_frames=3, max_duration_s=1.0)), monkeypatch,
                 clock, {1: ["cancel", 2.0, "fail"]})
    r = w.run()
    assert r["status"] == "failed" and "opencv failed" in r["reason"]


# --- real time
def test_rt_normal_completion(monkeypatch, clock):
    r = rt(monkeypatch, clock, {}, measure_s=0.3, max_duration_s=3.0)
    assert r["status"] == "completed" and r["window"]["end"] == "window_end"
    # success = B when idle at B, or the completion of the frame in flight at B (30 fps: at most one frame later)
    assert ev(r)["scheduled_measurement_end"] <= ev(r)["success"] <= ev(r)["scheduled_measurement_end"] + 0.05


@pytest.mark.timing
def test_rt_window_end_before_cap_in_flight_frame_crosses_cap(monkeypatch, clock):
    # review reproduction (defect A): window 0.4 s, cap 0.8 s, the only frame finishes at ~2.0 s -> was 'completed'
    r = rt(monkeypatch, clock, {0: [2.0]})
    d = r["duration"]
    assert r["status"] == "incomplete" and r["window"]["end"] == "max_duration" and r["counts"]["completed"] == 0
    assert d["deadline_overshoot_s"] == pytest.approx(1.2, abs=.06) and d["frame_completed_after_deadline"] == 0
    assert ev(r)["scheduled_measurement_end"] < ev(r)["deadline"] < ev(r)["success"]
    assert r["window"]["elapsed_s"] == pytest.approx(.4, abs=1e-3)


def test_rt_window_end_before_cap_in_flight_frame_finishes_within_cap(monkeypatch, clock):
    r = rt(monkeypatch, clock, {0: [.6]})
    assert r["status"] == "completed" and ev(r)["success"] == pytest.approx(.6, abs=.05)
    assert not r["duration"]["deadline_exceeded"] and r["counts"]["completed"] == 0  # completed after B: not a member


def test_rt_final_frame_crosses_cap(monkeypatch, clock):
    r = rt(monkeypatch, clock, {0: [.05], 1: [.05], 2: [1.0]}, measure_s=1.0, max_duration_s=0.9)
    # the crossing frame is identified by its CAPTURE index (which capture the slot held depends on pacing)
    assert r["status"] == "incomplete" and r["duration"]["frame_completed_after_deadline"] is not None
    assert r["counts"]["completed"] == 2 and r["window"]["end"] == "max_duration"


def test_rt_cap_during_warmup(monkeypatch, clock):
    r = rt(monkeypatch, clock, {0: [.5]}, warmup_s=0.5, max_duration_s=0.2)
    assert r["status"] == "incomplete" and r["window"]["measurement_started"] is False
    assert r["window"]["elapsed_s"] == 0.0 and r["counts"]["completed"] == 0


def test_rt_cap_between_frames(monkeypatch, clock):
    r = rt(monkeypatch, clock, {}, fps=2.0, measure_s=5.0, max_duration_s=0.3)  # waiting for the next frame
    assert r["status"] == "incomplete" and r["duration"]["frame_completed_after_deadline"] is None


def test_rt_cancel_before_cap_operation_ends_before_cap(monkeypatch, clock):
    r = rt(monkeypatch, clock, {0: [.1, "cancel", .1]}, measure_s=3.0, max_duration_s=1.3)
    assert r["status"] == "cancelled" and not r["duration"]["deadline_exceeded"]


@pytest.mark.timing
def test_rt_cancel_before_cap_operation_ends_after_cap(monkeypatch, clock):
    # review reproduction (defect B): cancel at ~0.375 s, the in-flight frame finishes ~0.7 s after the 1.3 s cap
    r = rt(monkeypatch, clock, {0: [.375, "cancel", 1.6]}, measure_s=3.0, max_duration_s=1.3)
    d = r["duration"]
    assert r["status"] == "cancelled" and r["window"]["end"] == "cancelled"  # was 'incomplete'
    assert d["deadline_exceeded"] and d["deadline_overshoot_s"] == pytest.approx(.675, abs=.06)
    assert ev(r)["cancel"] == pytest.approx(.375, abs=.03) and "was in flight" in r["reason"]
    assert r["counts"]["completed"] == 0 and r["window"]["elapsed_s"] == pytest.approx(1.3, abs=1e-3)


def test_rt_cancel_after_cap_before_operation_ends(monkeypatch, clock):
    r = rt(monkeypatch, clock, {0: [1.5, "cancel", .3]}, measure_s=3.0, max_duration_s=1.3)
    assert r["status"] == "incomplete" and r["window"]["end"] == "max_duration"


def test_rt_cancel_after_terminal_completion(monkeypatch, clock):
    w = scripted(Workload(EmbeddedSpec(**RTS, warmup_s=0.0, measure_s=0.3, max_duration_s=3.0)), monkeypatch, clock, {})
    real_phase = E.phase
    monkeypatch.setattr(E, "phase", lambda n: (n == "measure_end" and w.cancel.set(), real_phase(n)))
    r = w.run()
    assert r["status"] == "completed" and ev(r)["success"] < ev(r)["cancel"]


def test_rt_input_exhaustion(monkeypatch, clock):
    short_input(monkeypatch, 3)
    r = rt(monkeypatch, clock, {}, measure_s=3.0, max_duration_s=5.0)
    assert r["status"] == "incomplete" and r["window"]["end"] == "input_ended"


def test_rt_failure_is_preserved(monkeypatch, clock):
    r = rt(monkeypatch, clock, {0: ["cancel", 2.0, "fail"]}, measure_s=3.0, max_duration_s=1.3)
    assert r["status"] == "failed" and "opencv failed" in r["reason"]


# ---------------------------------------------------------------------------------------------- 5B.3 closure: real-time
# input exhaustion is observed by the capture thread and reaches Events.select even while a frame is in flight
VID = dict(mode="realtime", source="video", instrumentation="reduced", warmup_s=0.0)


def clip(tmp_path, monkeypatch, n, fps=20.0, name="clip.avi"):
    path = tmp_path / name
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), fps, (160, 120))
    base = (np.random.default_rng(5).random((120, 160)) * 255).astype(np.uint8)
    for i in range(n):
        w.write(cv2.cvtColor(np.roll(base, 2 * i, axis=1), cv2.COLOR_GRAY2BGR))
    w.release()
    monkeypatch.setenv("MEDT_SIM_MEDIA_DIR", str(tmp_path))
    return name


def gated_input(monkeypatch, frames, gate):
    """The source serves ``frames`` frames; its next read returns 'no frame' only once ``gate`` is released."""
    orig = E._open_source

    def open_src(*a):
        src, n = orig(*a), {"k": 0}
        read = src.read

        def gated():
            n["k"] += 1
            if n["k"] <= frames:
                return read()
            gate.wait(5)
            return None
        src.read = gated
        return src
    monkeypatch.setattr(E, "_open_source", open_src)


def vrt(monkeypatch, clock, plan, video, **kw):
    spec = {**VID, "video": video, "measure_s": 0.4, "max_duration_s": 5.0, **kw}
    return scripted(Workload(EmbeddedSpec(**spec)), monkeypatch, clock, plan).run()


def test_exhaustion_before_window_end_with_frame_in_flight(tmp_path, monkeypatch, clock):
    # review reproduction: one-frame video, exhausted at once, window ends at 0.4 s, the frame finishes ~1.2 s
    r = vrt(monkeypatch, clock, {0: ["real:0.1", 1.2]}, clip(tmp_path, monkeypatch, 1))
    e = ev(r)
    assert r["status"] == "incomplete" and r["window"]["end"] == "input_ended"  # was 'completed', input_end null
    assert r["duration"]["decisive_event"] == "input_ended" and r["counts"]["completed"] == 0
    assert e["input_end"] is not None and e["input_end"] < e["scheduled_measurement_end"] < e["success"]
    assert e["input_end"] < 0.2  # the observed read time, not the time the busy loop noticed it


def test_exhaustion_after_successful_completion(monkeypatch, clock):
    gate = threading.Event()
    gated_input(monkeypatch, 2, gate)
    real_phase = E.phase

    def phase(n):  # after processing ended (success): the source then reports its end
        real_phase(n)
        if n == "measure_end":
            gate.set()
            time.sleep(0.2)
    monkeypatch.setattr(E, "phase", phase)
    r = rt(monkeypatch, clock, {}, measure_s=0.3, max_duration_s=3.0)
    e = ev(r)
    assert r["status"] == "completed" and e["input_end"] is not None and e["input_end"] > e["success"]


def test_exhaustion_before_cancel(tmp_path, monkeypatch, clock):
    r = vrt(monkeypatch, clock, {0: ["real:0.1", .2, "cancel", .2]}, clip(tmp_path, monkeypatch, 1),
            measure_s=3.0)
    assert r["status"] == "incomplete" and r["duration"]["decisive_event"] == "input_ended"
    assert ev(r)["input_end"] < ev(r)["cancel"]


def test_cancel_before_exhaustion(monkeypatch, clock):
    gate = threading.Event()
    gated_input(monkeypatch, 1, gate)
    r = rt(monkeypatch, clock, {0: [.1, "cancel", .1, gate.set, .1]}, measure_s=3.0, max_duration_s=3.0)
    e = ev(r)
    assert r["status"] == "cancelled" and e["input_end"] is not None and e["cancel"] < e["input_end"]


def test_exhaustion_before_deadline_with_frame_crossing_it(tmp_path, monkeypatch, clock):
    r = vrt(monkeypatch, clock, {0: ["real:0.1", 2.0]}, clip(tmp_path, monkeypatch, 1), measure_s=3.0,
            max_duration_s=0.8)
    assert r["status"] == "incomplete" and r["duration"]["decisive_event"] == "input_ended"
    assert r["duration"]["deadline_exceeded"] and ev(r)["input_end"] < ev(r)["deadline"]


def test_deadline_before_exhaustion(monkeypatch, clock):
    gate = threading.Event()
    gated_input(monkeypatch, 1, gate)
    r = rt(monkeypatch, clock, {0: [1.0, gate.set, .1]}, measure_s=3.0, max_duration_s=0.5)
    e = ev(r)
    assert r["status"] == "incomplete" and r["duration"]["decisive_event"] == "max_duration"
    assert e["input_end"] is not None and e["input_end"] > e["deadline"]


def test_finite_video_shorter_than_the_window(tmp_path, monkeypatch, clock):
    r = vrt(monkeypatch, clock, {}, clip(tmp_path, monkeypatch, 6), measure_s=1.0)  # 6 frames at 20 fps = 0.3 s
    assert r["status"] == "incomplete" and r["window"]["end"] == "input_ended"
    assert ev(r)["input_end"] is not None


@pytest.mark.timing  # wall-clock tolerance: failed on the macOS runner at 0.366 s (TD-06)
def test_finite_video_shorter_than_the_window_ends_at_its_length(tmp_path, monkeypatch, clock):
    r = vrt(monkeypatch, clock, {}, clip(tmp_path, monkeypatch, 6), measure_s=1.0)  # 6 frames at 20 fps = 0.3 s
    assert r["status"] == "incomplete" and r["window"]["end"] == "input_ended"
    assert ev(r)["input_end"] == pytest.approx(0.25, abs=0.1)


def test_finite_video_longer_than_the_window_and_synthetic(tmp_path, monkeypatch, clock):
    r = vrt(monkeypatch, clock, {}, clip(tmp_path, monkeypatch, 40), measure_s=0.5)  # 2 s of video
    assert r["status"] == "completed" and ev(r)["input_end"] is None  # never exhausted; shutdown is not exhaustion
    s = rt(monkeypatch, clock, {}, measure_s=0.3, max_duration_s=3.0)
    assert s["status"] == "completed" and ev(s)["input_end"] is None
