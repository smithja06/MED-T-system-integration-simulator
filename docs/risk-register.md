# Risk Register

Likelihood (L) and impact (I) are rated H / M / L.

| ID | Risk | L | I | Mitigation | Owner |
|---|---|---|---|---|---|
| R-01 | **Brief assumes a combined edge + DIS pipeline that doesn't exist.** The simulator composition may diverge from what the CV subteam eventually builds. | H | H | Compose from production functions only. Label the composition simulator-specific. Ask the CV subteam to confirm the intended combination (Q-02). | Project lead |
| R-02 | `Full-Pipeline-LED-Array` and `main` have unrelated Git histories, so future integration may target the wrong branch. | H | M | Record both SHAs. The lead picks the integration base before Phase 7. | Project lead |
| R-03 | **There is no 24-patch decoder.** The demo can only show "real firmware" for 16 patches. | H | M | Use the compat adapter, golden-tested against native at N=16. Optionally add a derived sketch once the team confirms (Q-03). | Systems |
| R-04 | Protocol ambiguity between V1 and SK17 (sparse versus dense 9-state). Subteams may build against different formats. | H | H | Make codecs explicit and labelled. Raise Q-01 with the firmware lead (V1 author) and the CV lead (SK17 author). | Project lead |
| R-05 | Python 3.14 locally versus older Pythons on teammates' machines; OpenCV 5 versus 4 behaviour differences in DIS and Canny. | M | M | Pin versions. Run compat tests on both. Recommend 3.12 for subteams. | Systems |
| R-06 | Teammates lack a C++ compiler on Windows. | M | M | Ship a prebuilt host binary in releases, or document WSL `g++`. The compat adapter is the fallback, labelled. | Systems |
| R-07 | ORB homography compensation is too slow for 30 FPS, even on desktop at full resolution. | M | L | Run at reduced resolution and subsampled `perspectiveTransform`. Affine on a DIS vector grid is the cheap alternative. | CV |
| R-08 | Time budget: about 6 supervised hours for Phases 2-4 plus the demo. | H | H | Keep to the narrow MVP. Defer React, Docker and Playwright. Make one local commit per phase so rollback is easy. | Project lead |
| R-09 | Firmware targets classic ESP32 pins, but the production MCU is ESP32-S3. A sketch moved to S3 unchanged won't work. | H | M | Flag to the firmware subteam. Keep the pin map in the HAL profile, not the logic. Native simulation is unaffected. | Firmware |
| R-10 | Desktop performance numbers get misread as CM4 viability. | M | H | Tag every measurement with its class in the UI. Plan CM4 measurement in Phase 8. | Systems |
| R-11 | ERM constants are invented, so subteams may tune patterns to a fictional motor. | M | M | Show a provisional badge. Plan bench measurement. Treat the constants as configuration. | Tactile |
| R-12 | Licensing and authorisation of copying MED-T code into a personal repository. | L | M | MED-T code is Apache-2.0 and the repository is public. Still get lead confirmation (Q-08). Preserve NOTICE and headers. Copy nothing in Phase 1. | Project lead |
| R-13 | Firmware holds the last frame forever if the link drops, which is a safety and UX issue on real ERMs. | M | M | Surface it in the simulator. Propose a firmware staleness timeout (protocol and firmware change, not made here). | Firmware |
| R-14 | Per-frame relative normalisation always activates motors, even in an empty scene. | H | M | Offer fixed and running normalisation. Raise with the CV subteam. | CV |
| R-15 | The upstream edge pipeline crashes at end of video (`cv2.flip` before the `ok` check) and mirrors the image. | H | L | Don't reuse its loop. Document the mirroring. | CV |
