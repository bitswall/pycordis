"""Fibers, ported from upstream `packages/core/src/fiber.ts`."""

from __future__ import annotations

import asyncio  # futures and concurrent teardown
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from .component import INJECT_ATTRIBUTE, Inject, InjectLike, Runtime
from .events import EventEmitter, EventOptions
from .utils import (
    CAUGHT,
    DONE,
    AbortSignal,
    Handle,
    Result,
    SuppressedError,
    ValidationError,
    format_error,
    get_traceable,
    is_pending,
    join,
    reject_future,
    resolve_future,
    spawn,
    symbols,
    with_property,
)

if TYPE_CHECKING:
    from .context import Context
    from .reflect import Impl


class FiberState(StrEnum):
    """Lifecycle state of a `Fiber`."""

    # Waiting for required services.
    PENDING = "PENDING"
    # Waiting for asynchronous configuration validation before loading.
    VALIDATING = "VALIDATING"
    # Executing the component.
    LOADING = "LOADING"
    # Loaded and providing its services.
    ACTIVE = "ACTIVE"
    # Validating or applying a configuration update while providing its services.
    UPDATING = "UPDATING"
    # Waiting for dependents and tasks, and then reverting effects.
    UNLOADING = "UNLOADING"
    # Failed during validation, loading or updating.
    FAILED = "FAILED"
    # Permanently disposed.
    DISPOSED = "DISPOSED"


# States that accept effects and tasks.
_LIVE = frozenset({FiberState.LOADING, FiberState.ACTIVE, FiberState.UPDATING})
# States that provide services.
_READY = frozenset({FiberState.ACTIVE, FiberState.UPDATING})


class FiberError(Exception):
    """An operation cannot complete in the current lifecycle state of a fiber."""

    # Default message of each error code.
    messages = {
        "NOT_LIVE": "fiber is not live",
        "DISPOSED": "fiber has been disposed",
        "PENDING": "fiber is pending",
    }

    def __init__(self, code: str, missing: Sequence[str] | None = None) -> None:
        """Create an error.

        Args:
            code: `NOT_LIVE`, `DISPOSED` or `PENDING`.
            missing: services that a pending fiber is waiting for.
        """
        super().__init__(self.messages[code] + (f": missing {', '.join(missing)}" if missing else ""))
        self.code = code
        self.missing = missing


class UpdateSupersededError(Exception):
    """A configuration update was superseded by a newer one before it was accepted."""

    def __init__(self) -> None:
        """Create an error with the default message."""
        super().__init__("update superseded before it was accepted")


class StandardSchema(Protocol):
    """Validator accepted as the `Config` of a component.

    A class with a `model_validate()` method, such as a pydantic model, is
    accepted as well.
    """

    def validate(self, value: Any, /) -> Any:
        """Return a `Result`, or an awaitable of one.

        Args:
            value: raw configuration.
        """


@dataclass(slots=True, frozen=True)
class FiberOptions:
    """Lifecycle hooks of a fiber, which must not change its state."""

    # Wraps the validation: `(fiber, config, validate)`, may be asynchronous.
    config: Callable[[Fiber, Any, Callable[[Any], Any]], Any] | None = None
    # Called with `(fiber, config)` when an update is accepted.
    commit: Callable[[Fiber, Any], Any] | None = None
    # Called with `(fiber)` when the disposal starts.
    dispose: Callable[[Fiber], Any] | None = None
    # Describes where the component is declared, instead of the call site of `use()`.
    get_stack: Callable[[], list[str]] | None = None


@dataclass(slots=True, frozen=True)
class Snapshot:
    """Lifecycle state of a fiber with the data associated with it."""

    # The state.
    state: FiberState
    # Required services that are unavailable, if the fiber is pending.
    missing: list[str] | None = None
    # Instance of a class component, if the fiber is ready.
    value: Any = None
    # Error of a failed fiber.
    reason: BaseException | None = None
    # Awaitable of the current phase, if the fiber is not settled.
    inertia: Handle | None = None


@dataclass(slots=True)
class EffectMetadata:
    """Diagnostic description of an effect."""

    # Label of the effect, such as `ctx.on("event")`.
    label: str | None
    # Effects collected while this effect was executed.
    children: list[EffectMetadata]


@dataclass(slots=True, eq=False)
class _EffectNode:
    """An effect registered on a fiber."""

    # Reverts the effect.
    dispose: Callable[[], Any]
    # Disposers collected by the effect.
    children: list[Callable[[], Any]]
    # Diagnostic label.
    label: str | None = None


@dataclass(slots=True, eq=False)
class _Runner:
    """An operation that produces disposers."""

    # Starts the operation.
    execute: Callable[..., Any]
    # Changes when the operation becomes outdated.
    epoch: Any


@dataclass(slots=True, eq=False)
class _Validation:
    """Validation of a raw configuration."""

    # Configuration submitted by the user.
    raw: Any
    # `pending`, `fulfilled` or `rejected`.
    status: str = "pending"
    # Validated configuration, if fulfilled.
    value: Any = None
    # Error, if rejected.
    reason: BaseException | None = None


@dataclass(slots=True, eq=False)
class _Update:
    """A configuration update that is not accepted yet."""

    # Settles when the update is accepted or rejected.
    future: asyncio.Future[None]
    # Validation of the new configuration.
    validation: _Validation


@dataclass(slots=True, eq=False)
class _Failure:
    """Wraps the error of a failed execution."""

    # The error.
    reason: BaseException = field()


