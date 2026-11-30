"""Computer-vision unit tests (no hardware, no external media)."""
import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from medt_sim.contracts import CompensationConfig, PreprocessingConfig, SimulatorConfig, SyntheticSourceConfig
from medt_sim.sources import SyntheticSource
from medt_sim.vision.edge_density import EdgeDensityExtractor
from medt_sim.vision.grid import make_grid
from medt_sim.vision.motion_compensation import HomographyCompensator
from medt_sim.vision.optical_flow import DisFlowExtractor, aggregate_flow, subsample_vectors
from medt_sim.vision.preprocessing import preprocess, processed_size


def synth(scene, **kw):
    return SyntheticSource(SyntheticSourceConfig(scene=scene, **kw))


def gray_of(img):
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


# ----------------------------------------------------------------- grid
@pytest.mark.parametrize("mode,rows,cols", [("6x4", 6, 4), ("4x4", 4, 4)])
def test_grid_dimensions_and_row_major_order(mode, rows, cols):
    g = make_grid(mode, 320, 240)
    assert (g.rows, g.cols, g.count) == (rows, cols, rows * cols)
    ids = [g.patch_id(r, c) for r in range(rows) for c in range(cols)]
    assert ids == list(range(rows * cols))
    assert g.patch_id(1, 3) == 1 * cols + 3


@pytest.mark.parametrize("w,h", [(321, 243), (97, 61), (4, 6), (1000, 7)])
def test_grid_non_divisible_dimensions_cover_every_pixel(w, h):
    g = make_grid("6x4", w, h)
    cover = np.zeros((h, w), dtype=int)
    for r in range(g.rows):
        for c in range(g.cols):
            ys, xs = g.slices(r, c)
            assert cover[ys, xs].size > 0, "empty patch"
            cover[ys, xs] += 1
    assert (cover == 1).all()


def test_grid_rejects_invalid():
    with pytest.raises(ValueError):
        make_grid("6x4", 3, 100)
    with pytest.raises(ValueError):
        make_grid("5x5", 100, 100)


# --------------------------------------------------------- preprocessing
def test_preserve_aspect_resizing():
    cfg = PreprocessingConfig(process_width=320)
    img = np.zeros((1920, 1080, 3), np.uint8)  # portrait 9:16 like IMG_4228.MOV
    pre = preprocess(img, cfg)
    h, w = pre.gray.shape
    assert w == 320 and h == round(320 * 1920 / 1080)
    assert abs(w / h - 1080 / 1920) < 0.01
    assert (pre.valid_region.x1, pre.valid_region.y1) == (w, h)
    assert (pre.source_width, pre.source_height) == (1080, 1920)


def test_reference_stretch_mode_reproduces_dis_resize():
    cfg = PreprocessingConfig(resize_mode="reference_stretch", process_width=720, process_height=960)
    pre = preprocess(np.zeros((1920, 1080, 3), np.uint8), cfg)
    assert pre.gray.shape == (960, 720)


def test_no_implicit_mirror_and_explicit_rotation():
    img = np.zeros((100, 200, 3), np.uint8)
    img[:, :10] = 255  # bright stripe on the left
    pre = preprocess(img, PreprocessingConfig(process_width=200))
    assert pre.gray[:, :5].mean() > 200 and pre.gray[:, -5:].mean() < 10
    mir = preprocess(img, PreprocessingConfig(process_width=200, mirror_horizontal=True))
    assert mir.gray[:, -5:].mean() > 200
    rot = preprocess(img, PreprocessingConfig(process_width=100, rotation_deg=90))
    assert rot.gray.shape == (200, 100)
    assert processed_size(PreprocessingConfig(process_width=100, rotation_deg=90), 200, 100) == (100, 200)


# ----------------------------------------------------------- edge density
def test_uniform_scene_has_zero_edge_density():
    img = synth("uniform").read().image_bgr
    g = make_grid("6x4", img.shape[1], img.shape[0])
    res = EdgeDensityExtractor().extract(gray_of(img), g)
    assert np.all(res.density == 0.0)


def test_known_geometric_edges():
    # one vertical step edge at x = 100 in a 200x120 image
    gray = np.zeros((120, 200), np.uint8)
    gray[:, 100:] = 255
    g = make_grid("4x4", 200, 120)  # columns [0,50) [50,100) [100,150) [150,200)
    res = EdgeDensityExtractor(60, 150).extract(gray, g)
    d = res.density
    assert np.all(d[:, 0] == 0) and np.all(d[:, 3] == 0)
    assert np.all(d[:, 1] + d[:, 2] > 0)
    assert np.all((d >= 0) & (d <= 1)) and np.isfinite(d).all()
    assert res.valid_pixels.sum() == 200 * 120


def test_static_shapes_edges_bounded_and_finite():
    img = synth("static_shapes").read().image_bgr
    g = make_grid("6x4", img.shape[1], img.shape[0])
    d = EdgeDensityExtractor().extract(gray_of(img), g).density
    assert np.isfinite(d).all() and d.min() >= 0 and d.max() <= 1 and d.max() > 0


def test_invalid_canny_thresholds():
    with pytest.raises(ValueError):
        EdgeDensityExtractor(150, 60)
    with pytest.raises(ValidationError):
        SimulatorConfig.model_validate({"edge": {"canny_low": 200, "canny_high": 100}})


