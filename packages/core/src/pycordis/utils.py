"""Shared helpers, ported from upstream `packages/core/src/utils.ts`.

JavaScript features that have no direct Python counterpart are replaced here:

- `Symbol` and prototype chains: `Symbol` and `ProtoDict`;
- eagerly running promises: `spawn()`, `Handle` and `DONE`;
- `Proxy`: `Traced`, a view of an object that knows which context accesses it.
"""

from __future__ import annotations

import asyncio  # tasks and futures
import inspect  # classifies functions and awaitables
import os  # reads the settings of the terminal
import re  # splits names into words
import sys  # walks the call stack
import threading  # guards the state shared by all contexts
import types  # function types
import weakref  # caches view types without keeping classes alive
from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path  # recognizes the frames of this package
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .context import Context

# Errors of user code that are handled by the runtime. A cancelled operation of
# a component is a failure of the component, and not of the runtime.
CAUGHT = (Exception, asyncio.CancelledError)

# Directory of this package, whose frames are omitted from call sites.
_PACKAGE_DIR = str(Path(__file__).parent)

# Guards the global registry of symbols and the cache of view types.
_lock = threading.Lock()


class Symbol:
    """A unique key, compared by identity, like a JavaScript symbol."""

    # `description` is the text shown by `repr()`.
    __slots__ = ("description", "__weakref__")

    # Symbols shared by name, see `Symbol.for_()`.
    _registry: dict[str, Symbol] = {}

    def __init__(self, description: str = "") -> None:
        """Create a unique symbol.

        Args:
            description: text shown by `repr()`, which does not affect equality.
        """
        self.description = description

    @classmethod
    def for_(cls, key: str) -> Symbol:
        """Return the symbol shared by every caller using the same `key`.

        Args:
            key: name of the shared symbol.
        """
        with _lock:
            return cls._registry.setdefault(key, cls(key))

    def __repr__(self) -> str:
        """Format the symbol like JavaScript does."""
        return f"Symbol({self.description})"


class symbols:  # noqa: N801 - keeps the upstream name
    """Keys used internally and re-exposed as constants of `Context` and `Service`.

    Contexts are indexed with a `Symbol`. Hooks of ordinary objects are methods
    with a reserved name, since Python methods cannot be keyed by a symbol.
    """

    # context symbols
    shadow = Symbol.for_("cordis.shadow")  # def site of a context used by a service method
    root = Symbol.for_("cordis.root")  # root context
    filter = Symbol.for_("cordis.filter")  # listener filter
    isolate = Symbol.for_("cordis.isolate")  # isolation map
    intercept = Symbol.for_("cordis.intercept")  # interception map
    events = Symbol.for_("cordis.events")  # global event emitter
    services = Symbol.for_("cordis.services")  # service registry
    components = Symbol.for_("cordis.components")  # component registry

    # reserved names of object hooks
    caller = "__cordis_caller__"  # def site that accesses a traced object
    object_filter = "__cordis_filter__"  # listener filter of an event target
    init = "__cordis_init__"  # effect run after the construction of a component
    check = "__cordis_check__"  # availability predicate of a service
    extend = "__cordis_extend__"  # derives a service
    tracker = "__cordis_tracker__"  # tracing metadata
    merge_intercept = "__cordis_merge_intercept__"  # merges interception metadata
    resolve_intercept = "__cordis_resolve_intercept__"  # resolves interception metadata


