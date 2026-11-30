"""The frontend contract files must be regenerated whenever the Pydantic models change."""
import importlib.util
import re
from pathlib import Path

from medt_sim.contracts import SCHEMA_MODELS, SimulatorConfig

ROOT = Path(__file__).resolve().parents[2]


def _export_module():
    spec = importlib.util.spec_from_file_location("export_schemas", ROOT / "scripts" / "export_schemas.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_schema_json_is_current():
    mod = _export_module()
    assert mod.OUT.read_text(encoding="utf-8") == mod.build(), "run: python scripts/export_schemas.py && (cd frontend && npm run gen:types)"


def test_generated_typescript_covers_all_models():
    ts = (ROOT / "frontend" / "src" / "contracts" / "generated.ts").read_text(encoding="utf-8")
    assert ts.startswith("/* AUTO-GENERATED")
    for m in SCHEMA_MODELS:
        assert re.search(rf"export interface {m.__name__} \{{", ts), m.__name__
    for field in SimulatorConfig.model_fields:
        assert f"  {field}: " in ts


def test_default_config_is_6x4_and_round_trips():
    c = SimulatorConfig()
    assert c.grid.mode == "6x4"
    assert SimulatorConfig.model_validate_json(c.model_dump_json()) == c
