# Phase 2.2 Acceptance Criteria and Results

Evaluated on 2026-11-30, on Windows 11 with Python 3.14.2, OpenCV 5.1.0, Node 24.13 and Chromium (Playwright 1.65).

| Gate | Criterion | Status | Deterministic evidence |
|---|---|---|---|
| RT-01A | Stop cannot report success while retiring workers remain active | Met | `test_stop_retry_while_worker_blocked_does_not_report_success` (two Stops both raise while `read()` is stalled); `test_api_stop_reports_timeout_not_success_while_retiring` (500 `stop_timeout` twice, then 200 after the worker exits) |
| RT-01A | Retiring session ownership remains explicit | Met | Session stays current in `retiring`; `workers_alive ≥ 1`; source not closed while blocked; Start and Restart refused; `test_shutdown_with_retiring_session_is_bounded_and_reported` |
| RT-01A | Final accounting reconciled after worker exit | Met | `test_queued_frame_finalised_after_retired_worker_exits` (queued frame discarded, `in_flight` 0, invariant holds); final accounting available through `_last_session` |
| PUB-01 | Successful Stop invalidates obsolete live preview | Met | `test_stop_invalidates_preview_and_blocked_encoder_cannot_resurrect` (webcam-like and seekable): cache has no features or images before Stop returns |
| PUB-01 | A delayed encoder cannot resurrect stopped content | Met | Same test: released encoder is counted in `publications_discarded`; later commits are status-only |
| PUB-01 | Replacement sessions never receive old-session frames or metadata | Met | `test_replacement_session_cannot_receive_old_frame`; `test_config_change_affecting_presentation_never_mixes_revisions`; frontend cross-session rejection test |
| PUB-01 | Validation and commit atomic with respect to invalidation | Met | Generation and session checked and the cache written under `_pub_lock`, the same lock invalidation holds; `test_obsolete_publication_not_counted`; `test_publication_accounting_coherent_under_concurrency` (5/5 repeated runs) |
| PERF-01A | Failed or discarded publications are not counted as successful | Met | `test_failed_encode_not_counted_then_retry_counts_once`; `test_failed_serialisation_not_counted`; `test_obsolete_publication_not_counted` |
| PERF-01A | Counting happens at the authoritative commit point | Met | Single counting site inside the commit block; `len(ev_publish) == publications_unique` under concurrency |
| PERF-01A | Unique identity correct across sessions | Met | `test_status_only_and_reused_ids_across_sessions` |
| Secondary | RT-01B, CV-03, UI-01, PERF-01B, API-02 remainders | Met | See `phase-02.2-handoff.md` §5 |
| Suites | Existing and new suites pass | Met | Backend 155 + 1 skipped (references and webcam on); 145 + 11 skipped self-contained; Vitest 20; Playwright 12; typecheck and build pass |
| Boundary | Official MED-T repository unchanged; nothing pushed | Met | Read-only clones clean; `origin/main` still `282b133` |

All three gates pass. Each is covered by tests that fail on the reviewed `7e5325f` behaviour (re-run of Codex's reproductions: `phase-02.2-handoff.md` §2).
