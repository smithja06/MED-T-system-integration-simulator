# Phase 2.1 Handoff: Reliability, Security and Telemetry Remediation

**Date:** 2026-11-29.
**Next:** independent Codex re-review.
**Phase 3 not started.**

## 1. Repository state

| | |
|---|---|
| Start of phase | `main` @ `282b133` (= `origin/main`, the commit Codex reviewed), clean tree |
| Phase 2.1 commits | `d15fe10` engine, `a17d765` vision, `8a83c92` API security, `97723ad` UI/telemetry, `1070aac` docs/setup, plus a final handoff commit |
| Pushed | **No.** Phase 2.1 commits are local only. `origin/main` is still `282b133`. |
| Visibility | **Public** (unauthenticated GitHub API, 2026-11-29). Not changed. Publication authorisation is an open question (§10). |
| MED-T reference | Read-only scratch clones. Remote tips equal the pinned SHAs (`27a34f6`, `50371a0`, `d6607b6`). Nothing modified. |

## 2. Blocker status

| Blocker | Status | Key evidence |
|---|---|---|
| RT-01 lifecycle | Resolved | Session-scoped engine plus lifecycle lock (ADR-0011); deterministic race test; 14 lifecycle tests; 5 clean repeated runs |
| PERF-01 telemetry | Resolved (reporting) | Common window plus disjoint accounting (ADR-0013); benchmark runner. **The original 34/180 drop cause is still unexplained.** |
| API-01 browser security | Resolved (Chromium) | Origin allow-list, control token, loopback-only (ADR-0012); 36 API tests; real cross-origin browser test |

The full finding map is in `phase-02-review-remediation.md`.

## 3. Lifecycle and session architecture

- **Creates a new session:** start, restart, source switch.
- **Same session:** pause, resume, config change without a source change.
- **Ends the session:** stop.
- **Session ownership:**
  - source, worker threads, slot, pipeline and strategy;
  - accounting, latest result and telemetry rings.
- Session id: `uuid4().hex`.
- Lifecycle operations are serialised by a lock that workers never take, with bounded acquisition (`EngineBusy`).
- **Transactional switch:** pre-open and validate, then swap. Exclusive webcams stop first; a failed open leaves `error`, no session, and the previous requested config.
- Paused state is preserved.
- Requested and applied revisions are reported. Frames carry the applied revision.
- Continuity generations make flow resets durable.
- Sources are closed by their owning capture worker.
- Joins are bounded. A timeout reports `error`, keeps the source, and refuses new sessions until the worker exits.

## 4. Telemetry accounting model

- `captured = completed + superseded + discarded + failed + queued + in_flight`, asserted on every snapshot.
- Throughput over one common window `(max(end - 2 s, session_start), end]`, flagged `partial` and `frozen`.
- Latency percentiles over a 10 s look-back, labelled "not end-to-end".
- Unique publications per `(session, frame)`; repeats counted separately.

## 5. Frame identity and presentation

- Identity is `(session_id, frame_id, config_revision)`, plus `continuity_generation` and `time_basis` on every frame.
- The UI presents a frame only after all its images decode, and never older than the last committed frame.
- All frame-bound elements expose `data-frame-key`.
- Stop clears previews (`freshness: none`).
- Publisher errors show as a banner.
- Mirroring is presentation-only.

## 6. Measured performance (desktop host; not CM4)

**Method:**
- `scripts/benchmark.py` with warm-up 1 s excluded, and one common window from warm-up end to session end.
- Width 320, DIS ULTRAFAST, 6×4 unless noted, previews enabled (10 Hz) unless noted.
- Host: AMD Ryzen AI 9 HX 370, 24 logical threads (OpenCV 24 threads unless noted), Python 3.14.2, OpenCV 5.1.0, NumPy 2.5.5.
- During these runs the host showed 15-18 % background CPU (OneDrive syncing this OneDrive-hosted folder).

| Run | Window s | Capture / processed FPS | Session accounting (captured / completed / superseded / discarded) | Total ms p50 / p95 / p99 / max | Compensation p50 / p95 / max |
|---|---|---|---|---|---|
| Synthetic, 120 s, realtime | 119.0 | 30.01 / 30.00 | 3601 / 3600 / 0 / 1 (stop) | 3.16 / 5.25 / 8.63 / 12.92 | — |
| IMG_4228, realtime | 7.0 | 29.93 / 29.93 | 240 / 240 / 0 / 0 | 7.53 / 9.92 / 12.12 / 12.76 | — |
| IMG_4228, homography (A) | 7.0 | 29.94 / 29.94 | 240 / 237 / 3 / 0 | 26.8 / 33.4 / 34.6 / 36.9 | 18.5 / 24.1 / 26.8 |
| IMG_4228, homography (B) | 7.0 | 30.04 / 29.90 | 241 / 237 / 3 / 1 | 26.8 / 32.8 / 34.6 / 38.8 | 18.6 / 23.8 / 24.9 |
| IMG_4228, homography, 1 OpenCV thread | 7.0 | 29.88 / **26.46** | 240 / 212 / **28** / 0 | 34.9 / 45.3 / 48.7 / 51.5 | 21.0 / 30.1 / 34.6 |
| IMG_4228, homography, no JPEG previews | 7.0 | 29.91 / 30.05 | 240 / 237 / 3 / 0 | 26.1 / 32.0 / 34.9 / 36.2 | 17.4 / 22.9 / 27.0 |
| IMG_4228, every_frame, 242 frames, 6×4 | 0.93 | 121.8 / 123.9 | 242 / 242 / 0 / 0 | 6.74 / 8.71 / 11.21 / 12.22 | — |
| IMG_4228, every_frame, 242 frames, 4×4 | 1.04 | 120.3 / 122.3 | 242 / 242 / 0 / 0 | 6.17 / 8.04 / 8.89 / 9.44 | — |

