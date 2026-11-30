"""Runtime tests for the threaded engine."""
import threading
import time

import pytest
from pydantic import ValidationError

from medt_sim import extensions
from medt_sim.contracts import CombinedOutput, SimulatorConfig
from medt_sim.engine import Captured, Engine, LatestSlot
from medt_sim.sources import SourceError, SourceFrame

from conftest import wait_for


def synth_cfg(**synthetic):
    c = SimulatorConfig()
    data = c.model_dump()
    data["source"]["synthetic"].update(synthetic)
    return SimulatorConfig.model_validate(data)


@pytest.fixture
def engine():
    e = Engine()
    yield e
    e.shutdown()


def test_latest_slot_overwrites_and_is_bounded():
    s = LatestSlot()
    a = Captured(0, 0, None)
    b = Captured(1, 1, None)
    assert s.put(a) is None
    assert s.put(b) is a  # a superseded
    assert s.occupancy == 1
    assert s.get(0.01) is b and s.get(0.01) is None


def test_start_stop_repeatedly_without_leaks(engine, no_leaked_threads):
    for _ in range(20):
        engine.start()
        assert wait_for(lambda: engine.processed >= 1, 5)
        engine.stop()
        assert engine.state == "idle"
        assert engine.captured == engine.processed + engine.dropped_total


def test_both_extractors_synchronised_per_frame(engine):
    engine.start()
    assert wait_for(lambda: engine.processed >= 5, 5)
    f = engine.latest.features
    assert f.grid_mode == "6x4" and len(f.patches) == 24
    assert [p.patch_id for p in f.patches] == list(range(24))
    assert all(p.edge_valid and p.edge_density is not None for p in f.patches)
    assert all(p.motion_valid and p.motion_raw_px is not None for p in f.patches)
    assert f.flow_interval is not None and f.flow_interval.prev_frame_id < f.frame_id
    assert {"preprocess", "edge_density", "dis_flow", "total"} <= set(f.stage_ms)


def test_first_frame_motion_is_unavailable_not_zero(engine):
    engine.update_config({"source": {"playback": "every_frame", "synthetic": {"frame_count": 3}}})
    engine.start()
    assert wait_for(lambda: engine.state == "ended", 5)
    # capture frame 0 separately through the pipeline
    from medt_sim.vision.pipeline import FeaturePipeline
    from medt_sim.sources import SyntheticSource
    p = FeaturePipeline(engine.config, "t")
    fr = SyntheticSource(engine.config.source.synthetic).read()
    out = p.process(fr.image_bgr, frame_id=0, source_kind="synthetic", source_index=0, source_time_s=0.0,
                    capture_ns=0, discontinuity=False)
    f = out.features
    assert f.flow_interval is None and f.flow_reset_reason == "no_previous_frame"
    assert all(pt.motion_raw_px is None and not pt.motion_valid for pt in f.patches)
    assert all(pt.edge_density is not None for pt in f.patches)


def test_grid_switch_4x4_and_6x4(engine):
    engine.start()
    assert wait_for(lambda: engine.processed >= 2, 5)
    engine.update_config({"grid": {"mode": "4x4"}})
    assert wait_for(lambda: engine.latest.features.grid_mode == "4x4", 5)
    f = engine.latest.features
    assert len(f.patches) == 16 and (f.grid_rows, f.grid_cols) == (4, 4)
    assert f.config_revision == engine.config.revision
    engine.update_config({"grid": {"mode": "6x4"}})
    assert wait_for(lambda: len(engine.latest.features.patches) == 24, 5)


def test_every_frame_mode_is_deterministic_and_drop_free(engine):
    engine.update_config({"source": {"playback": "every_frame", "synthetic": {"frame_count": 40}}})
    seen = []

    class Recorder:
        name, version, label = "rec", "1", extensions.EXPERIMENTAL_LABEL

        def process(self, inputs):
            seen.append(inputs.features.source_frame_index)
            return CombinedOutput(strategy="rec", version="1", label=self.label)

    extensions.register("rec", Recorder)
    try:
        engine.update_config({"combined_strategy": "rec"})
        engine.start()
        assert wait_for(lambda: engine.state == "ended", 10)
        assert engine.captured == engine.processed == 40 and engine.dropped_total == 0
        assert seen == list(range(40))
        assert engine.latest.features.combined.label == extensions.EXPERIMENTAL_LABEL
    finally:
        engine.stop()
        extensions.unregister("rec")


def test_realtime_latest_frame_drops_are_counted_when_processing_is_slow(engine):
    class Slow:
        name, version, label = "slow", "1", extensions.EXPERIMENTAL_LABEL

        def process(self, inputs):
            time.sleep(0.08)  # ~12 FPS processing against a 60 FPS source
            return CombinedOutput(strategy="slow", version="1", label=self.label)

    extensions.register("slow", Slow)
    try:
        engine.update_config({"combined_strategy": "slow", "source": {"synthetic": {"fps": 60}}})
        engine.start()
        time.sleep(1.5)
        engine.stop()
        assert engine.dropped.get("superseded_by_newer_frame", 0) > 30
        assert engine.captured == engine.processed + engine.dropped_total
        # the frames that *were* processed are the newest ones, so their gaps are > 1
        assert engine.latest.features.flow_interval.frame_gap > 1
    finally:
        extensions.unregister("slow")


