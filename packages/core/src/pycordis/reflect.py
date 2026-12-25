"""Service resolution, ported from upstream `packages/core/src/reflect.ts`."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple

from .events import EventEmitter
from .utils import CAUGHT, ProtoDict, Symbol, Tracker, get_traceable, get_tracker, resolve_future, symbols

if TYPE_CHECKING:
    from .context import Context
    from .fiber import Disposer, Fiber


@dataclass(slots=True, frozen=True)
class Accessor:
    """A computed property of the context."""

    # Computes the value: `(ctx, receiver, error)`. `error` may be raised to reject the access.
    get: Callable[[Any, Any, AttributeError], Any]
    # Assigns the value: `(ctx, value, receiver, error)`, or `None` if the property is read-only.
    set: Callable[[Any, Any, Any, AttributeError], Any] | None = None


# Marks a property that is a service rather than an accessor.
SERVICE = Symbol("service")


@dataclass(slots=True, eq=False)
class Impl:
    """An active implementation of a service."""

    # Name of the service.
    name: str
    # Context that provides the implementation.
    ctx: Context
    # The implementation.
    value: Any
    # Availability predicate, called with the value traced by a dependent.
    check: Callable[[Any], bool] | None
    # Realm in which the implementation is registered.
    isolate: Symbol
    # Fibers whose current execution holds this implementation.
    dependents: set[Fiber] = field(default_factory=set)
    # Wakes the withdrawal of the implementation when the last dependent is gone.
    release: Callable[[], None] | None = None


class Location(NamedTuple):
    """Result of resolving an access, see `locate()`."""

    # Fiber that declares the service, or `None` if the provider accesses its own service.
    fiber: Fiber | None
    # Implementation reached by the access, or `None` if the fiber is not running.
    impl: Impl | None


def locate(ctx: Context, name: str) -> Location | None:
    """Resolve an access to service `name` from a def site by walking up its fibers.

    Args:
        ctx: def site of the access.
        name: name of the service.

    Returns:
        `None` if no fiber declares the service, or if the walk reaches a
        context that isolates `name` again.
    """
    # Realm of the access.
    key = ctx._isolate.get(name)
    # Isolation map being visited.
    table: ProtoDict | None = ctx._isolate
    # Fiber being visited.
    fiber = ctx.fiber
    while True:
        for impl in fiber._provisions:
            if impl.name == name and impl.ctx._isolate.get(name) is key:
                return Location(None, impl)
        while table is not fiber.ctx._isolate:
            if table is None or table.has_own(name):
                return None
            table = table.parent
        # The committed view holds exactly the names granted to the execution,
        # which may differ from the current `inject`.
        committed = fiber._committed
        if name in (committed if committed is not None else fiber.inject):
            return Location(fiber, committed.get(name) if committed is not None else None)
        if fiber.runtime is None:
            return None
        fiber = fiber.parent.fiber


class NamespaceView:
    """Exposes the services `prefix:name` as attributes `name`."""

    # `_ctx` is the accessing context, and `_prefix` the prefix with its colon.
    __slots__ = ("_ctx", "_prefix")

    def __init__(self, ctx: Context, prefix: str) -> None:
        """Create a view.

        Args:
            ctx: accessing context.
            prefix: prefix of the services, including the colon.
        """
        object.__setattr__(self, "_ctx", ctx)
        object.__setattr__(self, "_prefix", prefix)

    def __getattr__(self, name: str) -> Any:
        """Access a service of the namespace."""
        if name.startswith("_"):
            raise AttributeError(name)
        return self._ctx[self._prefix + name]

    def __setattr__(self, name: str, value: Any) -> None:
        """Assign a service of the namespace."""
        self._ctx[self._prefix + name] = value

    def __contains__(self, name: str) -> bool:
        """Return whether a service of the namespace is declared."""
        return self._prefix + name in self._ctx


class ServiceRegistry:
    """Service registry, accessed as `ctx[Context.services]`.

    Its events are `service(name, value)`, dispatched with `emit` when a binding
    changes, and `get(ctx, name, error, next)` and `set(ctx, name, value, error,
    next)`, dispatched with `cascade` when a service is accessed.
    """

    # The registry acts on behalf of the accessing context.
    __cordis_tracker__ = Tracker(property="ctx", no_shadow=True)

    def __init__(self, ctx: Context) -> None:
        """Create the registry of an application.

        Args:
            ctx: root context.
        """
        self.ctx = ctx
        # Active implementations by realm.
        self.store: dict[Symbol, Impl] = {}
        # Declared properties by name.
        self.props: dict[str, Accessor | Symbol] = {}
        # Registered fibers by the names of the services that they require.
        self._dependents: dict[str, dict[Fiber, None]] = {}
        # Emitter of the events of this registry.
        self._events = EventEmitter(ctx, label="ctx[Context.services]")

    # ----------------------------------------------------------------------
    # Property access
    # ----------------------------------------------------------------------

    def _read(self, ctx: Context, name: str, receiver: Any, error: AttributeError) -> Any:
        """Resolve a property read of a context.

        Args:
            ctx: accessing context, which may be a shadow.
            name: name of the property.
            receiver: traced object through which an associated property is read.
            error: error raised if the access is rejected.
        """
        # Declaration of the property.
        definition = self.props.get(name)
        if isinstance(definition, Accessor):
            return definition.get(ctx, receiver, error)
        # The accessing code, which governs the resolution.
        def_site = ctx._shadow or ctx
        if def_site.fiber.runtime is None:
            # The root cannot declare `inject`, so its accesses are unchecked.
            if definition is None:
                raise AttributeError(f'property "{name}" is not declared')
            # Current implementation in the realm of the use site.
            impl = self._get_impl(ctx, name, strict=False)
            return get_traceable(ctx, impl.value) if impl else None

        def resolve() -> Any:
            """Perform the default resolution."""
            # Result of walking up the fibers of the def site.
            location = locate(def_site, name)
            if location is None:
                raise error
            # Implementation held by the fiber.
            impl = location.impl
            if impl is not None:
                # The value as seen by the accessing context.
                view = get_traceable(ctx, impl.value)
                # Only the context of a component keeps views, since it lives as long as they do.
                if view is not impl.value and ctx is ctx.fiber.ctx and self._is_held(ctx.fiber, name, impl):
                    ctx.fiber._views[name] = impl, view
                return view
            raise AttributeError(f'cannot get required service "{name}" in inactive context')

        if "get" not in self._events._hooks:
            return resolve()
        return self._events.cascade("get", ctx, name, error, resolve)

    def _is_held(self, fiber: Fiber, name: str, impl: Impl) -> bool:
        """Return whether an access by the context of `fiber` is certain to reach `impl`.

        Args:
            fiber: accessing fiber.
            name: name of the service.
            impl: implementation held by the fiber.
        """
        return (
            fiber._committed is not None
            and fiber._committed.get(name) is impl
            and not fiber._provisions
            and "get" not in self._events._hooks
        )

    def _write(self, ctx: Context, name: str, value: Any, receiver: Any, error: AttributeError) -> None:
        """Perform a property assignment of a context.

        Args:
            ctx: accessing context, which may be a shadow.
            name: name of the property.
            value: new value.
            receiver: traced object through which an associated property is written.
            error: error raised if the access is rejected.
        """
        # Declaration of the property.
        definition = self.props.get(name)
        if definition is None:
            if ctx.fiber.runtime is not None:
                raise error
            ctx._own[name] = value
        elif isinstance(definition, Accessor):
            if definition.set is None:
                raise AttributeError(f'property "{name}" is read-only')
            definition.set(ctx, value, receiver, error)
        else:
            self._events.cascade("set", ctx, name, value, error, lambda: ctx.set(name, value))

    def _get_impl(self, ctx: Context, name: str, strict: bool = True) -> Impl | None:
        """Look up the implementation of `name` in the realm of `ctx`.

        Args:
            ctx: context whose realm is searched.
            name: name of the service.
            strict: whether to ignore a provider that is not ready.
        """
        # Realm of the service.
        key = ctx._isolate.get(name)
        # Implementation registered in the realm.
        impl = self.store.get(key) if key is not None else None
        if impl is None or (strict and not impl.ctx.fiber.is_ready):
            return None
        return impl

    def get(self, name: str) -> Any:
        """Get a service value without requiring `inject`.

        Returns `None` if the service is not provided in the current realm, or
        if its provider is not ready and the calling code is neither part of the
        provider nor holding the service.

        Args:
            name: name of the service.
        """
        # Context in which the service is consumed.
        use_site = self.ctx
        # Current implementation.
        impl = self._get_impl(use_site, name, strict=False)
        if impl is None:
            return None
        # The calling code.
        def_site = getattr(self, symbols.caller, use_site)
        if not impl.ctx.fiber.is_ready:
            # Implementation that the calling code is allowed to access.
            location = locate(def_site, name)
            if location is None or location.impl is not impl:
                return None
        # Trace the value with the same def site as a property read.
        ctx = use_site if def_site is use_site else use_site.extend({symbols.shadow: def_site})
        return get_traceable(ctx, impl.value)

    def set(self, name: str, value: Any) -> bool:
        """Replace the value of a service provided by the current fiber.

        Args:
            name: name of the service.
            value: new value.
        """
        # Current implementation.
        impl = self._get_impl(self.ctx, name, strict=False)
        if impl is None:
            raise ValueError(f'cannot set property "{name}" without provide')
        if impl.ctx.fiber is not self.ctx.fiber:
            raise ValueError(f'cannot set property "{name}" in multiple fibers')
        impl.value = value
        return True

    # ----------------------------------------------------------------------
    # Declaration
    # ----------------------------------------------------------------------

    def _check_name(self, name: str) -> None:
        """Raise if `name` is a member of `Context`.

        Args:
            name: name of a new property.
        """
        from .context import Context

        if Context._is_member(name):
            raise ValueError(f'property "{name}" is already declared as a member of Context')

    def provide(self, name: str, value: Any = None, check: Callable[[Any], bool] | None = None) -> Disposer:
        """Register a service implementation that is removed on unload.

        Disposal waits for all dependent fibers to finish unloading.

        Args:
            name: name of the service.
            value: implementation of the service.
            check: availability predicate, called with the value as seen by a dependent.

        Returns:
            a disposer that unregisters the service.
        """
        # Context providing the service.
        ctx = self.ctx
        # The registry itself, independent of the accessing context.
        registry = ctx._root._services

        def setup() -> Callable[[], Any]:
            """Register the implementation and return its inverse."""
            self._check_name(name)
            if registry.props.setdefault(name, SERVICE) is not SERVICE:
                raise ValueError(f'property "{name}" is already declared as an accessor')
            # Isolation map of the root, which defines the default realms.
            default = ctx._root._isolate
            if not default.has_own(name):
                default[name] = Symbol(name)
            # Realm of the implementation.
            key = ctx._isolate[name]
            # Existing implementation in the same realm.
            existing = registry.store.get(key)
            if existing is not None:
                raise ValueError(f'service "{name}" has been registered at <{existing.ctx.fiber.name}>')
            # The new implementation.
            impl = Impl(name, ctx, value, check, key)
            registry.store[key] = impl
            ctx.fiber._provisions[impl] = None
            if ctx.fiber.is_ready:
                registry._notify(ctx, [name])
            return lambda: withdraw(impl)

        async def withdraw(impl: Impl) -> None:
            """Unregister the implementation and wait for its dependents.

            Args:
                impl: implementation to withdraw.
            """
            if registry.store.get(impl.isolate) is impl:
                del registry.store[impl.isolate]
            registry._notify(ctx.isolate(name, impl.isolate), [name])
            # A retired implementation cannot gain new dependents, so it only
            # waits for the cleanup of the current ones.
            if impl.dependents:
                # Resolved when the last dependent releases the implementation.
                released = ctx._get_loop().create_future()
                impl.release = lambda: resolve_future(released)
                await released
                impl.release = None
            # The provider can access its own service until this point.
            ctx.fiber._provisions.pop(impl, None)

        return ctx.fiber.effect(setup, f'ctx.provide("{name}")')

    def notify(self, names: Sequence[str], filter: Callable[[Context, str], bool] | None = None) -> None:
        """Re-evaluate the fibers depending on `names`.

        Args:
            names: names of the services that may have changed.
            filter: selects the affected contexts, by default those in the realm of the current context.
        """
        self.ctx._root._services._notify(self.ctx, names, filter)

    def _notify(self, ctx: Context, names: Sequence[str], filter: Callable[[Context, str], bool] | None = None) -> None:
        """Implement `notify()` for an explicit context.

        Args:
            ctx: context whose realms are affected.
            names: names of the services that may have changed.
            filter: selects the affected contexts.
        """
        # Condition for a context to be affected.
        accept = filter or (lambda target, name: target._isolate.get(name) is ctx._isolate.get(name))
        # Collected first, since a refresh may change the dependents.
        fibers = {fiber: None for name in names for fiber in self._dependents.get(name, ())}
        for fiber in fibers:
            fiber._notify(names, accept)
        if "service" not in self._events._hooks:
            return
        for name in names:
            # Event target whose filter selects the listeners in the same realm.
            target = ctx.extend({symbols.filter: lambda target, name=name: accept(target, name)})
            # Current implementation.
            impl = self._get_impl(ctx, name, strict=False)
            try:
                self._events.emit(target, "service", name, impl.value if impl else None)
            except CAUGHT as error:
                ctx._root._components._report_error(ctx.fiber, error)

    def _track(self, fiber: Fiber, name: str) -> None:
        """Index a fiber by a service that it requires.

        Args:
            fiber: dependent fiber.
            name: name of the service.
        """
        self._dependents.setdefault(name, {})[fiber] = None

    def _untrack(self, fiber: Fiber, name: str) -> None:
        """Remove a fiber from the index of a service.

        Args:
            fiber: dependent fiber.
            name: name of the service.
        """
        # Fibers that require the service.
        fibers = self._dependents.get(name)
        if fibers is not None and fiber in fibers:
            del fibers[fiber]
            if not fibers:
                del self._dependents[name]

    def accessor(
        self,
        name: str,
        get: Callable[[Any, Any, AttributeError], Any],
        set: Callable[[Any, Any, Any, AttributeError], Any] | None = None,
    ) -> Disposer:
        """Define a computed context property.

        Args:
            name: name of the property.
            get: computes the value from `(ctx, receiver, error)`.
            set: assigns the value from `(ctx, value, receiver, error)`.
        """
        # Declared properties of the application.
        props = self.props

        def setup() -> Callable[[], Any]:
            """Declare the property and return its inverse."""
            self._check_name(name)
            if name in props:
                raise ValueError(f'property "{name}" is already declared')
            props[name] = Accessor(get, set)
            return lambda: props.pop(name) and None

        return self.ctx.fiber.effect(setup, f'ctx.accessor("{name}")')

    def namespace(self, name: str) -> Disposer:
        """Expose the services `name:key` as `ctx.name.key`.

        Args:
            name: prefix of the services.
        """
        return self.accessor(name, lambda ctx, receiver, error: NamespaceView(ctx, f"{name}:"))

    def mixin(self, source: str, mixins: Iterable[str] | Mapping[str, str]) -> Disposer:
        """Forward selected members of service `source` onto the context.

        Args:
            source: name of the service.
            mixins: names to forward as they are, or a map from members of the service to context properties.
        """
        # Context property of each member.
        entries = dict(mixins) if isinstance(mixins, Mapping) else {key: key for key in mixins}

        def define(key: str, value: str) -> Disposer:
            """Forward one member.

            Args:
                key: member of the service.
                value: name of the context property.
            """

            def get(ctx: Context, receiver: Any, error: AttributeError) -> Any:
                """Read the member through the accessing context.

                Args:
                    ctx: accessing context.
                    receiver: traced object of an associated access, which is unused.
                    error: error of a rejected access, which is unused.
                """
                # The service, or `None` if it is not provided.
                service = ctx[source]
                return None if service is None else getattr(service, key)

            def set(ctx: Context, new_value: Any, receiver: Any, error: AttributeError) -> None:
                """Assign the member through the accessing context.

                Args:
                    ctx: accessing context.
                    new_value: value to assign.
                    receiver: traced object of an associated access, which is unused.
                    error: error of a rejected access, which is unused.
                """
                setattr(ctx[source], key, new_value)

            return self.accessor(value, get, set)

        def setup() -> Iterable[Disposer]:
            """Define every accessor."""
            for key, value in entries.items():
                yield define(key, value)

        return self.ctx.fiber.effect(setup, f'ctx.mixin("{source}")')

    def _bind(self, ctx: Context, callback: Callable[..., Any]) -> Callable[..., Any]:
        """Wrap a listener so that its arguments are traced with its own context.

        Args:
            ctx: context that owns the listener.
            callback: the listener.
        """

        def bound(*args: Any) -> Any:
            """Call the listener with traced arguments."""
            return callback(*[arg if get_tracker(arg) is None else get_traceable(ctx, arg) for arg in args])

        return bound


EventEmitter.mixin(ServiceRegistry, "_events", ["on"])
