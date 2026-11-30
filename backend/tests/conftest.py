import os
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from medt_sim.contracts import SimulatorConfig


def wait_for(pred, timeout=10.0, interval=0.01):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(interval)
    return False


@pytest.fixture
def cfg():
    return SimulatorConfig()


@pytest.fixture
def media(tmp_path, monkeypatch):
    """Temporary media directory with a small generated video (no bundled media)."""
    d = tmp_path / "media"
    d.mkdir()
    path = d / "synthetic_clip.avi"
    w, h, n = 160, 120, 30
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 30.0, (w, h))
    assert vw.isOpened()
    rng = np.random.default_rng(0)
    base = cv2.GaussianBlur(rng.integers(0, 256, (h, w * 2), dtype=np.uint8), (0, 0), 2)
    for i in range(n):
        vw.write(cv2.cvtColor(np.ascontiguousarray(np.roll(base, -i, axis=1)[:, :w]), cv2.COLOR_GRAY2BGR))
    vw.release()
    monkeypatch.setenv("MEDT_SIM_MEDIA_DIR", str(d))
    return d


@pytest.fixture
def no_leaked_threads():
    yield
    assert wait_for(lambda: not [t for t in threading.enumerate() if t.name in ("capture", "processing")], 5)


def reference_root():
    r = os.environ.get("MEDT_REFERENCE_ROOT")
    return Path(r) if r else None
