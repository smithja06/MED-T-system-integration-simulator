# Phase 2.2 Handoff: Session Retirement and Publication Integrity

**Date:** 2026-11-30.
**Scope:** closure of the Codex Phase 2.1 re-review findings (reviewed HEAD `7e5325f`).
**Next:** independent re-review. Phase 3 not started.

## 1. Repository state

| | |
|---|---|
| Start | `main` @ `7e5325f`, clean; `origin/main` @ `282b133` |
| Phase 2.2 commit | see `git log`. One commit on top of `7e5325f`, no AI trailers, **not pushed** |
| MED-T reference | read-only scratch clones, unchanged; no new MED-T material copied |
| Visibility | still public (not changed); publication authorisation is still open (Q-14) |

## 2. Blocker status

| ID | Status | Before (`7e5325f`) / after: Codex's reproduction re-run on both trees |
|---|---|---|
| RT-01A | **Resolved** | Stop attempts with a stalled `read()`: before `[timeout, ok]` with 1 live worker; after `[timeout, timeout]`. Success only after the worker exits and the session is finalised. |
| PUB-01 | **Resolved** | Cache right after Stop contained a live frame: before `true`; after `false`. A blocked encoder released after Stop or Restart is discarded at commit. |
| PERF-01A | **Resolved** | Unique publications during persistent JPEG failure: before +1 (the old code dropped the failed image and still published `live`); after 0, with an error envelope and `publication_failures` incremented. |

## 3. Retirement semantics (RT-01A)

- Stop: `stopping`, then publication invalidated, then a bounded join.
- If a worker is still alive:
  - the session stays **current** in `retiring`, keeping its error message, live-worker count and full accounting;
  - its source stays with the blocked worker and is not closed concurrently;
  - Stop raises `StopTimeout`, which the API returns as **500 `stop_timeout`**, never success;
  - start, restart and source switch are refused.
- When the last worker exits, it finalises the queue (`discarded_on_retire`, or `discarded_on_stop` / `discarded_on_error`) and sets `end_ns`. The capture worker closes its source on exit.
- The next Stop completes cleanup and returns success.
- **Fully stopped** means:
  - all workers have exited;
  - the slot is empty and `in_flight` is 0 (invariant asserted);
  - the source is closed;
  - the session has moved to `_last_session` and its accounting is retained;
  - publication has been invalidated.
- Shutdown is bounded: it logs the timeout, stops the publisher, and still reports the retiring session.
- The `_orphans` list was removed.

## 4. Publication transaction (PUB-01 / PERF-01A)

1. **Snapshot.**
   - Under `_pub_lock`, take the publication generation and the current session.
   - Under that session's lock, take status, freshness, frame, visualization config and telemetry. Status comes from the same session object (`_status_for(s)`).
2. **Encode** JPEGs and serialise JSON outside every lock.
3. **Commit**, under `_pub_lock`:
   - if the generation or the session changed, discard and count `publications_discarded`;
   - otherwise write the cache with a fresh `seq`/`published_ns` and count the publication **here only**, as unique per `(session, frame)` or as a repeat.

Additional rules:
- Lifecycle transitions (`_launch`, Stop/retire start, retire timeout, finalisation) bump the generation and commit a status-only message under `_pub_lock` **before they return**.
- **Definition:** "publication" = committed to the engine broadcast cache. It is not WebSocket delivery and not browser rendering. Bytes already sent before invalidation cannot be recalled.
- The frontend drops messages whose `seq` is not newer within the same backend epoch, and any message whose `features.session_id` differs from `status.session_id`.
- New fields:
  - `LiveMessage.publication_generation`;
  - `SessionAccounting.publication_failures` and `publications_discarded`;
  - `EngineState` values `stopping` and `retiring`.

## 5. Secondary findings

| ID | Status | Correction | Test |
|---|---|---|---|
| RT-01B | Resolved | Pending config is promoted to `Session.config` (applied revision) only after `apply_config` succeeds. A failed apply is a processing failure and is never reported as applied. | `test_applied_revision_advances_only_after_apply` (barrier), `test_failed_config_application_is_not_reported_as_applied` |
| CV-03 remainder | Resolved | Flow history stores `time_basis`. A basis change resets flow (`time_basis_changed`), so px/s is null and nothing is subtracted across bases. | `test_pts_to_nominal_transition_never_mixes_time_bases` |
| UI-01 remainder | Resolved | Same-frame messages update the presented `freshness`/`status` without re-decoding. Stop clears the presentation and later decodes are ignored. | Vitest status-only and obsolete-message tests; Playwright `end of stream with unchanged frame identity…` and `stop during delayed image decoding…` |
| PERF-01B | Resolved | The benchmark window is `(session_start + warm-up, session_end]` from **logged session events**, not the post-launch clock. It adds `published` commit events and `published_unique`/`publish_fps` over the same window. | `test_benchmark_runner_report_is_consistent` (window anchored; published count equals events in window) |
| API-02 remainder | Resolved (buffering) | `read_body_bounded` stops consuming once the limit is exceeded (limit + one chunk), including chunked bodies. Symlink and junction tests are still deferred to Phase 7. | `test_request_body_bounded_while_streaming`: the reader pulled exactly 17 chunks (64 KiB / 4 KiB + 1), not 1000 |

**Found during this phase:** a publisher snapshot racing session finalisation produced an invalid `EngineStatus` (state `stopped`), reported as a publisher error. Fixed: a finalised session reports `idle`, and its publication is discarded at commit. Caught by `test_publication_accounting_coherent_under_concurrency` (it failed 4/5 before the fix and 8/8 + 5/5 passed after).

## 6. Test results (2026-11-30, same host as Phase 2.1)

| Suite | Result |
|---|---|
| New `test_phase22.py` | 19 passed |
| Backend, references and physical webcam enabled | **155 passed, 1 skipped** (symlink permission) |
| Backend, self-contained | 145 passed, 11 skipped (9 reference, 1 webcam, 1 symlink) |
| Concurrency-sensitive suites (`phase22`, lifecycle, continuity, engine, API) ×5 | 5/5 runs: 94 passed, 1 skipped |
| TypeScript typecheck, production build | pass |
| Vitest | 20 passed |
| Playwright (Chromium, real backend) | 12 passed |

- No new desktop performance measurements were made; no optimisation was in scope.
- The native firmware spike was not re-run.

## 7. Remaining limitations

- A worker blocked forever in a driver call keeps the session `retiring` and its device held. Python threads are not killed.
- Messages already sent before an invalidation can reach a client; the frontend filters them by `seq` and session.
- Only Chromium has been exercised.
- Symlink and junction validation is deferred (Phase 7).
- The original 34-drop incident is still unexplained.

## 8. Phase 3 readiness

The three Phase 2.1 re-review blockers are closed, with deterministic tests that fail on `7e5325f` behaviour. Recommend proceeding to Phase 3 after re-review, as scoped in `phase-02.1-handoff.md` §12:
- FW-01 assertions first;
- the firmware subprocess and UART as session-owned resources retired by the same Stop contract;
- packet records keyed by `(session_id, frame_id, config_revision)` plus `publication_generation`, separate from the 16-bit wire id.