class ProtoDict:
    """A mapping that falls back to a live parent, like a prototype chain."""

    # `own` holds the entries of this level, and `parent` is the next level.
    __slots__ = ("own", "parent")

    def __init__(self, parent: ProtoDict | None = None) -> None:
        """Create an empty level on top of `parent`.

        Args:
            parent: level consulted for the names that are missing here.
        """
        # Entries of this level.
        self.own: dict[str, Any] = {}
        self.parent = parent

    def get(self, name: str, default: Any = None) -> Any:
        """Return the nearest value of `name`.

        Args:
            name: key to look up.
            default: value returned if no level has the key.
        """
        # Level being searched.
        level: ProtoDict | None = self
        while level is not None:
            if name in level.own:
                return level.own[name]
            level = level.parent
        return default

    def __getitem__(self, name: str) -> Any:
        """Return the nearest value of `name`, or `None` like a missing property."""
        return self.get(name)

    def __setitem__(self, name: str, value: Any) -> None:
        """Set `name` to `value` on this level only."""
        self.own[name] = value

    def has_own(self, name: str) -> bool:
        """Return whether this level itself defines `name`."""
        return name in self.own

    def chain(self) -> Iterator[ProtoDict]:
        """Iterate the levels from this one to the outermost one."""
        # Level being visited.
        level: ProtoDict | None = self
        while level is not None:
            yield level
            level = level.parent


# --------------------------------------------------------------------------
# Asynchronous helpers
# --------------------------------------------------------------------------


class _Done:
    """An awaitable that is already complete."""

    # The object has no state.
    __slots__ = ()

    def __await__(self) -> Iterator[None]:
        """Complete without suspending."""
        return iter(())

    def done(self) -> bool:
        """Return `True`, like a completed future."""
        return True

    def __repr__(self) -> str:
        """Identify the constant."""
        return "DONE"


# Result of an operation that completed synchronously, so that `await` is always allowed.
DONE = _Done()

# Running tasks, since the event loop only keeps weak references to them.
_running: set[asyncio.Task[Any]] = set()


def is_pending(value: Any) -> bool:
    """Return whether `value` is an awaitable that may not be complete yet.

    Args:
        value: result of a callback that may be asynchronous.
    """
    return value is not None and value is not DONE and inspect.isawaitable(value)


async def _await(value: Awaitable[Any]) -> Any:
    """Turn any awaitable into a coroutine.

    Args:
        value: object to await.
    """
    return await value


def spawn(value: Awaitable[Any]) -> asyncio.Task[Any]:
    """Start `value` now, up to its first suspension, like calling an async function in JavaScript.

    Args:
        value: coroutine or other awaitable to run.
    """
    # The coroutine executed by the task.
    coroutine = value if inspect.iscoroutine(value) else _await(value)
    try:
        # The event loop that owns the task.
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coroutine.close()
        raise RuntimeError("asynchronous operations of a context require a running event loop") from None
    # The running task.
    task: asyncio.Task[Any] = asyncio.Task(coroutine, loop=loop, eager_start=True)
    if not task.done():
        _running.add(task)
        task.add_done_callback(_running.discard)
    return task


async def join(future: asyncio.Future[Any]) -> Any:
    """Wait for `future` without cancelling it when the waiter is cancelled.

    Args:
        future: future shared by several waiters.
    """
    if not future.done():
        await asyncio.wait({future})
    return future.result()


class Handle:
    """An awaitable view of a running task, which cannot be cancelled by its waiters."""

    # `_task` is the task being observed.
    __slots__ = ("_task",)

    def __init__(self, task: asyncio.Future[Any]) -> None:
        """Observe `task`.

        Args:
            task: task or future to wait for.
        """
        self._task = task

    def __await__(self) -> Iterator[Any]:
        """Wait for the task and return its result."""
        return join(self._task).__await__()

    def done(self) -> bool:
        """Return whether the task is complete."""
        return self._task.done()


def resolve_future(future: asyncio.Future[Any], value: Any = None) -> None:
    """Set the result of `future`, unless it is already settled.

    Args:
        future: future to resolve.
        value: result of the future.
    """
    if not future.done():
        future.set_result(value)


def reject_future(future: asyncio.Future[Any], error: BaseException) -> None:
    """Set the exception of `future`, unless it is already settled.

    Args:
        future: future to reject.
        error: exception raised to the waiters.
    """
    if not future.done():
        future.set_exception(error)


