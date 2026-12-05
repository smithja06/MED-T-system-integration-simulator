"""RT-02 (durable discontinuities), PERF-01 (accounting/windows), CV-03 (timing) regression tests."""
import threading
import time

import numpy as np
import pytest

from medt_sim import extensions
from medt_sim.contracts import CombinedOutput
from medt_sim.engine import THROUGHPUT_WINDOW_S, Engine

from conftest import ControlledSource, SourceFactory, wait_for


class Recorder:
    """Records every processed FeatureFrame (via the extension hook) without changing results."""

    name, version, label = "rec", "1", extensions.EXPERIMENTAL_LABEL
    frames: list = []
    gate: threading.Event | None = None

    def process(self, inputs):
        if Recorder.gate is not None:
            Recorder.gate.wait(5)
        Recorder.frames.append(inputs.features)
        return CombinedOutput(strategy="rec", version="1", label=self.label)


@pytest.fixture
def rec():
    Recorder.frames = []
    Recorder.gate = None
    extensions.register("rec", Recorder)
    yield Recorder
    extensions.unregister("rec")


@pytest.fixture
def factory():
    return SourceFactory()


@pytest.fixture
def engine(factory):
    e = Engine(source_factory=factory)
    yield e
    e.shutdown()


def invariant(a):
    return a.captured == a.completed + a.superseded + a.discarded + a.failed + a.queued + a.in_flight


# ------------------------------------------------------------------------------------------- RT-02
def test_resume_discontinuity_survives_dropped_first_frame(engine, factory, rec):
    """Codex RT-02 reproduction: webcam-like source, slow processing; the first frame after resume is
    superseded before processing sees it. The reset must still apply (no pairing across the pause)."""
    factory.queue.append(ControlledSource(webcam_like=True, fps=60))
    engine.update_config({"combined_strategy": "rec", "processing": {"max_fps": 5}})
    engine.start()
    assert wait_for(lambda: len(rec.frames) >= 3, 5)
    engine.pause()
    time.sleep(0.3)
    n_before = len(rec.frames)
    gen_before = engine.session.generation
    engine.resume()
    assert engine.session.generation == gen_before + 1
    assert wait_for(lambda: len(rec.frames) >= n_before + 3, 5)
    after = rec.frames[n_before:]
    first_new = next(f for f in after if f.continuity_generation == gen_before + 1)
    assert first_new.flow_interval is None and first_new.flow_reset_reason == "resumed_after_pause"
    assert all(p.motion_raw_px is None for p in first_new.patches)
    # the first captured frame after resume was superseded (processing at 5 FPS vs 60 FPS capture)
    assert engine.performance().accounting.superseded > 0
    for f in after:  # never paired across generations
        if f.flow_interval is not None:
            prev = next(p for p in rec.frames if p.frame_id == f.flow_interval.prev_frame_id)
            assert prev.continuity_generation == f.continuity_generation


def test_video_loop_discontinuity_survives_dropped_first_frame(engine, rec, media):
    engine.update_config({"combined_strategy": "rec", "processing": {"max_fps": 7},
                          "source": {"kind": "video", "playback": "realtime",
                                     "video": {"file": "synthetic_clip.avi", "loop": True}}})
    engine.start()
    assert wait_for(lambda: any(f.continuity_generation >= 2 for f in rec.frames), 10)
    engine.stop()
    for f in rec.frames:
        if f.flow_interval is not None:
            prev = next(p for p in rec.frames if p.frame_id == f.flow_interval.prev_frame_id)
            assert prev.continuity_generation == f.continuity_generation
    firsts = [next(f for f in rec.frames if f.continuity_generation == g) for g in (1, 2)]
    assert all(f.flow_reset_reason == "video_loop" for f in firsts)


def test_lower_processing_fps_than_capture_keeps_valid_intervals(engine, rec):
    engine.update_config({"combined_strategy": "rec", "processing": {"max_fps": 10},
                          "source": {"synthetic": {"fps": 60}}})
    engine.start()
    assert wait_for(lambda: len(rec.frames) >= 8, 5)
    engine.stop()
    paired = [f for f in rec.frames if f.flow_interval]
    assert paired and all(f.flow_interval.capture_frame_gap >= 2 for f in paired[1:])
    for f in paired:
        assert f.flow_interval.source_frame_gap == f.flow_interval.capture_frame_gap  # synthetic: indices align
        assert abs(f.flow_interval.dt_s - f.flow_interval.source_frame_gap / 60) < 1e-6


def test_restart_with_pending_frame_never_pairs_sessions(engine, rec):
    Recorder.gate = threading.Event()
    engine.update_config({"combined_strategy": "rec"})
    engine.start()
    assert wait_for(lambda: engine.session.queued == 1 and engine.session.in_flight == 1, 5)
    old = engine.session_id
    Recorder.gate.set()
    engine.restart()
    assert wait_for(lambda: any(f.session_id != old for f in rec.frames), 5)
    first_new = next(f for f in rec.frames if f.session_id != old)
    assert first_new.flow_interval is None and first_new.frame_id == 0
    a_old = engine._last_session
    assert a_old.id == old and invariant(engine.performance(a_old).accounting)
    assert a_old.discarded.get("discarded_on_restart", 0) + a_old.completed + a_old.superseded == a_old.captured


