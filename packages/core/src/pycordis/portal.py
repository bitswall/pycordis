"""Synchronous access to an application, which has no upstream counterpart.

An application is confined to the thread of its event loop, so its state needs
no lock on either build of Python. A `Portal` runs the loop in a background
thread and forwards calls from any other thread to it.
"""

from __future__ import annotations

import asyncio  # event loop of the application
import concurrent.futures  # futures waited for by other threads
import threading  # background thread
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .context import Context
from .utils import is_pending, unwrap

if TYPE_CHECKING:
    from .fiber import Fiber, FiberOptions


class PortalView:
    """A blocking view of a service."""

    # `_portal` runs the calls, and `_target` is the service.
    __slots__ = ("_portal", "_target")

    def __init__(self, portal: Portal, target: Any) -> None:
        """Create a view.

        Args:
            portal: portal of the application.
            target: service, traced with the root context.
        """
        self._portal = portal
        self._target = target

    def __getattr__(self, name: str) -> Any:
        """Read an attribute, turning a method into a blocking function."""
        # Attribute read on the thread of the application.
        value = self._portal.call(lambda: _Box(getattr(self._target, name))).value
        if not callable(value):
            return value
        return lambda *args, **kwargs: self._portal.call(lambda: value(*args, **kwargs))

    def __repr__(self) -> str:
        """Identify the service."""
        return f"PortalView <{unwrap(self._target)!r}>"


class _Box:
    """Carries a value that must not be awaited by `Portal.call()`."""

    # `value` is the carried object.
    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        """Store `value`.

        Args:
            value: any object, which may be awaitable.
        """
        self.value = value


class Portal:
    """Runs an application in a background thread for synchronous code.

    Example::

        with Portal() as portal:
            portal.use(MyComponent, {"key": "value"})
            portal.get("greeter").hello("world")
    """

    def __init__(self) -> None:
        """Create a portal, which starts on `start()` or in a `with` statement."""
        # Root context, available while the portal is running.
        self.ctx: Context | None = None
        # Event loop, or `None` if the portal does not accept calls.
        self._loop: asyncio.AbstractEventLoop | None = None
        # Set on the loop to end the application.
        self._stop: asyncio.Event | None = None
        # Background thread.
        self._thread: threading.Thread | None = None
        # Orders the calls before the end of the loop.
        self._lock = threading.Lock()

    def start(self) -> Portal:
        """Start the background thread."""
        if self._thread is not None:
            raise RuntimeError("the portal has already been started")
        # Resolved when the application is ready.
        ready: concurrent.futures.Future[None] = concurrent.futures.Future()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main(ready)), name="pycordis", daemon=True)
        self._thread.start()
        ready.result()
        return self

    async def _main(self, ready: concurrent.futures.Future[None]) -> None:
        """Host the application until the portal is closed.

        Args:
            ready: future resolved when the portal accepts calls.
        """
        # Root context, bound to this loop.
        ctx = Context()
        self._loop = ctx._get_loop()
        self._stop = asyncio.Event()
        self.ctx = ctx
        ready.set_result(None)
        await self._stop.wait()
        await ctx.fiber.dispose()

    def close(self) -> None:
        """Dispose every component and stop the background thread."""
        if self._thread is threading.current_thread():
            raise RuntimeError("closing the portal on its own thread would deadlock")
        with self._lock:
            # Loop to stop, unless the portal is already closed.
            loop, self._loop = self._loop, None
            if loop is not None and self._stop is not None:
                loop.call_soon_threadsafe(self._stop.set)
        if self._thread is not None:
            self._thread.join()

    def __enter__(self) -> Portal:
        """Start the portal."""
        return self.start()

    def __exit__(self, *info: object) -> None:
        """Close the portal."""
        self.close()

    def call(self, callback: Callable[..., Any], *args: Any, timeout: float | None = None) -> Any:
        """Run `callback` on the thread of the application and return its result.

        An awaitable result is awaited.

        Args:
            callback: function that may be asynchronous.
            args: arguments of the function.
            timeout: seconds after which the call is cancelled and `TimeoutError` is raised.
        """

        async def run() -> Any:
            """Run the function on the loop."""
            # Result of the function, or an awaitable of it.
            result = callback(*args)
            return await result if is_pending(result) else result

        if self._thread is threading.current_thread():
            raise RuntimeError("a blocking call on the thread of the portal would deadlock")
        with self._lock:
            if self._loop is None:
                raise RuntimeError("the portal is not running")
            # Future resolved by the loop.
            future = asyncio.run_coroutine_threadsafe(run(), self._loop)
        try:
            return future.result(timeout)
        except TimeoutError:
            future.cancel()
            raise

    def _get_ctx(self) -> Context:
        """Return the root context of a running portal."""
        if self.ctx is None:
            raise RuntimeError("the portal is not running")
        return self.ctx

    def use(self, component: Any, config: Any = None, options: FiberOptions | None = None) -> Fiber:
        """Instantiate a component and wait until it is active.

        Args:
            component: function, class, or object with an `apply` function.
            config: raw configuration.
            options: lifecycle hooks.
        """

        async def run() -> _Box:
            """Wait for the fiber, which is itself awaitable."""
            # Fiber of the component.
            fiber = self._get_ctx().use(component, config, options)
            await fiber
            return _Box(fiber)

        return self.call(run).value

    def get(self, name: str) -> Any:
        """Return a blocking view of a service, or `None` if it is unavailable.

        Args:
            name: name of the service.
        """
        # Service traced with the root context.
        service = self.call(lambda: _Box(self._get_ctx().get(name))).value
        return None if service is None else PortalView(self, service)
