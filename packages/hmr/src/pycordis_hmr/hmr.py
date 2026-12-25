"""Replacement of changed components, ported from upstream `packages/hmr/src/index.ts`."""

from __future__ import annotations

import asyncio
import importlib
import logging
import os
import sys
from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextvars import ContextVar  # recognizes a nested transaction
from dataclasses import dataclass, field
from enum import StrEnum
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path
from types import ModuleType
from typing import Any

from pycordis import Context, Fiber, Result as Validation, Runtime, Service
from pycordis.utils import is_pending
from pycordis_spec import Spec

from . import watch
from .modules import Backup, FreshFinder, ModuleGraph, ancestors, canonical, closure, is_library, namespace

# Reports the changes, and the errors of the new modules.
logger = logging.getLogger("pycordis.hmr")

# Default options of the watcher.
_WATCH = {
    "enabled": False,
    "files": [".", "!**/.*", "!**/__pycache__", "!**/node_modules", "!**/site-packages"],
    "interval": 1,
    "debounce": 0.1,
}
# Packages whose calls lead to a changed module.
_IMPORTERS = ("pycordis_hmr", "importlib", "_frozen_importlib", "_frozen_importlib_external")
# Transaction in which the current code runs.
_transaction: ContextVar[object | None] = ContextVar("pycordis.hmr.transaction", default=None)


class SkipReason(StrEnum):
    """Why a change cannot be applied while the application is running."""

    # The module belongs to the program that runs the application.
    HOST_MODULE = "host-module"
    # The module is an extension module, which a process cannot load again.
    NATIVE_ADDON = "native-addon"
    # The modules that provided one component now provide different ones.
    AMBIGUOUS_EXPORT = "ambiguous-export"


@dataclass(slots=True)
class Abort:
    """Components that keep running, because a new module of theirs failed; the next transaction with these files retries them."""

    # Names of the modules that were restored.
    modules: list[str]
    # The first error.
    error: Exception


@dataclass(slots=True)
class Skip:
    """A change that needs a restart."""

    # Names of the modules.
    modules: list[str]
    # Why it was not applied.
    reason: SkipReason


@dataclass(slots=True)
class Result:
    """Outcome of a transaction, in which each change is applied, aborted or skipped."""

    # Fibers that were replaced, some of which may have failed to load.
    settled: list[Fiber] = field(default_factory=list)
    # Changes with errors.
    aborted: list[Abort] = field(default_factory=list)
    # Changes that need a restart.
    skipped: list[Skip] = field(default_factory=list)


class _AmbiguousError(Exception):
    """The replacement of a component is not unique."""


@dataclass(slots=True, eq=False)
class _Attempt:
    """The import of a changed component."""

    # Record of the component.
    runtime: Runtime
    # Module that provides the component.
    source: str
    # Its attributes that hold the component; an empty one is the module itself.
    attributes: list[str]
    # The other modules that hold the component, with their attributes.
    others: dict[str, list[str]]
    # Text for the log.
    label: str
    # Changed modules that the component depended on.
    modules: set[str]
    # The new component.
    replacement: Any = None
    # Why there is none.
    error: Exception | None = None
    # Modules that were loaded for the first time.
    loaded: list[str] = field(default_factory=list)


@dataclass(slots=True, eq=False)
class _Unit:
    """Components that share changed modules, and hence are replaced together or not at all."""

    # Imports of the components.
    attempts: list[_Attempt] = field(default_factory=list)
    # Changed modules of the components.
    modules: set[str] = field(default_factory=set)

    @property
    def error(self) -> Exception | None:
        """The first failure, or else a reason to skip the unit, if there is any."""
        # Errors of the imports.
        errors = [attempt.error for attempt in self.attempts if attempt.error is not None]
        return min(errors, key=lambda error: isinstance(error, _AmbiguousError), default=None)


def _follow(module: ModuleType, attribute: str) -> Any:
    """Return an attribute of a module, or `None` if it does not exist.

    Args:
        module: a loaded module.
        attribute: dotted name, which is empty for the module itself.
    """
    # Object reached so far.
    value: Any = module
    for index, part in enumerate(attribute.split(".") if attribute else ()):
        value = namespace(module).get(part) if index == 0 else getattr(value, part, None)
    return value


def _holding(module: Any, component: Any) -> list[str]:
    """Return the attributes of a module that hold a component, the most specific one first.

    Args:
        module: a loaded module.
        component: the component.
    """
    if not isinstance(module, ModuleType):
        return []
    if module is component:
        return [""]
    # Name under which a function or class was defined, if it is one.
    name = getattr(component, "__qualname__", None)
    # Attributes found so far, starting with that name.
    result = [name] if isinstance(name, str) and name.isascii() and _follow(module, name) is component else []
    return result + [key for key, value in list(namespace(module).items()) if value is component and key != name]


