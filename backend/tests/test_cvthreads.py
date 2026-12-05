"""OpenCV thread control is portable: one thread = sequential (honoured by every parallel framework, including
macOS GCD), automatic = the default, and a count a framework cannot apply is refused with the reason, never reported
as applied. The GCD behaviour is emulated so it is covered on every platform (observed on GitHub's macOS runner:
setNumThreads(n > 0) ignored, setNumThreads(0) -> 1, setNumThreads(-1) -> default)."""
import cv2
import pytest
from fastapi.testclient import TestClient

from medt_sim import cvthreads
from medt_sim.api import create_app
from medt_sim.hardware import manager as Mg
from medt_sim.hardware import profiles as H
from medt_sim.hardware.manager import HardwareBusy

TOKEN = "g" * 32


class FakeGCD:
    """OpenCV as built for macOS: the parallel framework is Apple GCD."""

    def __init__(self, default: int):
        self.default, self.n = default, default

    def __getattr__(self, k):
        return getattr(cv2, k)

    def getBuildInformation(self):
        return "  Parallel framework:            GCD\n"

    def setNumThreads(self, n):
        if n == 0:
            self.n = 1
        elif n < 0:
            self.n = self.default
        # n > 0: ignored by GCD

    def getNumThreads(self):
        return self.n


def test_real_build_applies_one_thread_automatic_and_reports_the_framework():
    auto = cv2.getNumThreads()
    try:
        assert cvthreads.apply(1) == 1
        assert cvthreads.apply(None) == auto
        if cvthreads.parallel_framework() != "GCD":
            assert cvthreads.apply(2) == 2
        assert isinstance(cvthreads.parallel_framework(), (str, type(None)))
    finally:
        cvthreads.apply(None)


def test_gcd_emulation_translation_and_limitation():
    g = FakeGCD(default=8)
    assert cvthreads.parallel_framework(g) == "GCD"
    assert cvthreads.apply(1, g) == 1          # via sequential (0), the only explicit count GCD honours
    assert cvthreads.apply(None, g) == 8       # automatic restores the default
    assert cvthreads.apply(4, g) == 8          # ignored by GCD: the caller sees the truth, not the request
    assert "Apple GCD" in cvthreads.limitation(4, g) and cvthreads.limitation(1, g) is None
    assert cvthreads.limitation(None, g) is None
    assert cvthreads.limitation(4) is None or cvthreads.parallel_framework() == "GCD"


@pytest.fixture
def hw(tmp_path, monkeypatch):
    monkeypatch.delenv("MEDT_SIM_CONTAINER", raising=False)
    a = create_app(serve_frontend=False, token=TOKEN, results_dir=tmp_path / "exp", constrained_dir=tmp_path / "con",
                   hardware_dir=tmp_path / "hw")
    with TestClient(a):
        h = a.state.hardware
        fake = FakeGCD(default=h.auto_threads)
        monkeypatch.setattr(Mg, "cv2", fake)
        yield h, fake
    cvthreads.apply(None)


def _cfg(threads, output="direct_erm"):
    return H.preset("cm4", 1024, resources={"cv_threads": threads}, output=output).model_dump(mode="json")


def test_activation_on_gcd_one_thread_and_automatic_succeed(hw):
    h, fake = hw
    h.activate(_cfg(1))
    assert fake.n == 1 and h.applied["cv_threads_applied"] == 1 and h.applied["cv_threads_requested"] == 1
    h.activate(_cfg(None))
    assert fake.n == h.auto_threads and h.applied["cv_threads_applied"] == h.auto_threads


def test_activation_on_gcd_refuses_an_unenforceable_count_with_the_reason_and_rolls_back(hw):
    h, fake = hw
    h.activate(_cfg(1, "direct_erm"))
    before = (h.active.config_id(), dict(h.applied), fake.n, h.integration.config.output)
    with pytest.raises(HardwareBusy, match=r"cv_threads.*Apple GCD.*automatic or 1"):
        h.activate(_cfg(2, "dual_pca9685"))
    assert (h.active.config_id(), dict(h.applied), fake.n, h.integration.config.output) == before  # nothing changed
