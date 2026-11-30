"""Compatibility tests against the ORIGINAL MED-T source files.

Skipped unless reference checkouts are provided:
  MEDT_REFERENCE_ROOT       checkout of Full-Pipeline-LED-Array (27a34f6...)
  MEDT_REFERENCE_MAIN_ROOT  checkout of main (50371a0...)
The original functions are loaded with ``ast`` so that the scripts' module-level
capture loops, windows and model downloads never run.
"""
import ast
import os
from pathlib import Path

import cv2
import numpy as np
import pytest

from medt_sim.contracts import PreprocessingConfig
from medt_sim.vision.edge_density import EdgeDensityExtractor
from medt_sim.vision.grid import make_grid
from medt_sim.vision.optical_flow import aggregate_flow
from medt_sim.vision.preprocessing import preprocess
from medt_sim.vision.reference import dis_ref, edge_density_ref, global_motion_ref

FP = os.environ.get("MEDT_REFERENCE_ROOT")
MAIN = os.environ.get("MEDT_REFERENCE_MAIN_ROOT")
DIS_DIR = "MedT-ESP32 test/scripts/DepthMetricTesting"

pytestmark = pytest.mark.reference


def load(path: Path, names, inject=None):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    keep = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in keep} == set(names), f"missing functions in {path}"
    ns = {"cv2": cv2, "np": np, **(inject or {})}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(path), "exec"), ns)
    return ns, {n.name: n for n in keep}


def video_frames(n=6, step=5):
    p = Path(FP) / DIS_DIR / "IMG_4228.MOV"
    if not p.is_file():
        pytest.skip("reference video IMG_4228.MOV not available")
    cap = cv2.VideoCapture(str(p))
    frames = []
    i = 0
    while len(frames) < n:
        ok, f = cap.read()
        if not ok:
            break
        if i % step == 0 or (frames and len(frames) % 2 == 1):
            frames.append(f)
        i += 1
    cap.release()
    return frames


needs_main = pytest.mark.skipif(not MAIN, reason="MEDT_REFERENCE_MAIN_ROOT not set")
needs_fp = pytest.mark.skipif(not FP, reason="MEDT_REFERENCE_ROOT not set")


@needs_main
def test_vendored_edge_functions_are_textually_unchanged():
    _, orig = load(Path(MAIN) / "EdgeDensity/all_in_one_depth_edge_pipeline.py",
                   ["patch_means", "edge_density_patch_values"], {"ROWS": 6, "COLS": 4})
    _, vend = load(Path(edge_density_ref.__file__), ["patch_means", "edge_density_patch_values"],
                   {"ROWS": 6, "COLS": 4})
    for name in orig:
        assert ast.dump(orig[name]) == ast.dump(vend[name]), name


@needs_main
@needs_fp
@pytest.mark.parametrize("width", [320, 240, 333])
def test_edge_density_matches_reference(width):
    ns, _ = load(Path(MAIN) / "EdgeDensity/all_in_one_depth_edge_pipeline.py",
                 ["patch_means", "edge_density_patch_values"], {"ROWS": 6, "COLS": 4})
    ex = EdgeDensityExtractor(60, 150)
    for f in video_frames():
        pre = preprocess(f, PreprocessingConfig(process_width=width))
        ref = ns["edge_density_patch_values"](pre.bgr)  # original: BGR -> gray -> Canny -> patch_means
        g = make_grid("6x4", pre.gray.shape[1], pre.gray.shape[0])
        sim = ex.extract(pre.gray, g).density
        np.testing.assert_allclose(sim, ref, rtol=0, atol=1e-6)


@needs_fp
def test_vendored_dis_grid_matches_original():
    ns, _ = load(Path(FP) / DIS_DIR / "DIS.py", ["calculate_dense_flow_grid", "calculate_grid_dimensions"],
                 {"GRID_ROWS": 6, "GRID_COLUMNS": 4})
    frames = video_frames()
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_ULTRAFAST)
    for a, b in zip(frames[::2], frames[1::2]):
        ga = cv2.cvtColor(cv2.resize(a, (720, 960)), cv2.COLOR_BGR2GRAY)
        gb = cv2.cvtColor(cv2.resize(b, (720, 960)), cv2.COLOR_BGR2GRAY)
        flow = dis.calc(ga, gb, None)
        _, _, cw, ch = ns["calculate_grid_dimensions"](ga)
        ref_avg, ref_cnt = ns["calculate_dense_flow_grid"](flow, cw, ch)
        _, _, cw2, ch2 = dis_ref.calculate_grid_dimensions(ga)
        v_avg, v_cnt = dis_ref.calculate_dense_flow_grid(flow, cw2, ch2)
        assert np.array_equal(ref_avg, v_avg) and np.array_equal(ref_cnt, v_cnt)


