"""Export the Pydantic contracts as one JSON Schema bundle for the frontend.

Usage: python scripts/export_schemas.py [--check]
Writes frontend/src/contracts/schema.json; `npm run gen:types` turns it into generated.ts.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from pydantic.json_schema import models_json_schema  # noqa: E402

from medt_sim.contracts import SCHEMA_MODELS  # noqa: E402

OUT = ROOT / "frontend" / "src" / "contracts" / "schema.json"


def build() -> str:
    _, top = models_json_schema([(m, "serialization") for m in SCHEMA_MODELS], ref_template="#/$defs/{model}")
    bundle = {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": "MedtSimContracts",
              "type": "object", "properties": {m.__name__: {"$ref": f"#/$defs/{m.__name__}"} for m in SCHEMA_MODELS},
              "$defs": top["$defs"]}
    return json.dumps(bundle, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    text = build()
    if "--check" in sys.argv:
        ok = OUT.is_file() and OUT.read_text(encoding="utf-8") == text
        print("schema.json up to date" if ok else "schema.json is STALE: run python scripts/export_schemas.py")
        sys.exit(0 if ok else 1)
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT}")