def _trim(error: Exception) -> Exception:
    """Remove the calls that lead to the changed module from the traceback of an error.

    Args:
        error: error of an import.
    """
    # Calls that remain.
    trace = error.__traceback__
    while trace is not None and trace.tb_frame.f_globals.get("__name__", "").partition(".")[0] in _IMPORTERS:
        trace = trace.tb_next
    # An error without any other call, such as a missing module, keeps its traceback.
    return error if trace is None else error.with_traceback(trace)


def _is_duration(value: Any) -> bool:
    """Return whether `value` is a number of seconds.

    Args:
        value: raw option.
    """
    return type(value) in (int, float) and value >= 0


class HmrSchema:
    """Validator of the options of `Hmr`."""

    # Description and type of each option of the watcher.
    fields = {
        "enabled": ("a boolean", lambda value: isinstance(value, bool)),
        "files": ("an array of strings", lambda value: isinstance(value, list) and all(type(item) is str for item in value)),
        "interval": ("a positive number", lambda value: _is_duration(value) and value > 0),
        "debounce": ("a number that is not negative", _is_duration),
    }

    @staticmethod
    def validate(value: Any) -> Validation:
        """Validate the options and add the defaults.

        Args:
            value: raw options, all of which may be omitted.
        """
        if value is not None and not isinstance(value, dict):
            return Validation(issues=[{"message": "expect a map of options", "path": ()}])
        # Problems found so far.
        issues = [{"message": f'unknown key "{key}"', "path": (key,)} for key in value or {} if key != "watch"]
        # Options of the watcher.
        options = (value or {}).get("watch")
        if options is not None and not isinstance(options, dict):
            return Validation(issues=[*issues, {"message": "watch must be a map", "path": ("watch",)}])
        options = {key: item for key, item in (options or {}).items() if item is not None}
        for key, item in options.items():
            if key not in HmrSchema.fields:
                issues.append({"message": f'unknown key "{key}"', "path": ("watch", key)})
            elif not HmrSchema.fields[key][1](item):
                issues.append({"message": f"{key} must be {HmrSchema.fields[key][0]}", "path": ("watch", key)})
        return Validation(issues=issues) if issues else Validation({"watch": {**_WATCH, **options}})


