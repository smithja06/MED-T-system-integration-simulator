# SPDX-License-Identifier: Apache-2.0
#
# PRODUCTION-DERIVED CODE. See PROVENANCE.md at the repository root.
#
# Source repository: https://github.com/McMaster-MED-T/MEDT_SensorySubstitution
# Source branch:     Full-Pipeline-LED-Array
# Source commit:     27a34f643021676ee48dc3649eaa1326e70ffb02
# Source file:       MedT-ESP32 test/scripts/DepthMetricTesting/DIS.py
# Source lines:      20-36 (settings), 55-62 (calculate_grid_dimensions),
#                    69-109 (calculate_dense_flow_grid)
# Authors:           as recorded in the upstream Git history of that file
# Licence:           Apache License 2.0 (LICENSES/Apache-2.0.txt)
#
# Modifications (2026-11-29, MED-T System Integration Simulator):
#   * The module globals GRID_ROWS / GRID_COLUMNS are now keyword arguments
#     (grid_rows / grid_columns) whose defaults are the original values, so
#     the function can run for both the 6x4 and 4x4 grids. The computation is
#     otherwise unchanged.
#   * The capture loop, drawing and statistics windows are NOT included.
#   * The DIS object is created by the caller instead of at import time.
"""Reference DIS settings and grid aggregation, reproduced from DIS.py."""

import cv2
import numpy as np

# Original settings (DIS.py lines 20-36)
GRID_ROWS = 6
GRID_COLUMNS = 4
DIS_PRESET = cv2.DISOPTICAL_FLOW_PRESET_ULTRAFAST
FLOW_VECTOR_SPACING = 12
MIN_FLOW_MAGNITUDE = 0.5
MAX_FLOW_MAGNITUDE = 30
FLOW_DISPLAY_SCALE = 2
PROCESS_WIDTH = 720
PROCESS_HEIGHT = 960
# DIS.py line 200 / DIS_SubtractRotation.py line 43: 20 px displays as 100 %.
MAX_RELATIVE_MOTION_PX = 20.0


def calculate_grid_dimensions(frame, grid_rows=GRID_ROWS, grid_columns=GRID_COLUMNS):

    height, width = frame.shape[:2]

    cell_width = width // grid_columns
    cell_height = height // grid_rows

    return width, height, cell_width, cell_height


def calculate_dense_flow_grid(flow, cell_width, cell_height,
                              grid_rows=GRID_ROWS, grid_columns=GRID_COLUMNS):

    height, width = flow.shape[:2]

    grid_averages = np.zeros(
        (grid_rows, grid_columns),
        dtype=float
    )

    grid_counts = np.zeros(
        (grid_rows, grid_columns),
        dtype=int
    )

    # Calculate motion magnitude for every pixel
    magnitude = cv2.magnitude(
        flow[:, :, 0],
        flow[:, :, 1]
    )

    for row in range(grid_rows):

        for column in range(grid_columns):

            x1 = column * cell_width
            x2 = min(x1 + cell_width, width)

            y1 = row * cell_height
            y2 = min(y1 + cell_height, height)

            cell_motion = magnitude[y1:y2, x1:x2]

            if cell_motion.size > 0:

                grid_averages[row, column] = np.mean(
                    cell_motion
                )

                grid_counts[row, column] = cell_motion.size

    return grid_averages, grid_counts