class AbortSignal:
    """Notifies the work of a component that it should stop, like the DOM `AbortSignal`."""

    def __init__(self, aborted: bool = False) -> None:
        """Create a signal.

        Args:
            aborted: whether the signal is aborted from the beginning.
        """
        # Callbacks to run on abort.
        self._callbacks: list[Callable[[], Any]] = []
        # Set when the signal is aborted.
        self._event = asyncio.Event()
        if aborted:
            self._event.set()

    @property
    def aborted(self) -> bool:
        """Whether the signal has been aborted."""
        return self._event.is_set()

    def on_abort(self, callback: Callable[[], Any]) -> None:
        """Run `callback` on abort, or immediately if the signal is already aborted.

        Args:
            callback: function without parameters.
        """
        if self.aborted:
            callback()
        else:
            self._callbacks.append(callback)

    async def wait(self) -> None:
        """Wait until the signal is aborted."""
        await self._event.wait()

    def _abort(self, report: Callable[[BaseException], None]) -> None:
        """Abort the signal once.

        Args:
            report: receives the errors raised by the callbacks.
        """
        if self.aborted:
            return
        self._event.set()
        for callback in self._callbacks:
            try:
                callback()
            except CAUGHT as error:
                report(error)
        self._callbacks.clear()


# --------------------------------------------------------------------------
# Errors and validation
# --------------------------------------------------------------------------


@dataclass(slots=True)
class Result:
    """Outcome of a Standard Schema validation; it fails if `issues` is not empty."""

    # Validated value, meaningful without issues.
    value: Any = None
    # Problems found, each a mapping with `message` and an optional `path`.
    issues: Sequence[dict[str, Any]] = field(default_factory=tuple)


class ValidationError(TypeError):
    """A value failed the validation of a schema."""

    def __init__(self, issues: Sequence[dict[str, Any]], message: str = "invalid config") -> None:
        """Format `issues` into the message.

        Args:
            issues: problems reported for the value.
            message: summary placed before the list of issues.
        """
        # Lines of the error message.
        lines = [f"{message}:"]
        for issue in issues:
            # Dotted location of the issue.
            path = ".".join(str(key) for key in issue.get("path") or ())
            lines.append(f"  - {issue['message']}" + (f" (at {path})" if path else ""))
        super().__init__("\n".join(lines))
        self.issues = issues


class SuppressedError(Exception):
    """An error raised while another one was being handled during disposal."""

    def __init__(self, error: BaseException, suppressed: BaseException, message: str = "") -> None:
        """Combine two errors.

        Args:
            error: the latest error.
            suppressed: the earlier error, which may itself be a `SuppressedError`.
            message: description of the operation.
        """
        super().__init__(f"{message}: {error!r} (suppressed {suppressed!r})")
        self.error = error
        self.suppressed = suppressed


def build_stack() -> Callable[[], list[str]]:
    """Capture the nearest call site outside this package."""
    # Frame being inspected.
    frame: types.FrameType | None = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename.startswith(_PACKAGE_DIR):
        frame = frame.f_back
    if frame is None:
        return list
    # File, line and function of the call site; the frame itself is not retained.
    filename, line, name = frame.f_code.co_filename, frame.f_lineno, frame.f_code.co_name
    return lambda: [f'File "{filename}", line {line}, in {name}']


def format_error(reason: BaseException, get_stack: Callable[[], list[str]]) -> BaseException:
    """Attach the site where a component was used to an error raised in it.

    Args:
        reason: error to annotate.
        get_stack: returns the outer call sites.
    """
    for line in get_stack():
        # Text shown after the traceback.
        note = f"component used at {line}"
        if note not in getattr(reason, "__notes__", ()):
            reason.add_note(note)
    return reason


# --------------------------------------------------------------------------
# Tracing
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Tracker:
    """Describes how an object is traced when accessed through a context."""

    # Prefix of the services exposed as attributes: `foo` maps `obj.bar` to `ctx["foo:bar"]`.
    associate: str | None = None
    # Attribute replaced by the accessing context.
    property: str | None = None
    # Whether methods see the use site only, without the def site of the object.
    no_shadow: bool = False


