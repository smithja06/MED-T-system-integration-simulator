"""CV-01 (canonical patch identity), CV-02 (geometry), EXT-01 (strategy contract), COMP-01 regression tests."""
import cv2
import numpy as np
import pytest

from medt_sim import extensions
from medt_sim.contracts import CombinedOutput, CompensationConfig, SimulatorConfig
from medt_sim.engine import Engine
from medt_sim.sources import SyntheticSource
from medt_sim.vision import geometry
from medt_sim.vision.geometry import GeometryError, validate_for_source, validate_processed
from medt_sim.vision.motion_compensation import HomographyCompensator
from medt_sim.vision.pipeline import FeaturePipeline

from conftest import wait_for


def asymmetric_frame(w=320, h=240):
    """Textured block only in the top-left corner: canonical patch 0."""
    img = np.full((h, w, 3), 128, np.uint8)
    rng = np.random.default_rng(3)
    img[: h // 8, : w // 8] = rng.integers(0, 256, (h // 8, w // 8, 3), dtype=np.uint8)
    return img


def run_pipeline(cfg, frames):
    p = FeaturePipeline(cfg, "t")
    out = None
    for i, f in enumerate(frames):
        out = p.process(f, frame_id=i, source_kind="synthetic", source_index=i, source_time_s=i / 30,
                        time_basis="synthetic_nominal_index", capture_ns=i)
    return out


# ------------------------------------------------------------------------------------------ CV-01
@pytest.mark.parametrize("grid", ["6x4", "4x4"])
@pytest.mark.parametrize("mirror_display", [False, True])
def test_patch_identity_independent_of_display_mirror(grid, mirror_display):
    cfg = SimulatorConfig.model_validate({"grid": {"mode": grid}, "visualization": {"mirror_display": mirror_display}})
    f = run_pipeline(cfg, [asymmetric_frame()]).features
    dens = [p.edge_density for p in f.patches]
    assert int(np.argmax(dens)) == 0  # top-left is always canonical patch 0
    assert f.patches[0].bounds.x0 == 0 and f.patches[0].bounds.y0 == 0
    cols = f.grid_cols
    assert dens[cols - 1] == 0.0  # the top-right patch never receives the left-side texture


def test_flow_vectors_are_canonical(monkeypatch):
    """Rightward motion stays +dx in feature data regardless of display mirroring (the UI negates dx)."""
    rng = np.random.default_rng(1)
    tex = cv2.GaussianBlur(rng.integers(0, 256, (240, 400), dtype=np.uint8), (0, 0), 2)
    a = cv2.cvtColor(np.ascontiguousarray(tex[:, 40:360]), cv2.COLOR_GRAY2BGR)
    b = cv2.cvtColor(np.ascontiguousarray(tex[:, 37:357]), cv2.COLOR_GRAY2BGR)  # content moves +3 px
    for mirror in (False, True):
        cfg = SimulatorConfig.model_validate({"visualization": {"mirror_display": mirror}})
        f = run_pipeline(cfg, [a, b]).features
        inner = [p.mean_dx_px for p in f.patches if 0 < p.row < f.grid_rows - 1 and 0 < p.col < f.grid_cols - 1]
        assert np.allclose(inner, 3.0, rtol=0.15)


# ------------------------------------------------------------------------------------------ CV-02
def test_thin_image_from_extreme_aspect_ratio_rejected():
    cfg = SimulatorConfig()
    with pytest.raises(GeometryError, match="below the minimum"):
        validate_for_source(1920, 64, cfg.preprocessing, "6x4", "ultrafast")  # -> 320x11 (Codex repro)


@pytest.mark.parametrize("w,h", [(31, 100), (100, 31)])
def test_minimum_dimension(w, h):
    with pytest.raises(GeometryError):
        validate_processed(w, h, "4x4", "ultrafast")


def test_patch_minimum_on_6x4():
    with pytest.raises(GeometryError, match="patches smaller"):
        validate_processed(320, 40, "6x4", "ultrafast")  # 40/6 = 6 px rows


def test_dis_probe_detects_real_dis_failures(monkeypatch):
    # Never probe below the floors in tests: OpenCV 5.1 DIS at 320x20 raised a Windows access violation
    # (out-of-bounds access, reported by faulthandler) before surfacing cv2.error. That is why the floors run first.
    geometry._dis_supports.cache_clear()
    assert geometry._dis_supports(320, 240, "ultrafast") is True
    # A 2026-11-29 scan of 16 widths x heights 32..129 found no DIS failure above the floors, so the probe is a
    # safety net for other OpenCV builds. Check that the validator honours it:
    monkeypatch.setattr(geometry, "_dis_supports", lambda w, h, p: False)
    with pytest.raises(GeometryError, match="DIS"):
        validate_processed(320, 240, "6x4", "ultrafast")


def test_non_divisible_valid_geometry_accepted():
    validate_processed(321, 243, "6x4", "ultrafast")
    validate_processed(32, 48, "6x4", "ultrafast")  # minimum: 8 px patches


def test_engine_rejects_invalid_geometry_at_start(no_leaked_threads):
    e = Engine()
    try:
        e.update_config({"source": {"synthetic": {"width": 1920, "height": 64, "frame_count": 10}}})
        with pytest.raises(GeometryError):
            e.start()  # 1920x64 -> 320x11 (Codex CV-02 reproduction) is rejected before any worker starts
        assert e.state == "error" and e.workers_alive() == 0 and "minimum" in e.status().error
    finally:
        e.shutdown()


def test_source_switch_to_invalid_geometry_preserves_session():
    e = Engine()
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 1, 5)
        sid, rev = e.session_id, e.config.revision
        with pytest.raises(GeometryError):
            e.update_config({"source": {"synthetic": {"width": 1920, "height": 100}}})  # -> 320x17
        assert e.session_id == sid and e.config.revision == rev and e.state == "running"
    finally:
        e.shutdown()


