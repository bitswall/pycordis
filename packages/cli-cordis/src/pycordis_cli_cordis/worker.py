"""The process of an application, ported from upstream `packages/cli-cordis/src/worker`."""

from __future__ import annotations

import asyncio
import logging
import os  # ends the process
import sys
import threading  # limits the time to unload
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from multiprocessing.connection import Connection
from typing import Any

from pycordis import Context
from pycordis.utils import resolve_future
from pycordis_i18n import Pack
from pycordis_include import Include
from pycordis_logger import LoggerService, LoggingHandler
from pycordis_spec import Spec, SpecHost

from .config import DEFAULT_EXIT_TIMEOUT, DEFAULT_HEARTBEAT_INTERVAL
from .signals import handle_signals

# Seconds after which a session starts even if some components are still loading.
_SETTLE_TIMEOUT = 10


async def start(config: Mapping[str, Any], ctx: Context | None = None) -> Context:
    """Load an application.

    It has the service `std:logger`, which also receives the records of the
    `logging` module, and the components of the prelude and of the config file.
    An error of the prelude is raised, while one of the config file is logged.

    Args:
        config: options, see `RunSchema`.
        ctx: root context to use, instead of a new one.

    Returns:
        the root context.
    """
    ctx = ctx or Context()
    # Logging service.
    service = await ctx.use(LoggerService)

    def setup() -> Callable[[], None]:
        """Receive the records of the `logging` module, and return the inverse."""
        # Receives the records.
        handler = LoggingHandler(service)
        logging.getLogger().addHandler(handler)
        return lambda: logging.getLogger().removeHandler(handler)

    ctx.effect(setup, "logging")
    # Context of the prelude, whose names are relative to the working directory.
    hosted = ctx.extend({Spec.host_key: SpecHost(ctx)})
    for entry in config.get("prelude") or ():
        # The declaration, followed by its component.
        await (await hosted.use(Spec, entry))
    await ctx.use(Include, {"path": config["path"], "logger": True, "watch": config.get("watch", False)})
    return ctx


@contextmanager
def _limit(seconds: float) -> Iterator[None]:
    """End the process if the block takes too long, even if the event loop is blocked.

    Args:
        seconds: allowed duration.
    """

    def abort() -> None:
        """End the process without further cleanup."""
        print(Pack(__file__).bind()("unload_timeout", seconds=seconds), file=sys.stderr, flush=True)
        os._exit(1)

    # Runs in a thread of its own.
    timer = threading.Timer(seconds, abort)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def get_loaders(ctx: Context) -> list[Any]:
    """Return the fibers of the config file, as opposed to those of nested files.

    Args:
        ctx: root context.
    """
    # Record of the loader, if the application got that far.
    runtime = ctx[Context.components].get(Include)
    return [fiber for fiber in runtime.fibers if fiber.parent is ctx] if runtime is not None else []


async def _settle(ctx: Context) -> None:
    """Wait until the components of the config file have started, but not longer than some seconds.

    Args:
        ctx: root context.
    """
    # Waits for the components, whose errors have been logged.
    settling = [asyncio.ensure_future((await fiber).settle()) for fiber in get_loaders(ctx)]
    try:
        if settling:
            await asyncio.wait(settling, timeout=_SETTLE_TIMEOUT)
    finally:
        for task in settling:
            task.cancel()
        await asyncio.gather(*settling, return_exceptions=True)


async def _warn_waiting(ctx: Context) -> None:
    """Log which components wait for a service after the start, since they do nothing without telling anyone.

    Args:
        ctx: root context.
    """
    await _settle(ctx)
    # Returns the texts of this package.
    t = Pack(__file__).bind(ctx)
    for fiber in get_loaders(ctx):
        # Loader of the config file.
        loader = await fiber
        for id in loader.entries():
            # Declaration of the entry, which only exists if its group is running.
            spec = loader.resolve(id)
            # State of its component.
            snapshot = spec.snapshot if spec is not None else None
            if snapshot is not None and snapshot.missing:
                ctx["std:logger"]("app").warn("%s", t("waiting", id=id, services=", ".join(snapshot.missing)))