# Immutable types that never carry a tracker, checked first for speed.
_PLAIN_TYPES = frozenset({type(None), bool, int, float, str, bytes, list, dict, tuple, set})

# Special methods that are not forwarded by a view, or that it defines itself.
_SKIPPED_METHODS = frozenset({
    "__init__", "__new__", "__del__", "__getattribute__", "__getattr__", "__setattr__", "__delattr__",
    "__init_subclass__", "__class_getitem__", "__subclasshook__", "__reduce__", "__reduce_ex__",
    "__getstate__", "__setstate__", "__eq__", "__ne__", "__hash__", "__repr__", "__annotate__",
    "__annotate_func__",
})  # fmt: skip

# Flags of functions returning a coroutine or a generator.
_ASYNC_FLAGS = inspect.CO_COROUTINE | inspect.CO_GENERATOR | inspect.CO_ASYNC_GENERATOR


def get_tracker(value: Any) -> Tracker | None:
    """Return the tracing metadata of `value`, if any.

    Args:
        value: any object.
    """
    if type(value) in _PLAIN_TYPES or isinstance(value, type):
        return None
    # Attribute of the object, which may be unrelated for dynamic objects such as mocks.
    tracker = getattr(value, symbols.tracker, None)
    return tracker if isinstance(tracker, Tracker) else None


def get_traceable(ctx: Context, value: Any) -> Any:
    """Return `value` as seen by code running in `ctx`.

    Args:
        ctx: accessing context, which may be a shadow.
        value: any object; it is returned unchanged unless it has a tracker.
    """
    # Tracing metadata of the value.
    tracker = get_tracker(value)
    if tracker is None:
        return value
    return create_traceable(ctx, value, tracker)


def create_traceable(ctx: Context, value: Any, tracker: Tracker) -> Any:
    """Create a view of `value` accessed from `ctx`.

    Args:
        ctx: accessing context, which may be a shadow.
        value: object to view.
        tracker: tracing metadata of the object.
    """
    # The object behind an existing view.
    target = unwrap(value)
    return _view_type(type(target))(target, ctx, tracker, None)


def unwrap(value: Any) -> Any:
    """Return the object behind a view, or `value` itself.

    Args:
        value: any object.
    """
    return _get_target(value) if issubclass(type(value), Traced) else value


def get_use_site(ctx: Context) -> Context:
    """Return the context in which a service is consumed.

    Args:
        ctx: context, which may be a shadow.
    """
    return ctx if ctx._shadow is None else ctx._proto


def _find(cls: type, name: str) -> Any:
    """Find a class attribute without invoking descriptors.

    Args:
        cls: class to search with its bases.
        name: attribute name.
    """
    for base in cls.__mro__:
        if name in base.__dict__:
            return base.__dict__[name]
    return None


