"""Physical-pipe IPC proxy around the authentic native firmware host (TESTS / REPRODUCTIONS ONLY).

Usage:  python fw_ipc_proxy.py <mode> <native exe>

Forwards stdin to the real child and the child's stdout back byte for byte, over real OS pipes. Modes alter only the
FRAMING of one authentic reply (the content is never changed):

  truncate-run   the first RUN reply is forwarded WITHOUT its final newline, then stdout is closed and the proxy exits
  exit-after-run the first RUN reply is forwarded complete (with its newline), then stdout is closed and the proxy exits
  crlf           every reply is forwarded with CRLF instead of LF
  passthrough    unchanged
Phase 3.10 (actual terminators; "ready" is the startup READY line):
  cr-eof-run     the first RUN reply ends with CR alone, then stdout is closed (a partial CRLF, then EOF)
  cr-delayed-lf  the first RUN reply ends with CR; LF follows only after a pause (a CRLF split across writes)
  cr-x-run       the first RUN reply ends with CR followed by a non-LF character, then LF
  lf-run         every reply is forwarded with a bare LF (normalised from whatever the platform emitted)
  eof-at-start   stdout is closed before READY
  partial-ready  READY is forwarded without its terminator, then stdout is closed
  ready-then-eof READY is forwarded complete, then stdout is closed
"""
import time
import os
import subprocess
import sys
import threading


def main() -> int:
    mode, exe = sys.argv[1], sys.argv[2]
    if mode == "eof-at-start":  # stdout closes before any READY can exist
        os.close(1)
        os._exit(0)
    child = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    out = sys.stdout.buffer

    def pump_in():
        try:
            for line in sys.stdin.buffer:
                child.stdin.write(line)
                child.stdin.flush()
        except OSError:
            pass
        finally:
            try:
                child.stdin.close()
            except OSError:
                pass

    threading.Thread(target=pump_in, daemon=True).start()
    try:
        for line in child.stdout:  # authentic, newline-terminated reply lines
            is_run = b'"cmd":"run"' in line
            if mode == "truncate-run" and is_run:
                out.write(line.rstrip(b"\r\n"))  # identical content, terminator removed
                out.flush()
                break
            is_ready = b'"cmd":"ready"' in line
            body = line.rstrip(b"\r\n")
            if mode == "partial-ready" and is_ready:
                out.write(body)
                break
            if mode == "cr-eof-run" and is_run:
                out.write(body + b"\r")  # the first half of a CRLF, then EOF
                break
            if mode == "cr-delayed-lf" and is_run:
                out.write(body + b"\r")
                out.flush()
                time.sleep(0.3)  # the LF arrives in a separate, later write
                line = b"\n"
            if mode == "cr-x-run" and is_run:
                line = body + b"\rX\n"
            if mode == "crlf":
                line = body + b"\r\n"
            if mode == "lf-run":
                line = body + b"\n"
            out.write(line)
            out.flush()
            if mode == "exit-after-run" and is_run:
                break
            if mode == "ready-then-eof" and is_ready:
                break
    finally:
        try:
            out.flush()
        except OSError:
            pass
        os.close(1)  # the real descriptor: EOF for the parent now (sys.stdout never closes fd 1 itself)
        child.kill()
        child.wait()
    os._exit(0)  # the stdin pump may still block on the parent's open pipe


if __name__ == "__main__":
    main()
