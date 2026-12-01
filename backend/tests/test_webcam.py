"""Physical webcam test. Opt-in: set MEDT_SIM_TEST_WEBCAM=1 (opens camera 0 for ~3 s; no images are stored)."""
import os
import time

import pytest

from medt_sim.engine import Engine

from conftest import wait_for

pytestmark = [pytest.mark.webcam,
              pytest.mark.skipif(os.environ.get("MEDT_SIM_TEST_WEBCAM") != "1", reason="set MEDT_SIM_TEST_WEBCAM=1")]


def test_webcam_runs_and_releases(no_leaked_threads):
    e = Engine()
    try:
        e.update_config({"source": {"kind": "webcam", "webcam": {"device_index": int(os.environ.get("MEDT_SIM_WEBCAM_INDEX", "0"))}}})
        e.start()
        src = e.session.source
        assert wait_for(lambda: e.processed >= 10, 10)
        time.sleep(1.5)
        f = e.latest.features
        assert f.source_kind == "webcam" and f.source_frame_index is None and len(f.patches) == 24
        assert f.time_basis == "host_monotonic_capture"
        assert f.flow_interval is None or f.flow_interval.source_frame_gap is None
        assert e.performance().throughput.capture_fps
        e.pause()
        e.resume()  # webcam resume starts a new continuity generation
        gen = e.session.generation
        assert wait_for(lambda: e.latest.features.continuity_generation == gen, 5)
        e.stop()
        assert not src.is_open  # released
        m = e.publish_once()
        assert m["images"] == {} and m["features"] is None  # no stale camera imagery after stop
    finally:
        e.shutdown()