class Traced:
    """A view of an object that knows which context accesses it.

    Two contexts are involved in an access:

    - the def site, where the accessing code was defined, governs service resolution;
    - the use site, where the object is consumed, governs interception, isolation and effects.

    Methods run with a view whose tracked property is a *shadow*: the use site
    combined with the def site of the object itself.
    """

    # `_cx_target` is the object, `_cx_ctx` the accessing context, `_cx_tracker`
    # the metadata, and `_cx_shadow` the context seen by methods, if this view
    # is the `self` of a method. `_cx_owner`, `_cx_method_view` and `_cx_bound`
    # keep the results of `_method_view()` and `_bind_method()`.
    __slots__ = (
        "_cx_target", "_cx_ctx", "_cx_tracker", "_cx_shadow",
        "_cx_owner", "_cx_method_view", "_cx_bound", "__weakref__",
    )  # fmt: skip

    def __init__(self, target: Any, ctx: Context, tracker: Tracker, shadow: Context | None) -> None:
        """Create a view.

        Args:
            target: object to view, which is not a view itself.
            ctx: accessing context.
            tracker: tracing metadata.
            shadow: value of the tracked property within a method.
        """
        _set_target(self, target)
        _set_ctx(self, ctx)
        _set_tracker(self, tracker)
        _set_shadow(self, shadow)
        _set_method_view(self, None)
        _set_bound(self, None)

    def __getattribute__(self, name: str) -> Any:
        """Resolve an attribute on behalf of the accessing context."""
        # The object behind this view.
        target = _get_target(self)
        # Methods bound by earlier accesses.
        bound = _get_bound(self)
        if bound is not None and name in bound:
            # The method, the function behind it, and the name of an associated service that would hide it.
            call, function, full_name = bound[name]
            if (
                getattr(type(target), name, None) is function
                and name not in getattr(target, "__dict__", ())
                and (full_name is None or full_name not in _get_ctx(self)._root._services.props)
                and _is_current(self, target)
            ):
                return call
        if name == "__class__":
            return type(target)
        # Tracing metadata of the object.
        tracker = _get_tracker(self)
        # The accessing context.
        ctx = _get_ctx(self)
        if name == tracker.property:
            return _get_shadow(self) or get_use_site(ctx)
        if name == symbols.caller:
            return ctx._shadow or ctx
        # Name of the service associated with this attribute.
        full_name = None if tracker.associate is None else f"{tracker.associate}:{name}"
        if full_name is not None and full_name in ctx._root._services.props:
            return ctx._access(full_name, self)
        # Class of the object.
        cls = type(target)
        # Class attribute, before binding.
        member = _find(cls, name)
        if isinstance(member, property) and member.fget is not None:
            # Value of the attribute.
            value = member.fget(_method_view(self))
        elif isinstance(member, types.FunctionType) and name not in getattr(target, "__dict__", ()):
            # The method, which knows its caller.
            call = _bind_method(self, member)
            # A view must not refer to itself, so that it is freed at once.
            if _get_method_view(self) is not None:
                if bound is None:
                    bound = {}
                    _set_bound(self, bound)
                bound[name] = call, member, full_name
            return call
        else:
            value = getattr(target, name)
        # Tracing metadata of the value.
        inner = get_tracker(value)
        if inner is not None:
            return create_traceable(get_use_site(ctx), value, inner)
        return value

    def __setattr__(self, name: str, value: Any) -> None:
        """Assign an attribute on behalf of the accessing context."""
        # The object behind this view.
        target = _get_target(self)
        # Tracing metadata of the object.
        tracker = _get_tracker(self)
        if name in (tracker.property, symbols.caller):
            raise AttributeError(f'cannot set property "{name}" of a traced object')
        if tracker.associate is not None:
            # The accessing context.
            ctx = _get_ctx(self)
            # Name of the service associated with this attribute.
            full_name = f"{tracker.associate}:{name}"
            if full_name in ctx._root._services.props:
                ctx._assign(full_name, value, self)
                return
        # Class attribute, before binding.
        member = _find(type(target), name)
        if isinstance(member, property) and member.fset is not None:
            member.fset(_method_view(self), value)
        else:
            setattr(target, name, value)

    def __delattr__(self, name: str) -> None:
        """Delete an attribute of the object."""
        delattr(_get_target(self), name)

    def __eq__(self, other: Any) -> bool:
        """Compare the objects behind the views."""
        return bool(_get_target(self) == unwrap(other))

    def __hash__(self) -> int:
        """Hash the object behind this view."""
        return hash(_get_target(self))

    def __repr__(self) -> str:
        """Format the object behind this view."""
        return repr(_get_target(self))

    def __dir__(self) -> list[str]:
        """List the attributes of the object behind this view."""
        return dir(_get_target(self))