def test_switch_source_while_flow_history_exists(engine, rec, media):
    engine.update_config({"combined_strategy": "rec"})
    engine.start()
    assert wait_for(lambda: len(rec.frames) >= 3 and rec.frames[-1].flow_interval is not None, 5)
    engine.update_config({"source": {"kind": "video", "video": {"file": "synthetic_clip.avi"}}})
    assert wait_for(lambda: any(f.source_kind == "video" for f in rec.frames), 5)
    v = next(f for f in rec.frames if f.source_kind == "video")
    assert v.flow_interval is None and v.flow_reset_reason == "no_previous_frame"


def test_preprocessing_change_resets_history(engine, rec):
    engine.update_config({"combined_strategy": "rec"})
    engine.start()
    assert wait_for(lambda: len(rec.frames) >= 3, 5)
    engine.update_config({"preprocessing": {"process_width": 256}})
    assert wait_for(lambda: any(f.processed_size.width == 256 for f in rec.frames), 5)
    f = next(f for f in rec.frames if f.processed_size.width == 256)
    assert f.flow_interval is None and f.flow_reset_reason == "preprocessing_changed"


# ------------------------------------------------------------------------------------------ PERF-01
def test_accounting_invariant_holds_under_concurrent_snapshots(engine):
    engine.update_config({"source": {"synthetic": {"fps": 120}}, "processing": {"max_fps": 40}})
    engine.start()
    bad = []
    stop = threading.Event()

    def snap():
        while not stop.is_set():
            a = engine.performance().accounting
            if a and not invariant(a):
                bad.append(a)

    ts = [threading.Thread(target=snap) for _ in range(3)]
    [t.start() for t in ts]
    time.sleep(1.5)
    stop.set()
    [t.join() for t in ts]
    engine.stop()
    assert not bad
    a = engine.performance().accounting
    assert a.superseded > 0 and a.queued == 0 and a.in_flight == 0 and invariant(a)


@pytest.mark.timing
def test_common_window_reconciles_with_drops(engine):
    """Same window for capture and completion: superseded frames show up as a rate difference (Codex PERF-01)."""
    engine.update_config({"source": {"synthetic": {"fps": 60}}, "processing": {"max_fps": 20}})
    engine.start()
    time.sleep(THROUGHPUT_WINDOW_S + 0.5)
    tp = engine.performance().throughput
    assert not tp.partial and abs(tp.duration_s - THROUGHPUT_WINDOW_S) < 1e-6
    assert tp.capture_fps == pytest.approx(tp.captured / tp.duration_s, abs=1e-2)
    assert tp.processing_fps == pytest.approx(tp.completed / tp.duration_s, abs=1e-2)
    assert tp.capture_fps > 50 and tp.processing_fps < 22  # the drop is visible in the same window


def test_partial_window_and_frozen_after_stop(engine):
    engine.start()
    assert wait_for(lambda: engine.processed >= 3, 5)
    tp = engine.performance().throughput
    assert tp.partial
    engine.stop()
    tp1 = engine.performance().throughput
    time.sleep(0.4)
    tp2 = engine.performance().throughput
    assert tp1.frozen and tp1 == tp2  # rates no longer decay after stop; the window ends at session end


def test_unique_publications_by_session_and_frame(engine):
    engine.start()
    assert wait_for(lambda: engine.processed >= 2, 5)
    engine.pause()
    time.sleep(0.1)
    s = engine.session
    u0 = s.publications_unique
    for _ in range(5):
        m = engine.publish_once()
        assert m["freshness"] == "paused"
    assert s.publications_unique <= u0 + 1 and s.publications_repeat >= 4
    engine.restart()  # new session: frame ids restart at 0, publications are counted again
    assert engine.state == "paused"  # restart preserves the paused state
    engine.resume()
    assert wait_for(lambda: engine.session.completed >= 1, 5)
    engine.publish_once()
    assert engine.session.publications_unique >= 1


def test_publisher_error_envelope(engine, monkeypatch):
    import json

    def boom(*a):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(engine, "_snapshot", boom)
    assert wait_for(lambda: json.loads(engine.latest_message()[1] or "{}").get("type") == "error", 3)
    m = json.loads(engine.latest_message()[1])
    assert m["error"] == "publisher failed (RuntimeError)" and "secret" not in m["error"]


# --------------------------------------------------------------------------------------------- CV-03
def test_webcam_timing_fields(engine, factory, rec):
    factory.queue.append(ControlledSource(webcam_like=True))
    engine.update_config({"combined_strategy": "rec"})
    engine.start()
    assert wait_for(lambda: len([f for f in rec.frames if f.flow_interval]) >= 3, 5)
    f = [f for f in rec.frames if f.flow_interval][-1]
    assert f.time_basis == "host_monotonic_capture" and f.source_frame_index is None
    assert f.flow_interval.source_frame_gap is None  # unavailable, not 1
    assert f.flow_interval.capture_frame_gap >= 1 and f.flow_interval.host_dt_s > 0


def test_video_uses_presentation_timestamps(engine, rec, media):
    engine.update_config({"combined_strategy": "rec", "source": {
        "kind": "video", "playback": "every_frame", "video": {"file": "synthetic_clip.avi"}}})
    engine.start()
    assert wait_for(lambda: engine.state == "ended", 10)
    bases = {f.time_basis for f in rec.frames}
    assert bases <= {"video_pts", "video_nominal_index"} and len(bases) == 1
    times = [f.source_time_s for f in rec.frames]
    assert all(b > a for a, b in zip(times, times[1:]))
    assert np.allclose(np.diff(times), 1 / 30, atol=2e-3)