def test_grid_change_to_invalid_geometry_rejected_on_running_session():
    e = Engine()
    try:
        e.update_config({"grid": {"mode": "4x4"}, "source": {"synthetic": {"width": 1920, "height": 200}}})
        e.start()  # 320x33: valid on 4x4 (8 px rows)
        assert wait_for(lambda: e.processed >= 2, 5)
        rev = e.config.revision
        with pytest.raises(GeometryError, match="patches smaller"):
            e.update_config({"grid": {"mode": "6x4"}})  # 33/6 = 5 px rows
        assert e.config.revision == rev and e.state == "running"
        n = e.processed
        assert wait_for(lambda: e.processed > n, 5)
        a = e.performance().accounting
        assert a.failed == 0
    finally:
        e.shutdown()


# ------------------------------------------------------------------------------------------ EXT-01
class Mutator:
    name, version, label = "mut", "1", extensions.EXPERIMENTAL_LABEL
    instances = 0
    resets: list = []

    def __init__(self):
        Mutator.instances += 1
        self.calls = 0

    def reset(self, reason):
        Mutator.resets.append(reason)

    def process(self, inputs):
        self.calls += 1
        inputs.features.patches[0].edge_density = 999.0  # mutating the copy must not leak
        with pytest.raises(ValueError):
            inputs.gray[0, 0] = 0  # read-only view
        n = len(inputs.features.patches)
        return CombinedOutput(strategy="mut", version="1", label=self.label, per_patch={"calls": [float(self.calls)] * n})


@pytest.fixture
def mut():
    Mutator.instances, Mutator.resets = 0, []
    extensions.register("mut", Mutator)
    yield Mutator
    extensions.unregister("mut")


def test_strategy_inputs_protected_and_output_validated(mut):
    cfg = SimulatorConfig.model_validate({"combined_strategy": "mut"})
    src = SyntheticSource(cfg.source.synthetic)
    f = run_pipeline(cfg, [src.read().image_bgr, src.read().image_bgr]).features
    assert f.patches[0].edge_density != 999.0
    assert f.combined.per_patch["calls"] == [2.0] * 24 and f.combined_error is None
    assert f.stage_ms["total"] >= f.stage_ms["combined_strategy"]


