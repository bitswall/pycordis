"""Execution of a declaration, ported from upstream `packages/spec/src/runtime.ts`."""

from __future__ import annotations

import asyncio  # future of an import
import logging  # reports errors of declarations
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from pycordis import Context, Fiber, FiberError, FiberOptions, UpdateSupersededError, ValidationError, symbols
from pycordis.utils import CAUGHT, ProtoDict, is_pending, resolve_future, spawn

from .expression import PyExpr, RawValue, add_note, deep_equal, interpolate
from .importer import ComponentNotFoundError, import_component

if TYPE_CHECKING:
    from .spec import Spec

# Receives the errors of declarations and of their hosts.
logger = logging.getLogger("pycordis.spec")


def _clone_config(value: Any) -> Any:
    """Give a configuration its own identity, without copying nested values.

    Args:
        value: raw configuration.
    """
    if isinstance(value, (list, dict)):
        return value.copy()
    if isinstance(value, PyExpr):
        return PyExpr(value.source)
    return RawValue(value.value if isinstance(value, RawValue) else value)


def can_update(fiber: Fiber) -> bool:
    """Return whether a fiber still accepts changes of its declaration.

    Args:
        fiber: fiber to test; a disposed one can still be live.
    """
    return fiber.is_live and not fiber.is_disposed


def call_host(method: Callable[..., Any], *args: Any) -> None:
    """Call a method of a host, whose failure is only logged.

    Args:
        method: method of the host.
        args: arguments of the method.
    """
    try:
        method(*args)
    except Exception as error:
        logger.error("error in a spec host", exc_info=error)


