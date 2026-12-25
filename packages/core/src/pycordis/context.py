"""The context, ported from upstream `packages/core/src/context.ts`."""

from __future__ import annotations

import asyncio  # identifies the event loop of an application
import threading  # identifies the thread of an application
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from .utils import ProtoDict, Symbol, create_traceable, get_traceable, get_tracker, get_use_site, symbols, unwrap

if TYPE_CHECKING:
    from .component import InjectLike
    from .fiber import Disposer, Fiber, FiberOptions

# Marks a missing entry, since `None` is a valid value.
_MISSING = object()

# Symbols whose value is a registry shared by the whole application, and its attribute on the root.
_REGISTRIES = {
    symbols.events: "_events",
    symbols.services: "_services",
    symbols.components: "_components",
}


class _ContextType(type):
    """Exposes the keys of a context on the class only.

    An attribute of the class itself would hide the service of the same name on
    its instances, such as `ctx.events`.
    """

    # Key of the root context: `ctx[Context.root]`.
    root = symbols.root
    # Key of the listener filter consulted during event dispatch.
    filter = symbols.filter
    # Key of the global event emitter. `Context.isolate` and `Context.intercept` are keys as well as methods.
    events = symbols.events
    # Key of the service registry: `ctx[Context.services]`.
    services = symbols.services
    # Key of the component registry: `ctx[Context.components]`.
    components = symbols.components


