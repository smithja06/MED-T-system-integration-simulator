import os
import threading
import time
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
import pytest

from medt_sim.contracts import SimulatorConfig, SourceInfo
from medt_sim.sources import FrameSource, SourceFrame, SyntheticSource, create_source


def wait_for(pred, timeout=10.0, interval=0.005):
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


class ControlledSource(FrameSource):
    """Deterministic test source (simulator test utility, not product code).

    Wraps a SyntheticSource, but every blocking point can be controlled:
      * ``open_gate``: open() waits for this event (simulates a slow camera open)
      * ``stall_at``:  read() of that frame index blocks until ``release`` is set (simulates a hung driver)
      * ``fail_open``: open() raises SourceError
      * ``webcam_like``: behaves like a non-seekable live source (source_index None, host time basis)
    Tracks ``closed`` so tests can assert resource release.
    """

    def __init__(self, kind_cfg=None, *, open_gate: Optional[threading.Event] = None, stall_at: Optional[int] = None,
                 fail_open: bool = False, webcam_like: bool = False, width=320, height=240, fps=30.0,
                 frame_count: Optional[int] = None):
        from medt_sim.contracts import SyntheticSourceConfig
        self.inner = SyntheticSource(SyntheticSourceConfig(width=width, height=height, fps=fps,
                                                           frame_count=frame_count))
        self.kind = "webcam" if webcam_like else "synthetic"
        self.seekable = not webcam_like
        self.nominal_fps = fps
        self.open_gate = open_gate
        self.stall_at = stall_at
        self.release = threading.Event()
        self.fail_open = fail_open
        self.closed = False
        self.close_count = 0
        self.opened = False
        self.reads = 0
        self.stalled = threading.Event()

    def open(self):
        if self.open_gate is not None:
            self.open_gate.wait()
        if self.fail_open:
            from medt_sim.sources import SourceError
            raise SourceError("controlled source failed to open")
        self.width, self.height = self.inner.width, self.inner.height
        self.opened = True

    def read(self):
        if self.stall_at is not None and self.reads == self.stall_at:
            self.stalled.set()
            self.release.wait()
        f = self.inner.read()
        self.reads += 1
        if f is None:
            return None
        if self.kind == "webcam":
            return SourceFrame(f.image_bgr, None, time.perf_counter(), "host_monotonic_capture")
        return f

    def restart(self):
        self.inner.restart()

    def close(self):
        self.close_count += 1
        self.closed = True

    def info(self):
        return SourceInfo(kind=self.kind, description="controlled test source", width=self.width, height=self.height,
                          fps=self.nominal_fps)


class SourceFactory:
    """Engine source_factory that hands out pre-built ControlledSources, else falls back to real sources."""

    def __init__(self):
        self.queue: list[FrameSource] = []
        self.created: list[FrameSource] = []

    def __call__(self, source_cfg):
        src = self.queue.pop(0) if self.queue else create_source(source_cfg)
        self.created.append(src)
        return src
