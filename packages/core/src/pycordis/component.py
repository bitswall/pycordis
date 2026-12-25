"""Components, ported from upstream `packages/core/src/component.ts`."""

from __future__ import annotations

import inspect  # inspects the parameters of a component
import logging  # reports errors that nobody listens to
import types  # recognizes bound methods
import weakref  # aliases do not keep functions alive
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Union

from .events import EventEmitter
from .utils import CAUGHT, Tracker, build_stack, is_pending, spawn

if TYPE_CHECKING:
    from .context import Context
    from .fiber import Fiber, FiberOptions

# Receives the errors of an application without `error` listener.
logger = logging.getLogger("pycordis")

# Attribute of a method decorated with `Inject`, holding its dependencies.
INJECT_ATTRIBUTE = "__cordis_inject__"


class Inject:
    """Decorator declaring a required service on a class component or one of its methods.

    - On a class, it adds the service to `inject`, together with the inherited ones.
    - On a method, it runs the method with `ctx.inject()` while the declared services are available.
    """

    def __init__(self, name: str, config: Any = None) -> None:
        """Declare a dependency.

        Args:
            name: name of the required service.
            config: interception metadata passed to the service.
        """
        self.name = name
        self.config = config

    def __call__(self, value: Any) -> Any:
        """Decorate a class or a function.

        Args:
            value: class or method to decorate.
        """
        if isinstance(value, type):
            # The inherited declaration is merged into the own one of the class.
            value.inject = {**Inject.resolve(getattr(value, "inject", None)), self.name: self.config}
        elif inspect.isfunction(value):
            # Dependencies declared by all decorators of the method.
            deps = value.__dict__.setdefault(INJECT_ATTRIBUTE, {})
            deps[self.name] = self.config
        else:
            raise TypeError("@Inject() can only be used on class or class methods")
        return value

    @staticmethod
    def resolve(inject: InjectLike) -> dict[str, Any]:
        """Normalize a declaration into a map from service names to interception metadata.

        Args:
            inject: one name, an iterable of names, a map, or `None`.
        """
        if inject is None:
            return {}
        if isinstance(inject, str):
            return {inject: None}
        if isinstance(inject, Mapping):
            return dict(inject)
        return dict.fromkeys(inject)


# Accepted forms of a dependency declaration.
InjectLike = Union[None, str, Iterable[str], Mapping[str, Any]]


@dataclass(slots=True, eq=False)
class Component:
    """An object component.

    A component is a function, a class, or any object with an `apply` function,
    such as a module or an instance of this class. All of them are called with
    `(ctx, config)`, or with `(ctx)` if they do not accept a config, and may
    have the attributes below except `apply`.

    A function may return or yield disposers, which revert it on unload. A class
    defines `__cordis_init__()` for the same purpose.
    """

    # Function that runs the component.
    apply: Callable[..., Any]
    # Name used for diagnostics.
    name: str | None = None
    # Services required before the component activates.
    inject: InjectLike = None
    # Validator applied to the configuration, see `StandardSchema`.
    Config: Any = None

    @staticmethod
    def define(
        apply: Callable[..., Any], *, name: str | None = None, inject: InjectLike = None, Config: Any = None
    ) -> Component:
        """Create an object component from a function.

        Args:
            apply: function that runs the component.
            name: name used for diagnostics.
            inject: required services.
            Config: validator of the configuration.
        """
        return Component(apply, name, inject, Config)


@dataclass(slots=True, eq=False)
class Runtime:
    """Shared record of the fibers of a registered component."""

    # Function or class that runs the component, which identifies this record.
    callback: Callable[..., Any]
    # Display name.
    name: str | None
    # Validator applied to the configuration of each fiber.
    Config: Any
    # Whether the callback accepts a config.
    accepts_config: bool
    # Whether the config may be omitted.
    optional_config: bool
    # The component as it was registered, which may be a module or another object around the callback.
    component: Any
    # Registered fibers, in order.
    fibers: dict[Fiber, None] = field(default_factory=dict)

    def call(self, ctx: Context, config: Any) -> Any:
        """Run the callback.

        A missing config does not override the default value of the parameter.

        Args:
            ctx: context of the fiber.
            config: validated configuration.
        """
        if not self.accepts_config or (config is None and self.optional_config):
            return self.callback(ctx)
        return self.callback(ctx, config)