class Disposer:
    """Reverts an effect when called.

    The result of the call can always be awaited. If the setup is asynchronous,
    awaiting the disposer itself waits for the setup and returns the disposer.
    """

    # `_settle` reverts the effect, `_task` is the asynchronous setup, and
    # `_node` is the registration on the fiber.
    __slots__ = ("_settle", "_task", "_node", "__weakref__")

    def __init__(self, settle: Callable[[], Any], task: asyncio.Task[Any] | None) -> None:
        """Create a disposer.

        Args:
            settle: reverts the effect.
            task: asynchronous setup, if any.
        """
        self._settle = settle
        self._task = task
        # Registration on the fiber, set right after the creation.
        self._node: _EffectNode | None = None

    def __call__(self) -> Any:
        """Revert the effect now; repeated calls share one teardown."""
        return self._settle()

    def __await__(self) -> Iterator[Any]:
        """Wait for the setup."""
        if self._task is not None:
            yield from join(self._task).__await__()
        return self


def _drain(disposables: list[Callable[[], Any]]) -> asyncio.Task[None] | None:
    """Run disposers one after another in reverse order, even if some of them fail.

    Args:
        disposables: disposers, removed from the list as they run.

    Returns:
        `None` if every disposer is synchronous, or the task running the rest.
    """
    # Error to raise at the end.
    failure: BaseException | None = None

    def record(reason: BaseException) -> None:
        """Combine an error with the earlier ones.

        Args:
            reason: the new error.
        """
        nonlocal failure
        if failure is None:
            failure = reason
        else:
            failure = SuppressedError(reason, failure, "an error was suppressed during disposal")

    async def drain_async(first: Any) -> None:
        """Continue after the first asynchronous disposer.

        Args:
            first: awaitable returned by that disposer.
        """
        # Result being awaited.
        result = first
        while True:
            try:
                if is_pending(result):
                    await result
            except CAUGHT as reason:
                record(reason)
            result = None
            if not disposables:
                break
            try:
                result = disposables.pop()()
            except CAUGHT as reason:
                record(reason)
        if failure is not None:
            raise failure

    while disposables:
        try:
            # Result of the disposer.
            pending = disposables.pop()()
        except CAUGHT as reason:
            record(reason)
            continue
        if is_pending(pending):
            return spawn(drain_async(pending))
    if failure is not None:
        raise failure
    return None


def _execute(runner: _Runner, collect: Callable[[Callable[[], Any]], None], *args: Any) -> Any:
    """Run an operation and collect the disposers that it produces.

    Args:
        runner: operation to run.
        collect: receives each disposer.
        args: arguments of the operation.

    Returns:
        `None` if the operation is synchronous, or a coroutine that completes it.
    """
    # Epoch in which the operation started.
    old_epoch = runner.epoch

    def safe_collect(dispose: Any) -> None:
        """Collect a disposer, ignoring `None`."""
        if callable(dispose):
            collect(dispose)
        elif dispose is not None:
            raise TypeError("Invalid effect")

    async def wait(effect: Any) -> None:
        """Collect the disposer returned by an asynchronous function.

        Args:
            effect: awaitable of a disposer.
        """
        safe_collect(await effect)

    async def advance(iterator: Any) -> None:
        """Collect the disposers of an asynchronous generator until it is outdated.

        Args:
            iterator: asynchronous iterator over disposers.
        """
        # Whether the generator is exhausted.
        done = False
        try:
            while runner.epoch == old_epoch:
                try:
                    # Disposer yielded by the generator.
                    dispose = await anext(iterator)
                except StopAsyncIteration:
                    done = True
                    return
                safe_collect(dispose)
        finally:
            # Close the generator so that its `finally` blocks run.
            if not done and hasattr(iterator, "aclose"):
                await iterator.aclose()

    # Value returned by the operation.
    effect = runner.execute(*args)
    if effect is None or effect is DONE:
        return None
    if callable(effect):
        collect(effect)
        return None
    if is_pending(effect):
        return wait(effect)
    if hasattr(effect, "__aiter__"):
        return advance(effect.__aiter__())
    if hasattr(effect, "__iter__") and not isinstance(effect, (str, bytes, Mapping)):
        # Iterator over the disposers.
        iterator = iter(effect)
        while True:
            try:
                # Disposer yielded by the generator.
                dispose = next(iterator)
            except StopIteration as stop:
                # A generator may also return a disposer.
                safe_collect(stop.value)
                return None
            safe_collect(dispose)
    raise TypeError("Invalid effect")


def _normalize_update(
    ctx: Context, name: Any, listener: Callable[..., Any], options: EventOptions, next: Callable[..., Disposer]
) -> Disposer:
    """Let `await next()` work in `update` listeners whatever the other ones return.

    Args:
        ctx: owner of the listener.
        name: name of the event.
        listener: function called on dispatch.
        options: options of the listener.
        next: performs the default registration.
    """

    def wrapped(*args: Any) -> Any:
        """Replace a missing result with a completed awaitable."""
        # Result of the listener.
        result = listener(*args)
        return DONE if result is None else result

    return next(wrapped)


