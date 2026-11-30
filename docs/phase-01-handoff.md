# Phase 1 Handoff

**Date:** 2026-11-29.
**Reviewer next:** Codex independent architecture review, then project-lead approval.
**Phase 2 is not started.**

## 1. Repository state

| Repo | Branch | SHA | State |
|---|---|---|---|
| Simulator (this repo) | `main` | base `58b1ba7` | Phase 1 docs and spike added. See the commit log for the local checkpoint. Not pushed. |
| MED-T reference | `Full-Pipeline-LED-Array` | `27a34f643021676ee48dc3649eaa1326e70ffb02` | Read-only clone outside this repo. Untouched. |
| MED-T reference | `main` | `50371a03a5a80c3a16b3c90bcea4d83441cb30b3` | Inspected (edge density pipeline). |
| MED-T reference | `system-control-led-tests` | `d6607b640b0c60aa3b38c94ce792b0e7ce497d48` | Inspected (legacy LED demos). |

No MED-T source code was copied into this repository. The spike references it by path at run time.

## 2. Phase 1 acceptance checklist

| Criterion | Status |
|---|---|
| Integration repository inspected | Done: all 29 tracked files on the branch, plus `main` and `system-control-led-tests` |
| Branch and source commit recorded | Done (§1) |
| Authoritative CV implementation identified | **Partly resolved.** DIS is `DIS.py`, compensation is `DIS_SubtractRotation.py`, edge density is `main:EdgeDensity/all_in_one_depth_edge_pipeline.py`. **No combined edge + DIS implementation exists** (Q-02). |
| Binary protocol documented from source | Done (`binary-protocol.md`) and verified with the native decoder |
| Patch ordering established | Canonical 6×4 row-major. The 4×6 brightness script and the LED transpose are flagged (ADR-0006). |
| Firmware reuse feasibility evaluated | Done: the unmodified sketch runs natively (spike, 9/9) |
| Hardware-independent architecture | `architecture.md` |
| Real-time execution model | `architecture.md` §5, ADR-0004 |
| Unknown hardware and classification requirements | `hardware-profiles.md`, §3 below |
| Measurable acceptance criteria for later phases | `development-roadmap.md`, `mvp-acceptance-criteria.md` |
| No production behaviour changed | Confirmed: the reference checkout is untouched and nothing was pushed |

## 3. Open questions (need project-lead or subteam answers)

| ID | Question | Blocks |
|---|---|---|
| Q-01 | Which wire format is current going forward: V1 (COBS, CRC-8, `b<<2|d`) or the SK17 skeleton (`AA55`, sum checksum, `e*3+d`)? The simulator defaults to V1. | Phase 3 default codec |
| Q-02 | What exactly does "combined edge density + DIS" mean? Which metric drives intensity and which drives pattern? Is Depth Anything still in scope for the CM4? | Phase 4 classifier default |
| Q-03 | How do 24 patches map to the 16-LED board for the demo: drop rows, pool, or crop? Is a 24-channel V1 firmware variant intended? | Phase 3/4 LED view |
| Q-04 | ESP32-S3 board config: `platformio.ini`, USB-CDC or UART0, and the pin map for S3 (GPIO23 doesn't exist there). | Phase 8 |
| Q-05 | DFR1154 to CM4 transport (UVC, MJPEG over Wi-Fi, other) and the resolution and FPS used. | Phase 8 camera |
| Q-06 | ERM array geometry, driver topology (per-motor MOSFET, PCA9685 ×2, or multiplexed) and supply. | ERM profile |
| Q-07 | What should "five intensity levels" mean on the wire? V1 validation rejects values above 2 per field. | Protocol change (not in scope here) |
| Q-08 | Confirm authorisation to vendor Apache-2.0 MED-T code into this personal repository, and confirm the repository is private. | Phase 2 start |
| Q-09 | May sample media (`IMG_4228.MOV`, 14.7 MB) be committed here, or should it be fetched at setup? | Phase 2 |
| Q-10 | Should the output send rate be 20 Hz (current upstream) or 30 Hz (brief)? | Phase 3 default |

## 4. Recommended Phase 2 scope

As defined in `development-roadmap.md` Phase 2, limited to:

- the video, webcam and synthetic sources;
- vendored `edge_density` and `dis_flow` functions with compat tests;
- the threaded engine;
- a FastAPI + WebSocket server and the static Live workspace.

Compensation stays `none`. There is no classification and no protocol work.

## 5. Notes for the Codex reviewer

- **Verify the claims about absent code** with `git grep -i -E "canny|sobel|edge"` on `Full-Pipeline-LED-Array` and `git merge-base origin/main origin/Full-Pipeline-LED-Array` (which returns no common ancestor).
- **Verify the protocol by rerunning the spike** (`spikes/phase1-protocol-verification/README.md`).
- **Challenge points:**
  - ADR-0005 (no React for the MVP);
  - the subprocess firmware host versus a DLL;
  - the default classifier mapping (edge → pattern, motion → intensity), which is a simulator choice and not upstream behaviour.
