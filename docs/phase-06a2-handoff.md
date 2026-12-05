# Phase 6A.2 handoff: serial endpoint classification and dry-run accounting

**Status:** implemented and validated by the implementer on 2026-12-05, for independent verification of these two
corrections only.

- **Not independently approved.**
- **Phase 6B has not started.**
- **Nothing ran on physical hardware.** Linux pseudo-terminals stand in for a serial device.

Base: `3af753b`. One commit (this change).

## 1. Root causes

| Defect | Root cause |
|---|---|
| Serial URL arming bypass | `SerialSink` set `physical = "://" not in port`. Every pySerial URL was therefore non-physical, including handlers that open a real device: `spy://<device>`, and `alt://<device>?class=...` (found in this check). Separately, `file:<device path>` opened the device as a "capture file" (also found in this check). |
| Armed dry-run accounting | `--target none` uses a sink whose `write` returns 0. The transport counted every write call as a written packet, whatever byte count was returned, and nothing prevented arming a target that cannot write. |

## 2. Corrections

- **Serial endpoints: an explicit allowlist** (`transport.SERIAL_URL_SCHEMES`; case-insensitive, like pySerial).
  - Physical: a device path, and `spy://` (always; the wrapper is never inspected).
  - Non-physical: `loop://`, and `socket://` (the TD-38 TCP class).
  - Every other handler is refused when the target is parsed, before anything opens. Callers report it cleanly:
    send-test exits 3, deploy exits 2 via a usage error, the bridge exits 1 with the error, and the API returns an
    error.
  - Capture-file targets that name a device are refused.
  - The shared `arm_admission` policy is unchanged and is still the only arming rule for every entry point.
- **Dry run.**
  - `arm_admission` refuses to arm the dry-run sink, which covers deploy and send-test.
  - `deploy --target none --arm` is rejected before execution, with no result file.
  - `written_packets` now counts only complete writes. Incomplete writes go to `short_writes` and set the transport
    error, so an armed deployment's transport outcome becomes `failed`.
  - Generated packets stay in the scheduler counts (`prepared`, `sent_to_transport`), apart from writes.

## 3. Before (`3af753b`) / after: Linux pseudo-terminal reproduction

Script: `scratchpad/6a2/repro.py` (outside the repository). Image: `medt-sim:6a-test`.

| Check | Before | After |
|---|---|---|
| plain device, 24-patch, no acknowledgement | rc 3, 0 bytes | rc 3, 0 bytes |
| `spy://<pty>` (also `SPY://`), no acknowledgement | **rc 0, 19 bytes (valid V1)** | rc 3, 0 bytes |
| `alt://<pty>?class=Serial`, no acknowledgement | **rc 0, 19 bytes** | refused, 0 bytes |
| `file:<pty>`, no acknowledgement | **rc 0, 19 bytes** | refused, 0 bytes |
| `rfc2217://`, unknown scheme | failed to open (rc 2) | refused by policy (rc 3), 0 bytes |
| plain device and `spy://<pty>`, with the acknowledgement | 19 bytes, exact | 19 bytes, exact |
| plain device, legacy16 (LED) | 15 bytes, exact | 15 bytes, exact |
| `loop://`, no acknowledgement | 3 written | 3 written |
| deploy via `spy://`, no acknowledgement | **rc 0, 190 bytes** | exit 2, 0 bytes |
| bridge `--replay` via `spy://`, no acknowledgement | **rc 0, 57 bytes** | rc 3, 0 bytes |
| `deploy --target none --arm` | **rc 0, "written", 20 packets / 0 bytes** | rejected (exit 2), no result |
| `deploy --target none` (compute-only) | completed, 0 writes | completed, 0 writes, 29 prepared |
| armed `file:` deploy | 20 packets, 300 B = file size | unchanged |
| armed `tcp-listen`, no peer | failed, exit 1 | unchanged |
| sink writing one byte short | **3 "written" packets**, overall completed | 0 written, 3 short writes, overall failed |
| `send-test --target none --arm` | rc 0 | rc 3 |

## 4. Tests

| Suite | Result |
|---|---|
| `test_hardware_phase6a1.py` + `test_hardware_phase6a.py`, Windows | 136 passed, 6 skipped (POSIX pseudo-terminal) |
| The same, Linux (`medt-sim:6a-test`, working tree at `/app/backend`) | **142 passed, 0 skipped** |