class Context(metaclass=_ContextType):
    """The context through which a component interacts with its environment.

    A service `foo` is accessed as `ctx.foo`, and a service `foo:bar` as `ctx["foo:bar"]`.

    A context belongs to the event loop, and hence to the thread, that first
    runs a component in it. Other threads access it through a `Portal`.
    """

    # `_proto` is the parent context, `_own` the properties defined on this
    # context, `_shadow` the def site if this context is a shadow, `_root` the
    # root context, `_fiber` the owner, and `_isolate` and `_intercept` the maps
    # of this context. The other slots are only set on the root context.
    __slots__ = (
        "_proto", "_own", "_shadow", "_root", "_fiber", "_isolate", "_intercept",
        "_events", "_services", "_components", "_loop", "_thread", "__weakref__",
    )  # fmt: skip

    def __init__(self) -> None:
        """Create a root context."""
        # Imported here since these modules depend on the context.
        from .component import ComponentRegistry
        from .events import EventEmitter, forward_internal
        from .fiber import Fiber
        from .reflect import ServiceRegistry

        # A root context has no parent.
        self._proto = None
        # Properties defined on this context.
        self._own = {}
        # Def site, only set on a shadow.
        self._shadow = None
        # Root of the application.
        self._root = self
        # Realm of each isolated service.
        self._isolate = ProtoDict()
        # Metadata of each intercepted service.
        self._intercept = ProtoDict()
        # Event loop that owns the application, once known.
        self._loop = None
        # Thread that owns the application, once known.
        self._thread = None
        # Root fiber.
        self._fiber = Fiber(self, None, {}, None)
        # Service registry shared by the application.
        self._services = ServiceRegistry(self)
        # Component registry shared by the application.
        self._components = ComponentRegistry(self)
        # Emitter of the global events.
        self._events = EventEmitter(self, register=forward_internal)
        self._services.namespace("std")
        # Built-in properties survive a restart of the root fiber.
        self._fiber._disposables.clear()

    @staticmethod
    def _is_member(name: str) -> bool:
        """Return whether `name` is a member of every context, and hence unavailable to services.

        Args:
            name: name of a property.
        """
        return name.startswith("_") or name in Context.__dict__

    @staticmethod
    def is_(value: Any) -> bool:
        """Test whether `value` is a context.

        Args:
            value: any object.
        """
        return isinstance(value, Context)

    @property
    def fiber(self) -> Fiber:
        """The fiber associated with this context."""
        return self._fiber

    # ----------------------------------------------------------------------
    # Derivation
    # ----------------------------------------------------------------------

    def _derive(self, meta: Mapping[Any, Any]) -> Context:
        """Create a child of this context, which must not be a shadow.

        Args:
            meta: own properties of the child.
        """
        # The child, which skips the initialization of a root context.
        child = object.__new__(Context)
        # Properties without a dedicated slot.
        own = dict(meta)
        _set_proto(child, self)
        _set_shadow(child, None)
        _set_root(child, self._root)
        _set_fiber(child, own.pop("fiber", self._fiber))
        _set_isolate(child, own.pop(symbols.isolate, self._isolate))
        _set_intercept(child, own.pop(symbols.intercept, self._intercept))
        _set_own(child, own)
        return child

    def _create_shadow(self, def_site: Context) -> Context:
        """Create a shadow of this use site.

        Args:
            def_site: context that governs service resolution.
        """
        # The shadow, which is otherwise identical to this context.
        shadow = self._derive({})
        shadow._shadow = def_site
        return shadow

    def extend(self, meta: Mapping[Any, Any] | None = None) -> Context:
        """Create a child context whose own properties shadow the inherited ones.

        Args:
            meta: own properties of the child, keyed by a name or a `Symbol`.
        """
        # Properties without the def site, which is not inherited.
        own = dict(meta or {})
        # Def site of the child, if it is used by a service method.
        def_site = own.pop(symbols.shadow, self._shadow)
        # The child without def site.
        child = get_use_site(self)._derive(own)
        return child if def_site is None else child._create_shadow(def_site)

    def isolate(self, name: str, label: Symbol | None = None) -> Context:
        """Create a child context with an isolated realm for service `name`.

        Passing the same `label` to separate calls joins their realms.

        Args:
            name: name of the isolated service.
            label: identity of the realm, which is unique if omitted.
        """
        # Isolation map of the child.
        isolate = ProtoDict(self._isolate)
        isolate[name] = label if label is not None else Symbol(name)
        return self.extend({symbols.isolate: isolate})

    def intercept(self, name: str, config: Any) -> Context:
        """Create a child context that adds interception metadata for service `name`.

        Args:
            name: name of the intercepted service.
            config: metadata, interpreted by the service.
        """
        # Interception map of the child.
        intercept = ProtoDict(self._intercept)
        intercept[name] = config
        return self.extend({symbols.intercept: intercept})

    # ----------------------------------------------------------------------
    # Property access
    # ----------------------------------------------------------------------

    def _lookup(self, key: Any) -> Any:
        """Find an own or inherited property, or return `_MISSING`.

        Args:
            key: name or `Symbol` of the property.
        """
        # Context being searched.
        ctx: Context | None = self
        while ctx is not None:
            if key in ctx._own:
                return ctx._own[key]
            ctx = ctx._proto
        return _MISSING

    def __getitem__(self, key: Any) -> Any:
        """Return the value of a `Symbol`, or access a service by its full name."""
        if isinstance(key, str):
            return self._access(key)
        # `Context.isolate` and `Context.intercept` are both methods and keys.
        if key is symbols.isolate or key is Context.isolate:
            return self._isolate
        if key is symbols.intercept or key is Context.intercept:
            return self._intercept
        if key is symbols.shadow:
            return self._shadow
        if key is symbols.root:
            return self._root
        if key in _REGISTRIES:
            # Registry shared by the application.
            registry = getattr(self._root, _REGISTRIES[key])
            return create_traceable(self, registry, get_tracker(registry))
        # Value of a custom symbol.
        value = self._lookup(key)
        return None if value is _MISSING else value

    def __setitem__(self, key: Any, value: Any) -> None:
        """Define a property keyed by a `Symbol`, or assign a service by its full name."""
        if isinstance(key, str):
            self._assign(key, value)
        else:
            self._own[key] = value

    def __delitem__(self, key: Any) -> None:
        """Delete a property defined on this context."""
        del self._own[key]

    def __getattr__(self, name: str) -> Any:
        """Access a service; called only if `name` is not a member of `Context`."""
        if name.startswith("_"):
            raise AttributeError(f"'Context' object has no attribute {name!r}")
        return self._access(name)

    def __setattr__(self, name: str, value: Any) -> None:
        """Assign a service, or an internal slot."""
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        elif self._is_member(name):
            raise AttributeError(f'property "{name}" is already declared as a member of Context')
        else:
            self._assign(name, value)

    def __contains__(self, name: Any) -> bool:
        """Return whether `name` is defined or declared, without checking access."""
        return (
            self._lookup(name) is not _MISSING
            or name in self._root._services.props
            or (isinstance(name, str) and not name.startswith("_") and self._is_member(name))
        )

    def _access(self, name: str, receiver: Any = None) -> Any:
        """Resolve a property on behalf of this context.

        Args:
            name: full name of the property.
            receiver: traced object through which an associated property is read.
        """
        # Property defined with `extend()`, or assigned on the root context.
        value = self._lookup(name)
        if value is not _MISSING:
            return get_traceable(self, value)
        # Service used before by the component that owns this context.
        kept = self._fiber._views.get(name)
        if kept is not None and self is self._fiber.ctx:
            # The implementation and its view, which are compared with the current state.
            impl, view = kept
            if self._root._services._is_held(self._fiber, name, impl) and unwrap(view) is impl.value:
                return view
        # Error raised if the access is rejected.
        error = AttributeError(f'cannot get property "{name}" without inject')
        return self._root._services._read(self, name, receiver, error)

    def _assign(self, name: str, value: Any, receiver: Any = None) -> None:
        """Assign a property on behalf of this context.

        Args:
            name: full name of the property.
            value: new value.
            receiver: traced object through which an associated property is written.
        """
        # Error raised if the access is rejected.
        error = AttributeError(f'cannot set property "{name}" without provide')
        self._root._services._write(self, name, value, receiver, error)

    def __repr__(self) -> str:
        """Identify the context by the name of its fiber."""
        return f"Context <{self._fiber.name}>"

    # ----------------------------------------------------------------------
    # Event loop
    # ----------------------------------------------------------------------

    def _check_thread(self) -> None:
        """Raise if the calling thread does not own the application."""
        # The root context, which holds the owner.
        root = self._root
        if root._loop is None or root._loop.is_closed() or root._thread == threading.get_ident():
            return
        raise RuntimeError("the context belongs to another thread, use a Portal to access it")

    def _get_loop(self) -> asyncio.AbstractEventLoop:
        """Return the running event loop, which becomes the owner of the application."""
        try:
            # The loop of the calling thread.
            loop = asyncio.get_running_loop()
        except RuntimeError:
            raise RuntimeError("a running event loop is required, use a Portal in synchronous code") from None
        # The root context, which holds the owner.
        root = self._root
        if root._loop is not loop:
            if root._loop is not None and not root._loop.is_closed():
                raise RuntimeError("the context belongs to another event loop, use a Portal to access it")
            root._loop = loop
            root._thread = threading.get_ident()
        return loop

    # ----------------------------------------------------------------------
    # Members mixed in from the fiber and the registries
    # ----------------------------------------------------------------------

    def effect(self, setup: Callable[[], Any], label: str | None = None) -> Disposer:
        """Register a revertible effect, see `Fiber.effect()`.

        Args:
            setup: applies the effect and returns or yields its disposers.
            label: diagnostic label.
        """
        return self._fiber.effect(setup, label)

    def get(self, name: str) -> Any:
        """Get a service without requiring `inject`, see `ServiceRegistry.get()`.

        Args:
            name: name of the service.
        """
        return self[symbols.services].get(name)

    def set(self, name: str, value: Any) -> bool:
        """Replace the value of a provided service, see `ServiceRegistry.set()`.

        Args:
            name: name of the service.
            value: new value.
        """
        return self[symbols.services].set(name, value)

    def provide(self, name: str, value: Any = None, check: Callable[[Any], bool] | None = None) -> Disposer:
        """Register a service, see `ServiceRegistry.provide()`.

        Args:
            name: name of the service.
            value: implementation of the service.
            check: optional availability predicate.
        """
        return self[symbols.services].provide(name, value, check)

    def inject(self, deps: InjectLike, callback: Callable[..., Any]) -> Fiber:
        """Run `callback` while services are available, see `ComponentRegistry.inject()`.

        Args:
            deps: required services.
            callback: function component.
        """
        return self[symbols.components].inject(deps, callback)

    def use(self, component: Any, config: Any = None, options: FiberOptions | None = None) -> Fiber:
        """Instantiate a component, see `ComponentRegistry.use()`.

        Args:
            component: function, class, or object with an `apply` function.
            config: raw configuration.
            options: lifecycle hooks.
        """
        return self[symbols.components].use(component, config, options)

    def plugin(self, component: Any, config: Any = None, options: FiberOptions | None = None) -> Fiber:
        """Alias of `use()`, kept for compatibility with earlier versions of Cordis.

        Args:
            component: function, class, or object with an `apply` function.
            config: raw configuration.
            options: lifecycle hooks.
        """
        return self.use(component, config, options)

    def on(self, name: Any, listener: Callable[..., Any], *, prepend: bool = False, global_: bool = False) -> Disposer:
        """Register a listener of a global event, see `EventEmitter.on()`.

        Args:
            name: name of the event.
            listener: function called with the arguments of the event.
            prepend: whether to run before the existing listeners.
            global_: whether to ignore the filter of the event target.
        """
        return self[symbols.events].on(name, listener, prepend=prepend, global_=global_)

    def once(self, name: Any, listener: Callable[..., Any], *, prepend: bool = False, global_: bool = False) -> Disposer:
        """Register a listener that runs once, see `EventEmitter.once()`.

        Args:
            name: name of the event.
            listener: function called with the arguments of the event.
            prepend: whether to run before the existing listeners.
            global_: whether to ignore the filter of the event target.
        """
        return self[symbols.events].once(name, listener, prepend=prepend, global_=global_)

    def emit(self, *args: Any) -> None:
        """Dispatch a global event to every listener, see `EventEmitter.emit()`.

        Args:
            args: optional event target, event name, and arguments.
        """
        self._root._events.emit(*args)

    async def parallel(self, *args: Any) -> None:
        """Dispatch a global event concurrently, see `EventEmitter.emit_async()`.

        Args:
            args: optional event target, event name, and arguments.
        """
        await self._root._events.emit_async(*args)

    def bail(self, *args: Any) -> Any:
        """Dispatch a global event until a listener decides, see `EventEmitter.bail()`.

        Args:
            args: optional event target, event name, and arguments.
        """
        return self._root._events.bail(*args)

    async def serial(self, *args: Any) -> Any:
        """Dispatch a global event in order, see `EventEmitter.bail_async()`.

        Args:
            args: optional event target, event name, and arguments.
        """
        return await self._root._events.bail_async(*args)

    def waterfall(self, *args: Any) -> Any:
        """Dispatch a global event as a chain, see `EventEmitter.cascade()`.

        Args:
            args: optional event target, event name, arguments, and the innermost callback.
        """
        return self._root._events.cascade(*args)


# Direct writers of the slots, which bypass `Context.__setattr__`.
_set_proto, _set_shadow = Context._proto.__set__, Context._shadow.__set__  # type: ignore[attr-defined]
_set_root, _set_fiber = Context._root.__set__, Context._fiber.__set__  # type: ignore[attr-defined]
_set_isolate, _set_intercept = Context._isolate.__set__, Context._intercept.__set__  # type: ignore[attr-defined]
_set_own = Context._own.__set__  # type: ignore[attr-defined]
