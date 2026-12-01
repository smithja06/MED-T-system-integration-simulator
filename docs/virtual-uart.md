# Virtual UART

`backend/medt_sim/comms/uart.py`. This module is simulator-specific, deterministic and seeded.

It models wire timing, not a measured ESP32 or physical UART.

## Timing

- **Byte time:** `byte_us = (1 + data_bits + parity + stop_bits) · 1e6 / baud`. For 8N1 at 115200 that is 86.806 µs.
- **Frame time:** a 15-byte (16-patch) frame takes 1302.08 µs; a 19-byte (24-patch) frame takes 1649.31 µs.
- **Send order:** frames are sent back to back. `start = max(enqueue + delivery_delay_us, wire_free)`, and `end = start + len · byte_us`.
- **Byte arrival:** each byte arrives at the receiver at `start + (i+1)·byte_us`. The native host receives these times, so partial arrivals across firmware `loop()` calls happen naturally.

All of these times are on the comms session's **virtual** timeline (`vt_*` fields). Host times (`host_*`, `ipc_ms`, `tx_rate_hz_host`) use `perf_counter`. The two clock domains are never subtracted from each other.

## Configuration (`UartConfig`, validated)

| Field | Default | Bounds |
|---|---|---|
| `baud` | 115200 | 1200 to 2,000,000 |
| `data_bits` | 8 | 5 to 9 |
| `parity` | false | |
| `stop_bits` | 1 | 1 to 2 |
| `fifo_bytes` | 256 | 19 to 65536 |
| `delivery_delay_us` | 0 | 0 to 1 s |
| `drop_probability` | 0 | 0 to 1 |
| `corrupt_probability` | 0 | 0 to 1 |
| `truncate_probability` | 0 | 0 to 1 |
| `seed` | 1 | ≥ 0 |

UART settings are fixed for a comms session. Changing them through the API while a session is running returns 409, so you must stop the session first.

## Faults (per frame, decided at enqueue, seeded)

| Fault | Effect | Typical outcome on the legacy firmware |
|---|---|---|
| `drop` | The frame never reaches the wire. | Result `dropped`; firmware state unchanged. |
| `corrupt` | One random bit of one random byte is flipped. The flipped byte can be the delimiter. | Usually a CRC or COBS reject (host-inferred), or `incomplete` if the delimiter was destroyed. |
| `truncate` | The frame is cut at a random point, so the delimiter is lost. | `incomplete`. The legacy firmware then merges the frame with the next one and rejects the merged frame. |
| `overflow` | The FIFO cannot hold the frame (drop-newest policy). The queue is unchanged. | Result `overflow`. |

With the same seed and the same sequence of enqueues, you get the same faults, bytes and times (`test_uart_faults_are_seeded_and_reproducible`).

These fault models are not implemented: duplication, burst loss and jitter.
