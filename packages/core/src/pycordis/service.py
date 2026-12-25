"""Services, ported from upstream `packages/core/src/service.ts`."""

from __future__ import annotations

import copy  # derives a service
from typing import TYPE_CHECKING, Any

from .reflect import locate
from .utils import Tracker, symbols, unwrap

if TYPE_CHECKING:
    from .context import Context


class Service:
    """Base class of the services registered on a context.

    A subclass is a class component. Within its methods, `self.ctx` is the
    context of the caller, so an effect registered by a method is reverted
    together with the caller, while services are resolved with the declarations
    of the service itself.

    Optional hooks of a subclass:

    - `__cordis_init__()`: effect run after construction;
    - `__cordis_check__()`: whether the service is available to the accessing dependent;
    - `__cordis_merge_intercept__(*values)`: merges interception metadata.

    A callable service defines `__call__`, which replaces upstream `Service.invoke`.
    """

    # Describes how an object that is not a service is traced.
    Tracker = Tracker
    # Names of the hooks, for code that refers to them dynamically.
    init = symbols.init
    check = symbols.check
    extend = symbols.extend
    tracker = symbols.tracker
    merge_intercept = symbols.merge_intercept
    resolve_intercept = symbols.resolve_intercept

    def __init__(self, ctx: Context, name: str) -> None:
        """Register this instance as service `name`.

        Args:
            ctx: context associated with this instance.
            name: name of the service.
        """
        self.ctx = ctx
        self.name = name
        # Members `name:key` are exposed as attributes `key`.
        self.__cordis_tracker__ = Tracker(associate=name, property="ctx")
        ctx.provide(name, self, getattr(type(self), symbols.check, None))

    def __cordis_filter__(self, ctx: Context) -> bool:
        """Accept the listeners in the same realm when this service is an event target.

        Args:
            ctx: context that owns a listener.
        """
        return ctx._isolate.get(self.name) is self.ctx._isolate.get(self.name)

    def __cordis_extend__(self, **props: Any) -> Any:
        """Derive an instance from this service that keeps the current caller.

        Unlike upstream, later changes of this service do not affect the derived one.

        Args:
            props: attributes of the derived instance.
        """
        # The derived instance, which is not registered as a service.
        derived = copy.copy(unwrap(self))
        derived.ctx = self.ctx
        for name, value in props.items():
            setattr(derived, name, value)
        return derived

    def __cordis_merge_intercept__(self, *values: Any) -> Any:
        """Merge interception metadata.

        Args:
            values: metadata from the lowest to the highest precedence.
        """
        # Merged entries.
        result: dict[str, Any] = {}
        for value in values:
            result.update(value)
        return result

    def __cordis_resolve_intercept__(self) -> Any:
        """Resolve the interception metadata of the current caller.

        It combines the `inject` metadata of the declaring fiber with the
        entries added by `Context.intercept()`.
        """
        # Metadata from the outermost to the innermost context.
        values = [level.own[self.name] for level in self.ctx._intercept.chain() if level.has_own(self.name)]
        values.reverse()
        # Fiber that admits the access.
        location = locate(getattr(self, symbols.caller, None) or self.ctx, self.name)
        if location is not None and location.fiber is not None:
            # Metadata of the dependency declaration.
            value = location.fiber.inject.get(self.name)
            if value is not None:
                values.insert(0, value)
        return self.__cordis_merge_intercept__(*values)