async def _converse(ctx: Context, session: Callable[[Context], Awaitable[None]]) -> None:
    """Run a session once the components have started, whose errors have been logged.

    Args:
        ctx: root context.
        session: function that ends with the session.
    """
    await _settle(ctx)
    await session(ctx)


async def _unload(ctx: Context) -> None:
    """Unload an application, keeping its log output until its own components are gone.

    Args:
        ctx: root context.
    """
    for fiber in get_loaders(ctx):
        try:
            await fiber.dispose()
        except Exception as error:
            ctx["std:logger"].error(error)
    await ctx.fiber.dispose()


async def _report(connection: Connection, interval: float, stop: Callable[[str], None]) -> None:
    """Send heartbeats to the supervisor, and follow its requests.

    Args:
        connection: connection to the supervisor.
        interval: seconds between two heartbeats.
        stop: called with the reason to stop.
    """
    try:
        connection.send({"type": "start"})
        while True:
            while connection.poll():
                if connection.recv()["type"] == "stop":
                    stop("terminated by the supervisor")
            await asyncio.sleep(interval)
            connection.send({"type": "heartbeat"})
    except (EOFError, OSError):
        # No one supervises this process any more.
        stop("supervisor disconnected")


async def serve(
    config: Mapping[str, Any],
    connection: Connection | None = None,
    session: Callable[[Context], Awaitable[None]] | None = None,
) -> None:
    """Run an application until the process is asked to stop, and unload it.

    Args:
        config: options, see `RunSchema`.
        connection: connection to the supervisor, if there is one.
        session: function called with the root context once the application has loaded.
            The application ends with it.
    """
    # Event loop of the application.
    loop = asyncio.get_running_loop()
    # Reason to stop, once there is one.
    reason: asyncio.Future[str] = loop.create_future()
    # Root context.
    ctx = Context()
    # Options of the supervision.
    daemon = config.get("daemon") or {}
    # Sends the heartbeats.
    reporter: asyncio.Task[None] | None = None
    # Runs the session.
    conversation: asyncio.Task[None] | None = None
    # Looks for components that wait.
    check: asyncio.Task[None] | None = None
    with handle_signals(lambda name: loop.call_soon_threadsafe(resolve_future, reason, f"terminated by {name}")):
        # Loads the application.
        loading = loop.create_task(start(config, ctx))
        try:
            await asyncio.wait({loading, reason}, return_when=asyncio.FIRST_COMPLETED)
            if loading.done():
                loading.result()
                if connection is not None:
                    # The supervisor only restarts an application that has loaded.
                    interval = daemon.get("heartbeat_interval", DEFAULT_HEARTBEAT_INTERVAL)
                    reporter = loop.create_task(_report(connection, interval, lambda text: resolve_future(reason, text)))
            if session is not None and loading.done():
                conversation = loop.create_task(_converse(ctx, session))
                conversation.add_done_callback(lambda _: resolve_future(reason, "the connection has ended"))
            elif loading.done():
                check = loop.create_task(_warn_waiting(ctx))
            # Text for the log.
            text = await reason
            if conversation is not None and conversation.done():
                conversation.result()
            if connection is not None:
                try:
                    # It must not be started again, whatever its exit code.
                    connection.send({"type": "exit"})
                except OSError:
                    pass
            # Logging service, unless the application is still loading.
            service = ctx.get("std:logger")
            if service is not None:
                service("app").info("%s", text)
        finally:
            with _limit(daemon.get("exit_timeout", DEFAULT_EXIT_TIMEOUT)):
                if not loading.done():
                    loading.cancel()
                    await asyncio.wait({loading})
                for task in (conversation, check):
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.wait({task})
                await _unload(ctx)
                if reporter is not None:
                    # Heartbeats continue until here, since unloading may take a while.
                    reporter.cancel()
                    await asyncio.wait({reporter})