New tests cover:

- the classification table, and unsupported handlers in send-test and deploy;
- device paths given as `file:`, and regular capture files;
- `loop://` still working;
- dry-run arming in deploy and send-test, compute-only runs, complete-write accounting, and armed file counts;
- API arming with a `spy://` port, and refusal of `alt://`;
- real pseudo-terminal cases: `spy://`, `alt://`, `file:` and the plain device.

The full suite, the Docker profile matrix and the frontend were not rerun (out of scope). The frontend is unaffected:
no API shape changed.

## 5. Limits

- TD-38 still applies to `socket://`, `tcp:`, `tcp-listen:` and regular capture files.
- The device-path check for `file:` is name- and `stat`-based. It refuses existing non-regular files, `/dev/...`,
  Windows device namespaces and reserved names.

## 6. Phase 6A.3 addendum: file capture admission (base `2cf95e5`, one commit)

**Root cause.** The 6A.2 device check called `os.stat` on the raw string and treated any error as "absent", including
ENOTDIR from `relative/` where `relative` is a symbolic link to a device. `FileSink` then opened a
`pathlib.Path`-normalised name (the trailing `/` or `/.` dropped), which followed the symlink to the device. Validation
and opening used different path semantics, and a failed validation was taken as permission to create a file.

**Correction.** There is one regular-file admission policy, in `FileSink`
(`transport.admit_capture_path` / `transport.open_capture`):

- The path is normalised once, and that exact path is validated with `lstat` and then opened.
- Symbolic links are refused, including dangling ones. So are directories, devices, pipes and sockets.
- A validation error other than "does not exist" is refused.
- A new file is accepted only inside an existing directory and is created exclusively (`O_CREAT|O_EXCL|O_NOFOLLOW`).
- An existing file is opened append-only with `O_NOFOLLOW` (and `O_NONBLOCK`/`O_NOCTTY` on POSIX), never truncated.
- Before any byte is written, the opened descriptor's `fstat` must be a regular file with the validated device and
  inode.
- Invalid targets are never opened.

**Before (`2cf95e5`) / after.** Linux, real pseudo-terminal, send-test of one experimental24 frame with `--arm` and no
acknowledgement, to `file:<target>`. Script: `scratchpad/6a3/repro.py`.

| Target | Before | After |
|---|---|---|
| device path, `relative` (symlink), absolute symlink, device path + `/` | rc 3, 0 bytes | rc 3, 0 bytes |
| `relative/`, `relative/.`, absolute symlink + `/`, `sub/../relative/`, `.//relative//` | **rc 0, 19 bytes each on the pty** | rc 3, 0 bytes |
| armed deploy to `file:relative/` | **completed, 9 packets / 171 bytes on the pty** | rejected (exit 2), 0 bytes, no result |
| dangling symlink | **rc 0, created the link's target file** | refused, nothing created |
| FIFO, Unix socket, directory (with and without `/`), `/dev/null` | refused | refused |
| path below a regular file (`plain.v1/x`) | rc 2 (open error) | refused by policy (rc 3) |
| new file: relative, absolute, `sub/../norm.v1` | 19 bytes, exact V1, written 1 = 19 B | unchanged |
| existing regular file | appended, exact; existing content kept | unchanged |
| armed capture deploy | 20 packets = 20 frames, 300 B = file size | unchanged |
| compute-only (`--target none`) | completed, 0 written | unchanged |

**Tests.** `test_hardware_phase6a1.py` + `test_hardware_phase6a.py`:

- Windows: 144 passed, 7 skipped (POSIX-only).
- Linux (`medt-sim:6a-test`): **151 passed, 0 skipped**.

The new tests cover the new-file variants, append-without-truncation, non-regular targets, the descriptor check (an
injected device `fstat`, and a file replaced between `lstat` and `open`), armed capture counts, and every symlink and
special-file variant on a real pseudo-terminal, including the original deployment reproduction.

**Limits.**

- Symbolic links are refused even when they point at a regular file. Use the real path.
- Intermediate directory components may still be symbolic links (the final component is checked).
- No full backend suite, Docker matrix or frontend run (out of scope).

