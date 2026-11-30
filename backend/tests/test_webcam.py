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
        assert wait_for(lambda: e.processed >= 10, 10)
        time.sleep(1.5)
        f = e.latest.features
        assert f.source_kind == "webcam" and f.source_frame_index is None and len(f.patches) == 24
        assert e.performance().capture_fps
        e.pause()
        e.resume()  # webcam resume forces a flow reset
        assert wait_for(lambda: e.latest.features.flow_reset_reason == "resumed_after_pause", 5)
        e.stop()
        assert e.source._cap is None  # released
    finally:
        e.shutdown()