# Direct accessors of the slots, which bypass `Traced.__getattribute__`.
_get_target, _set_target = Traced._cx_target.__get__, Traced._cx_target.__set__  # type: ignore[attr-defined]
_get_ctx, _set_ctx = Traced._cx_ctx.__get__, Traced._cx_ctx.__set__  # type: ignore[attr-defined]
_get_tracker, _set_tracker = Traced._cx_tracker.__get__, Traced._cx_tracker.__set__  # type: ignore[attr-defined]
_get_shadow, _set_shadow = Traced._cx_shadow.__get__, Traced._cx_shadow.__set__  # type: ignore[attr-defined]
_get_owner, _set_owner = Traced._cx_owner.__get__, Traced._cx_owner.__set__  # type: ignore[attr-defined]
_get_method_view = Traced._cx_method_view.__get__  # type: ignore[attr-defined]
_set_method_view = Traced._cx_method_view.__set__  # type: ignore[attr-defined]
_get_bound, _set_bound = Traced._cx_bound.__get__, Traced._cx_bound.__set__  # type: ignore[attr-defined]

# View type of each traced class.
_view_types: weakref.WeakKeyDictionary[type, type[Traced]] = weakref.WeakKeyDictionary()


def _forward_method(name: str) -> Callable[..., Any]:
    """Create a special method that forwards to the viewed object.

    Args:
        name: name of the special method.
    """

    def forward(self: Traced, /, *args: Any, **kwargs: Any) -> Any:
        """Call the special method of the object with this view."""
        return getattr(self, name)(*args, **kwargs)

    # Name shown in tracebacks.
    forward.__name__ = name
    return forward


def _view_type(cls: type) -> type[Traced]:
    """Return the view type of `cls`, which supports the same operators.

    Python looks up special methods on the type, so they cannot be handled by
    `__getattribute__`.

    Args:
        cls: class of the viewed objects.
    """
    # Cached view type, which is usually found without the lock.
    view = _view_types.get(cls)
    if view is not None:
        return view
    with _lock:
        view = _view_types.get(cls)
        if view is None:
            # Special methods defined by the class.
            names = {
                name
                for base in cls.__mro__
                if base is not object
                for name, member in base.__dict__.items()
                if name.startswith("__") and name.endswith("__") and not name.startswith("__cordis_")
                if name not in _SKIPPED_METHODS and callable(member) and not isinstance(member, type)
            }
            # Attributes of the view type.
            namespace: dict[str, Any] = {"__slots__": ()}
            namespace.update((name, _forward_method(name)) for name in names)
            view = _view_types[cls] = type(f"Traced[{cls.__name__}]", (Traced,), namespace)
        return view


def with_property(target: Any, ctx: Context) -> Any:
    """Return a view of `target` whose tracked property is `ctx`.

    Args:
        target: object to view.
        ctx: context seen by the methods of the view.
    """
    # Metadata of the object, or the default property of a plain class component.
    tracker = get_tracker(target) or Tracker(property="ctx")
    return _view_type(type(target))(target, ctx, tracker, ctx)


def _is_current(view: Traced, target: Any) -> bool:
    """Return whether the `self` kept by `view` can be used for another call.

    Args:
        view: view that has a method view.
        target: object behind the view.
    """
    # The kept `self`.
    kept = _get_method_view(view)
    # A call may have stored properties on its context, which the next call must not see.
    return getattr(target, _get_tracker(view).property) is _get_owner(view) and not _get_shadow(kept)._own


def _method_view(view: Traced) -> Any:
    """Return the `self` of the methods called through `view`.

    Args:
        view: view through which a method is accessed.
    """
    # Tracing metadata of the object.
    tracker = _get_tracker(view)
    if tracker.no_shadow or tracker.property is None or _get_shadow(view) is not None:
        return view
    # The object behind the view.
    target = _get_target(view)
    # Result of an earlier call.
    kept = _get_method_view(view)
    if kept is not None:
        if _is_current(view, target):
            return kept
        # The methods bound to it are outdated as well.
        _set_method_view(view, None)
        _set_bound(view, None)
    # Context held by the object, whose def site governs its accesses.
    owner = getattr(target, tracker.property, None)
    if owner is None:
        return view
    # The accessing context.
    ctx = _get_ctx(view)
    # Context seen by the method.
    shadow = get_use_site(ctx)._create_shadow(owner._shadow or owner)
    kept = type(view)(target, ctx, tracker, shadow)
    _set_owner(view, owner)
    _set_method_view(view, kept)
    return kept


