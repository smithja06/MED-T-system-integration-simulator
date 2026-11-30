# Phase 2.1 Acceptance Criteria and Results

Evaluated 2026-11-29 on the desktop host:

- AMD Ryzen AI 9 HX 370, Windows 11
- Python 3.14.2, OpenCV 5.1.0
- Node 24.13, Chromium via Playwright 1.65

Status values:

- **Met:** verified by tests or recorded runs.
- **Met with limitation:** verified, with the stated gap.
- **Not met.**

| # | Criterion (brief §23) | Status | Evidence |
|---|---|---|---|
| 1 | RT-01 races have regression coverage and no longer reproduce | Met | `test_lifecycle.py` (14 tests), incl. the deterministic Stop-between-join-and-cleanup + Start reproduction; 5 consecutive clean runs |
| 2 | Failed source switches produce coherent session and config state | Met | `test_failed_source_switch_preserves_running_session`, `test_failed_open_during_switch_preserves_session`, `test_source_switch_to_invalid_geometry_preserves_session` |
| 3 | Optical-flow discontinuities survive frame overwrites | Met | `test_resume_discontinuity_survives_dropped_first_frame` (asserts superseded > 0), `test_video_loop_discontinuity_survives_dropped_first_frame` |
| 4 | Source and worker cleanup have explicit, tested ownership | Met with limitation | `test_stalled_source_stop_timeout_reports_error_and_recovers`, `test_processing_failure_is_accounted_and_releases_source`, webcam release test. A physical camera hang was not induced. |
| 5 | Canonical patch identity stable across presentation mirroring | Met | `test_patch_identity_independent_of_display_mirror` (both grids, mirror on/off); Vitest; Playwright mirrored click maps to canonical patch 0 |
| 6 | Unsupported processing geometry rejected | Met | `test_vision_contracts.py` geometry tests; 422 `invalid_geometry`; the 1920×64 → 320×11 reproduction is rejected before workers start |
| 7 | Every captured frame represented in the accounting model | Met | Invariant asserted in every snapshot; concurrent-snapshot test; failure accounting test; benchmark report |
| 8 | Source timing semantics accurate and labelled | Met | `time_basis`; PTS verified on IMG_4228; webcam `source_frame_gap = null`; `host_dt_s` |
| 9 | Comparable capture and processing FPS use consistent windows | Met | `ThroughputWindow`; `test_common_window_reconciles_with_drops`; benchmark single window |
| 10 | Cumulative statistics separately identified | Met | `SessionAccounting`; separate UI panel group |
| 11 | Session and frame identities consistent through publication | Met | `test_session_identity_consistent_in_published_messages`; unique publications keyed by session and frame |
| 12 | Frontend images and overlays cannot silently mix frame identities | Met | `usePresentation`; Vitest (4 presentation tests); Playwright randomised-decode coherence test (40 samples, one key each) |
| 13 | Foreign browser origins cannot access protected controls or previews | Met with limitation | `test_api.py` security tests; real cross-origin Playwright test. Chromium only. |
| 14 | Legitimate local frontend remains functional | Met | All 10 Playwright tests drive the real UI with the token flow; dev-origin test |
| 15 | Repository and toolchain documentation truthful | Met | `PROVENANCE.md` (verified public), `setup.md` (validated versus floor), corrected Phase 2 handoff, `pyproject`/`engines` |
| 16 | Reference tests cannot pass through empty comparisons | Met | SHA-256 pin, ≥6 frames / ≥3 pairs asserted, `test_corrupt_or_mismatched_clip_fails_instead_of_skipping`; 10/10 with references |
| 17 | Essential CombinedStrategy boundaries validated | Met | 6 EXT-01 tests |
| 18 | Existing CV capabilities remain functional | Met | All Phase 2 vision, reference and engine tests retained and passing; A/B shows no baseline pipeline regression |
| 19 | All applicable suites pass | Met | Backend 137 passed + 1 skipped (references and webcam enabled); fresh clone 127 passed + 11 skipped; Vitest 18/18; Playwright 10/10; typecheck and build pass |
| 20 | Official MED-T repository unchanged | Met | Read-only scratch clones, `git status` clean; remote tips equal the pinned SHAs |
| 21 | All remaining findings have a status and future phase | Met | `phase-02-review-remediation.md` |
| 22 | Ready for independent re-review | Met | Commits `d15fe10`..HEAD, handoff |

No criterion is unmet. The three principal blockers (RT-01, PERF-01, API-01) are resolved with regression coverage.
