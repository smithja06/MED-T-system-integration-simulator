# SPDX-License-Identifier: Apache-2.0
#
# PRODUCTION-DERIVED CODE. See PROVENANCE.md at the repository root.
#
# Source repository: https://github.com/McMaster-MED-T/MEDT_SensorySubstitution
# Source branch:     main
# Source commit:     50371a03a5a80c3a16b3c90bcea4d83441cb30b3
# Source file:       EdgeDensity/all_in_one_depth_edge_pipeline.py
# Source lines:      38-39 (ROWS, COLS), 109-121 (patch_means),
#                    132-138 (edge_density_patch_values)
# Authors:           as recorded in the upstream Git history of that file
# Licence:           Apache License 2.0 (LICENSES/Apache-2.0.txt)
#
# Modifications (2026-11-29, MED-T System Integration Simulator):
#   * Only the two functions above are reproduced. Depth Anything V2,
#     classification, packet code and the capture loop are NOT included.
#   * Function bodies are unchanged. The module constants ROWS/COLS that were
#     used as default arguments are reproduced with their original values.
#   * Comments added.
"""Reference edge-density functions, reproduced from MED-T main."""

import cv2
import numpy as np

ROWS = 6
COLS = 4

# Reference Canny thresholds (default arguments of edge_density_patch_values).
REFERENCE_CANNY_LOW = 60
REFERENCE_CANNY_HIGH = 150


def patch_means(metric_map: np.ndarray, rows=ROWS, cols=COLS) -> np.ndarray:
    h, w = metric_map.shape[:2]
    ys = np.linspace(0, h, rows + 1, dtype=int)
    xs = np.linspace(0, w, cols + 1, dtype=int)

    out = np.zeros((rows, cols), dtype=np.float32)

    for r in range(rows):
        for c in range(cols):
            patch = metric_map[ys[r]:ys[r+1], xs[c]:xs[c+1]]
            out[r, c] = float(np.mean(patch))

    return out


def edge_density_patch_values(frame_bgr: np.ndarray,
                              canny_low=60,
                              canny_high=150) -> np.ndarray:
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, canny_low, canny_high)
    edge_map = (edges > 0).astype(np.float32)
    return patch_means(edge_map)
