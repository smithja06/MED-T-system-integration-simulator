# Phase 5A Closure Handoff: Failure Precedence over Cancellation

**Status:** implemented and tested locally. **Not independently approved**; this is a checkpoint for final operational
acceptance of Phase 5A. Phase 5B not started.
**Baseline:** `781a140` (Phase 5A.2). Measurement accounting, cancellation commitment, restoration, ownership,
sampling and exports are unchanged.

## Root cause

The warm-up branch evaluated `cancel.wait(...)` first. A Cancel acknowledged after the integrated session had already
failed (for example native host EOF) returned `cancelled during warm-up`, and the session's failure state was never
inspected. The measurement loop had the same precedence: a failure that appeared while the loop waited on the cancel
event was overwritten by `cancelled`. At terminal commitment, `_commit_locked` also turned `incomplete` into
`cancelled`.

## Correction

- `ExperimentRunner._operational_failure(s, phase)` is a shared helper that reads the integrated session's own
  failure state. It is checked after every cancel wait, before a cancellation is honoured, in warm-up and in
  measurement.
  - A failure observed in warm-up gives `failed`.
  - A failure observed in measurement gives `incomplete`, the same classification as without a Cancel.
  - Both carry the actual diagnostic in `reason` and `operational_failure {phase, integrated_state, error}`.
- `_commit_locked` (same runner lock as before) never overrides a result that carries `operational_failure`. The
  cancellation is still recorded (`cancellation {acknowledged, phase, status_without_cancellation,
  failure_preserved: true}`) and noted in `reason`.
- Healthy cancellations are unchanged (`cancelled`). Cancel never touches the session, so the expected effects of a
  cancellation (the Stop that follows, native host shutdown) happen after this check and are never classified as
  failures. A failure in the Stop itself was already `failed` (`cleanup.error`) and is unchanged.
- Cleanup, restoration, queue clearing and the terminal-commitment synchronization are unchanged.

## Evidence (`scripts/repro_phase5a_closure.py`, real native host, HTTP API with token)

| Case | `781a140` | Now |
|---|---|---|
| legacy16, 5 s warm-up, kill `medt_fw_host`, status shows native EOF, authenticated Cancel | FAIL: `cancelled during warm-up`, failure omitted | PASS: `failed`, reason includes `native firmware host failed: … (EOF)`, cancellation recorded (`failure_preserved`) |
| Same without Cancel | PASS: `failed` | PASS: `failed` (+ `operational_failure`) |
| Native failure during measurement (runner parked in a tick), then Cancel | FAIL: `cancelled after 0.06 s`, failure omitted | PASS: `incomplete` with the native diagnostic, cancellation recorded |
| Healthy warm-up Cancel | PASS: `cancelled` | PASS: `cancelled` |

All runs: `cleanup.stopped` true, configuration restored, 0 `medt_fw_host` processes left.

## Tests

| Suite | Result |
|---|---|
| `test_perf_phase5a_closure.py` (new, 6) | 6 passed, then 6/6 on three further runs. Cases: warm-up failure then Cancel; failure without Cancel; measurement failure then Cancel; failure preserved when Cancel arrives at terminal commitment; healthy warm-up and teardown cancellations on the native profile; the API path (unauthenticated Cancel refused, history and CSV show `failed`). |
| Perf 5A, 5A.1, 5A.2, plus integration 4B/4B.1 and API | 125 passed, 1 skipped. |
| Earlier reproductions | 5A.1: 11/11 PASS; 5A.2: 10/10 PASS. |
| Cleanup | 0 `medt_fw_host` processes after every suite. The fixtures assert that sessions are retired, ownership is released and no native child is left. |

The full backend suite and frontend suites were not re-run: the change is confined to `perf/experiments.py` outcome
classification, and no API or frontend contract changed.

## Deferred

Unchanged: TD-13 (a prerequisite for Phase 5B endurance and fault testing), TD-21, TD-22, TD-23 and TD-24.