# Whether functions evaluate their annotations on demand, as of Python 3.14.
_LAZY_ANNOTATIONS = sys.version_info >= (3, 14)


def _bind_method(view: Traced, function: types.FunctionType) -> Callable[..., Any]:
    """Bind `function` to the object seen by the accessing context.

    Args:
        view: view through which the method is accessed.
        function: function defined by the class.
    """
    # The method with its shadowed `self`.
    method = types.MethodType(function, _method_view(view))
    if _get_tracker(view).no_shadow or function.__code__.co_flags & _ASYNC_FLAGS:
        return method
    # Context in which the result is consumed.
    use_site = get_use_site(_get_ctx(view))

    def call(*args: Any, **kwargs: Any) -> Any:
        """Call the method and trace its result for the caller."""
        return get_traceable(use_site, method(*args, **kwargs))

    # Same as `functools.update_wrapper()`, which is much slower.
    call.__module__ = function.__module__
    call.__name__ = function.__name__
    call.__qualname__ = function.__qualname__
    call.__doc__ = function.__doc__
    call.__type_params__ = function.__type_params__
    if _LAZY_ANNOTATIONS:
        call.__annotate__ = function.__annotate__  # type: ignore[attr-defined]
    else:
        call.__annotations__ = function.__annotations__
    if function.__dict__:
        call.__dict__.update(function.__dict__)
    call.__wrapped__ = function  # type: ignore[attr-defined]
    return call


# --------------------------------------------------------------------------
# Text
# --------------------------------------------------------------------------

# Position between two words of a name in camel case.
_WORD_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def hyphenate(name: str) -> str:
    """Convert `fooBar`, `FooBar` or `foo_bar` to `foo-bar`.

    Args:
        name: name of a function, class or variable.
    """
    return _WORD_BOUNDARY.sub("-", name).replace("_", "-").lower()


def _enable_ansi(stream: Any) -> bool:
    """Let the Windows console behind `stream` interpret color sequences, and return whether it does.

    Args:
        stream: text stream connected to a terminal.
    """
    if sys.platform != "win32":
        return True
    import ctypes  # calls the console functions of Windows
    import msvcrt  # finds the console of the stream

    # Functions of the operating system.
    kernel32 = ctypes.windll.kernel32
    # Current mode of the console.
    mode = ctypes.c_uint32()
    try:
        # Handle of the console.
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
    except (OSError, ValueError):
        return False
    # 4 is `ENABLE_VIRTUAL_TERMINAL_PROCESSING`.
    return bool(kernel32.GetConsoleMode(handle, ctypes.byref(mode)) and kernel32.SetConsoleMode(handle, mode.value | 4))


def supports_color(stream: Any) -> int:
    """Return the colors supported by `stream`: 0 for none, 1 for 16, 2 for 256, and 3 for all of them.

    The environment variables `NO_COLOR` and `FORCE_COLOR` take precedence.

    Args:
        stream: text stream, or `None`.
    """
    if os.environ.get("NO_COLOR"):
        return 0
    # Level requested by the user.
    forced = os.environ.get("FORCE_COLOR")
    if forced is not None:
        return min(int(forced), 3) if forced.isdecimal() else int(forced.lower() != "false")
    # Kind of the terminal.
    term = os.environ.get("TERM", "")
    if stream is None or not stream.isatty() or term == "dumb":
        return 0
    if os.environ.get("COLORTERM") in ("truecolor", "24bit"):
        return 3
    if sys.platform == "win32":
        return 3 if _enable_ansi(stream) else 0
    return 2 if "256" in term else 1
