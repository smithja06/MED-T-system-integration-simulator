# Release candidate 0.10.0rc2

| | |
|---|---|
| Version | **0.10.0rc2** (Python / PEP 440); **0.10.0-rc.2** (frontend package, semver) |
| Status | software release **candidate** (GitHub pre-release `v0.10.0rc2`) |
| Nature | engineering development and testing platform. **Not a clinical or medical device. Not validated on physical hardware.** |
| Previous | [0.10.0rc1](release-0.10.0rc1.md) |
| Date | 2026-12-06 |

Everything in [0.10.0rc1](release-0.10.0rc1.md) still applies. This file lists what changed.

## New

- **Delete previous constrained runs** (Performance lab → Constrained runs). Tick runs in the list and press
  **Delete**; it is confirmed in place (no pop-up). Each selected run's whole folder under `results/constrained/`
  (record, results, logs and saved frames) is removed from this computer; this cannot be undone.
  - The run being launched cannot be deleted (`409 run_active`); folders outside the results folder are refused.
  - `DELETE /api/constrained/{id}` needs the control token, like every DELETE.
- **A footer for the list of previous runs.** When the toolbar above the list has scrolled off the screen and the list
  is still showing, a footer pinned to the bottom of the screen repeats Compare, Export CSV and Delete, with the number
  of runs selected and "clear". The comparison scrolls into view when it opens.

## Validation

- Test suites on Windows 11: backend 1791 passed, 19 skipped (platform skips); vitest 93 passed; Playwright
  (Chromium, real backend) 39 passed. A browser test imports 12 runs, checks the footer appears only once the toolbar
  has scrolled away, compares two runs from it, deletes all 12 from it and confirms they are gone on the server.
- macOS (GitHub Apple Silicon runner): backend 1779 passed, vitest 93, Playwright 39. The machine-timing tests are
  informational there (TD-06).

## What is not claimed

No physical Raspberry Pi, ESP32, LED or motor run. No performance figure for any Pi. No clinical suitability.
