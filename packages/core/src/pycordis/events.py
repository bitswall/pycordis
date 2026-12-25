"""Events, ported from upstream `packages/core/src/events.ts`."""

from __future__ import annotations

import asyncio  # concurrent dispatch
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .utils import CAUGHT, Symbol, Tracker, get_use_site, is_pending, spawn, symbols

if TYPE_CHECKING:
    from .context import Context
    from .fiber import Disposer


@dataclass(slots=True)
class EventOptions:
    """Options of an event listener."""

    # Insert the listener before the existing listeners of the same event.
    prepend: bool = False
    # Receive dispatches regardless of the filter of the event target.
    global_: bool = False


@dataclass(slots=True, eq=False)
class Hook:
    """A registered listener."""

    # Context that owns the listener.
    ctx: Context
    # Function called on dispatch.
    callback: Callable[..., Any]
    # Options of the registration.
    options: EventOptions
    # Whether the listener was removed, possibly during a dispatch.
    removed: bool = False


# Intercepts a registration: `(ctx, name, listener, options, next)`.
Register = Callable[..., "Disposer"]


def _label(name: Any) -> str:
    """Format an event name.

    Args:
        name: string or `Symbol`.
    """
    return f'"{name}"' if isinstance(name, str) else repr(name)


def _aggregate(name: Any, errors: Sequence[BaseException]) -> None:
    """Raise the errors of a dispatch together, if any.

    Args:
        name: name of the event.
        errors: errors raised by the listeners.
    """
    if errors:
        raise BaseExceptionGroup(f"one or more listeners of event {_label(name)} failed", errors)


