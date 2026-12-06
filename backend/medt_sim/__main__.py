"""``python -m medt_sim [--port 8765] [--dev-origin http://127.0.0.1:5173]``

The server binds to the IPv4 loopback address only (API-01). Non-loopback binding is refused. Exposing
the simulator on a network needs a separate design with real authentication; it is out of scope.

Container mode (Phase 5B): ``--container`` binds 0.0.0.0 INSIDE the container's own network namespace so that
Docker's port publishing can reach it. It is accepted only when the image sets ``MEDT_SIM_CONTAINER=1`` and the
process runs in a container. Exposure is decided by the publishing rule, which defaults to loopback
(``127.0.0.1:8765:8765`` in compose.yaml). The Host allow-list, the exact Origin allow-list and the control token
are unchanged, so a request naming any other host is still refused (400) even if a port were published wider.
"""
import argparse
import ipaddress
import os
import sys
from pathlib import Path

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


def in_container() -> bool:
    return os.environ.get("MEDT_SIM_CONTAINER") == "1" and (Path("/.dockerenv").exists()
                                                            or Path("/run/.containerenv").exists())


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="medt_sim")
    p.add_argument("--host", default="127.0.0.1", help="Loopback address to bind (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--dev-origin", action="append", default=[],
                   help="Additional allowed browser origin, e.g. the Vite dev server http://127.0.0.1:5173")
    p.add_argument("--hardware-config", default=os.environ.get("MEDT_SIM_HARDWARE_CONFIG"),
                   help="Phase 6A: activate this saved HardwareConfig JSON at start (OpenCV threads, output profile)")
    p.add_argument("--container", action="store_true",
                   help="Bind 0.0.0.0 inside a container (requires MEDT_SIM_CONTAINER=1 in a container)")
    p.add_argument("--allow-container-launch", action="store_true",
                   default=os.environ.get("MEDT_SIM_ALLOW_CONTAINER_LAUNCH") == "1",
                   help="ADR-0017: let the dashboard start constrained runs of the embedded workload (it runs "
                        "scripts/medt_container.py; needs Docker for container runs). Off by default; refused in a "
                        "container")
    args = p.parse_args(argv)
    if args.container and args.allow_container_launch:
        print("refusing --allow-container-launch inside a container (no Docker access by design)", file=sys.stderr)
        return 2
    if args.container:
        if not in_container():
            print("refusing --container: not running in a container image with MEDT_SIM_CONTAINER=1",
                  file=sys.stderr)
            return 2
        args.host = "0.0.0.0"  # container namespace only; the host publishes it on loopback (compose.yaml)
    elif not is_loopback(args.host):
        print(f"refusing to bind to non-loopback address {args.host!r}: the simulator API has no network "
              "authentication. Only loopback binding is supported.", file=sys.stderr)
        return 2
    hw = None
    if args.hardware_config:
        import json
        hw = json.loads(Path(args.hardware_config).read_text(encoding="utf-8"))
    uvicorn.run(create_app(port=args.port, dev_origins=args.dev_origin, hardware_config=hw,
                           allow_container_launch=args.allow_container_launch), host=args.host,
                port=args.port,
                log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
