"""Compare two embedded-workload results frame by frame (cross-platform / cross-environment correctness).

    python scripts/compare_embedded.py A.json B.json        # workload results or container records

REQUIRED equal: resolved configuration identity (classifier and mapping ids, valid nibbles, patch count), grid, canonical
patch ids, processed size, source indices and source times, packet structure validity. REPORTED (not required to be
bit-identical across unrelated architectures/OpenCV builds): feature differences, category / state / packet agreement.
Exit 0 when the required properties hold.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def load(p):
    d = json.loads(Path(p).read_text(encoding="utf-8"))
    return d.get("workload_result") or d


def maxdiff(a, b):
    m = 0.0
    for x, y in zip(a, b):
        if x is None or y is None:
            if (x is None) != (y is None):
                return float("inf")
            continue
        m = max(m, abs(x - y))
    return m


def main(a_path, b_path) -> int:
    a, b = load(a_path), load(b_path)
    ra, rb = a["resolved_config"], b["resolved_config"]
    req = {k: ra.get(k) == rb.get(k) for k in ("classifier_id", "mapping_id", "legacy_mapping_id", "valid_nibbles",
                                                 "patch_count")}
    req["vision_config"] = ra["vision"] == rb["vision"]
    ta, tb = a.get("trace") or [], b.get("trace") or []
    n = min(len(ta), len(tb))
    req["trace_frames"] = n > 0
    req["grid_and_patch_ids"] = all(ta[i]["grid"] == tb[i]["grid"] and ta[i]["patch_ids"] == tb[i]["patch_ids"]
                                    for i in range(n))
    req["processed_size"] = all(ta[i]["processed"] == tb[i]["processed"] for i in range(n))
    req["source_index_and_time"] = all((ta[i]["source_index"], ta[i]["source_time_s"]) ==
                                       (tb[i]["source_index"], tb[i]["source_time_s"]) for i in range(n))
    req["packets_valid"] = all(x["packets"]["verification"]["valid"] == x["packets"]["verification"]["checked"]
                               for x in (a, b))
    rep = {"frames_compared": n,
           "edge_density_max_abs_diff": max((maxdiff(ta[i]["edge_density"], tb[i]["edge_density"]) for i in range(n)),
                                            default=None),
           "motion_px_max_abs_diff": max((maxdiff(ta[i]["motion_px"], tb[i]["motion_px"]) for i in range(n)),
                                         default=None),
           "categories_equal_frames": sum(ta[i]["categories"] == tb[i]["categories"] for i in range(n)),
           "states_equal_frames": sum(ta[i]["states"] == tb[i]["states"] for i in range(n)),
           "wire_equal_frames": sum(ta[i]["wire_hex"] == tb[i]["wire_hex"] for i in range(n)),
           "a": {"machine": a["environment"]["machine"], "opencv": a["environment"]["opencv"]},
           "b": {"machine": b["environment"]["machine"], "opencv": b["environment"]["opencv"]}}
    print(json.dumps({"required": req, "required_ok": all(req.values()), "reported": rep}, indent=1))
    return 0 if all(req.values()) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
