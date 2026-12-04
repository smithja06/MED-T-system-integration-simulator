"""Physical-pipe IPC proxy around the authentic native firmware host (TESTS / REPRODUCTIONS ONLY).

Usage:  python fw_ipc_proxy.py <mode> <native exe>

Forwards stdin to the real child and the child's stdout back byte for byte, over real OS pipes. Modes alter only the
FRAMING of one authentic reply (the content is never changed):

  truncate-run   the first RUN reply is forwarded WITHOUT its final newline, then stdout is closed and the proxy exits
  exit-after-run the first RUN reply is forwarded complete (with its newline), then stdout is closed and the proxy exits
  crlf           every reply is forwarded with CRLF instead of LF
  passthrough    unchanged
"""
import os
import subprocess
import sys
import threading


def main() -> int:
    mode, exe = sys.argv[1], sys.argv[2]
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
            if mode == "crlf":
                line = line.rstrip(b"\r\n") + b"\r\n"
            out.write(line)
            out.flush()
            if mode == "exit-after-run" and is_run:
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
