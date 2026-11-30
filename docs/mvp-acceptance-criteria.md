# MVP Acceptance Criteria

Each criterion is pass/fail, and each has a named verification method.

## 1. December 1: Systems Control demonstration

| # | Criterion | Verification |
|---|---|---|
| D1-1 | `python -m simulator.server` starts on Windows and the UI loads at `http://127.0.0.1:<port>` | manual |
| D1-2 | Video source plays `IMG_4228.MOV`; webcam source works when a camera is present and fails gracefully otherwise | manual + `test_sources` |
| D1-3 | The live 6×4 overlay shows per-patch edge density and DIS magnitude, computed by production-derived functions | compat tests pass |
| D1-4 | Patch index convention `p = r*4 + c` (unmirrored) is shown in the UI and verified by a synthetic test | `test_patch_indexing` |
| D1-5 | Classification preset `v1_9state` produces V1 nibble states, and the threshold method is selectable | `test_preset_roundtrip` |
| D1-6 | V1 packets are byte-identical to golden fixtures from the production encoder | `test_v1_encoder_golden` |
| D1-7 | The 16-patch path runs through the **unmodified production firmware** compiled natively, and the applied grid is visible | `test_native_decoder_golden` + UI |
| D1-8 | The packet inspector shows hex, frame ID, CRC and accept/reject; fault injection (drop, bit-flip) changes the counts | manual + `test_uart_faults` |
| D1-9 | The virtual 4×4 LED view reproduces the firmware transpose and the 25/60/100 % and 1/2/4 Hz semantics | `test_led_reconstruction` |
| D1-10 | The ERM 6×4 view shows commanded duty and a provisional response, with a "provisional / uncalibrated" badge | UI |
| D1-11 | Desktop processing FPS ≥ 30 at 240×320 with compensation `none`; FPS and stage times are shown and labelled `desktop` | UI + log |
| D1-12 | Every displayed component is labelled production-derived, production firmware (native), compatibility adapter, or simulator-specific | UI review |
| D1-13 | Start/stop is repeated 20 times without restart, leaked threads or orphan firmware processes | `test_engine_shutdown` |
| D1-14 | `pytest` passes, and tests that need the reference checkout are skipped cleanly without it | CI-less local run |

## 2. December 3: usable by subteams

| # | Criterion |
|---|---|
| D3-1 | Compensation methods `none`, `median`, `affine_ransac` and `homography_orb` are selectable, with status and success rate shown |
| D3-2 | Performance view shows p50/p95/p99 end-to-end latency, frame age, queue depth, drops, CPU and RSS, with a measurement class |
| D3-3 | An experiment run (`every_frame`) exports JSONL and CSV, and two identical runs give identical packet hashes |
| D3-4 | Config JSON for hardware profiles and experiments is validated with clear errors |
| D3-5 | The README setup takes a new Windows user to a running demo in ≤ 15 minutes |
| D3-6 | `simulation-limitations.md` is linked from the UI |

## 3. Explicitly not required for the MVP

- 24-patch production firmware: it doesn't exist; the compat adapter is acceptable.
- ERM firmware.
- Calibrated motor model.
- CM4 measurements.
- DFR1154 camera integration.
- HIL.
- Depth Anything.
- The React/Vite frontend.