class SpecRuntime:
    """Realizes `disabled`, `intercept`, `name` and `config` of a declaration.

    It registers itself with its spec, and reads the latest declaration on
    construction.
    """

    def __init__(self, ctx: Context, spec: Spec) -> None:
        """Start the declaration.

        Args:
            ctx: context in which expressions are evaluated.
            spec: owner of the declaration.
        """
        self.ctx = ctx
        self.spec = spec
        # Declaration realized by this runtime.
        self.config: dict[str, Any] = spec.config
        # Evaluated `disabled`, or `None` if it failed.
        self._disabled: bool | None = None
        # Evaluated `intercept`, or `None` if it failed or is not needed.
        self._intercept: ProtoDict | None = None
        # Resolved when the running import ends or is cancelled.
        self._import_task: asyncio.Future[None] | None = None
        # Error of an evaluation or an import.
        self._failure: BaseException | None = None
        # Configuration that corresponds to the declaration, the only one with a source location.
        self._latest_config: Any = None
        # Submitted configurations that are not accepted yet; an earlier one may win if a later one is invalid.
        self._pending_configs: list[Any] = []
        # Fiber stopped by this runtime, rather than by its component.
        self._detached: Fiber | None = None
        spec._runtime = self
        self.update(self.config)

    def update(self, next: dict[str, Any]) -> None:
        """Reconcile the component with a new declaration.

        Args:
            next: the new declaration.
        """
        # Declaration realized so far.
        prev, self.config = self.config, next
        self._failure = None

        # step 1: evaluate `disabled` and `intercept`
        if self._disabled is None or not deep_equal(next.get("disabled"), prev.get("disabled")):
            self._resolve_disabled(next.get("disabled"))
        if self._disabled is not False:
            self._intercept = None
            self._stop()
            return
        if self._intercept is None or not deep_equal(next.get("intercept"), prev.get("intercept")):
            self._resolve_intercept(next.get("intercept"))
        if self._intercept is None:
            self._stop()
            return

        # step 2: import the component
        fiber = self._get_fiber()
        if next["name"] != prev["name"] or (self._import_task is None and fiber is None):
            self._stop()
            self._import(next["name"])
            return
        if self._import_task is not None or fiber is None:
            return

        # step 3: update the inner fiber
        if deep_equal(next.get("config"), prev.get("config")):
            return
        call_host(self.spec.host.report, "reload", fiber, self.spec)
        # Submission with its own identity.
        config = self._latest_config = _clone_config(next.get("config"))
        self._pending_configs.append(config)

        def finish(future: asyncio.Future[None]) -> None:
            """Forget the submission, and log why it was rejected.

            Args:
                future: result of the update.
            """
            self._take_pending(config)
            # Reason of the rejection, if any.
            error = None if future.cancelled() else future.exception()
            if error is not None and not isinstance(error, (UpdateSupersededError, FiberError)):
                logger.error("invalid config of %s", self.spec.label, exc_info=error)

        fiber.update(config).add_done_callback(finish)

    def dispose(self) -> Awaitable[Any] | None:
        """Stop the component, and return an awaitable of its unloading if there is any."""
        # Owner of the declaration.
        spec = self.spec
        if spec._runtime is self:
            self._stop()
            spec._runtime = None
        # Fiber that may still be unloading.
        fiber = spec._inner_fiber
        if fiber is None or not fiber.is_disposed or fiber.parent.fiber is not self.ctx.fiber:
            return None
        return spawn(fiber.settle())

    def _get_fiber(self) -> Fiber | None:
        """Return the inner fiber, unless its disposal has started."""
        # Fiber registered with the spec.
        fiber = self.spec._inner_fiber
        return None if fiber is None or fiber.is_disposed else fiber

    def _pending(self) -> Awaitable[Any] | None:
        """Return the pending work of this runtime, if any."""
        if self._import_task is not None:
            return self._import_task
        # Fiber of the component.
        fiber = self._get_fiber()
        return None if fiber is None else fiber.inertia

    def _take_pending(self, config: Any) -> bool:
        """Remove a submission by identity, and return whether it was there.

        Args:
            config: submitted configuration.
        """
        for index, item in enumerate(self._pending_configs):
            if item is config:
                del self._pending_configs[index]
                return True
        return False

    def _fail(self, error: BaseException) -> None:
        """Record and log an error of the declaration.

        Args:
            error: the error.
        """
        self.spec._report(error)
        self._failure = error

    def _resolve_disabled(self, disabled: Any) -> None:
        """Evaluate `disabled`.

        Args:
            disabled: a boolean, an expression, or `None`.
        """
        try:
            self._disabled = bool(interpolate(self.ctx, disabled, ("disabled",), self.spec._locate))
        except Exception as error:
            self._fail(error)
            self._disabled = None

    def _resolve_intercept(self, intercept: Any) -> None:
        """Evaluate `intercept`, changing the metadata of a running component in place.

        Args:
            intercept: a map, an expression, or `None`.
        """
        try:
            # Evaluated metadata.
            value = interpolate(self.ctx, intercept, ("intercept",), self.spec._locate)
            if value is not None and not isinstance(value, dict):
                raise TypeError("intercept must evaluate to an object")
        except Exception as error:
            self._fail(error)
            self._intercept = None
            return
        if self._intercept is None:
            self._intercept = ProtoDict(self.ctx[Context.intercept])
        self._intercept.own = dict(value or {})

    def _stop(self) -> None:
        """Cancel the import and dispose the component, without changing the declaration."""
        if self._import_task is not None:
            resolve_future(self._import_task)
            self._import_task = None
        # Fiber to dispose.
        fiber = self._get_fiber()
        if fiber is not None:
            self._detached = fiber
            fiber.dispose()

    def _import(self, name: str) -> None:
        """Import and start the component, once the previous one has unloaded.

        Args:
            name: name of the component.
        """
        # Owner of the declaration.
        spec = self.spec
        # Resolved when the import ends.
        task = self._import_task = asyncio.get_running_loop().create_future()

        def cancelled() -> bool:
            """Return whether the result is not needed anymore."""
            return self._import_task is not task or not can_update(spec.ctx.fiber) or not can_update(self.ctx.fiber)

        async def run() -> None:
            """Perform the import."""
            try:
                if spec._inner_fiber is not None:
                    await spec._inner_fiber.settle()
                if cancelled():
                    return
                # The imported component.
                component = await import_component(name, spec.host.base_dir)
                if not cancelled():
                    self._start(component)
            except CAUGHT as error:
                if cancelled():
                    return
                if isinstance(error, ComponentNotFoundError):
                    # Where the name is written, if known.
                    location = spec._locate(("name",))
                    if location:
                        add_note(error, f"named at {location}")
                self._fail(error)
            finally:
                if self._import_task is task:
                    self._import_task = None
                resolve_future(task)

        spawn(run())

    def _start(self, component: Any) -> None:
        """Create the inner fiber.

        Args:
            component: the imported component.
        """
        # Context of the component, with its interception metadata.
        ctx = self.ctx.extend({symbols.intercept: self._intercept})
        self._latest_config = self.config.get("config")
        # Hooks connecting the component with its declaration.
        options = FiberOptions(self._on_config, self._on_commit, self._on_dispose, self.spec._get_stack)
        # Fiber of the component.
        fiber = self.spec._inner_fiber = ctx.use(component, self._latest_config, options)
        call_host(self.spec.host.report, "apply", fiber, self.spec)

    # ----------------------------------------------------------------------
    # Hooks of the inner fiber
    # ----------------------------------------------------------------------

    def _on_config(self, fiber: Fiber, config: Any, validate: Callable[[Any], Any]) -> Any:
        """Evaluate and validate a configuration.

        Args:
            fiber: the inner fiber.
            config: raw configuration.
            validate: applies the schema of the component.
        """
        # Whether the configuration is written in the declaration.
        declared = config is self._latest_config

        def trace(error: ValidationError) -> None:
            """Describe where the invalid values are written.

            Args:
                error: error of the schema.
            """
            if declared and config is self._latest_config:
                self._trace_validation(error)

        async def wait(pending: Any) -> Any:
            """Wait for an asynchronous schema.

            Args:
                pending: awaitable of the validated configuration.
            """
            try:
                return await pending
            except ValidationError as error:
                trace(error)
                raise

        try:
            # Validated configuration, or an awaitable of it.
            value = validate(interpolate(self.ctx, config, ("config",), self.spec._locate if declared else None))
        except ValidationError as error:
            trace(error)
            raise
        return wait(value) if is_pending(value) else value

    def _trace_validation(self, error: ValidationError) -> None:
        """Add the locations of the issues to an error.

        Args:
            error: error of the schema.
        """
        for issue in error.issues:
            # Position of the value within the declaration.
            path = ("config", *(issue.get("path") or ()))
            # Where the value is written, if known.
            location = self.spec._locate(path)
            if location:
                add_note(error, f"{issue['message']} (at {'.'.join(map(str, path))}, {location})")

    def _on_commit(self, fiber: Fiber, config: Any) -> None:
        """Write back a configuration that the component gave itself.

        Args:
            fiber: the inner fiber.
            config: accepted raw configuration.
        """
        if self._take_pending(config):
            return
        if self.spec._inner_fiber is fiber and not fiber.is_disposed and can_update(fiber.parent.fiber):
            self._commit({"config": config})

    def _on_dispose(self, fiber: Fiber) -> None:
        """Disable the declaration if the component disposes itself.

        Args:
            fiber: the inner fiber.
        """
        call_host(self.spec.host.report, "unload", fiber, self.spec)
        # The declaration has changed, or its fiber is unloading.
        if fiber is self._detached or not can_update(fiber.parent.fiber):
            return
        self._disabled = True
        self._intercept = None
        self._commit({"disabled": True})

    def _commit(self, patch: dict[str, Any]) -> None:
        """Change the declaration on behalf of the component.

        Args:
            patch: changed keys.
        """
        self.config = {**self.config, **patch}
        self._latest_config = self.config.get("config")
        # Owner of the declaration, and its fiber.
        spec, fiber = self.spec, self.spec.ctx.fiber
        if not can_update(fiber):
            return
        spec.config.update(patch)
        # The declaration as submitted by the container of the spec.
        config = fiber.config = {**fiber.config, **patch}
        call_host(spec.host.commit, spec, patch)
        if fiber.options.commit is not None:
            fiber.options.commit(fiber, config)
