"""``python -m medt_sim [--port 8765] [--dev-origin http://127.0.0.1:5173]``

The server binds to the IPv4 loopback address only (API-01). Non-loopback binding is refused. Exposing
the simulator on a network needs a separate design with real authentication; it is out of scope.
"""
import argparse
import ipaddress
import sys

import uvicorn

from .api import create_app

LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1"}


def is_loopback(host: str) -> bool:
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="medt_sim")
    p.add_argument("--host", default="127.0.0.1", help="Loopback address to bind (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--dev-origin", action="append", default=[],
                   help="Additional allowed browser origin, e.g. the Vite dev server http://127.0.0.1:5173")
    args = p.parse_args(argv)
    if not is_loopback(args.host):
        print(f"refusing to bind to non-loopback address {args.host!r}: the simulator API has no network "
              "authentication. Only loopback binding is supported.", file=sys.stderr)
        return 2
    uvicorn.run(create_app(port=args.port, dev_origins=args.dev_origin), host=args.host, port=args.port,
                log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
