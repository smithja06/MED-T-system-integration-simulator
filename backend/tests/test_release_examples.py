"""Release candidate (Phase 6B/7): the shipped example hardware configurations are valid, reusable through the saved-
configuration workflow, activate as described, and keep physical endpoints unconnected and unarmed by default; the
installation check script runs."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import pytest
from fastapi.testclient import TestClient

from medt_sim import __version__
from medt_sim.api import create_app
from medt_sim.hardware.profiles import HardwareConfig, applied_output_profile, integration_output

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = sorted((ROOT / "examples" / "hardware").glob("*.json"))
TOKEN = "e" * 32
HDR = {"X-MEDT-Token": TOKEN}
EXPECTED = {  # file stem -> (output, tactile profile, compute mode, receiver mode)
    "01_desktop_experimental24": ("direct_erm", "experimental24", "virtual_desktop", "virtual"),
    "02_legacy16_led_virtual": ("legacy_led", "legacy16", "virtual_desktop", "virtual"),
    "03_cm4_1gb_constrained": ("direct_erm", "experimental24", "docker", "virtual"),
    "04_cm4_2gb_constrained": ("direct_erm", "experimental24", "docker", "virtual"),
    "05_cm5_2gb_constrained": ("direct_erm", "experimental24", "docker", "virtual"),
    "06_pi_zero_budget": ("legacy_led", "legacy16", "docker", "virtual"),
    "07_dual_pca9685_virtual": ("dual_pca9685", "experimental24", "virtual_desktop", "virtual"),
    "08_physical_legacy16_serial_bench": ("legacy_led", "legacy16", "virtual_desktop", "physical_esp32"),
    "09_headless_compute_only": ("legacy_led", "legacy16", "physical_pi", "virtual"),
    "10_pi_to_esp32_legacy16": ("legacy_led", "legacy16", "physical_pi", "physical_esp32"),
    "11_cm4_4gb_constrained": ("direct_erm", "experimental24", "docker", "virtual"),
    "12_cm4_8gb_constrained": ("direct_erm", "experimental24", "docker", "virtual"),
    "13_cm5_4gb_constrained": ("direct_erm", "experimental24", "docker", "virtual"),
    "14_cm5_8gb_constrained": ("direct_erm", "experimental24", "docker", "virtual"),
    "15_cm5_16gb_constrained": ("direct_erm", "experimental24", "docker", "virtual"),
    "16_pi_zero_2_w_constrained": ("legacy_led", "legacy16", "docker", "virtual"),
}


def test_version_is_the_release_candidate():
    assert __version__ == "0.10.0rc1"
    pkg = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == "0.10.0-rc.1"  # the same version in npm (semver) notation


def test_every_example_is_listed_and_valid():
    assert {p.stem for p in EXAMPLES} == set(EXPECTED)
    for p in EXAMPLES:
        cfg = HardwareConfig.model_validate_json(p.read_text(encoding="utf-8"))
        assert json.loads(cfg.model_dump_json()) == json.loads(p.read_text(encoding="utf-8")), p.name  # canonical
        assert (cfg.output, cfg.tactile_profile, cfg.compute_mode, cfg.receiver_mode) == EXPECTED[p.stem], p.name
        assert cfg.serial.port is None, f"{p.name}: no device name may be shipped as an active default"
        assert cfg.output != "direct_erm" or cfg.receiver_mode == "virtual"  # no physical motor example
        if cfg.output == "dual_pca9685":
            assert cfg.receiver_mode == "virtual" and cfg.pca9685.failure_policy == "hold"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("MEDT_SIM_CONTAINER", raising=False)
    hw_dir = tmp_path / "hw"
    hw_dir.mkdir()
    for p in EXAMPLES:  # the documented workflow: copy the examples into the saved-configuration directory
        shutil.copy(p, hw_dir / p.name)
    a = create_app(serve_frontend=False, token=TOKEN, results_dir=tmp_path / "exp", constrained_dir=tmp_path / "con",
                   hardware_dir=hw_dir)
    with TestClient(a) as client:
        yield client, a
    cv2.setNumThreads(a.state.hardware.auto_threads)


def test_examples_load_through_the_saved_configuration_workflow_and_activate(app):
    client, a = app
    saved = {s["file"]: s for s in client.get("/api/hardware").json()["saved"]}
    assert set(saved) == set(EXPECTED) and all(s["valid"] for s in saved.values())
    for stem, (output, profile, _, _) in EXPECTED.items():
        cfg = client.get(f"/api/hardware/saved/{stem}").json()
        cfg = cfg.get("config", cfg)
        want = HardwareConfig.model_validate_json((ROOT / "examples" / "hardware" / f"{stem}.json").read_text())
        assert HardwareConfig.model_validate(cfg).config_id() == want.config_id() == saved[stem]["config_id"]
        r = client.put("/api/hardware/active", json=cfg, headers=HDR)
        assert r.status_code == 200, (stem, r.text)
        ic = a.state.integration.config
        assert ic.profile == profile, stem
        assert ic.profile == integration_output(output)[0], stem
        assert applied_output_profile(ic.profile, ic.output) == output, stem  # what actually executes
        if want.resources.cv_threads is not None:
            assert cv2.getNumThreads() == want.resources.cv_threads


@pytest.mark.parametrize("stem", ["08_physical_legacy16_serial_bench", "10_pi_to_esp32_legacy16"])
def test_physical_examples_cannot_connect_or_arm_until_a_port_is_set(app, stem):
    client, a = app
    cfg = json.loads((ROOT / "examples" / "hardware" / f"{stem}.json").read_text())
    assert client.put("/api/hardware/active", json=cfg, headers=HDR).status_code == 200
    r = client.post("/api/hardware/transport/connect", json={}, headers=HDR)
    assert r.status_code == 409 and "no serial port" in r.text
    assert client.post("/api/hardware/transport/arm", json={}, headers=HDR).status_code >= 400
    assert a.state.hardware.transport is None


def test_doctor_runs_and_reports_json():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "doctor.py"), "--json"], capture_output=True,
                       text=True, timeout=120)
    rep = json.loads(r.stdout)
    names = {c["check"] for c in rep["checks"]}
    assert {"python", "frontend build", "native legacy16 firmware host", "package numpy"} <= names
    assert r.returncode == (0 if rep["ok"] else 1)