def _inspect_config(callback: Callable[..., Any]) -> tuple[bool, bool]:
    """Return whether `callback` accepts a config after the context, and whether it is optional.

    Args:
        callback: function or class of a component.
    """
    try:
        # Declared parameters.
        signature = inspect.signature(callback)
    except (TypeError, ValueError):
        return True, False

    def accepts(*args: None) -> bool:
        """Return whether the callback accepts this number of arguments."""
        try:
            signature.bind(*args)
            return True
        except TypeError:
            return False

    # Whether the callback can be called with the context only.
    optional = accepts(None)
    # If neither form is accepted, the call with a config reports the regular error.
    return accepts(None, None) or not optional, optional


def _get_name(component: Any) -> str | None:
    """Return the display name of a component.

    Args:
        component: any component.
    """
    # Explicit name, unless it is something else such as a property of a class.
    name = getattr(component, "name", None)
    if not isinstance(name, str) and callable(component):
        name = getattr(component, "__name__", None)
    return name if isinstance(name, str) and name not in ("apply", "<lambda>") else None


class ComponentRegistry:
    """Component registry, accessed as `ctx[Context.components]`.

    Its events are dispatched with `emit`, and their listeners must not change
    the state of the fiber:

    - `fiber(fiber)`: a fiber was registered, or removed on disposal;
    - `replace(fiber)`: a fiber was reassigned by `replace()`;
    - `status(fiber, old_state)`: the state of a fiber changed;
    - `error(fiber, error)`: an error occurred that cannot be raised to a
      caller. Without any listener, it is logged to the `pycordis` logger.
    """

    # The registry acts on behalf of the accessing context.
    __cordis_tracker__ = Tracker(property="ctx", no_shadow=True)

    def __init__(self, ctx: Context) -> None:
        """Create the registry of an application.

        Args:
            ctx: root context.
        """
        self.ctx = ctx
        # Identifier of the latest fiber.
        self._counter = 0
        # Records of the registered components.
        self._internal: dict[Callable[..., Any], Runtime] = {}
        # Replacements of functions and classes.
        self._aliases: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()
        # Replacements of bound methods, which are created on each access.
        self._method_aliases: dict[Any, Any] = {}
        # Emitter of the events of this registry.
        self._events = EventEmitter(ctx, label="ctx[Context.components]")

    def _report_error(self, fiber: Fiber, error: BaseException) -> None:
        """Dispatch the `error` event, dropping the errors of its listeners.

        Args:
            fiber: fiber in which the error occurred.
            error: the error.
        """
        # Listeners of the event.
        _, hooks, _ = self._events._resolve(("error",))
        if not hooks:
            logger.error("unhandled error in component <%s>", fiber.name, exc_info=error)
        for hook in hooks:
            if hook.removed:
                continue
            try:
                # Result of the listener, whose failure is dropped as well.
                result = hook.callback(fiber, error)
                if is_pending(result):
                    spawn(result).add_done_callback(lambda task: task.cancelled() or task.exception())
            except CAUGHT:
                pass

    def _allocate_id(self) -> int:
        """Return a new fiber identifier."""
        self._counter += 1
        return self._counter

    def resolve(self, component: Any) -> Callable[..., Any] | None:
        """Return the function or class identifying `component`, or `None` if it is invalid.

        Args:
            component: any object.
        """
        if callable(component):
            return component
        # The attribute is read defensively, since it may be computed.
        try:
            # Function that runs the component.
            apply = getattr(component, "apply", None)
        except Exception:
            return None
        return apply if callable(apply) else None

    def _aliases_of(self, key: Callable[..., Any]) -> Any:
        """Return the table that holds the replacement of `key`.

        Args:
            key: function identifying a component.
        """
        try:
            weakref.ref(key)
        except TypeError:
            return self._method_aliases
        return self._method_aliases if isinstance(key, types.MethodType) else self._aliases

    def _forward(self, component: Any) -> tuple[Callable[..., Any], Any] | None:
        """Follow the replacements of a component.

        Args:
            component: any object.

        Returns:
            the identifying function and the component itself, or `None` if it is invalid.
        """
        # Function identifying the component.
        key = self.resolve(component)
        while key is not None:
            # Replacement of the component.
            following = self._aliases_of(key).get(key)
            if following is None:
                return key, component
            component = following
            key = self.resolve(following)
        return None

    def _require(self, component: Any) -> tuple[Callable[..., Any], Any]:
        """Like `_forward()`, raising for an invalid component.

        Args:
            component: any object.
        """
        # Identifying function and component.
        result = self._forward(component)
        if result is None:
            raise TypeError(
                'invalid component, expect function or object with an "apply" method, '
                f"received {type(component).__name__}"
            )
        return result

    def _create(self, callback: Callable[..., Any], component: Any) -> Runtime:
        """Create the record of a component.

        Args:
            callback: function identifying the component.
            component: the component.
        """
        # The new record.
        runtime = Runtime(callback, _get_name(component), getattr(component, "Config", None), *_inspect_config(callback), component)
        self._internal[callback] = runtime
        return runtime

    def get(self, component: Any) -> Runtime | None:
        """Return the record of a component, following its replacements.

        Args:
            component: any component.
        """
        # Identifying function and component.
        result = self._forward(component)
        return self._internal.get(result[0]) if result else None

    def has(self, component: Any) -> bool:
        """Return whether a component, or its replacement, is registered.

        Args:
            component: any component.
        """
        return self.get(component) is not None

    def _unregister(self, runtime: Runtime) -> None:
        """Remove the record of a component without fibers.

        Args:
            runtime: record to remove.
        """
        self._internal.pop(runtime.callback, None)

    def replace(self, old_component: Any, new_component: Any) -> list[Fiber]:
        """Replace a component in place.

        Its fibers restart under the new component, and later uses of the old
        component are redirected.

        Args:
            old_component: component to replace.
            new_component: its replacement.

        Returns:
            the fibers that were reassigned.
        """
        # Function currently identifying the old component.
        old_key, _ = self._require(old_component)
        # Function identifying the new component, without following replacements.
        key = self.resolve(new_component)
        if key is None:
            self._require(new_component)
            raise AssertionError("unreachable")
        # The new component is an implementation of its own again.
        self._aliases_of(key).pop(key, None)
        # Records of both components.
        runtime, target = self._internal.get(old_key), self._internal.get(key)
        if old_key != key:
            self._internal.pop(old_key, None)
            self._aliases_of(old_key)[old_key] = new_component
        # Fibers to reassign.
        fibers = list(runtime.fibers) if runtime else []
        if not fibers:
            return fibers
        if target is None:
            target = self._create(key, new_component)
        for fiber in fibers:
            fiber._replace(target, Inject.resolve(getattr(new_component, "inject", None)))
        return fibers

    def keys(self) -> list[Callable[..., Any]]:
        """Return the identifying functions of the registered components."""
        return list(self._internal)

    def values(self) -> list[Runtime]:
        """Return the records of the registered components."""
        return list(self._internal.values())

    def entries(self) -> list[tuple[Callable[..., Any], Runtime]]:
        """Return the identifying functions together with their records."""
        return list(self._internal.items())

    def inject(self, deps: InjectLike, callback: Callable[..., Any]) -> Fiber:
        """Run `callback` as a child component while all services in `deps` are available.

        Args:
            deps: required services.
            callback: function component.
        """
        return self.use(Component(callback, _get_name(callback), deps))

    def use(self, component: Any, config: Any = None, options: FiberOptions | None = None) -> Fiber:
        """Instantiate a component in the current context.

        Awaiting the returned fiber waits until it settles.

        Args:
            component: function, class, or object with an `apply` function.
            config: raw configuration.
            options: lifecycle hooks.
        """
        from .fiber import Fiber

        # Identifying function, and component after replacements.
        callback, target = self._require(component)
        # Parent context.
        ctx = self.ctx
        ctx._get_loop()
        ctx.fiber.assert_live()
        # The registry itself, independent of the accessing context.
        registry = ctx._root._components
        # Record shared by the fibers of the component.
        runtime = registry._internal.get(callback) or registry._create(callback, target)
        return Fiber(ctx, config, Inject.resolve(getattr(target, "inject", None)), runtime, options, build_stack())


EventEmitter.mixin(ComponentRegistry, "_events", ["on"])
