"""Declarations of components, ported from upstream `packages/spec/src/index.ts`."""

from __future__ import annotations

import asyncio  # future of a rejected update
import json  # quotes the names of realms
import os
import re  # recognizes names that need no quotes
from collections.abc import Awaitable, Iterator, Sequence
from pathlib import Path
from typing import Any

from pycordis import Component, Context, Fiber, FiberError, FiberOptions, FiberState, Inject, Result, Snapshot, Symbol, symbols
from pycordis.utils import DONE, ProtoDict, spawn

from .expression import PyExpr, RawValue, deep_equal, interpolate
from .runtime import SpecRuntime, call_host, logger

# Keys of a declaration.
KEYS = ("id", "name", "config", "disabled", "intercept", "inject", "isolate")


class SpecHost:
    """Container of declarations, provided to its descendants as `ctx[Spec.host_key]`.

    The methods do nothing by default, and are overridden as needed.
    """

    def __init__(self, ctx: Context, base_dir: str | os.PathLike[str] | None = None) -> None:
        """Create a host.

        Args:
            ctx: context of the container.
            base_dir: directory of relative component names, by default the working directory.
        """
        self.ctx = ctx
        self.base_dir = Path(base_dir) if base_dir is not None else Path.cwd()

    def locate(self, spec: Spec, path: Sequence[Any]) -> str | None:
        """Return where a value is written, such as `cordis.yml:3:5`.

        Args:
            spec: declaration containing the value.
            path: keys leading to the value.
        """
        return None

    def report(self, type: str, fiber: Fiber, spec: Spec) -> None:
        """Observe a lifecycle step of a component.

        Args:
            type: `apply`, `reload` or `unload`.
            fiber: fiber of the component.
            spec: declaration of the component.
        """

    def commit(self, spec: Spec, patch: dict[str, Any]) -> None:
        """Persist a change made by a component to its own declaration.

        Args:
            spec: changed declaration.
            patch: `{"config": ...}` for an update, or `{"disabled": True}` for a disposal.
        """

    def attach(self, spec: Spec) -> None:
        """Register a new declaration.

        Args:
            spec: the declaration.
        """

    def detach(self, spec: Spec, task: Awaitable[Any]) -> None:
        """Observe that a declaration is unloading.

        Args:
            spec: the declaration.
            task: settles once the component has unloaded.
        """


def validate_spec_config(value: Any) -> list[dict[str, Any]]:
    """Return the issues of a declaration, each with a `message` and a `path`.

    Args:
        value: declaration to check.
    """
    if not isinstance(value, dict):
        return [{"message": "spec must be an object", "path": ()}]
    # Problems found so far.
    issues: list[dict[str, Any]] = []

    def check(key: str, expected: str, valid: Any, required: bool = False) -> None:
        """Check one field.

        Args:
            key: name of the field.
            expected: description of the valid values.
            valid: returns whether a value is valid.
            required: whether the field must be present.
        """
        # Value of the field.
        field = value.get(key)
        if field is None:
            if required:
                issues.append({"message": f"{key} is required", "path": (key,)})
        elif not valid(field):
            issues.append({"message": f"{key} must be {expected}", "path": (key,)})

    check("id", "a non-empty string", lambda field: isinstance(field, str) and field)
    check("name", "a string", lambda field: isinstance(field, str), required=True)
    check("disabled", "a boolean", lambda field: isinstance(field, (bool, PyExpr)))
    check("intercept", "an object", lambda field: isinstance(field, (dict, PyExpr, RawValue)))
    check("inject", "an array or an object", lambda field: isinstance(field, (list, dict, PyExpr, RawValue)))
    check("isolate", "an object", lambda field: isinstance(field, dict))
    if isinstance(value.get("inject"), list):
        for index, name in enumerate(value["inject"]):
            if not isinstance(name, str):
                issues.append({"message": f"inject.{index} must be a string", "path": ("inject", index)})
    if isinstance(value.get("isolate"), dict):
        for name, label in value["isolate"].items():
            if label is not True and not isinstance(label, str):
                issues.append({"message": f"isolate.{name} must be true or a string", "path": ("isolate", name)})
    # A misspelled key would otherwise be ignored silently.
    issues += [{"message": f'unknown key "{key}"', "path": (key,)} for key in value if key not in KEYS]
    return issues