def test_end_of_stream_without_loop(engine):
    engine.update_config({"source": {"synthetic": {"frame_count": 10}}})
    engine.start()
    assert wait_for(lambda: engine.state == "ended", 5)
    assert engine.captured == 10
    engine.restart()  # restart from ended re-opens the source
    assert wait_for(lambda: engine.state in ("running", "ended") and engine.captured >= 1, 5)


def test_restart_resets_flow_history(engine):
    engine.update_config({"source": {"playback": "every_frame"}})
    engine.start()
    assert wait_for(lambda: engine.processed >= 10, 5)
    reasons = []
    t = threading.Thread(target=lambda: [reasons.append(engine.latest.features) or time.sleep(0.001)
                                         for _ in range(3000)])
    engine.restart()
    t.start()
    t.join()
    assert any(f.flow_reset_reason == "restart" and f.source_frame_index == 0 for f in reasons)


def test_pause_and_resume(engine):
    engine.start()
    assert wait_for(lambda: engine.processed >= 3, 5)
    engine.pause()
    time.sleep(0.2)
    n = engine.captured
    time.sleep(0.3)
    assert engine.captured == n and engine.state == "paused"
    engine.resume()
    assert wait_for(lambda: engine.captured > n, 5)
    with pytest.raises(RuntimeError):
        engine.resume()


def test_config_validation(engine):
    with pytest.raises(ValidationError):
        engine.update_config({"grid": {"mode": "5x5"}})
    with pytest.raises(ValidationError):
        engine.update_config({"preprocessing": {"process_width": 10}})
    with pytest.raises(ValidationError):
        engine.update_config({"unknown_section": {}})
    with pytest.raises(ValidationError):
        engine.update_config({"source": {"video": {"file": "../secret.mp4"}}})
    with pytest.raises(ValueError):
        engine.update_config({"combined_strategy": "not_registered"})
    rev = engine.config.revision
    engine.update_config({"edge": {"canny_low": 30, "canny_high": 90}})
    assert engine.config.revision == rev + 1


def test_source_switching_while_running(engine, media, no_leaked_threads):
    engine.start()
    assert wait_for(lambda: engine.processed >= 2, 5)
    first_session = engine.session_id
    engine.update_config({"source": {"kind": "video", "video": {"file": "synthetic_clip.avi"}}})
    assert engine.session_id != first_session
    assert wait_for(lambda: engine.latest is not None and engine.latest.features.source_kind == "video", 5)
    assert wait_for(lambda: engine.state == "ended", 10)
    f = engine.latest.features
    assert f.source_size.width == 160 and f.processed_size.width == 320
    engine.stop()


def test_video_loop_marks_discontinuity(engine, media):
    engine.update_config({"source": {"kind": "video", "playback": "every_frame",
                                     "video": {"file": "synthetic_clip.avi", "loop": True}}})
    frames = []

    class Rec:
        name, version, label = "rec2", "1", extensions.EXPERIMENTAL_LABEL

        def process(self, inputs):
            frames.append(inputs.features)
            return CombinedOutput(strategy="rec2", version="1", label=self.label)

    extensions.register("rec2", Rec)
    try:
        engine.update_config({"combined_strategy": "rec2"})
        engine.start()
        assert wait_for(lambda: len(frames) >= 45, 10)
        engine.stop()
        wraps = [f for f in frames if f.source_frame_index == 0 and f.frame_id > 0]
        assert wraps and all(f.flow_reset_reason == "source_discontinuity" and f.flow_interval is None for f in wraps)
    finally:
        extensions.unregister("rec2")


def test_missing_video_is_rejected(engine, media):
    with pytest.raises(SourceError):
        engine.update_config({"source": {"kind": "video", "video": {"file": "nope.mp4"}}})


def test_inaccessible_webcam_reports_error(engine, monkeypatch):
    import medt_sim.sources as src

    class FakeCap:
        def __init__(self, *a):
            pass

        def isOpened(self):
            return False

        def release(self):
            pass

    monkeypatch.setattr(src.cv2, "VideoCapture", FakeCap)
    engine.update_config({"source": {"kind": "webcam"}})
    with pytest.raises(SourceError):
        engine.start()
    assert engine.state == "idle"


def test_processing_rate_limit(engine):
    engine.update_config({"processing": {"max_fps": 10}})
    engine.start()
    time.sleep(1.6)
    perf = engine.performance()
    assert perf.processing_fps is not None and perf.processing_fps < 12
    assert perf.capture_fps > 25  # capture is independent of processing


def test_performance_snapshot_is_measured(engine):
    assert engine.performance().processing_fps is None  # nothing measured yet -> unavailable, not 0
    engine.start()
    assert wait_for(lambda: engine.processed >= 20, 5)
    time.sleep(1.1)
    p = engine.performance()
    assert p.capture_fps and p.processing_fps
    assert p.stage_ms["dis_flow"].count > 0 and p.stage_ms["dis_flow"].p95 is not None
    assert p.stage_ms["motion_compensation"].count == 0  # disabled -> no samples
    assert p.frame_age_ms_at_processing.p50 is not None
    assert p.queue_capacity == {"capture_to_processing": 1}
    assert p.provenance.measurement_class == "desktop_measured"
    engine.update_config({"hardware_profile": "cm4_1gb"})
    p = engine.performance()
    assert "not CM4" in p.hardware_profile_note