# ------------------------------------------------------------- DIS flow
def _push_pair(a, b, mode="6x4", dt=1 / 30):
    ex = DisFlowExtractor()
    g = make_grid(mode, a.shape[1], a.shape[0])
    r0, reason0 = ex.push(a, 0, 0, 0.0, g)
    r1, reason1 = ex.push(b, 1, 1, dt, g)
    return r0, reason0, r1, reason1


def test_first_frame_has_no_flow():
    a = gray_of(synth("global_translation").read().image_bgr)
    r0, reason0, _, _ = _push_pair(a, a)
    assert r0 is None and reason0 == "no_previous_frame"


def test_identical_frames_give_near_zero_motion():
    a = gray_of(synth("global_translation").read().image_bgr)
    _, _, r1, reason1 = _push_pair(a, a.copy())
    assert reason1 is None
    assert np.nanmax(r1.mean_mag) < 0.05 and r1.valid.all()


@pytest.mark.parametrize("speed", [2.0, 4.0])
def test_synthetic_translation_recovered(speed):
    src = synth("global_translation", speed_px_per_frame=speed)
    a, b = gray_of(src.read().image_bgr), gray_of(src.read().image_bgr)
    _, _, r1, _ = _push_pair(a, b)
    # texture moves left by `speed` px; interior patches should measure it within 15 %
    inner_dx = r1.mean_dx[1:-1, 1:-1]
    assert np.allclose(inner_dx, -speed, rtol=0.15), inner_dx
    assert np.allclose(r1.mean_mag[1:-1, 1:-1], speed, rtol=0.15)
    assert np.isfinite(r1.flow).all()


def test_translating_object_localised():
    src = synth("translating_object", speed_px_per_frame=3.0)
    a, b = gray_of(src.read().image_bgr), gray_of(src.read().image_bgr)
    _, _, r1, _ = _push_pair(a, b, "4x4")
    # The object occupies the vertical middle rows. DIS (coarse-to-fine, ULTRAFAST) bleeds some
    # flow into the adjacent textureless background, so assert localisation, not exact zeros.
    still = np.concatenate([r1.mean_mag[0], r1.mean_mag[-1]])
    assert np.median(still) < 0.3
    assert r1.mean_mag[1:3].max() > 1.5
    assert r1.mean_mag[1:3].max() > 3 * np.median(still) + 1.0


def test_flow_reset_reasons():
    src = synth("global_translation")
    a = gray_of(src.read().image_bgr)
    g = make_grid("6x4", a.shape[1], a.shape[0])
    ex = DisFlowExtractor(max_frame_gap_s=0.5)
    ex.push(a, 0, 0, 0.0, g)
    assert ex.push(a, 1, 1, 2.0, g)[1] == "frame_gap_exceeded"
    assert ex.push(a, 2, 0, 2.1, g)[1] == "non_monotonic_source_index"
    small = cv2.resize(a, (a.shape[1] // 2, a.shape[0] // 2))
    gs = make_grid("6x4", small.shape[1], small.shape[0])
    assert ex.push(small, 3, 5, 2.2, gs)[1] == "resolution_changed"
    ex.reset()
    assert ex.push(small, 4, 6, 2.3, gs)[1] == "no_previous_frame"
    assert ex.push(small, 5, 8, 2.3 + 2 / 30, gs)[1] is None  # frame gap 2 is still continuous


def test_non_finite_flow_marks_patch_invalid():
    flow = np.zeros((60, 40, 2), np.float32)
    flow[:10, :10] = np.nan  # whole first patch of a 6x4 grid (10x10 cells)
    g = make_grid("6x4", 40, 60)
    _, mean_mag, _, _, valid = aggregate_flow(flow, g)
    assert not valid[0, 0] and np.isnan(mean_mag[0, 0])
    assert valid[0, 1] and mean_mag[0, 1] == 0.0


def test_subsample_vectors_shape():
    flow = np.ones((48, 36, 2), np.float32)
    v = subsample_vectors(flow, 12)
    assert len(v) == 4 * 4 * 3 and v[2] == 1.0 and v[3] == 1.0


# --------------------------------------------------------- compensation
def test_homography_compensation_removes_global_translation():
    src = synth("global_translation", speed_px_per_frame=3.0)
    a, b = gray_of(src.read().image_bgr), gray_of(src.read().image_bgr)
    _, _, r1, _ = _push_pair(a, b)
    res = HomographyCompensator(CompensationConfig(mode="homography_orb")).compensate(a, b, r1.flow)
    assert res.info.status == "ok" and res.residual is not None
    g = make_grid("6x4", a.shape[1], a.shape[0])
    _, comp, _, _, _ = aggregate_flow(res.residual, g)
    assert np.nanmedian(comp) < 0.25 * np.nanmedian(r1.mean_mag)


def test_compensation_reports_insufficient_features_on_uniform_scene():
    a = gray_of(synth("uniform").read().image_bgr)
    flow = np.zeros(a.shape + (2,), np.float32)
    res = HomographyCompensator(CompensationConfig(mode="homography_orb")).compensate(a, a, flow)
    assert res.info.status == "insufficient_features" and res.residual is None