class EventEmitter:
    """Event subscription and dispatch with automatic cleanup when a component unloads.

    When reached through a traced object, such as a service, a listener belongs
    to the accessing context; otherwise it belongs to the context of the emitter.

    Dispatch methods accept an optional event target before the event name. Its
    filter selects the listeners. Unlike in JavaScript, where it is `this`, the
    target is not passed to the listeners.
    """

    # Listeners are owned by the accessing context.
    __cordis_tracker__ = Tracker(property="ctx", no_shadow=True)

    def __init__(self, ctx: Context, *, label: str = "ctx", register: Register | None = None) -> None:
        """Create an emitter scoped to `ctx`.

        Args:
            ctx: default owner of the listeners.
            label: prefix of the effect labels of the listeners.
            register: called as `(ctx, name, listener, options, next)` to
                intercept a registration. `next(listener=..., options=...)`
                performs the default one.
        """
        self.ctx = get_use_site(ctx)
        self._label = label
        # Hook that intercepts registrations.
        self._register_hook = register
        # Listeners of each event.
        self._hooks: dict[Any, list[Hook]] = {}

    @staticmethod
    def mixin(cls: type, attribute: str, methods: Sequence[str]) -> None:
        """Define `methods` on `cls`, each forwarding to the emitter held by the instance.

        Args:
            cls: class receiving the methods.
            attribute: attribute of the instance holding the emitter.
            methods: names of the methods to forward.
        """

        def define(key: str) -> None:
            """Define the method `key`."""

            def forward(self: Any, *args: Any, **kwargs: Any) -> Any:
                """Forward to the emitter, traced with the accessing context."""
                return getattr(getattr(self, attribute), key)(*args, **kwargs)

            # Metadata shown by `help()`.
            forward.__name__ = key
            forward.__doc__ = getattr(EventEmitter, key).__doc__
            setattr(cls, key, forward)

        for method in methods:
            if hasattr(cls, method):
                raise TypeError(f'property "{method}" is already defined on the class')
            define(method)

    def _resolve(self, args: tuple[Any, ...]) -> tuple[Any, list[Hook], tuple[Any, ...]]:
        """Split the arguments of a dispatch and select its listeners.

        Args:
            args: optional event target, event name, and arguments.
        """
        # Event target, or `None`.
        target = None
        if not isinstance(args[0], (str, Symbol)):
            target, args = args[0], args[1:]
        # Event name, and arguments of the listeners.
        name, params = args[0], args[1:]
        # A copy, since listeners may change the registrations.
        hooks = list(self._hooks.get(name, ()))
        if target is not None and hooks:
            # Filter of the target.
            accept = _get_filter(target)
            if accept is not None:
                hooks = [hook for hook in hooks if hook.options.global_ or accept(hook.ctx)]
        return name, hooks, params

    def emit(self, *args: Any) -> None:
        """Dispatch an event synchronously to all matching listeners.

        Every listener runs even if an earlier one raises; the errors are raised
        together as an `ExceptionGroup`. An asynchronous listener is started
        without being awaited, and its error is reported to the component registry.

        Args:
            args: optional event target, event name, and arguments.
        """
        # Event name, matching listeners, and their arguments.
        name, hooks, params = self._resolve(args)
        # Errors raised by the listeners.
        errors: list[BaseException] = []
        for hook in hooks:
            if hook.removed:
                continue
            try:
                # Result of the listener, ignored unless it is asynchronous.
                result = hook.callback(*params)
                if is_pending(result):
                    spawn(_report_failure(hook, result))
            except CAUGHT as error:
                errors.append(error)
        _aggregate(name, errors)

    async def emit_async(self, *args: Any) -> None:
        """Dispatch an event to all matching listeners concurrently.

        The errors are raised together as an `ExceptionGroup` after all listeners settle.

        Args:
            args: optional event target, event name, and arguments.
        """
        # Event name, matching listeners, and their arguments.
        name, hooks, params = self._resolve(args)
        # Errors raised by the listeners.
        errors: list[BaseException] = []
        # Results of the asynchronous listeners.
        pending: list[Any] = []
        for hook in hooks:
            if hook.removed:
                continue
            try:
                # Result of the listener, ignored unless it is asynchronous.
                result = hook.callback(*params)
                if is_pending(result):
                    pending.append(spawn(result))
            except CAUGHT as error:
                errors.append(error)
        # Outcomes of the asynchronous listeners.
        results = await asyncio.gather(*pending, return_exceptions=True)
        errors.extend(result for result in results if isinstance(result, BaseException))
        _aggregate(name, errors)

    def bail(self, *args: Any) -> Any:
        """Dispatch an event in order until a listener returns something else than `None`.

        Args:
            args: optional event target, event name, and arguments.
        """
        # Matching listeners and their arguments.
        _, hooks, params = self._resolve(args)
        for hook in hooks:
            if hook.removed:
                continue
            # Decision of the listener.
            result = hook.callback(*params)
            if result is not None:
                return result
        return None

    async def bail_async(self, *args: Any) -> Any:
        """Like `bail()`, awaiting each listener before the next one.

        Args:
            args: optional event target, event name, and arguments.
        """
        # Matching listeners and their arguments.
        _, hooks, params = self._resolve(args)
        for hook in hooks:
            if hook.removed:
                continue
            # Decision of the listener.
            result = hook.callback(*params)
            if is_pending(result):
                result = await result
            if result is not None:
                return result
        return None

    def cascade(self, *args: Any) -> Any:
        """Dispatch an event whose final argument is a continuation.

        Each listener receives the arguments followed by `next`. Calling
        `next()` runs the remaining listeners and finally the supplied callback;
        omitting it short-circuits the chain.

        Args:
            args: optional event target, event name, arguments, and the innermost callback.
        """
        # Matching listeners and their arguments.
        _, hooks, params = self._resolve(args)
        # Innermost callback.
        inner = params[-1]
        # Arguments shared by the listeners.
        shared = params[:-1]
        # Listeners that have not run yet.
        remaining = iter(hooks)

        def dispatch() -> Any:
            """Run the next listener, or the innermost callback."""
            # Next listener that is still registered.
            hook = next((hook for hook in remaining if not hook.removed), None)
            if hook is None:
                return inner()
            # Whether the continuation of this listener was used.
            called = False

            def proceed() -> Any:
                """Run the rest of the chain once."""
                nonlocal called
                if called:
                    raise RuntimeError("next() called multiple times")
                called = True
                return dispatch()

            return hook.callback(*shared, proceed)

        return dispatch()

    def on(self, name: Any, listener: Callable[..., Any], *, prepend: bool = False, global_: bool = False) -> Disposer:
        """Register a listener that is removed when the fiber of its owner unloads.

        Args:
            name: name of the event.
            listener: function called with the arguments of the event.
            prepend: whether to run before the existing listeners.
            global_: whether to ignore the filter of the event target.

        Returns:
            a disposer that unregisters the listener.
        """
        # Owner of the listener.
        ctx = self.ctx
        ctx.fiber.assert_live()
        # The listener receives traced arguments.
        bound = ctx._root._services._bind(ctx, listener)
        # Label of the effect.
        label = f"{self._label}.on({_label(name)})"
        # Options of this registration.
        options = EventOptions(prepend, global_)

        def register(listener: Callable[..., Any] = bound, options: EventOptions = options) -> Disposer:
            """Perform the default registration.

            Args:
                listener: function to register instead of the original one.
                options: options to use instead of the original ones.
            """
            return self._register(ctx, label, name, listener, options)

        if self._register_hook is None:
            return register()
        return self._register_hook(ctx, name, bound, options, register)

    def once(self, name: Any, listener: Callable[..., Any], *, prepend: bool = False, global_: bool = False) -> Disposer:
        """Register a listener that unregisters itself upon its first invocation.

        Args:
            name: name of the event.
            listener: function called with the arguments of the event.
            prepend: whether to run before the existing listeners.
            global_: whether to ignore the filter of the event target.
        """
        # Whether the listener has run.
        called = False
        # Disposer of the registration, once it is known.
        dispose: Disposer | None = None

        def run_once(*args: Any) -> Any:
            """Unregister the listener, then run it."""
            nonlocal called
            if called:
                return None
            called = True
            if dispose is not None:
                dispose()
            return listener(*args)

        dispose = self.on(name, run_once, prepend=prepend, global_=global_)
        # The listener may run during its registration, e.g. by a replay in `register`.
        if called:
            dispose()
        return dispose

    def _register(self, ctx: Context, label: str, name: Any, callback: Callable[..., Any], options: EventOptions) -> Disposer:
        """Register a listener as an effect.

        Args:
            ctx: owner of the listener.
            label: label of the effect.
            name: name of the event.
            callback: function called on dispatch.
            options: options of the listener.
        """

        def setup() -> Callable[[], None]:
            """Insert the listener and return its inverse."""
            # The registration.
            hook = Hook(ctx, callback, options)
            # Listeners of the same event.
            hooks = self._hooks.setdefault(name, [])
            hooks.insert(0 if options.prepend else len(hooks), hook)
            return lambda: self._unregister(name, hook)

        return ctx.fiber.effect(setup, label)

    def _unregister(self, name: Any, hook: Hook) -> None:
        """Remove a listener.

        Args:
            name: name of the event.
            hook: registration to remove.
        """
        hook.removed = True
        # Listeners of the same event.
        hooks = self._hooks.get(name)
        if hooks and hook in hooks:
            hooks.remove(hook)
            if not hooks:
                del self._hooks[name]


