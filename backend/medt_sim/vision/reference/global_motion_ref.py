# SPDX-License-Identifier: Apache-2.0
#
# PRODUCTION-DERIVED CODE. See PROVENANCE.md at the repository root.
#
# Source repository: https://github.com/McMaster-MED-T/MEDT_SensorySubstitution
# Source branch:     Full-Pipeline-LED-Array
# Source commit:     27a34f643021676ee48dc3649eaa1326e70ffb02
# Source file:       MedT-ESP32 test/scripts/DepthMetricTesting/DIS_SubtractRotation.py
# Source lines:      30-33 (ORB/RANSAC settings), 50-53 (ORB/matcher init),
#                    73-168 (estimate_global_camera_flow)
# Authors:           as recorded in the upstream Git history of that file
# Licence:           Apache License 2.0 (LICENSES/Apache-2.0.txt)
#
# Modifications (2026-11-29, MED-T System Integration Simulator):
#   * The module globals orb, matcher, MINIMUM_GOOD_MATCHES and
#     RANSAC_REPROJECTION_THRESHOLD are now keyword arguments whose defaults
#     are the original values; ORB / matcher objects are created by the caller
#     (make_orb / make_matcher) and reused across frames.
#   * The function body is otherwise unchanged.
"""Reference ORB + RANSAC homography global-motion estimate."""

import cv2
import numpy as np

# Original settings (DIS_SubtractRotation.py lines 30-33)
ORB_FEATURES = 1000
RANSAC_REPROJECTION_THRESHOLD = 3.0
MINIMUM_GOOD_MATCHES = 8


def make_orb(nfeatures=ORB_FEATURES):
    return cv2.ORB_create(nfeatures=nfeatures)


def make_matcher():
    return cv2.BFMatcher(cv2.NORM_HAMMING)


def estimate_global_camera_flow(previous_gray, current_gray, *, orb, matcher,
                                minimum_good_matches=MINIMUM_GOOD_MATCHES,
                                ransac_reprojection_threshold=RANSAC_REPROJECTION_THRESHOLD):
    """
    Estimate the dominant image transformation between frames using
    ORB feature matching and a RANSAC homography.

    The homography approximates image motion caused by camera rotation.
    It can also absorb some translation and dominant scene motion, so
    the residual should be interpreted as approximate parallax, not
    perfectly isolated physical translation.
    """

    height, width = previous_gray.shape[:2]

    keypoints1, descriptors1 = orb.detectAndCompute(
        previous_gray, None
    )
    keypoints2, descriptors2 = orb.detectAndCompute(
        current_gray, None
    )

    # Not enough features/descriptors to estimate global motion
    if (
        descriptors1 is None
        or descriptors2 is None
        or len(keypoints1) < minimum_good_matches
        or len(keypoints2) < minimum_good_matches
    ):
        return None, 0, 0

    # K-nearest-neighbour matching with Lowe's ratio test
    knn_matches = matcher.knnMatch(
        descriptors1,
        descriptors2,
        k=2
    )

    good_matches = []

    for pair in knn_matches:
        if len(pair) == 2:
            first_match, second_match = pair

            if first_match.distance < 0.75 * second_match.distance:
                good_matches.append(first_match)

    if len(good_matches) < minimum_good_matches:
        return None, len(good_matches), 0

    points_previous = np.float32([
        keypoints1[m.queryIdx].pt for m in good_matches
    ])

    points_current = np.float32([
        keypoints2[m.trainIdx].pt for m in good_matches
    ])

    # Estimate transformation from previous-frame coordinates
    # to current-frame coordinates.
    homography, inlier_mask = cv2.findHomography(
        points_previous,
        points_current,
        cv2.RANSAC,
        ransac_reprojection_threshold
    )

    if homography is None or inlier_mask is None:
        return None, len(good_matches), 0

    inlier_count = int(np.sum(inlier_mask))

    # Generate a coordinate for every pixel in the previous frame
    x_coordinates, y_coordinates = np.meshgrid(
        np.arange(width, dtype=np.float32),
        np.arange(height, dtype=np.float32)
    )

    pixel_coordinates = np.stack(
        (x_coordinates, y_coordinates),
        axis=-1
    )

    # Predict where each pixel moves under the estimated global transform
    predicted_positions = cv2.perspectiveTransform(
        pixel_coordinates.reshape(-1, 1, 2),
        homography
    )

    predicted_positions = predicted_positions.reshape(
        height, width, 2
    )

    # Global camera-induced flow: predicted position - original position
    global_flow = predicted_positions - pixel_coordinates

    return global_flow.astype(np.float32), len(good_matches), inlier_count