**Observations:**
- The common window makes drops visible. With one OpenCV thread, p95 total (45 ms) exceeds the 33 ms frame budget, and the processed rate (26.5) falls below capture (29.9) in the same window. That is consistent with 28 superseded frames.
- **The original Phase 2 incident (34/180 superseded) is not explained by this evidence.**
- Absolute timings are about 35-40 % above the Phase 2 figures. An interleaved A/B of the isolated pipeline (Phase 2 `282b133` vs Phase 2.1, IMG_4228, 120 frames, 3 repetitions) gave:
  - baseline p50: 4.85-5.49 ms vs 4.98-5.46 ms, so no regression;
  - homography p50: 15.3-15.7 ms vs 16.7-16.9 ms, about +1.4 ms from the new non-finite and valid-fraction checks.

  Host background load is the suspected, not proven, cause of the higher absolute in-engine figures.
- Every-frame totals are within window ±2 frames because of the warm-up boundary. Session accounting is exact.

## 7. Test results

| Suite | Phase 2 (Codex) | Phase 2.1 |
|---|---|---|
| Backend pytest, references and webcam enabled (dev tree) | 60 passed | **137 passed, 1 skipped** (symlink creation not permitted for this Windows account) |
| Backend pytest, fresh clone, optional inputs off | 51 passed, 9 skipped | **127 passed, 11 skipped** (9 reference, 1 webcam, 1 symlink) |
| Reference compatibility | 8 passed | **10 passed** (+ mirror mapping, + corrupt-fixture) |
| Concurrency-sensitive suites ×5 (lifecycle, continuity, engine, API) | — | 5/5 runs: 76 passed, 1 skipped |
| TypeScript typecheck and production build | pass | pass |
| Vitest | 10 | **18 passed** |
| Playwright (Chromium, real backend) | 6 | **10 passed** (dev tree and fresh clone) |
| Fresh-clone setup (`-Dev`, `-Python` path containing spaces) | — | Succeeded, 68 s (warm pip and npm caches) |

**Failures found and fixed during the phase:**
- `test_benchmark` compared a rounded duration exactly. This was a test bug: accounting was correct.
- A Playwright failure exposed a real UI bug: a config reload loop wiped unsaved edits. It now has a regression test.
- Codex's 9-case native firmware spike was not re-run. It is unchanged in this phase.

## 8. Browser and webcam validation

- **Browser:** Chromium headless only (Playwright), including a real foreign-origin page. Firefox, Safari and Edge have not been tested.
- **Webcam:** laptop camera 0 (DirectShow, 640×480) passed `test_webcam.py`:
  - host time basis;
  - source gap `null`;
  - a new continuity generation on resume;
  - `is_open` false after stop;
  - no images or features published after stop.

  No images were saved.

## 9. Remaining limitations

- The original 34-drop cause is unknown.
- A physical camera hang was not induced.
- Symlink and junction handling is verified by inspection only on this account.
- Only Chromium has been exercised.
- Compensation can follow a dominant foreground object.
- Stop waits behind a slow source open (serialised, bounded).
- Python transitive dependencies are not locked.
- A second machine has not been validated.

## 10. Open questions

| ID | Question |
|---|---|
| Q-14 (new) | The repository is public. Is publishing the derived MED-T code and these documents authorised? Should visibility change? This is the project lead's decision; agents will not change it. |
| Q-11 (carried) | Team combined implementation and its location. |
| Q-12 (carried) | CM4 processing resolution. |
| Q-13 (carried) | Sample media distribution. |

Phase 1 questions remain as listed in `phase-01-handoff.md`.

## 11. Deferred (with phase)

| Phase | Item |
|---|---|
| 3 | FW-01 native harness assertions and timing |
| 5 | COMP-01 spatial support and alternatives; aggregation vectorisation |
| 7 | API-02 platform symlink tests, other browsers, hash-locked Python, second machine |
| When the team's schema arrives | EXT-01 combined-output renderer and config |

## 12. Phase 3 readiness recommendation

The integration gates Codex identified (lifecycle, browser access, telemetry) are closed, with regression coverage.

Recommended Phase 3 scope, **after the Codex re-review**:
1. Production-derived V1 encoder with golden fixtures.
2. Native 16-patch firmware host as a session-owned subprocess, meeting the FW-01 assertions first.
3. Virtual UART with byte timing and seeded faults.
4. Packet inspector correlating `(session, frame)` with the 16-bit wire id.
5. Deterministic and manual state injection.

The experimental 24-patch receiver should wait for Q-03.