def _get_filter(target: Any) -> Callable[[Context], bool] | None:
    """Return the listener filter of an event target.

    Args:
        target: context, or object with a `__cordis_filter__` method.
    """
    from .context import Context

    if isinstance(target, Context):
        return target[symbols.filter]
    return getattr(target, symbols.object_filter, None)


async def _report_failure(hook: Hook, result: Any) -> None:
    """Report the error of an asynchronous listener.

    Args:
        hook: the listener.
        result: awaitable returned by the listener.
    """
    try:
        await result
    except CAUGHT as error:
        hook.ctx._root._components._report_error(hook.ctx.fiber, error)


# Deprecated global events, with the attribute of the root that dispatches them now.
_FORWARDED: dict[str, tuple[Any, str]] = {
    "internal/fiber": (symbols.components, "fiber"),
    "internal/replace": (symbols.components, "replace"),
    "internal/status": (symbols.components, "status"),
    "internal/get": (symbols.services, "get"),
    "internal/set": (symbols.services, "set"),
    "internal/service": (symbols.services, "service"),
}


def forward_internal(
    ctx: Context, name: Any, listener: Callable[..., Any], options: EventOptions, next: Callable[[], Disposer]
) -> Disposer:
    """Forward a listener of a deprecated `internal/*` event to its current host.

    Args:
        ctx: owner of the listener.
        name: name of the event.
        listener: function called on dispatch.
        options: options of the listener.
        next: performs the default registration.
    """
    if name == "internal/update":
        return ctx.fiber.on("update", listener, prepend=options.prepend, global_=options.global_)
    if name not in _FORWARDED:
        return next()
    # Registry that dispatches the event, and its current name.
    host, event = _FORWARDED[name]
    return ctx[host].on(event, listener, prepend=options.prepend, global_=options.global_)
