"""``python -m medt_sim [--host 127.0.0.1] [--port 8765]``"""
import argparse

import uvicorn

from .api import create_app


def main() -> None:
    p = argparse.ArgumentParser(prog="medt_sim")
    p.add_argument("--host", default="127.0.0.1", help="Bind address (default: localhost only)")
    p.add_argument("--port", type=int, default=8765)
    args = p.parse_args()
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("WARNING: binding to a non-loopback address exposes unauthenticated control of this simulator.")
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