@needs_fp
def test_reference_stretch_pipeline_matches_dis_py():
    """Simulator reference_stretch mode reproduces DIS.py end to end (720x960, 6x4, ULTRAFAST)."""
    ns, _ = load(Path(FP) / DIS_DIR / "DIS.py", ["calculate_dense_flow_grid", "calculate_grid_dimensions"],
                 {"GRID_ROWS": 6, "GRID_COLUMNS": 4})
    cfg = PreprocessingConfig(resize_mode="reference_stretch", process_width=720, process_height=960)
    frames = video_frames()
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_ULTRAFAST)
    for a, b in zip(frames[::2], frames[1::2]):
        # original script path
        ga = cv2.cvtColor(cv2.resize(a, (720, 960)), cv2.COLOR_BGR2GRAY)
        gb = cv2.cvtColor(cv2.resize(b, (720, 960)), cv2.COLOR_BGR2GRAY)
        ref_avg, _ = ns["calculate_dense_flow_grid"](dis.calc(ga, gb, None), 180, 160)
        # simulator path
        pa, pb = preprocess(a, cfg), preprocess(b, cfg)
        assert np.array_equal(pa.gray, ga) and np.array_equal(pb.gray, gb)
        g = make_grid("6x4", 720, 960)  # 720/4 and 960/6 divide exactly -> identical bounds
        _, mean_mag, _, _, valid = aggregate_flow(dis.calc(pa.gray, pb.gray, None), g)
        assert valid.all()
        np.testing.assert_allclose(mean_mag, ref_avg, rtol=1e-5, atol=1e-6)


@needs_fp
def test_documented_difference_linspace_vs_floor_bounds():
    """Non-divisible sizes: the simulator covers all pixels; DIS.py drops the remainder.
    This test pins the difference so it stays documented, not accidental."""
    a, b = video_frames()[:2]
    ga = cv2.cvtColor(cv2.resize(a, (322, 573)), cv2.COLOR_BGR2GRAY)
    gb = cv2.cvtColor(cv2.resize(b, (322, 573)), cv2.COLOR_BGR2GRAY)
    flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_ULTRAFAST).calc(ga, gb, None)
    _, _, cw, ch = dis_ref.calculate_grid_dimensions(ga)
    ref_avg, ref_cnt = dis_ref.calculate_dense_flow_grid(flow, cw, ch)
    g = make_grid("6x4", 322, 573)
    _, sim, _, _, _ = aggregate_flow(flow, g)
    assert ref_cnt.sum() < 322 * 573  # floor division drops pixels
    assert ref_cnt[0, 0] == cw * ch and abs(sim[0, 0] - ref_avg[0, 0]) < 1e-3  # first cell identical bounds
    assert not np.allclose(sim, ref_avg, atol=1e-9)  # other cells differ by construction


@needs_fp
def test_vendored_homography_matches_original():
    orb = global_motion_ref.make_orb()
    matcher = global_motion_ref.make_matcher()
    ns, _ = load(Path(FP) / DIS_DIR / "DIS_SubtractRotation.py", ["estimate_global_camera_flow"],
                 {"orb": orb, "matcher": matcher, "MINIMUM_GOOD_MATCHES": 8, "RANSAC_REPROJECTION_THRESHOLD": 3.0})
    frames = video_frames()
    for a, b in zip(frames[::2], frames[1::2]):
        ga = cv2.cvtColor(cv2.resize(a, (580, 720)), cv2.COLOR_BGR2GRAY)
        gb = cv2.cvtColor(cv2.resize(b, (580, 720)), cv2.COLOR_BGR2GRAY)
        r = ns["estimate_global_camera_flow"](ga, gb)
        v = global_motion_ref.estimate_global_camera_flow(ga, gb, orb=orb, matcher=matcher)
        assert r[1:] == v[1:]
        if r[0] is None:
            assert v[0] is None
        else:
            np.testing.assert_allclose(v[0], r[0], rtol=0, atol=1e-4)
