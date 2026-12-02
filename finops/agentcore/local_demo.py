"""Explicitly local, unauthenticated synthetic-user bridge. Do not deploy."""
import argparse
from functools import partial

import uvicorn

from routing import DemoBackend, demo_route
from server import make_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actor", required=True, choices=["alice", "bob", "carol", "dave", "admin"])
    parser.add_argument("--backend-port", type=int, default=8000)
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()
    backend = DemoBackend(args.actor, args.backend_port)
    app = make_app(partial(demo_route, backend=backend), local_demo=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