class SpecSchema:
    """Validator of a declaration."""

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate a declaration, and copy it since a write-back changes it.

        Args:
            value: raw declaration.
        """
        # Problems of the declaration.
        issues = validate_spec_config(value)
        return Result(issues=issues) if issues else Result(dict(value))


def _within(table: ProtoDict | None, boundary: ProtoDict, name: str) -> bool:
    """Return whether an isolation map resolves a name through another one.

    Args:
        table: map at which the resolution starts.
        boundary: map that may be reached.
        name: name of a service.
    """
    while table is not None:
        if table is boundary:
            return True
        if table.has_own(name):
            return False
        table = table.parent
    return False


class Spec:
    """Realizes the declaration of a component within the lifecycle of its own fiber.

    `await spec` waits until the declaration settles. The result is the instance
    of a class component, or `None`; the error of a failed declaration is raised.
    The nearest instance is available to components as the service `spec`.
    """

    # Key of the nearest declaration of a context.
    key = Symbol.for_("cordis.spec")
    # Key of the nearest container of a context.
    host_key = Symbol.for_("cordis.spec.host")
    # Validator of the declaration.
    Config = SpecSchema

    def __init__(self, ctx: Context, config: dict[str, Any]) -> None:
        """Realize a declaration.

        Args:
            ctx: context of the spec fiber.
            config: the declaration.
        """
        # Container of the declaration.
        host = ctx[Spec.host_key]
        if host is None:
            raise TypeError("spec host is not available on the context")
        self.host: SpecHost = host
        self.config = config
        # Realms of the services isolated with `true`.
        self._realm: dict[str, Symbol] = {}
        # Realm in which this instance provides itself.
        self._spec_realm = Symbol("spec")
        # Isolation boundary of the declaration, which is changed in place.
        isolate = ProtoDict(ctx[Context.isolate])
        isolate["spec"] = self._spec_realm
        # Context of the declaration.
        self.ctx = ctx.extend({symbols.isolate: isolate})
        # Evaluated `inject`, or `None` before the start and after a failure.
        self._inject: dict[str, Any] | None = None
        # Current runtime; with an outer fiber, it exists while that fiber is running.
        self._runtime: SpecRuntime | None = None
        # Fiber that declares the services of `inject`, if there are any.
        self._outer_fiber: Fiber | None = None
        # Fiber of the component, kept until it has unloaded.
        self._inner_fiber: Fiber | None = None
        # Error of `inject`.
        self._failure: BaseException | None = None

        def setup() -> Iterator[Any]:
            """Provide this instance; it is withdrawn after the component has unloaded."""
            yield self.ctx.provide("spec", self)
            ctx[Spec.key] = self
            # Before the first evaluation, whose errors the host may locate.
            call_host(host.attach, self)
            yield dispose

        def dispose() -> Any:
            """Stop the component."""
            if not self.is_disposed:
                del ctx[Spec.key]
            self._failure = None
            self._stop()
            # Settles once the component has unloaded.
            task = DONE if self._inner_fiber is None else spawn(self._inner_fiber.settle())
            call_host(host.detach, self, task)
            return task

        ctx.effect(setup, "spec")
        ctx.fiber.on("update", lambda config, next: self._update(config))
        self._update_isolate()
        self._update(config)

    @staticmethod
    def realm(name: str, label: str) -> Symbol:
        """Return the realm shared by all declarations that isolate a service under the same label.

        Args:
            name: name of the service.
            label: name of the realm.
        """
        # Names with special characters are quoted, so that different pairs never collide.
        quoted = [text if re.fullmatch(r"\w*", text) else json.dumps(text) for text in (name, label)]
        return Symbol.for_(f"cordis.isolate.{quoted[0]}@{quoted[1]}")

    @property
    def id(self) -> str | None:
        """Identifier of the declaration."""
        return self.config.get("id")

    @property
    def label(self) -> str:
        """Identifier of the declaration, or the name of its component."""
        return self.id or self.config["name"]

    @property
    def is_disposed(self) -> bool:
        """Whether the disposal of this declaration has started."""
        return self.ctx[Spec.key] is not self

    @property
    def fiber(self) -> Fiber | None:
        """Fiber of the component, or `None` if no component is running."""
        # Fiber that may have unloaded.
        fiber = self._inner_fiber
        return None if fiber is None or fiber.state is FiberState.DISPOSED else fiber

    @property
    def state(self) -> FiberState | None:
        """Lifecycle state of this declaration, see `snapshot`."""
        # Current snapshot.
        snapshot = self.snapshot
        return None if snapshot is None else snapshot.state

    @property
    def snapshot(self) -> Snapshot | None:
        """Lifecycle state of the first stage that is not active, or `None` if no component is running.

        The stages are, from the outermost one: the spec fiber, a component that
        is unloading, `inject`, the other expressions, the import, and the component.
        """
        if self.ctx.fiber.state is not FiberState.ACTIVE:
            return self.ctx.fiber.snapshot
        # Component that is running or unloading.
        inner = self.fiber
        if inner is not None and inner.is_disposed:
            return inner.snapshot
        if self._failure is not None:
            return Snapshot(FiberState.FAILED, reason=self._failure)
        # Fiber that declares the services of `inject`.
        outer = self._outer_fiber
        if outer is not None and outer.state is not FiberState.ACTIVE:
            return outer.snapshot
        # Runtime of the declaration.
        runtime = self._runtime
        if runtime is not None and runtime._failure is not None:
            return Snapshot(FiberState.FAILED, reason=runtime._failure)
        if runtime is not None and runtime._import_task is not None:
            return Snapshot(FiberState.LOADING)
        return None if inner is None else inner.snapshot

    @property
    def inertia(self) -> Awaitable[Any] | None:
        """Awaitable of the pending work of this declaration, or `None` when it is settled."""
        if self.ctx.fiber.inertia is not None:
            return self.ctx.fiber.inertia
        if self._outer_fiber is not None and self._outer_fiber.inertia is not None:
            return self._outer_fiber.inertia
        if self._inner_fiber is not None and self._inner_fiber.inertia is not None:
            return self._inner_fiber.inertia
        return None if self._runtime is None else self._runtime._pending()

    async def _wait(self) -> Any:
        """Implement `await spec`."""
        while (inertia := self.inertia) is not None:
            await inertia
        # Settled state.
        snapshot = self.snapshot
        if snapshot is not None and snapshot.state is FiberState.FAILED and snapshot.reason is not None:
            raise snapshot.reason
        return snapshot.value if snapshot is not None and snapshot.state is FiberState.ACTIVE else None

    def __await__(self) -> Iterator[Any]:
        """Wait until the declaration settles."""
        return self._wait().__await__()

    def update(self, config: dict[str, Any]) -> asyncio.Future[None]:
        """Replace the declaration.

        Args:
            config: new declaration.

        Returns:
            a future that settles when the declaration is accepted or rejected.
        """
        if not self.is_disposed:
            return self.ctx.fiber.update(config)
        # Rejected result, which may be ignored by the caller.
        future = asyncio.get_running_loop().create_future()
        future.set_exception(FiberError("DISPOSED"))
        future.exception()
        return future

    def retry(self) -> bool:
        """Try to load the component again if its import or an expression has failed.

        Returns:
            whether there was such a failure.
        """
        # Runtime of the declaration.
        runtime = self._runtime
        if self.is_disposed or runtime is None or runtime._failure is None:
            return False
        runtime.update(self.config)
        return True

    # ----------------------------------------------------------------------
    # Diagnostics
    # ----------------------------------------------------------------------

    def _locate(self, path: Sequence[Any]) -> str | None:
        """Return where a value of this declaration is written, if known.

        Args:
            path: keys leading to the value.
        """
        try:
            return self.host.locate(self, path)
        except Exception as error:
            logger.error("error in a spec host", exc_info=error)
            return None

    def _get_stack(self) -> list[str]:
        """Describe this declaration, followed by the declarations that contain it."""
        # Where the declaration is written, if known.
        location = self._locate(())
        # Describes the containing declarations.
        outer = self.ctx.fiber.options.get_stack
        return ([f"{self.label} ({location})"] if location else []) + (outer() if outer is not None else [])

    def _report(self, error: BaseException) -> None:
        """Log an error of the declaration.

        Args:
            error: the error.
        """
        logger.error("cannot load %s", self.label, exc_info=error)

    # ----------------------------------------------------------------------
    # Reconciliation
    # ----------------------------------------------------------------------

    def _update(self, next: dict[str, Any]) -> None:
        """Reconcile with a new declaration.

        Args:
            next: the new declaration.
        """
        # Declaration realized so far.
        prev, self.config = self.config, next
        self._failure = None

        # step 1: isolate, before anything that evaluates or creates a fiber
        if not deep_equal(next.get("isolate"), prev.get("isolate")):
            self._update_isolate()

        # step 2: a literal `disabled: true` needs no service
        if next.get("disabled") is True:
            self._stop()
            self._inject = None
            return

        # step 3: only a transition between empty and non-empty dependencies changes the context
        outer = self._outer_fiber
        if self._inject is None or not deep_equal(next.get("inject"), prev.get("inject")):
            # Whether there is something to update in place.
            initialized = self._inject is not None
            self._resolve_inject(next.get("inject"))
            if not initialized or self._inject is None or (outer is None) is bool(self._inject):
                self._stop()
                if self._inject is not None:
                    self._start()
                return
            if outer is not None:
                # An unfinished load could evaluate the new declaration with its old services.
                loading = outer.state is FiberState.LOADING
                outer.set_inject(self._inject)
                if loading:
                    outer.restart()
                    return

        # step 4: the rest; a runtime that is created later reads `self.config`
        if outer is not None and (outer.is_disposed or not outer.is_live):
            return
        if self._runtime is not None:
            self._runtime.update(next)

    def _resolve_inject(self, inject: Any) -> None:
        """Evaluate `inject`.

        Args:
            inject: a list, a map, an expression, or `None`.
        """
        try:
            # Evaluated dependencies.
            value = interpolate(self.ctx, inject, ("inject",), self._locate)
            if value is not None and not isinstance(value, (list, tuple, dict)):
                raise TypeError("inject must evaluate to an array or an object")
            self._inject = Inject.resolve(value)
        except Exception as error:
            self._report(error)
            self._failure = error
            self._inject = None

    def _start(self) -> None:
        """Create the runtime, within an outer fiber if there are dependencies."""
        if not self._inject:
            SpecRuntime(self.ctx, self)
            return

        def apply(ctx: Context) -> Any:
            """Run the declaration while the services are available.

            Args:
                ctx: context that can access the services.
            """
            return SpecRuntime(ctx, self).dispose

        # Component declaring the dependencies.
        component = Component.define(apply, name="spec:inner", inject=self._inject)
        self._outer_fiber = self.ctx.use(component, None, FiberOptions(get_stack=self._get_stack))

    def _stop(self) -> None:
        """Dispose the runtime and the outer fiber."""
        # The component is stopped before the outer fiber waits for it.
        if self._runtime is not None:
            self._runtime.dispose()
        # Fiber to dispose.
        outer, self._outer_fiber = self._outer_fiber, None
        if outer is not None:
            outer.dispose()

    def _update_isolate(self) -> None:
        """Apply `isolate` to the boundary in place.

        The services provided inside the boundary move along with it, and the
        fibers whose services change are notified. The change is synchronous, so
        that the next one starts from a consistent registry.
        """
        # Context of the declaration, inside the boundary.
        ctx = self.ctx
        # Registry shared by the application, and its implementations by realm.
        services = ctx[Context.services]
        store = services.store

        # step 1: create the new map
        boundary = ctx[Context.isolate]
        # The new map, whose entries are moved into `boundary` below.
        table = ProtoDict(ctx.fiber.ctx[Context.isolate])
        for name, label in (self.config.get("isolate") or {}).items():
            if label is True:
                table[name] = self._realm.setdefault(name, Symbol(f"{name}#{self.label}"))
            else:
                table[name] = Spec.realm(name, label)
        # The realm of the `spec` service never changes.
        table["spec"] = self._spec_realm

        # step 2: compute the services that are affected, as `(old realm, new realm, provided inside)`
        diff: dict[str, tuple[Symbol | None, Symbol | None, bool]] = {}
        # Names mapped by the old or the new chain.
        names = {name: None for start in (boundary, table) for level in start.chain() for name in level.own}
        for name in names:
            # Realms of the service on both sides of the change.
            before, after = boundary.get(name), table.get(name)
            if after is None:
                # The default realm, which may not exist yet.
                after = ctx[Context.root][Context.isolate][name] = Symbol(name)
            if before is after:
                continue
            for symbol in (before, after):
                # Implementation that leaves or enters the view of the boundary.
                impl = store.get(symbol) if symbol is not None else None
                if impl is None:
                    continue
                # Whether the provider is inside the boundary.
                inside = _within(impl.ctx[Context.isolate], boundary, name)
                diff[name] = (before, after, inside)
                if not inside:
                    break

        # step 3: change the boundary in place, since the contexts inside refer to it
        boundary.parent, boundary.own = table.parent, table.own

        # step 4: move the implementations provided inside
        for before, after, inside in diff.values():
            # Implementation in the old realm.
            impl = store.get(before) if before is not None else None
            if inside and impl is not None and after not in store:
                store[after] = store.pop(before)
                impl.isolate = after

        # step 5: notify the fibers on the other side of each provider
        for side in (0, 1):
            # Context that resolves the names on this side of the change.
            notifier = ctx
            for name, change in diff.items():
                if change[side] is not None:
                    notifier = notifier.isolate(name, change[side])

            def affected(target: Context, name: str, side: int = side) -> bool:
                """Return whether a context sees the change.

                Args:
                    target: context of a dependent.
                    name: name of the service.
                    side: `0` for the old realm, and `1` for the new one.
                """
                # Isolation map of the dependent.
                table = target[Context.isolate]
                # Realm on this side of the change.
                symbol = diff[name][side]
                return (
                    symbol is not None
                    and table.get(name) is symbol
                    and _within(table, boundary, name) is not diff[name][2]
                )

            if diff:
                notifier[Context.services].notify(list(diff), affected)
