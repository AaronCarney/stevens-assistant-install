"""Serving the listener's app with uvicorn, on 127.0.0.1 alone, in a thread the core stops (Stevens
project, `docs/areas/dashboard/design/dashboard-edge.md`, "Pieces", the listener)."""

from __future__ import annotations

import socket
import sys
import threading
import time

import uvicorn
from starlette.types import ASGIApp

LOOPBACK = "127.0.0.1"


class Serving:
    """Made by `serve`; `stop` ends it."""

    def __init__(self, server: uvicorn.Server, thread: threading.Thread) -> None:
        self._server = server
        self._thread = thread

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join()


def serve(app: ASGIApp, port: int, *, seconds: float = 30) -> Serving:
    """Returns once uvicorn serves the port. Raises `OSError` where the port cannot be bound, such as
    one another program holds, or uvicorn does not start."""
    listening = _bind(port)
    config = uvicorn.Config(
        app,
        host=LOOPBACK,
        port=port,
        # The core's own logging stays as it is; no request line is logged, so no address is.
        log_config=None,
        access_log=False,
        lifespan="off",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=_run, args=(server, listening), name="core-dashboard")
    thread.start()
    end = time.monotonic() + seconds
    while not server.started:
        if not thread.is_alive() or time.monotonic() > end:
            server.should_exit = True
            thread.join()
            listening.close()
            raise OSError(f"the dashboard could not listen on {LOOPBACK}:{port}")
        time.sleep(0.01)
    return Serving(server, thread)


def _bind(port: int) -> socket.socket:
    listening = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            # No other program may bind the port while the core holds it.
            listening.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # A restart may bind the port while the last run's connections close.
            listening.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listening.bind((LOOPBACK, port))
    except OSError as taken:
        listening.close()
        raise OSError(f"the dashboard could not listen on {LOOPBACK}:{port}") from taken
    return listening


def _run(server: uvicorn.Server, listening: socket.socket) -> None:
    try:
        server.run(sockets=[listening])
    except SystemExit:
        # uvicorn exits where it cannot start; `serve` sees the thread end.
        pass
    finally:
        listening.close()