class Fiber:
    """An instantiation of a component, managing its lifecycle, effects, updates and tasks.

    Awaiting a fiber waits until it settles. The result is the instance of a
    class component, or `None`. A failed fiber raises its error, and a pending or
    disposed one raises a `FiberError`.

    Its event `update(config, next)` is dispatched with `cascade` when an update
    is accepted. Omitting `next()` applies the update in place, and calling it
    restarts the component.
    """

    def __init__(
        self,
        parent: Context,
        config: Any,
        inject: dict[str, Any],
        runtime: Runtime | None,
        options: FiberOptions | None = None,
        get_stack: Callable[[], list[str]] = list,
    ) -> None:
        """Create a fiber and start its lifecycle; use `Context.use()` instead.

        Args:
            parent: context on which the component is instantiated.
            config: raw configuration.
            inject: normalized dependencies.
            runtime: record of the component, or `None` for the root fiber.
            options: lifecycle hooks.
            get_stack: returns the call site of `use()`.
        """
        self.parent = parent
        self.runtime = runtime
        self.options = options or FiberOptions()
        self._get_stack = self.options.get_stack or get_stack

        # Whether the disposal has started.
        self._disposed = False
        # Current state.
        self._state = FiberState.PENDING
        # Current phase, or `None` when settled.
        self._inertia: asyncio.Future[Any] | None = None
        # Ends a phase that waits for validation.
        self._interrupt: Callable[[], None] | None = None
        # Error of the latest execution.
        self._failure: _Failure | None = None
        # Instance of a class component.
        self._instance: Any = None

        # Updates that are not accepted yet, in order.
        self._pending_updates: list[_Update] = []

        # Declared dependencies.
        self._inject: dict[str, Any] = {}
        # Available implementations of the dependencies, shared with `_committed` until the first change.
        self._staged: dict[str, Impl] = {}
        # Implementations held by the current execution, or `None` without execution.
        self._committed: dict[str, Impl] | None = None
        # Views of the held services, by name and with the implementation, for repeated accesses.
        self._views: dict[str, tuple[Impl, Any]] = {}

        # Services provided by this fiber, in order.
        self._provisions: dict[Impl, None] = {}
        # Wakes the unload when a provided service loses its last dependent.
        self._release: Callable[[], None] | None = None

        # Registered effects, in order.
        self._disposables: dict[_EffectNode, None] = {}
        # Signal of the current execution, created on demand.
        self._signal: AbortSignal | None = None
        # Active tasks of the current execution.
        self._tasks: set[asyncio.Task[Any]] = set()

        # Execution of the component.
        self._runner = _Runner(self._run_component, 0)
        # Reverts this fiber, or restarts the root fiber.
        self.dispose: Callable[[], Any]

        if runtime is None:
            # Identifier, preserved across restarts and disposal.
            self.id = 0
            # Context of the component.
            self.ctx = parent
            # Validation of the current configuration.
            self._validation = _Validation(config, "fulfilled", config)
            self._state = FiberState.ACTIVE
            self._committed = self._staged
            # Emitter of the events of this fiber.
            self._events = EventEmitter(parent, label="ctx.fiber", register=_normalize_update)
            self.dispose = self._dispose_root
            return

        self.id = parent._root._components._allocate_id()
        self.ctx = parent.extend({"fiber": self})
        self._validation = _Validation(config)
        self._events = EventEmitter(self.ctx, label="ctx.fiber", register=_normalize_update)

        def setup() -> Callable[[], Any]:
            """Register the fiber and return its inverse."""
            runtime.fibers[self] = None
            self._set_inject(inject)
            self._emit("fiber", self)
            self._validate_config()
            self._advance_inactive()
            return self._teardown

        self.dispose = parent.fiber.effect(setup, "ctx.use()")

    def _dispose_root(self) -> Handle:
        """Revert everything in the application, keeping the root context usable."""
        self.restart()
        return Handle(spawn(self.settle()))

    async def _teardown(self) -> None:
        """Dispose this fiber; the part before the first `await` runs immediately."""
        self._disposed = True
        # A later update is rejected by `update()`, so the queue stays empty.
        updates, self._pending_updates = self._pending_updates, []
        for update in updates:
            reject_future(update.future, FiberError("DISPOSED"))
        # Record of the component, which is not the root.
        runtime = self.runtime
        assert runtime is not None
        runtime.fibers.pop(self, None)
        for name in self._inject:
            self.ctx._root._services._untrack(self, name)
        if not runtime.fibers:
            self.ctx._root._components._unregister(runtime)
        self._emit("fiber", self)
        self._bump()
        if self.options.dispose is not None:
            self._callback(self.options.dispose, self)
        while self._inertia is not None:
            await join(self._inertia)
        self._failure = None

    def _run_component(self, config: Any) -> Any:
        """Run the component and return its effect.

        Args:
            config: validated configuration.
        """
        # Record of the component, which is not the root.
        runtime = self.runtime
        assert runtime is not None
        self._instance = None
        if not isinstance(runtime.callback, type):
            return runtime.call(self.ctx, config)
        # Instance of the class component.
        instance = self._instance = runtime.call(self.ctx, config)
        self._inject_methods(instance)
        # Effect of the instance.
        init = getattr(instance, symbols.init, None)
        return init() if init is not None else None

    def _inject_methods(self, instance: Any) -> None:
        """Run the methods decorated with `Inject` while their services are available.

        Args:
            instance: instance of a class component.
        """
        # Attributes of the class, where a subclass overrides its bases.
        members: dict[str, Any] = {}
        for cls in reversed(type(instance).__mro__):
            members.update(cls.__dict__)
        for method in members.values():
            # Services declared by the decorators.
            deps = getattr(method, "__dict__", {}).get(INJECT_ATTRIBUTE)
            if deps:
                self.ctx.inject(deps, lambda ctx, method=method: method(with_property(instance, ctx)))

    # ----------------------------------------------------------------------
    # Public state
    # ----------------------------------------------------------------------

    @property
    def config(self) -> Any:
        """Raw configuration; assigning it neither validates nor applies an update."""
        return self._validation.raw

    @config.setter
    def config(self, value: Any) -> None:
        """Replace the raw configuration.

        Args:
            value: configuration written back by the component.
        """
        self._validation.raw = value

    @property
    def name(self) -> str:
        """Display name inherited from the nearest named ancestor, or `root`."""
        # Fiber being visited.
        fiber = self
        while fiber.runtime is not None:
            if fiber.runtime.name:
                return fiber.runtime.name
            fiber = fiber.parent.fiber
        return "root"

    @property
    def inject(self) -> Mapping[str, Any]:
        """Required services with their interception metadata."""
        return self._inject

    @property
    def state(self) -> FiberState:
        """Current lifecycle state."""
        return self._state

    @property
    def inertia(self) -> Handle | None:
        """Awaitable of the current phase, or `None` when settled."""
        return None if self._inertia is None else Handle(self._inertia)

    @property
    def snapshot(self) -> Snapshot:
        """Current lifecycle state with its associated data."""
        # State described by the snapshot.
        state = self._state
        # Error of a failed fiber.
        failure = self._get_failure()
        return Snapshot(
            state,
            missing=[name for name in self._inject if name not in self._staged] if state is FiberState.PENDING else None,
            value=self._instance if state in _READY else None,
            reason=failure if state is FiberState.FAILED else None,
            inertia=self.inertia,
        )

    @property
    def is_live(self) -> bool:
        """Whether this fiber accepts effects and tasks."""
        return self._state in _LIVE

    @property
    def is_ready(self) -> bool:
        """Whether this fiber provides its services."""
        return self._state in _READY

    @property
    def is_disposed(self) -> bool:
        """Whether the disposal of this fiber has started."""
        return self._disposed

    def assert_live(self) -> None:
        """Raise a `FiberError` with code `NOT_LIVE` if this fiber is not live."""
        if self._state not in _LIVE:
            raise FiberError("NOT_LIVE")

    async def settle(self) -> Snapshot:
        """Wait for the current phases to finish and return the settled snapshot.

        Unlike `await fiber`, it does not raise the error of the fiber.
        """
        while self._inertia is not None:
            await join(self._inertia)
        return self.snapshot

    async def _wait(self) -> Any:
        """Implement `await fiber`."""
        # Settled state.
        settled = await self.settle()
        if settled.state is FiberState.ACTIVE:
            return settled.value
        if settled.reason is not None:
            raise settled.reason
        if settled.state is FiberState.PENDING:
            raise FiberError("PENDING", settled.missing)
        raise FiberError("DISPOSED")

    def __await__(self) -> Iterator[Any]:
        """Wait until the fiber settles."""
        return self._wait().__await__()

    def __repr__(self) -> str:
        """Identify the fiber by its name and state."""
        return f"Fiber <{self.name}#{self.id} {self._state}>"

    # ----------------------------------------------------------------------
    # Public operations
    # ----------------------------------------------------------------------

    def restart(self) -> None:
        """Schedule a reload with the current configuration."""
        self.ctx._get_loop()
        if self._disposed:
            raise FiberError("DISPOSED")
        self._failure = None
        self._bump()

    def update(self, config: Any) -> asyncio.Future[None]:
        """Submit a configuration update.

        The latest valid update supersedes the earlier pending ones. An accepted
        update dispatches the `update` event, or reloads a failed fiber.

        Args:
            config: new raw configuration.

        Returns:
            a future that settles when the update is accepted or rejected.
        """
        # Update waiting for its validation.
        update = _Update(self.ctx._get_loop().create_future(), _Validation(config))
        # A caller that drops the future does not cause an unhandled error.
        update.future.add_done_callback(lambda future: future.cancelled() or future.exception())
        if self._disposed:
            reject_future(update.future, FiberError("DISPOSED"))
            return update.future
        self._pending_updates.append(update)
        self._validate_update(update)
        self._advance()
        return update.future

    def set_inject(self, inject: InjectLike) -> None:
        """Replace the dependencies of this fiber.

        The execution is kept if every required service still resolves to the
        implementation that it holds; otherwise the fiber loads again.

        Args:
            inject: new dependencies.
        """
        self.ctx._get_loop()
        if self._disposed:
            raise FiberError("DISPOSED")
        self._set_inject(Inject.resolve(inject))
        self._advance()

    def _replace(self, runtime: Runtime, inject: dict[str, Any]) -> None:
        """Reassign this fiber to another component, see `ComponentRegistry.replace()`.

        Args:
            runtime: record of the new component.
            inject: dependencies of the new component.
        """
        if self.runtime is not None and runtime is not self.runtime:
            self.runtime.fibers.pop(self, None)
            runtime.fibers[self] = None
            self.runtime = runtime
        self._set_inject(inject)
        self._emit("replace", self)
        self._validation = _Validation(self.config)
        self._validate_config()
        # A synchronous rejection removes the update from the queue.
        for update in list(self._pending_updates):
            update.validation = _Validation(update.validation.raw)
            self._validate_update(update)
        self._failure = None
        self._bump()

    # ----------------------------------------------------------------------
    # Lifecycle
    # ----------------------------------------------------------------------

    def _bump(self) -> None:
        """Invalidate the current execution and advance the lifecycle."""
        # Epoch of the invalidated execution.
        old_epoch = self._runner.epoch
        self._runner.epoch += 1
        self._advance(old_epoch)

    def _advance(self, epoch: int | None = None) -> None:
        """Advance the lifecycle, unless a phase that cannot be interrupted is running.

        Args:
            epoch: epoch of the execution, which is the current one by default.
        """
        if self._inertia is not None and self._interrupt is None:
            return
        if self._committed is not None:
            self._advance_active(self._runner.epoch if epoch is None else epoch)
        else:
            self._advance_inactive()

    def _advance_active(self, epoch: int) -> None:
        """Advance the lifecycle with an existing execution.

        Args:
            epoch: epoch of the execution.
        """
        if self._runner.epoch != epoch or self._failure is not None or not self._committable():
            self._instance = None
            self._enter(FiberState.UNLOADING, lambda: spawn(self._unload()))
            return
        self._commit(self._staged)
        if self._accept_update():
            self._update()
        elif self._pending_updates:
            self._enter_validating(FiberState.UPDATING)
        else:
            self._enter(None)

    def _advance_inactive(self) -> None:
        """Advance the lifecycle without an existing execution."""
        if self._accept_update():
            self._failure = None
        # Validation of the current configuration.
        validation = self._validation
        if self._disposed or not self._committable():
            self._enter(None)
        elif self._pending_updates or validation.status == "pending":
            self._enter_validating(FiberState.VALIDATING)
        elif self._failure is not None or validation.status == "rejected":
            self._enter(None)
        else:
            self._commit(self._staged)
            self._enter(FiberState.LOADING, lambda: spawn(self._load(validation.value)))

    def _enter_validating(self, state: FiberState) -> None:
        """Wait for a configuration decision, which can be interrupted.

        Args:
            state: `VALIDATING` or `UPDATING`.
        """
        if self._interrupt is not None:
            return
        # Resolved when the phase ends.
        phase = self.ctx._get_loop().create_future()
        self._enter(state, lambda: phase, lambda: resolve_future(phase))

    def _enter(
        self,
        state: FiberState | None,
        start: Callable[[], asyncio.Future[Any] | None] = lambda: None,
        interrupt: Callable[[], None] | None = None,
    ) -> None:
        """Enter a phase, or settle, and publish the new state.

        Args:
            state: state of the phase, or `None` to settle.
            start: starts the phase and returns its future.
            interrupt: ends the phase early.
        """
        # State before the transition.
        old_state = self._state
        # Whether the services were available before the transition.
        was_ready = self.is_ready
        # Ends the previous phase.
        old_interrupt = self._interrupt
        self._inertia = start()
        self._interrupt = interrupt
        self._state = state or self._get_state()
        if old_interrupt is not None:
            old_interrupt()
        if old_state is self._state:
            return
        self._emit("status", self, old_state)
        if was_ready == self.is_ready:
            return
        # Registry shared by the application.
        services = self.ctx._root._services
        for impl in list(self._provisions):
            if services.store.get(impl.isolate) is impl:
                services._notify(self.ctx.isolate(impl.name, impl.isolate), [impl.name])

    def _get_failure(self) -> BaseException | None:
        """Return the error of the execution or of the validation, if any."""
        return self._failure.reason if self._failure is not None else self._validation.reason

    def _get_state(self) -> FiberState:
        """Return the settled state."""
        if self._disposed:
            return FiberState.DISPOSED
        if self._get_failure() is not None:
            return FiberState.FAILED
        return FiberState.ACTIVE if self._committed is not None else FiberState.PENDING

    async def _load(self, config: Any) -> None:
        """Execute the component.

        Args:
            config: validated configuration.
        """
        # Epoch of this execution.
        old_epoch = self._runner.epoch
        # Disposers returned or yielded by the component.
        children: list[Callable[[], Any]] = []

        def collect(dispose: Callable[[], Any]) -> None:
            """Collect a disposer into one effect, so that they run serially."""
            if not children:
                self._register(_EffectNode(lambda: _drain(children), children, "apply"))
            self._collect(children, dispose)

        try:
            await asyncio.sleep(0)
            if self._runner.epoch == old_epoch and self.runtime is not None:
                # Asynchronous part of the component.
                pending = _execute(self._runner, collect, config)
                if pending is not None:
                    await pending
        except CAUGHT as reason:
            self._report_error(format_error(reason, self._get_stack))
            # An outdated load still needs cleanup, but cannot fail the new target.
            if self._runner.epoch == old_epoch:
                self._failure = _Failure(reason)
        self._advance_active(old_epoch)

    async def _unload(self) -> None:
        """Revert the current execution."""
        # An effect setup that triggered this unload registers its disposer first.
        await asyncio.sleep(0)
        # Signal and tasks of the execution.
        signal, self._signal = self._signal, None
        tasks, self._tasks = self._tasks, set()
        if signal is not None:
            signal._abort(self._report_error)
        # Dependents may use the services during their own teardown, so the
        # effects of this fiber wait until every dependent has unloaded.
        while any(impl.dependents for impl in self._provisions):
            # Resolved when a provided service loses its last dependent.
            released = asyncio.get_running_loop().create_future()
            self._release = lambda released=released: resolve_future(released)
            await released
        self._release = None
        # Tasks may still use the effects and the required services.
        if tasks:
            await asyncio.wait(tasks)
        # Effects are reverted concurrently, starting with the latest one.
        nodes = list(reversed(self._disposables))
        self._disposables.clear()
        await asyncio.gather(*(self._revert(node) for node in nodes))
        self._commit(None)
        self._advance_inactive()

    async def _revert(self, node: _EffectNode) -> None:
        """Revert one effect and report its error.

        Args:
            node: registered effect.
        """
        try:
            # Result of the disposer.
            result = node.dispose()
            if is_pending(result):
                await result
        except CAUGHT as reason:
            self._report_error(format_error(reason, self._get_stack))

    def _update(self) -> None:
        """Dispatch an accepted update to the current execution."""
        # Epoch of the execution.
        epoch = self._runner.epoch
        # Resolved when the update ends.
        phase = self.ctx._get_loop().create_future()
        self._enter(FiberState.UPDATING, lambda: phase)
        spawn(self._run_update(self._validation.value, epoch, phase))

    async def _run_update(self, config: Any, epoch: int, phase: asyncio.Future[Any]) -> None:
        """Run the `update` listeners.

        Args:
            config: validated configuration.
            epoch: epoch of the execution.
            phase: future of the phase.
        """

        def restart() -> Any:
            """Restart the component, which is the default behavior."""
            if self._runner.epoch == epoch:
                self._bump()
            return DONE

        try:
            # Result of the outermost listener.
            result = self._events.cascade("update", config, restart)
            if is_pending(result):
                await result
            await asyncio.sleep(0)
        except CAUGHT as reason:
            self._report_error(format_error(reason, self._get_stack))
            if self._runner.epoch == epoch:
                self._failure = _Failure(reason)
        try:
            self._advance_active(epoch)
        finally:
            resolve_future(phase)

    # ----------------------------------------------------------------------
    # Configuration
    # ----------------------------------------------------------------------

    def _accept_update(self) -> bool:
        """Accept the latest update if it is valid, and supersede the earlier ones."""
        if not self._pending_updates or self._pending_updates[-1].validation.status != "fulfilled":
            return False
        # The accepted update, and the ones that it supersedes.
        *earlier, update = self._pending_updates
        self._pending_updates = []
        for superseded in earlier:
            reject_future(superseded.future, UpdateSupersededError())
        self._validation = update.validation
        if self.options.commit is not None:
            self._callback(self.options.commit, self, self.config)
        resolve_future(update.future)
        return True

    def _validate_config(self) -> None:
        """Validate the current configuration."""
        # Validation that is replaced by its result.
        validation = self._validation

        def finish(result: _Validation) -> bool:
            """Store the result, unless the configuration changed."""
            if self._validation is not validation:
                return False
            self._validation = result
            if result.reason is not None:
                self._report_error(format_error(result.reason, self._get_stack))
            return True

        self._validate(validation.raw, finish)

    def _validate_update(self, update: _Update) -> None:
        """Validate the configuration of an update.

        Args:
            update: pending update.
        """
        # Validation that is replaced by its result.
        validation = update.validation

        def finish(result: _Validation) -> bool:
            """Store the result, or reject the update."""
            if update.validation is not validation or update not in self._pending_updates:
                return False
            if result.reason is not None:
                self._pending_updates.remove(update)
                reject_future(update.future, result.reason)
            else:
                update.validation = result
            return True

        self._validate(validation.raw, finish)

    def _validate(self, raw: Any, finish: Callable[[_Validation], bool]) -> None:
        """Validate a configuration.

        Args:
            raw: raw configuration.
            finish: receives the result, and returns whether it is still relevant.
        """

        async def validate_async(pending: Any) -> None:
            """Wait for an asynchronous validator, and then advance the lifecycle.

            Args:
                pending: awaitable of the validated configuration.
            """
            try:
                # Result of the validation.
                result = _Validation(raw, "fulfilled", await pending)
            except CAUGHT as reason:
                result = _Validation(raw, "rejected", reason=reason)
            # The caller advances the lifecycle itself before this point.
            await asyncio.sleep(0)
            if not self._disposed and finish(result):
                self._advance()

        try:
            # Validated configuration, or an awaitable of it.
            value = self._run_validation(raw)
        except CAUGHT as reason:
            finish(_Validation(raw, "rejected", reason=reason))
            return
        if is_pending(value):
            spawn(validate_async(value))
        else:
            finish(_Validation(raw, "fulfilled", value))

    def _run_validation(self, raw: Any) -> Any:
        """Apply the schema of the component and the `config` hook.

        Args:
            raw: raw configuration.
        """
        # Schema of the component, read once since the component may be replaced.
        schema = self.runtime.Config if self.runtime is not None else None

        def validate(config: Any) -> Any:
            """Perform the default validation.

            Args:
                config: configuration to validate.
            """
            return config if schema is None else _apply_schema(schema, config)

        if self.options.config is not None:
            return self.options.config(self, raw, validate)
        return validate(raw)

    # ----------------------------------------------------------------------
    # Dependencies
    # ----------------------------------------------------------------------

    def _set_inject(self, inject: dict[str, Any]) -> None:
        """Replace the dependencies without advancing the lifecycle.

        Args:
            inject: normalized dependencies.
        """
        # Previous dependencies.
        previous, self._inject = self._inject, inject
        # Registry shared by the application.
        services = self.ctx._root._services
        for name in previous:
            if name not in inject:
                services._untrack(self, name)
        self._staged = {}
        for name in inject:
            if name not in previous:
                services._track(self, name)
            self._stage(name)

    def _notify(self, names: Sequence[str], accept: Callable[[Context, str], bool]) -> None:
        """Re-evaluate some dependencies.

        Args:
            names: names of the services that may have changed.
            accept: returns whether a context is affected.
        """
        if self._disposed:
            return
        # Whether an implementation changed.
        changed = False
        for name in names:
            if name in self._inject and accept(self.ctx, name) and self._stage(name):
                changed = True
        if changed:
            self._advance()

    def _stage(self, name: str) -> bool:
        """Resolve a dependency and return whether it changed.

        Args:
            name: name of the service.
        """
        # Implementation that is available now.
        impl = self._resolve_impl(name)
        if impl is self._staged.get(name):
            return False
        if self._staged is self._committed:
            self._staged = dict(self._staged)
        if impl is not None:
            self._staged[name] = impl
        else:
            del self._staged[name]
        return True

    def _resolve_impl(self, name: str) -> Impl | None:
        """Find an implementation that is ready and admits this fiber.

        Args:
            name: name of the service.
        """
        # Implementation in the realm of this fiber.
        impl = self.ctx._root._services._get_impl(self.ctx, name)
        if impl is None or impl.check is None:
            return impl
        try:
            return impl if impl.check(get_traceable(self.ctx, impl.value)) else None
        except CAUGHT as error:
            self.ctx._root._components._report_error(impl.ctx.fiber, error)
            return None

    def _committable(self) -> bool:
        """Return whether the available implementations satisfy the current or the next execution."""
        if self._staged is self._committed:
            return True
        for name in self._inject:
            # Available implementation.
            impl = self._staged.get(name)
            if impl is None or (self._committed is not None and self._committed.get(name) is not impl):
                return False
        return True

    def _commit(self, following: dict[str, Impl] | None) -> None:
        """Hold a set of implementations, releasing the previous ones.

        Args:
            following: implementations to hold, or `None` to release all of them.
        """
        # Implementations held so far.
        previous = self._committed
        if previous is following:
            return
        self._committed = following
        # An unloaded component must not keep the services alive.
        self._views.clear()
        for name, impl in (previous or {}).items():
            if following is not None and following.get(name) is impl:
                continue
            if self not in impl.dependents:
                continue
            impl.dependents.discard(self)
            if impl.dependents:
                continue
            if impl.release is not None:
                impl.release()
            if impl.ctx.fiber._release is not None:
                impl.ctx.fiber._release()
        # Only a new execution can acquire implementations.
        if previous is None:
            for impl in (following or {}).values():
                if impl.ctx.fiber is not self:
                    impl.dependents.add(self)

    # ----------------------------------------------------------------------
    # Effects and tasks
    # ----------------------------------------------------------------------

    def effect(self, setup: Callable[[], Any], label: str | None = None) -> Disposer:
        """Register a revertible effect.

        Args:
            setup: applies the effect. It returns a disposer, or is a generator
                yielding disposers, which run in reverse order. Both forms may
                be asynchronous.
            label: diagnostic label.

        Returns:
            a `Disposer` that reverts the effect.
        """
        self.ctx._check_thread()
        self.assert_live()
        # Disposers collected from the setup.
        disposables: list[Callable[[], Any]] = []
        # The setup, whose epoch is `True` until the disposal starts.
        runner = _Runner(setup, True)
        try:
            # Asynchronous part of the setup.
            pending = _execute(runner, lambda dispose: self._collect(disposables, dispose))
        except BaseException:
            self._roll_back(disposables)
            raise
        # Running setup.
        task = spawn(pending) if pending is not None else None
        # Result shared by all callers of the disposer.
        teardown: Any = DONE

        def run() -> Any:
            """Run the disposers, and keep the registration until they finish."""
            try:
                # Asynchronous part of the teardown.
                draining = _drain(disposables)
            except BaseException:
                self._disposables.pop(node, None)
                raise
            if draining is None:
                self._disposables.pop(node, None)
                return DONE
            return Handle(spawn(finish(draining)))

        async def finish(draining: asyncio.Task[None]) -> None:
            """Remove the registration after an asynchronous teardown.

            Args:
                draining: the running teardown.
            """
            try:
                await draining
            finally:
                self._disposables.pop(node, None)

        async def run_after(setup_task: asyncio.Task[Any]) -> None:
            """Wait for the setup, even if it fails, before the teardown.

            Args:
                setup_task: the running setup.
            """
            await asyncio.wait({setup_task})
            await run()

        def settle() -> Any:
            """Start the teardown once."""
            nonlocal teardown
            if runner.epoch:
                runner.epoch = False
                teardown = Handle(spawn(run_after(task))) if task is not None else run()
            return teardown

        async def watch(setup_task: asyncio.Task[Any]) -> None:
            """Revert the effect if its setup fails before the disposal starts.

            Args:
                setup_task: the running setup.
            """
            await asyncio.wait({setup_task})
            if (setup_task.cancelled() or setup_task.exception() is not None) and runner.epoch:
                try:
                    await settle()
                except CAUGHT as error:
                    self._report_error(error)

        # The disposer returned to the caller.
        disposer = Disposer(settle, task)
        # Registration on this fiber.
        node = disposer._node = self._register(_EffectNode(disposer, disposables, label))
        if task is not None:
            spawn(watch(task))
        return disposer

    def _roll_back(self, disposables: list[Callable[[], Any]]) -> None:
        """Revert a setup that failed, delaying the unload of this fiber until it is done.

        Args:
            disposables: disposers collected before the failure.
        """
        try:
            # Asynchronous part of the rollback.
            draining = _drain(disposables)
        except CAUGHT as error:
            self._report_error(error)
            return
        if draining is None:
            return

        async def finish() -> None:
            """Report the error of the rollback, and remove its registration."""
            # Let the registration below happen first.
            await asyncio.sleep(0)
            try:
                await draining
            except CAUGHT as error:
                self._report_error(error)
            finally:
                self._disposables.pop(node, None)

        # Awaitable of the rollback.
        handle = Handle(spawn(finish()))
        # Registration that makes the unload wait.
        node = self._register(_EffectNode(lambda: handle, []))

    def leak(self, dispose: Callable[[], Any]) -> None:
        """Exclude an effect of this fiber from its automatic disposal.

        Args:
            dispose: disposer created by `effect()`, which the caller must run.
        """
        if isinstance(dispose, Disposer) and dispose._node is not None:
            self._disposables.pop(dispose._node, None)

    def get_effects(self) -> list[EffectMetadata]:
        """Describe the effects currently registered on this fiber."""

        def describe(node: _EffectNode) -> EffectMetadata:
            """Describe an effect and the effects that it collected.

            Args:
                node: registration of the effect.
            """
            # Registrations of the collected effects.
            children = [item._node for item in node.children if isinstance(item, Disposer) and item._node is not None]
            return EffectMetadata(node.label, [describe(child) for child in children])

        return [describe(node) for node in self._disposables]

    def _register(self, node: _EffectNode) -> _EffectNode:
        """Register an effect for automatic disposal.

        Args:
            node: effect to register.
        """
        self._disposables[node] = None
        return node

    def _collect(self, disposables: list[Callable[[], Any]], dispose: Callable[[], Any]) -> None:
        """Move a disposer into an enclosing effect.

        Args:
            disposables: disposers of the enclosing effect.
            dispose: disposer to collect.
        """
        self.leak(dispose)
        disposables.append(dispose)

    @property
    def signal(self) -> AbortSignal:
        """Signal of the current execution, aborted when it starts unloading."""
        if not self.is_live:
            return AbortSignal(aborted=True)
        if self._signal is None:
            self._signal = AbortSignal()
        return self._signal

    def task(self, callback: Callable[[], Any]) -> asyncio.Task[Any]:
        """Run `callback` as an active task, which delays the disposal of the effects.

        Args:
            callback: function that may be asynchronous.
        """
        self.ctx._get_loop()
        self.assert_live()
        # Result of the callback, or an awaitable of it.
        result = callback()

        async def run() -> Any:
            """Wait for the result."""
            return await result if is_pending(result) else result

        # The running task.
        task = spawn(run())
        if not task.done():
            # Tasks of the current execution, which may unload before the task ends.
            tasks = self._tasks
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        return task

    # ----------------------------------------------------------------------
    # Error reporting
    # ----------------------------------------------------------------------

    def _emit(self, name: str, *args: Any) -> None:
        """Dispatch an event of the component registry.

        Args:
            name: name of the event.
            args: arguments of the listeners.
        """
        # Emitter of the registry, which does not exist yet while the root is created.
        events = self.ctx._root._components._events
        if name in events._hooks:
            self._callback(events.emit, name, *args)

    def _callback(self, callback: Callable[..., Any], *args: Any) -> None:
        """Call a function whose failure is only reported.

        Args:
            callback: function that may be asynchronous.
            args: arguments of the function.
        """

        async def watch(pending: Any) -> None:
            """Report the failure of an asynchronous function.

            Args:
                pending: awaitable returned by the function.
            """
            try:
                await pending
            except CAUGHT as error:
                self._report_error(error)

        try:
            # Result of the function, ignored unless it is asynchronous.
            result = callback(*args)
            if is_pending(result):
                spawn(watch(result))
        except CAUGHT as error:
            self._report_error(error)

    def _report_error(self, error: BaseException) -> None:
        """Report an error that cannot be raised to a caller.

        Args:
            error: the error.
        """
        self.ctx._root._components._report_error(self, error)


