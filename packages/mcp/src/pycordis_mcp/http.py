"""Connections of AI programs to an application that is already running."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import socket
import sys
from collections.abc import AsyncIterator, Iterator, MutableMapping
from typing import Any

import uvicorn
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pycordis import Component, Context

from .mcp import TEXTS
from .server import MAX_SESSIONS, create_server

# Receives the messages if the application has no logging service.
logger = logging.getLogger("pycordis.mcp")
# The only address, which other computers cannot reach.
HOST = "127.0.0.1"
# Path of the connection.
PATH = "/mcp"
# Smallest number of characters of a key. A random one of this length cannot be guessed.
MIN_KEY = 32
# Seconds that open requests get when the connections end.
_GRACE = 2


def is_good_key(key: str | None) -> bool:
    """Return whether a key is long enough and can be sent in a header.

    Args:
        key: the key, or `None` if it is missing.
    """
    return key is not None and len(key) >= MIN_KEY and key.isascii() and key.isprintable() and " " not in key


async def _answer(send: Any, status: int, text: str) -> None:
    """Send a short answer.

    Args:
        send: function that sends a part of the answer.
        status: number of the HTTP status.
        text: explanation.
    """
    # Header lines; the first one names the kind of permission that is missing.
    headers = [(b"www-authenticate", b"Bearer")] if status == 401 else []
    headers.append((b"content-type", b"text/plain; charset=utf-8"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": text.encode()})


class _Gate:
    """Lets only requests with the key through, and ends all of them when the application stops."""

    def __init__(self, app: Any, key: str) -> None:
        """Protect an application of the web server.

        Args:
            app: the application behind the gate.
            key: the key.
        """
        self.app = app
        self.key = key.encode("ascii")
        # Set when the connections end.
        self.stopping = asyncio.Event()
        # Whether a refused request was logged, which happens once so that nobody can fill the log.
        self.warned = False

    def _is_allowed(self, scope: MutableMapping[str, Any]) -> bool:
        """Return whether a request has the key.

        Args:
            scope: description of the request.
        """
        # Values of the header, of which there must be one.
        values = [value for name, value in scope["headers"] if name == b"authorization"]
        if len(values) != 1:
            return False
        # Kind of the permission, and the key.
        scheme, _, key = values[0].partition(b" ")
        # The comparison takes the same time for every wrong key.
        return hmac.compare_digest(key, self.key) and scheme.lower() == b"bearer"

    async def __call__(self, scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        """Answer a request."""
        if scope["type"] != "http":
            return
        if not self._is_allowed(scope):
            if not self.warned:
                self.warned = True
                logger.warning("refused a request without the right key; further ones are not logged")
            return await _answer(send, 401, "The key is missing or wrong.")
        if scope["path"] != PATH:
            return await _answer(send, 404, f"Use the path {PATH}.")
        # Progress of the answer.
        started = finished = False

        async def observe(message: MutableMapping[str, Any]) -> None:
            """Send a part of the answer, and remember the progress.

            Args:
                message: the part.
            """
            nonlocal started, finished
            started = started or message["type"] == "http.response.start"
            finished = finished or (message["type"] == "http.response.body" and not message.get("more_body", False))
            await send(message)

        # Works on the request, and waits for the end of the connections.
        work = asyncio.ensure_future(self.app(scope, receive, observe))
        stop = asyncio.ensure_future(self.stopping.wait())
        try:
            await asyncio.wait({work, stop}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (work, stop):
                task.cancel()
            await asyncio.wait({work, stop})
        if not work.cancelled():
            work.result()
        elif not started:
            await _answer(send, 503, "The application is stopping.")
        elif not finished:
            await send({"type": "http.response.body", "body": b"", "more_body": False})


class _WebServer(uvicorn.Server):
    """A web server that leaves the signals to the application."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        """Do nothing, instead of replacing the handlers of the application."""
        yield


def _open_port(port: int) -> socket.socket:
    """Reserve a port on this computer.

    Args:
        port: number of the port.
    """
    # The reserved port.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            # Otherwise another program could take over the port, and receive the key.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # The port may be used again at once after a restart, but not by two programs.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
    except BaseException:
        sock.close()
        raise
    return sock


def _apply(ctx: Context, config: dict[str, Any]) -> None:
    """Accept connections. A problem is logged, since the rest of the application works without them.

    Args:
        ctx: context of the component.
        config: `port`, and `key`, which may be missing.
    """
    # Returns the texts of this package.
    t = TEXTS.bind(ctx)
    # Logging service of the application, if there is one.
    service = ctx[Context.root].get("std:logger")
    # Receives the messages.
    log = logger if service is None else service("mcp")
    # The options.
    port, key = config["port"], config["key"]

    async def listen() -> AsyncIterator[Any]:
        """Open the port, and return the function that closes it."""
        if not is_good_key(key):
            log.error("%s", t("http.key", length=MIN_KEY))
            return
        try:
            # The reserved port.
            sock = _open_port(port)
        except OSError as error:
            log.error("%s", t("http.port", port=port, problem=error))
            return
        # Manages the connections. A request with the header `Origin` comes from a web page, and none is allowed.
        manager = StreamableHTTPSessionManager(
            create_server(ctx),
            max_sessions=MAX_SESSIONS,
            security_settings=TransportSecuritySettings(
                allowed_hosts=[HOST, "localhost", f"{HOST}:{port}", f"localhost:{port}"], allowed_origins=[]
            ),
        )
        # Checks the key.
        gate = _Gate(manager.handle_request, key)
        # The web server.
        server = _WebServer(
            uvicorn.Config(
                gate, log_config=None, log_level="warning", access_log=False, server_header=False,
                lifespan="off", ws="none", timeout_graceful_shutdown=_GRACE,
            )
        )  # fmt: skip

        async def run() -> None:
            """Serve until the component stops."""
            try:
                async with manager.run():
                    await server.serve([sock])
            finally:
                sock.close()

        # The running server.
        task = asyncio.create_task(run())

        async def stop() -> None:
            """End all connections, and close the port."""
            gate.stopping.set()
            server.should_exit = True
            await asyncio.wait({task})
            if task.exception() is not None:
                log.error("%s", t("http.failed", problem=task.exception()))

        yield stop
        while not server.started and not task.done():
            await asyncio.sleep(0.01)
        if server.started:
            log.info("%s", t("http.open", address=f"http://{HOST}:{port}{PATH}"))

    ctx.effect(listen, "mcp.http")


# The component.
HttpConnections = Component.define(_apply, name="mcp-http", inject=["std:mcp"])