class Hmr(Service):
    """Replaces the components of changed modules in place, as the service `std:hmr`.

    The option `watch` is a map:

    - `enabled`: whether to follow the changes of files, `False` by default;
    - `files`: files and directories, relative to the config file or else to the
      working directory, and patterns of excluded ones, which start with `!`;
    - `interval`: seconds between two checks, 1 by default;
    - `debounce`: seconds without another change before reloading, 0.1 by default.
    """

    # Validator of the options.
    Config = HmrSchema

    def __init__(self, ctx: Context, config: dict[str, Any]) -> None:
        """Provide the service.

        Args:
            ctx: context of the component.
            config: options, see the class.
        """
        super().__init__(ctx, "std:hmr")
        self.config = config
        # Container of the declaration, if it is written in a config file.
        host = ctx[Spec.host_key]
        # Directory to which the watched files are relative.
        self.base_dir = Path(host.base_dir if host is not None else Path.cwd())
        # Imports between the modules.
        self._graph = ModuleGraph()
        # Modules of the program, which are never replaced.
        self._host_modules: set[str] = set()
        # Lets transactions run one at a time.
        self._lock = asyncio.Lock()
        # The running transaction.
        self._current: object | None = None
        # Loads changed files.
        self._finder = FreshFinder()

        def setup() -> Callable[[], None]:
            """Register the finder, and return the inverse."""
            sys.meta_path.insert(0, self._finder)
            return lambda: sys.meta_path.remove(self._finder)

        ctx.effect(setup, "hmr.finder")

    async def __cordis_init__(self) -> Any:
        """Find the modules of the program, and start the watcher."""
        # Loaded modules.
        modules = dict(sys.modules)
        await asyncio.to_thread(self._graph.prepare, modules)
        self._host_modules = await asyncio.to_thread(
            closure, ["__main__", __name__], lambda name: self._graph.edges(name, modules)
        )
        # Options of the watcher.
        options = self.config["watch"]
        if options["enabled"] and options["files"]:
            # State of the files before any change.
            states = await asyncio.to_thread(watch.scan, self.base_dir, options["files"])
            self._info("watching %s", str(self.base_dir))
            # Task that polls the files.
            task = asyncio.get_running_loop().create_task(self._watch(states))
            yield lambda: task.cancel() and None

    def _info(self, text: str, *args: Any) -> None:
        """Log a message to `std:logger`, or else to the `logging` module, which drops it by default.

        Args:
            text: message with placeholders.
            args: values of the placeholders.
        """
        # Logging service of the application, if there is one.
        service = self.ctx[Context.root].get("std:logger")
        (logger if service is None else service("hmr")).info(text, *args)

    def _describe(self, name: str) -> str:
        """Return the path of a module relative to `base_dir`, or its name if it is somewhere else.

        Args:
            name: name of the module.
        """
        # File of the module.
        module = sys.modules.get(name)
        file = self._graph.file(module) if isinstance(module, ModuleType) else None
        # Canonical directory, to compare it with the file.
        base = canonical(self.base_dir)
        return os.path.relpath(file, base) if file is not None and base in ancestors(file) else name

    async def _watch(self, states: watch.States) -> None:
        """Reload the changes of the watched files.

        Args:
            states: state of the files when the watcher starts.
        """
        # Options of the watcher.
        options = self.config["watch"]
        # Files whose changes could not be applied because of an error.
        retained: set[str] = set()
        while True:
            await asyncio.sleep(options["interval"])
            # Files that changed since the last transaction.
            changed: set[str] = set()
            while True:
                # Current state of the files.
                current = await asyncio.to_thread(watch.scan, self.base_dir, options["files"])
                # Files that were changed, added or removed.
                latest = {path for path in states.keys() | current.keys() if states.get(path) != current.get(path)}
                states = current
                # Modules that were loaded since the last check, before their files change.
                await asyncio.to_thread(self._graph.record, dict(sys.modules))
                if not latest:
                    break
                changed |= latest
                # An editor may write several files, or one file in several steps.
                await asyncio.sleep(options["debounce"])
            if not changed:
                continue
            logger.debug("changes detected at %s", ", ".join(sorted(changed)))
            # Previous failures may be repaired by these changes.
            files = changed | {path for path in retained if os.path.exists(path)}
            try:
                # Outcome of the transaction.
                result = await self.reconcile(lambda files=files: files)
            except Exception as error:
                logger.warning("cannot reload the changes", exc_info=error)
                retained = files
                continue
            if result.skipped:
                # Description of each change.
                lines = [f"- {self._describe(name)} ({skip.reason})" for skip in result.skipped for name in skip.modules]
                logger.warning("skipped changes, which apply after a restart:\n%s", "\n".join(lines))
            retained = files if result.aborted else set()

    async def reconcile(
        self, callback: Callable[[], Iterable[str | os.PathLike[str]] | Awaitable[Iterable[str | os.PathLike[str]]]]
    ) -> Result:
        """Run `callback`, and replace the components whose files it changed.

        Transactions run one at a time. One that is started by `callback` is
        rejected. An error of `callback` is raised, and nothing is replaced.

        A changed module that no component depends on is loaded again by its
        next import, while existing references keep the previous one.

        Args:
            callback: returns the absolute paths of the changed files, or of
                directories that contain them. It may be asynchronous.
        """
        if self._current is not None and _transaction.get() is self._current:
            raise RuntimeError("cannot start a transaction inside another transaction")
        async with self._lock:
            # Identity of this transaction.
            self._current = object()
            # Restores the variable.
            token = _transaction.set(self._current)
            try:
                # Imports of the running modules, before `callback` changes their files.
                await asyncio.to_thread(self._graph.record, dict(sys.modules))
                # Changed paths, or an awaitable of them.
                paths = callback()
                return await self._reconcile(await paths if is_pending(paths) else paths)
            finally:
                _transaction.reset(token)
                self._current = None

    async def _reconcile(self, paths: Iterable[str | os.PathLike[str]]) -> Result:
        """Replace the components that depend on changed files.

        Args:
            paths: absolute paths of files and directories.
        """
        # Outcome of the transaction.
        result = Result()
        # Paths as they are written, and those that they lead to.
        roots: set[str] = set()
        for path in paths:
            if not os.path.isabs(path):
                raise ValueError(f"invalid path {os.fspath(path)!r}, expect an absolute path")
            roots |= {os.path.normcase(os.path.abspath(path)), canonical(path)}
        if not roots:
            return result
        self._finder.roots |= roots
        self._graph.forget(roots)
        # The search paths of Python remember the content of directories.
        importlib.invalidate_caches()

        # Reading many files takes a while, so it is done ahead of the synchronous part.
        modules = dict(sys.modules)
        await asyncio.to_thread(self._graph.prepare, modules)
        # From here on, no other code runs until the components are replaced.
        fibers = self._apply(self._match(roots, result), result)
        # Declarations whose component could not be imported so far.
        specs = self._retry()

        for fiber in fibers:
            await fiber.settle()
        for spec in specs:
            while (inertia := spec.inertia) is not None:
                await inertia
            if spec.fiber is not None:
                fibers.append(spec.fiber)
        await asyncio.to_thread(self._graph.record, dict(sys.modules))
        # A fiber may have been disposed by another one that contains it.
        result.settled = [fiber for fiber in fibers if fiber.runtime is not None and fiber in fiber.runtime.fibers]
        return result

    def _retry(self) -> list[Spec]:
        """Load the declarations again that have failed, and return them."""
        # Record of the declarations.
        runtime = self.ctx[Context.components].get(Spec)
        # Declarations that are running.
        specs = [fiber.snapshot.value for fiber in runtime.fibers] if runtime is not None else []
        return [spec for spec in specs if isinstance(spec, Spec) and spec.retry()]

    def _match(self, roots: set[str], result: Result) -> set[str]:
        """Return the changed modules that can be loaded again, and report the others.

        Args:
            roots: canonical paths of the changed files and directories.
            result: receives the modules that need a restart.
        """
        # Changed modules.
        changed: set[str] = set()
        for name, module in list(sys.modules.items()):
            # File of the module.
            file = self._graph.file(module) if isinstance(module, ModuleType) and not is_library(name) else None
            if file is None or roots.isdisjoint(ancestors(file)):
                continue
            if name in self._host_modules:
                result.skipped.append(Skip([name], SkipReason.HOST_MODULE))
            elif file.endswith(tuple(map(os.path.normcase, EXTENSION_SUFFIXES))):
                result.skipped.append(Skip([name], SkipReason.NATIVE_ADDON))
            else:
                changed.add(name)
        return changed

    def _apply(self, changed: set[str], result: Result) -> list[Fiber]:
        """Import the new modules and replace the components, or restore the previous modules after an error.

        Args:
            changed: names of the changed modules.
            result: receives the changes that were not applied.

        Returns:
            the replaced fibers, which are restarting.
        """
        if not changed:
            return []
        # Loaded modules, and the imports between them.
        modules = {name: module for name, module in sys.modules.items() if isinstance(module, ModuleType)}
        edges = {name: self._graph.edges(name, modules) for name in modules}
        # Modules that import a module.
        importers: dict[str, set[str]] = {}
        for name, targets in edges.items():
            if name not in self._host_modules:
                for target in targets:
                    importers.setdefault(target, set()).add(name)
        # The changed modules, and all modules that depend on them.
        evicted = closure(changed, lambda name: importers.get(name, ()), lambda name: name in self._host_modules)
        # Changed components.
        attempts = self._discover(evicted, edges)

        # The previous modules.
        backup = Backup(evicted)
        # Modules that remain, none of which depends on a changed one.
        retained = set(sys.modules)
        try:
            for attempt in attempts:
                self._import(attempt)
            # Modules by name, where a new module that failed is represented by the previous one.
            known = {**backup.modules, **sys.modules}
            # Imports between the new modules.
            new_edges = {name: self._graph.edges(name, known, latest=True) for name in known if name not in retained}
            units, restored = self._partition(attempts, evicted, edges, new_edges)
        except BaseException:
            # Such as `sys.exit()` in a module.
            for name in set(sys.modules) - retained:
                del sys.modules[name]
            backup.restore(evicted)
            raise
        for name in {name for attempt in attempts for name in attempt.loaded}:
            # A module that was loaded together with one that is restored refers to the wrong version.
            if closure([name], lambda name: new_edges.get(name, ())) & restored:
                sys.modules.pop(name, None)
        backup.restore(restored)

        # Replaced fibers.
        fibers: list[Fiber] = []
        for unit in units:
            # Why the unit is not replaced, if so.
            error = unit.error
            if isinstance(error, _AmbiguousError):
                result.skipped.append(Skip(sorted(unit.modules), SkipReason.AMBIGUOUS_EXPORT))
            elif error is not None:
                result.aborted.append(Abort(sorted(unit.modules), error))
            else:
                for attempt in unit.attempts:
                    self._info("reload component at %s", attempt.label)
                    try:
                        fibers += self.ctx[Context.components].replace(attempt.runtime.component, attempt.replacement)
                    except Exception as failure:
                        logger.warning("cannot reload component at %s", attempt.label, exc_info=failure)
        return fibers

    def _discover(self, evicted: set[str], edges: dict[str, set[str]]) -> list[_Attempt]:
        """Find the components that are provided by changed modules.

        A module that merely imports a component does not provide it.

        Args:
            evicted: names of the changed modules.
            edges: imports of each module.
        """
        # Components found so far.
        attempts: list[_Attempt] = []
        for runtime in self.ctx[Context.components].values():
            # The component as it was registered.
            component = runtime.component
            # Changed modules that hold the component, with their attributes.
            holders = {name: found for name in sorted(evicted) if (found := _holding(sys.modules.get(name), component))}
            if not holders:
                continue
            # Modules in which the component was defined, according to its attributes.
            definitions = [getattr(item, "__module__", None) for item in (component, runtime.callback)]
            if isinstance(component, ModuleType):
                definitions = [namespace(component).get("__name__")]
            # Module that provides the component.
            source = next((name for name in definitions if _holding(sys.modules.get(name), component)), None)
            if source is None:
                # A module that got the component from another one is not its source.
                source = next(
                    (
                        name
                        for name in holders
                        if not any(_holding(sys.modules.get(target), component) for target in edges[name] - {name})
                    ),
                    None,
                )
            if source not in holders:
                continue
            # Changed modules that the component depends on.
            reached = closure([source], lambda name: edges.get(name, ()), lambda name: name not in evicted)
            others = {name: found for name, found in holders.items() if name != source}
            attempts.append(_Attempt(runtime, source, holders[source], others, self._describe(source), reached))
        return attempts

    def _import(self, attempt: _Attempt) -> None:
        """Import the replacement of a component.

        Args:
            attempt: the component, which receives the replacement or the error.
        """
        # Modules that are already loaded.
        before = set(sys.modules)
        # Tells whether an object is a component.
        resolve = self.ctx[Context.components].resolve

        def load(name: str, attributes: Sequence[str]) -> Any:
            """Import a module and return its component, or `None` if there is none.

            Args:
                name: name of the module.
                attributes: attributes that held the previous component.
            """
            # The new module.
            module = importlib.import_module(name)
            return next((value for item in attributes if resolve(value := _follow(module, item)) is not None), None)

        try:
            attempt.replacement = load(attempt.source, attempt.attributes)
            if attempt.replacement is None:
                # The component may have moved, in which case its users import it from elsewhere.
                found = [value for name, attributes in attempt.others.items() if (value := load(name, attributes)) is not None]
                if not found:
                    raise TypeError(f"{attempt.label} does not provide the component <{attempt.runtime.name}> any more")
                if any(value is not found[0] for value in found):
                    raise _AmbiguousError
                attempt.replacement = found[0]
        except Exception as error:
            attempt.error = error
            if not isinstance(error, _AmbiguousError):
                logger.error("cannot import the changes of %s", attempt.label, exc_info=_trim(error))
        attempt.loaded = [name for name in sys.modules if name not in before]

    def _partition(
        self, attempts: list[_Attempt], evicted: set[str], edges: dict[str, set[str]], new_edges: dict[str, set[str]]
    ) -> tuple[list[_Unit], set[str]]:
        """Group the components that share changed modules, before or after the change.

        Args:
            attempts: imports of the components.
            evicted: names of the changed modules.
            edges: imports of each module before the change.
            new_edges: imports of each new module.

        Returns:
            the groups, and the names of the modules to restore.
        """
        # Groups found so far, which share no module.
        units: list[_Unit] = []
        for attempt in attempts:
            # Modules that lead to the new component.
            starts = [attempt.source, *(attempt.others if attempt.replacement is None else ())]
            reached = closure(starts, lambda name: new_edges.get(name, ()), lambda name: name not in new_edges)
            # Group of this component, merged with those that share a module with it.
            unit = _Unit([attempt], attempt.modules | (reached & evicted))
            for other in [other for other in units if other.modules & unit.modules]:
                units.remove(other)
                unit = _Unit(other.attempts + unit.attempts, other.modules | unit.modules)
            units.append(unit)
        # Groups that are not replaced.
        kept = [unit for unit in units if unit.error is not None]
        # A changed module outside all groups is restored with the groups that it
        # depends on, unless it also depends on one that is replaced.
        for name in evicted.difference(*(unit.modules for unit in units)):
            reached = closure([name], lambda name: edges.get(name, ()), lambda name: name not in evicted)
            if not any(reached & unit.modules for unit in units if unit.error is None):
                for unit in kept:
                    if reached & unit.modules:
                        unit.modules.add(name)
        return units, {name for unit in kept for name in unit.modules}