EventEmitter.mixin(Fiber, "_events", ["on"])


def _apply_schema(schema: Any, config: Any) -> Any:
    """Validate a configuration with a schema.

    Args:
        schema: `StandardSchema`, or a class with a `model_validate()` method.
        config: raw configuration.
    """

    def unwrap_result(result: Any) -> Any:
        """Return the validated value, or raise the issues.

        Args:
            result: outcome of the schema.
        """
        if not isinstance(result, Result):
            raise TypeError("validate() of a Standard Schema must return a Result")
        if result.issues:
            raise ValidationError(result.issues)
        return result.value

    async def wait(pending: Any) -> Any:
        """Unwrap the result of an asynchronous schema.

        Args:
            pending: awaitable of the outcome.
        """
        return unwrap_result(await pending)

    if callable(getattr(schema, "model_validate", None)):
        try:
            # A model with default values does not require a configuration.
            return schema.model_validate({} if config is None else config)
        except Exception as error:
            # Structured errors of pydantic.
            errors = getattr(error, "errors", None)
            if not callable(errors):
                raise
            raise ValidationError([{"message": item["msg"], "path": item["loc"]} for item in errors()]) from error
    if not callable(getattr(schema, "validate", None)):
        raise TypeError("component Config must implement Standard Schema")
    # Outcome of the validation, or an awaitable of it.
    result = schema.validate(config)
    return wait(result) if is_pending(result) else unwrap_result(result)
