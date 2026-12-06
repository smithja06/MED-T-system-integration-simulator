# ESP32 guide (legacy16 serial bench)

Release 0.10.0rc1. **Nothing here has been run against a physical ESP32 by this project.** The transport is tested with
pyserial `loop://`, `socket://`, capture files and a Linux pseudo-terminal. Safety rules:
[physical-deployment.md §8](physical-deployment.md#8-safety-read-before-anything-moves). Bench order:
[bench-checklist.md](bench-checklist.md).

## 1. Identify the board and what is flashed on it

- **Board:** read the module marking. `ESP32-WROOM-32` / `ESP32-WROVER` / "ESP32-DevKitC" is a **classic ESP32**;
  `ESP32-S3-...` is an S3. With Espressif's tooling (yours, not this project's) `esptool.py chip_id` prints the chip.
- **Serial interface:** a USB-UART bridge (CP210x, CH340: `/dev/ttyUSB0` / `COMn`) or native USB (S3:
  `/dev/ttyACM0` / `COMn`).
- **Installed firmware:** this project cannot read it. You must know what you flashed. The only receiver firmware in
  this repository is the official **legacy LED sketch** (vendored unchanged, 16 patches, 4×4), whose pin map targets a
  classic ESP32. Do **not** assume it works on an ESP32-S3 (GPIO23 does not exist there).
- This project **never flashes** a board. Flashing is left for later, with your own Arduino tooling.

## 2. Compatible profiles

| Firmware on the board | Profile / output | Allowed |
|---|---|---|
| Legacy LED sketch | `legacy16` / `legacy_led` (examples 08, 10) | yes: LED output arms with `--arm` |
| Your own 24-patch test firmware | `experimental24` / `direct_erm` or `dual_pca9685` | only with `--i-have-verified-output-shutdown`; **not in this repository** |
| Unknown | none | do not arm |

- The experimental24 **virtual** receiver is a model; it does not prove that 24-patch firmware exists.
- **Never send experimental24 packets to a legacy16 receiver.** A 24-patch frame for a 16-patch configuration is
  refused, never truncated or resized.

## 3. V1 format and baud rate

- 115200 baud, 8N1 (`serial.baud`, the approved V1 rate).
- Frames are COBS-encoded with a CRC and end with a `0x00` delimiter ([binary-protocol.md](binary-protocol.md)). A
  legacy16 test packet is 15 bytes on the wire.
- Legacy state 0 is **not off** (25 % blinking at 1 Hz). There is **no all-off packet**.

## 4. Find the port (nothing is opened or sent)

```sh
PYTHONPATH=backend python -m medt_sim.hardware.transport list-ports
```

Run it with the board unplugged, then plugged in; the new entry is the board. Close the Arduino serial monitor: only
one program can own the port.

## 5. Software check without the board

```sh
PYTHONPATH=backend python -m medt_sim.hardware.transport send-test --target serial:loop:// --profile legacy16 --count 3 --arm
```

Expected: `written_packets: 3`, `bytes_written: 45`, `physical: false`. This proves the software path only.

## 6. Legacy16 send-test (LEDs only, motor supply disconnected)

```sh
# 1. not armed: the port opens, nothing is written
PYTHONPATH=backend python -m medt_sim.hardware.transport send-test --target serial:COM5 --profile legacy16 --count 3 --interval-s 0.5
# 2. armed: three LED packets
PYTHONPATH=backend python -m medt_sim.hardware.transport send-test --target serial:COM5 --profile legacy16 --count 3 --interval-s 0.5 --arm
```

`COM5` / `/dev/ttyUSB0` are placeholders: use the port from §4. "Written" means the operating system accepted the
bytes. There is no acknowledgement from the ESP32: **only what you see on the LEDs confirms the output.** Record it
against the packet states the tool prints.

## 7. Capture and inspect bytes

```sh
PYTHONPATH=backend python -m medt_sim.hardware.transport send-test --target file:legacy.v1 --profile legacy16 --count 3 --arm
python -c "d=open('legacy.v1','rb').read(); print(len(d), [f.hex() for f in d.split(b'\x00') if f])"
PYTHONPATH=backend python -m medt_sim.hardware.bridge receiver --replay legacy.v1 --profile legacy16
```

The first command writes exactly the bytes a serial target would receive. The last decodes them with the existing
virtual receiver (labelled replay). `bridge serial --replay legacy.v1 --serial COM5 --profile legacy16 --arm` writes a
capture to the board verbatim.

## 8. Transport errors

| Message / result | Meaning | What to do |
|---|---|---|
| `cannot open COM5: could not open port ... PermissionError` | port busy or no permission | close the serial monitor; on Linux join `dialout` and log in again |
| `cannot open ...: FileNotFoundError` | wrong name or unplugged | re-run `list-ports` |
| `... is already owned by ... (one owner per endpoint)` | another session in this program holds the port | disconnect it first |
| `unsupported serial URL handler 'alt://'` | `alt://`, `rfc2217://`, `hwgrep://`, ... | use a device path; `loop://` / `socket://` are for software tests only |
| `refusing to arm a motor-capable output ...` / `... cannot be determined` / `the dry-run target ('none') ... cannot be armed` | the arming policy | expected; use LEDs and legacy16 for first tests |
| `refused_incompatible > 0` | frames whose patch count differs from the configuration (for example 24-patch frames for legacy16) | use `--profile legacy16`; frames are never resized |
| `serial write failed`, `write_timeouts`, `short_writes > 0` | the OS did not accept the whole frame | check the cable and the baud rate; the transport outcome is failed |
| armed run, `written_packets: 0`, overall `failed` | nothing reached the transport | check the target and the bridge |

## 9. Stop and disconnect

- Ctrl+C stops `send-test`, `deploy` and `bridge`; the port is closed and output is disarmed.
- In the dashboard: **Disarm**, then **Disconnect** (Hardware workspace).
- **Stopping the software does not stop the board.** The ESP32 keeps its last applied state. Unplug it or cut the
  LED/motor supply. That is the only verified stop.