def test_strategy_state_survives_unrelated_config_changes(mut):
    cfg = SimulatorConfig.model_validate({"combined_strategy": "mut"})
    p = FeaturePipeline(cfg, "t")
    p.apply_config(cfg.model_copy(update={"edge": cfg.edge.model_copy(update={"canny_low": 10})}))
    p.apply_config(cfg.model_copy(update={"grid": cfg.grid.model_copy(update={"mode": "4x4"})}))
    assert mut.instances == 1
    p.apply_config(cfg.model_copy(update={"preprocessing": cfg.preprocessing.model_copy(update={"process_width": 256})}))
    assert mut.instances == 1 and mut.resets == ["preprocessing_changed"]


@pytest.mark.parametrize("bad,match", [
    ({"x": [1.0] * 23}, "23 values"),
    ({"x": [float("nan")] * 24}, "not finite"),
    ({"x": [float("inf")] + [None] * 23}, "not finite"),
])
def test_invalid_strategy_output_reported_not_raised(bad, match):
    class Bad:
        name, version, label = "bad", "1", extensions.EXPERIMENTAL_LABEL

        def process(self, inputs):
            return CombinedOutput(strategy="bad", version="1", label=self.label, per_patch=bad)

    extensions.register("bad", Bad)
    try:
        cfg = SimulatorConfig.model_validate({"combined_strategy": "bad"})
        f = run_pipeline(cfg, [asymmetric_frame()]).features
        assert f.combined is None and match in f.combined_error
        assert all(p.edge_density is not None for p in f.patches)  # features unaffected
    finally:
        extensions.unregister("bad")


def test_none_values_allowed_in_strategy_output():
    out = CombinedOutput(strategy="s", version="1", label="l", per_patch={"x": [None] * 16})
    assert extensions.validate_output(out, 16) is out


# ------------------------------------------------------------------------------------------ COMP-01
def test_compensation_rejects_non_finite_transform(monkeypatch):
    from medt_sim.vision.reference import global_motion_ref as ref

    def fake(prev, cur, **kw):
        g = np.zeros(prev.shape + (2,), np.float32)
        g[5, 5, 0] = np.nan
        return g, 100, 90

    monkeypatch.setattr(ref, "estimate_global_camera_flow", fake)
    a = np.zeros((48, 64), np.uint8)
    res = HomographyCompensator(CompensationConfig(mode="homography_orb")).compensate(a, a, np.zeros((48, 64, 2), np.float32))
    assert res.info.status == "invalid_transform" and res.residual is None and res.info.valid_fraction < 1


def test_compensation_follows_dominant_foreground_documented_limitation():
    """Codex COMP-01 scenario: untextured static background, textured foreground moving +6 px.
    The homography is accepted with many inliers but describes the FOREGROUND, so the static background
    gets a large residual. This test pins the limitation; it is not a desired behaviour."""
    h, w = 240, 320
    rng = np.random.default_rng(7)
    tex = cv2.GaussianBlur(rng.integers(0, 256, (160, 200), dtype=np.uint8), (0, 0), 1.5)
    a = np.full((h, w), 128, np.uint8)
    b = a.copy()
    a[40:200, 60:260] = tex
    b[40:200, 66:266] = tex
    flow = np.zeros((h, w, 2), np.float32)
    flow[40:200, 66:266, 0] = 6.0  # known input field: only the foreground moves
    res = HomographyCompensator(CompensationConfig(mode="homography_orb")).compensate(a, b, flow)
    assert res.info.status == "ok" and res.info.inlier_ratio > 0.8
    bg = res.residual[:30, :, 0]
    fg = res.residual[60:180, 90:240, 0]
    assert abs(float(np.median(fg))) < 1.0 and float(np.median(bg)) < -4.0
