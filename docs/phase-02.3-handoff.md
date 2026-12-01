# Phase 2.3 Handoff: Final Publication Boundary Fix

**Date:** 2026-11-30.
**Base:** `964e2e1`, the Codex Phase 2.2 gate review (RT-01A PASS, PERF-01A PASS, PUB-01 FAIL).
**Next:** targeted Codex verification. Phase 3 not started.

## Root cause

The success path of `publish_once` committed through a generation and session check. The `_publish_loop` exception handler wrote the error envelope with the raw `_commit_locked`, without the failed attempt's identity. A delayed encode or serialisation failure could therefore overwrite the Stop or replacement-session lifecycle message. The browser then kept the old pixels labelled "live".

## Changes

| File | Change |
|---|---|
| `backend/medt_sim/engine.py` | `_claim()` captures `(generation, session)` before any work. Every failure in snapshot, encode or serialise raises `PublicationFailed(gen, session, cause)`. `_commit_guarded(gen, s, body)` is now the single guarded commit for success and error paths: under `_pub_lock`, it discards when the generation or session is obsolete. `_commit_error()` uses it and counts a discarded error in `publications_discarded`. The raw `_commit_locked` is called only by `_commit_guarded` and by lifecycle invalidation, which bumps the generation under the same lock. The `published` event is emitted only for the first commit of a `(session, frame)`; repeats emit `republished`. |
| `backend/medt_sim/contracts.py` | `PublisherError` carries `session_id` and `publication_generation`. |
| `frontend/src/hooks/useLiveStream.ts` | Error envelopes obey the same `seq` ordering and must match the current status session. Obsolete ones are dropped. |
| `frontend/src/hooks/usePresentation.ts` | A decode that completes after a same-frame status update (e.g. EOF) commits with the newest freshness and status. |
| `frontend/src/workspaces/LiveWorkspace.tsx`, `App.tsx` | While a current-session publisher error persists, a `live` frame is labelled **"stale (publisher error)"**, so it is never shown as fresh. |
| `scripts/benchmark.py` | `published_unique` counts `published` events (distinct frames); `republished_commits` is reported separately; it asserts one `published` event per frame; adds `--synthetic-fps` and `--preview-fps`. |

## PUB-01 error-path evidence

The new tests were run against `964e2e1` (backend exported with `git archive`) and against this fix.

| Test | `964e2e1` | Fix |
|---|---|---|
| A: encode blocked across Stop, then raises | **FAIL**: no discard; the error replaced the idle Stop message | pass |
| B: serialise blocked across Stop + Start, then raises (every cache write recorded) | **FAIL**: `obsolete error overwrote the new session's message` | pass |
| C: current-session error stays visible, with identity | FAIL (old envelope has no `session_id`) | pass |
| D: failed and obsolete attempts not counted | FAIL (uses the new guarded API) | pass |
| E: 3 publishers with intermittent failures + 6 restarts + Stop; invariant checked inside every cache write | FAIL (old error envelopes carry no session identity) | pass, 5/5 repeated runs |
| F (Playwright): obsolete error injected into the real WebSocket after Stop | n/a | pass: preview stays "No frame", no error banner |

## Secondary findings

| Finding | Status | Evidence |
|---|---|---|
| Same-frame freshness during initial decode | Closed | Vitest `EOF arriving while the frame's first JPEG is still decoding…`: fails with the `964e2e1` hook, passes now. Playwright EOF-during-decode test passes. |
| Benchmark unique publications | Closed | `test_benchmark_unique_publications_count_distinct_frames` (2 FPS source, 10 Hz publisher): `published_unique` equals the distinct frames and repeats are reported separately. Fails on `964e2e1`. |

## Results

| Suite | Result |
|---|---|
| `test_phase23.py` | 6 passed (5/5 repeats) |
| Backend, self-contained | 151 passed, 11 skipped (9 reference, 1 webcam, 1 symlink) |
| Concurrency-sensitive (phase23, phase22, lifecycle, continuity, engine, API) ×5 | 5/5: 100 passed, 1 skipped |
| TypeScript typecheck, production build | pass |
| Vitest | 23 passed |
| Playwright (Chromium) | 14 passed |

Reference compatibility and webcam suites were not re-run: these changes do not touch vision or sources.

**Test fix:** `test_queued_frame_finalised_after_retired_worker_exits` (Phase 2.2) failed once in 5 combined runs. The test installed its processing hold after Start, so processing could sometimes drain all frames first. It now patches before Start, and 5/5 repeats pass. This was a test-harness race, not an engine defect.

## Remaining limitations

- Messages already sent cannot be recalled; the client filters them by `seq` and session.
- A persistent current-session publisher error leaves the last frame visible but labelled stale.
- Only Chromium has been tested.
- Earlier deferrals are unchanged (FW-01 Phase 3, symlink Phase 7, 34-drop incident unexplained, publication authorisation Q-14).
