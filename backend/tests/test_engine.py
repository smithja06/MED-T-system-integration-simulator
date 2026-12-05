"""Runtime tests for the threaded engine (behaviour preserved from Phase 2, updated to the 2.1 API)."""
import time

import pytest
from pydantic import ValidationError

from medt_sim import extensions
from medt_sim.contracts import CombinedOutput, SimulatorConfig
from medt_sim.engine import Engine
from medt_sim.sources import SourceError

from conftest import wait_for


@pytest.fixture
def engine():
    e = Engine()
    yield e
    e.shutdown()


def acct(e):
    return e.performance().accounting


def test_start_stop_repeatedly_without_leaks(engine, no_leaked_threads):
    ids = set()
    for _ in range(20):
        engine.start()
        ids.add(engine.session_id)
        assert wait_for(lambda: engine.processed >= 1, 5)
        engine.stop()
        assert engine.state == "idle" and engine.workers_alive() == 0
        a = acct(engine)
        assert a.captured == a.completed + a.superseded + a.discarded + a.failed + a.queued + a.in_flight
    assert len(ids) == 20  # never reused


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
    assert f.session_id == engine.session_id


def test_first_frame_motion_is_unavailable_not_zero():
    from medt_sim.sources import SyntheticSource
    from medt_sim.vision.pipeline import FeaturePipeline
    cfg = SimulatorConfig()
    p = FeaturePipeline(cfg, "t")
    fr = SyntheticSource(cfg.source.synthetic).read()
    f = p.process(fr.image_bgr, frame_id=0, source_kind="synthetic", source_index=0, source_time_s=0.0,
                  time_basis=fr.time_basis, capture_ns=0).features
    assert f.flow_interval is None and f.flow_reset_reason == "no_previous_frame"
    assert all(pt.motion_raw_px is None and not pt.motion_valid for pt in f.patches)
    assert all(pt.edge_density is not None for pt in f.patches)


def test_grid_switch_4x4_and_6x4(engine):
    engine.start()
    assert wait_for(lambda: engine.processed >= 2, 5)
    sid = engine.session_id
    engine.update_config({"grid": {"mode": "4x4"}})
    assert wait_for(lambda: engine.latest.features.grid_mode == "4x4", 5)
    f = engine.latest.features
    assert len(f.patches) == 16 and (f.grid_rows, f.grid_cols) == (4, 4)
    assert f.config_revision == engine.config.revision == engine.status().applied_config_revision
    assert engine.session_id == sid  # same session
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
        a = acct(engine)
        assert a.captured == a.completed == 40 and a.superseded == a.discarded == a.failed == 0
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
        a = acct(engine)
        assert a.superseded > 30
        assert a.captured == a.completed + a.superseded + a.discarded + a.failed
        f = engine.latest.features
        assert f.flow_interval.capture_frame_gap > 1 and f.flow_interval.source_frame_gap > 1
        # EXT-01: strategy time is included in total
        assert f.stage_ms["total"] >= f.stage_ms["combined_strategy"] >= 80
    finally:
        extensions.unregister("slow")


def test_end_of_stream_without_loop_releases_source(engine):
    engine.update_config({"source": {"synthetic": {"frame_count": 10}}})
    engine.start()
    assert wait_for(lambda: engine.state == "ended", 5)
    assert engine.captured == 10 and engine.workers_alive() == 0
    old = engine.session_id
    engine.restart()  # restart from ended -> new session
    assert engine.session_id != old
    assert wait_for(lambda: engine.captured >= 1, 5)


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
    with pytest.raises(ValidationError):  # CV-01: mirroring is no longer a processing option
        engine.update_config({"preprocessing": {"mirror_horizontal": True}})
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
    assert f.time_basis in ("video_pts", "video_nominal_index")
    engine.stop()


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
    assert engine.state == "error" and "not accessible" in engine.status().error
    assert engine.workers_alive() == 0


@pytest.mark.timing
def test_processing_rate_limit(engine):
    engine.update_config({"processing": {"max_fps": 10}})
    engine.start()
    time.sleep(2.3)
    tp = engine.performance().throughput
    assert tp.processing_fps is not None and tp.processing_fps < 12
    assert tp.capture_fps > 25  # capture is independent of processing, same window


def test_performance_snapshot_is_measured(engine):
    assert engine.performance().throughput is None  # nothing measured yet -> unavailable, not 0
    engine.start()
    assert wait_for(lambda: engine.processed >= 20, 5)
    time.sleep(1.1)
    p = engine.performance()
    assert p.throughput.capture_fps and p.throughput.processing_fps
    assert p.stage_ms["dis_flow"].count > 0 and p.stage_ms["dis_flow"].p95 is not None
    assert p.stage_ms["motion_compensation"].count == 0  # disabled -> no samples
    assert p.frame_age_ms_at_processing.p50 is not None
    assert p.queue_capacity == {"capture_to_processing": 1}
    assert p.provenance.measurement_class == "desktop_measured"
    engine.update_config({"hardware_profile": "cm4_1gb"})
    assert "not CM4" in engine.performance().hardware_profile_note
