"""Access to the loaded modules, the counterpart of upstream `packages/hmr/src/runtime/modules.ts`."""

from __future__ import annotations

import ast  # finds the imports of a module
import importlib.util
import os
import sys
import weakref  # remembers modules while they are used
from collections.abc import Callable, Iterable, Iterator, Mapping
from importlib.machinery import ModuleSpec, SourceFileLoader
from types import CodeType, ModuleType
from typing import Any, NamedTuple, TypeGuard


class Request(NamedTuple):
    """An import statement."""

    # Number of leading dots.
    level: int
    # Dotted name of the module, which may be empty after dots.
    module: str
    # Imported names of a `from` statement, or `None` for `import module`.
    names: tuple[str, ...] | None
    # Whether the statement binds the outermost package, like `import a.b`.
    binds_package: bool = False


def is_module(value: Any) -> TypeGuard[ModuleType]:
    """Return whether an object is a real module.

    `isinstance()` is not enough: extension libraries such as `cryptography` register
    objects that only claim to be modules, and that cannot be read or replaced like one.

    Args:
        value: object from `sys.modules`, or from a module.
    """
    return issubclass(type(value), ModuleType)


def namespace(module: ModuleType) -> dict[str, Any]:
    """Return the attributes of a module, without loading a lazy one.

    Args:
        module: a loaded module.
    """
    return ModuleType.__getattribute__(module, "__dict__")


def canonical(path: str | os.PathLike[str]) -> str:
    """Return the identity of a file, whatever the way in which its path is written.

    Args:
        path: absolute path.
    """
    return os.path.normcase(os.path.realpath(path))


def ancestors(path: str) -> Iterator[str]:
    """Return a path and all directories that contain it.

    Args:
        path: absolute path.
    """
    # Path of the previous step.
    previous = None
    while path != previous:
        yield path
        previous, path = path, os.path.dirname(path)


def is_library(name: str) -> bool:
    """Return whether a module belongs to the standard library, which never changes.

    Args:
        name: dotted name of the module.
    """
    return name.partition(".")[0] in sys.stdlib_module_names


def closure(
    roots: Iterable[str], edges: Callable[[str], Iterable[str]], stop: Callable[[str], bool] = lambda name: False
) -> set[str]:
    """Return the modules reachable from others.

    Args:
        roots: names of the first modules.
        edges: returns the names of the modules imported by a module.
        stop: returns whether to leave out a module, and what is only reachable through it.
    """
    # Modules found so far, and those whose imports have not been followed yet.
    result: set[str] = set()
    queue = list(roots)
    while queue:
        # Module to follow next.
        name = queue.pop()
        if name not in result and not stop(name):
            result.add(name)
            queue.extend(edges(name))
    return result


def _is_type_checking(test: ast.expr) -> bool:
    """Return whether a condition is `TYPE_CHECKING`.

    Args:
        test: condition of an `if` statement.
    """
    return "TYPE_CHECKING" in (getattr(test, "id", None), getattr(test, "attr", None))


def find_requests(source: str | bytes) -> list[Request]:
    """Return the imports of a module, including those within functions.

    Imports for type checkers are left out. A module with a syntax error has none.

    Args:
        source: source code.
    """
    try:
        # Nodes that have not been visited yet.
        nodes: list[ast.AST] = [ast.parse(source)]
    except (SyntaxError, ValueError):
        return []
    # Imports found so far.
    requests: list[Request] = []
    while nodes:
        # Statement, or a part of one.
        node = nodes.pop()
        if isinstance(node, ast.Import):
            requests += [Request(0, alias.name, None, alias.asname is None) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            requests.append(Request(node.level, node.module or "", tuple(alias.name for alias in node.names)))
        elif isinstance(node, ast.If) and _is_type_checking(node.test):
            nodes += node.orelse
        elif not isinstance(node, ast.expr):
            # An expression contains no statement.
            nodes += ast.iter_child_nodes(node)
    return requests


# Imports by file, with the state of the file. Reading them takes a while, so they are shared by all instances.
_cache: dict[str, tuple[tuple[int, int], list[Request]]] = {}


class ModuleGraph:
    """The imports between the loaded modules.

    Python does not record them, so they are read from the source code, once per version of a file.
    """

    def __init__(self) -> None:
        """Create a graph; its content is read when it is needed."""
        # Canonical path by path of a file or its directory, since following links is slow.
        self._paths: dict[str, str] = {}
        # Files whose cached imports are up to date.
        self._current: set[str] = set()
        # Imports of the modules at the time when they were loaded, since their files may have changed.
        self._loaded: weakref.WeakKeyDictionary[ModuleType, list[Request]] = weakref.WeakKeyDictionary()

    def file(self, module: ModuleType) -> str | None:
        """Return the canonical path of a module, if it was loaded from a file.

        Args:
            module: a loaded module.
        """
        # Path recorded by the import system.
        path = namespace(module).get("__file__")
        if not isinstance(path, str):
            return None
        if path not in self._paths:
            # Directory, which many modules have in common, and own name.
            directory, name = os.path.split(path)
            if os.path.islink(path):
                self._paths[path] = canonical(path)
            else:
                if directory not in self._paths:
                    self._paths[directory] = canonical(directory)
                self._paths[path] = os.path.join(self._paths[directory], os.path.normcase(name))
        return self._paths[path]

    def forget(self, roots: set[str]) -> None:
        """Check the state of changed files and links again.

        Args:
            roots: changed files and directories, both as written and as canonical paths.
        """
        for path in [*self._paths, *self._current]:
            # The canonical path is that before the change.
            if not roots.isdisjoint([*ancestors(os.path.normcase(path)), *ancestors(self._paths.get(path, path))]):
                self._paths.pop(path, None)
                self._current.discard(path)

    def prepare(self, modules: Mapping[str, ModuleType]) -> None:
        """Read what the other methods need, which takes a while.

        Args:
            modules: modules by name.
        """
        for name, module in modules.items():
            if is_module(module) and not is_library(name):
                self.file(module)
                self.requests(module)
        self.record(modules)

    def record(self, modules: Mapping[str, ModuleType]) -> None:
        """Remember the imports of the modules that were loaded since the last call.

        Args:
            modules: modules by name.
        """
        for name, module in modules.items():
            if is_module(module) and not is_library(name) and module not in self._loaded:
                self._loaded[module] = self.requests(module)

    def requests(self, module: ModuleType) -> list[Request]:
        """Return the imports of a module.

        Args:
            module: a loaded module.
        """
        # Attributes and file of the module.
        attributes = namespace(module)
        path = attributes.get("__file__")
        if not isinstance(path, str) or not path.endswith((".py", ".pyw")):
            # The main module of an executable is stored in an archive.
            get_source = getattr(attributes.get("__loader__"), "get_source", None)
            try:
                return find_requests(get_source(attributes["__name__"]) or "") if get_source else []
            except (ImportError, OSError, SyntaxError):
                return []
        if path in self._current:
            return _cache[path][1]
        try:
            # State of the file.
            status = os.stat(path)
            state = (status.st_mtime_ns, status.st_size)
            # Imports read earlier.
            cached = _cache.get(path)
            if cached is None or cached[0] != state:
                with open(path, "rb") as file:
                    cached = _cache[path] = (state, find_requests(file.read()))
            self._current.add(path)
            return cached[1]
        except OSError:
            return []

    def edges(self, name: str, modules: Mapping[str, ModuleType], latest: bool = False) -> set[str]:
        """Return the modules imported by a module.

        Args:
            name: name of the module.
            modules: modules by name; an import of any other module is left out.
            latest: whether to read the current file, rather than the version that was loaded.
        """
        # The importing module.
        module = modules.get(name)
        if not is_module(module) or is_library(name):
            return set()
        # Attributes of the module, and its package.
        attributes = namespace(module)
        package = attributes.get("__package__") or ""
        # Imported modules found so far.
        result: set[str] = set()
        # Imports of the requested version.
        requests = None if latest else self._loaded.get(module)
        for level, target, names, binds_package in self.requests(module) if requests is None else requests:
            if level:
                try:
                    # Absolute name of the module.
                    target = importlib.util.resolve_name("." * level + target, package)
                except ImportError:
                    continue
            if names is None:
                result.add(target)
                while binds_package and "." in target:
                    target = target.rpartition(".")[0]
                    result.add(target)
                continue
            for item in names:
                # Submodule that the name may refer to.
                submodule = modules.get(f"{target}.{item}")
                if submodule is None or target not in modules:
                    result.add(target)
                else:
                    result.add(f"{target}.{item}")
                    # The package may provide something else under this name.
                    if namespace(modules[target]).get(item, submodule) is not submodule:
                        result.add(target)
        return {item for item in result if item in modules and not is_library(item)}


class _FreshLoader(SourceFileLoader):
    """Compiles the source code each time.

    Python recognizes outdated bytecode by the size of the source file and the
    second in which it was changed, which misses quick successive changes.
    """

    def get_code(self, fullname: str) -> CodeType | None:
        """Return the code of the module.

        Args:
            fullname: name of the module.
        """
        return self.source_to_code(self.get_data(self.path), self.path)


class FreshFinder:
    """Loads the files that changed during this process without their bytecode; it belongs at the start of `sys.meta_path`."""

    def __init__(self) -> None:
        """Create a finder without files."""
        # Canonical paths of the changed files and directories.
        self.roots: set[str] = set()

    def find_spec(self, name: str, path: Any = None, target: ModuleType | None = None) -> ModuleSpec | None:
        """Describe how a changed module is loaded, or return `None` for other modules.

        Args:
            name: name of the module.
            path: search path of a submodule.
            target: module that is reloaded.
        """
        if not self.roots or is_library(name):
            return None
        for finder in sys.meta_path:
            if isinstance(finder, FreshFinder) or not hasattr(finder, "find_spec"):
                continue
            # Regular description of the module.
            spec = finder.find_spec(name, path, target)
            if spec is None:
                continue
            # Loader chosen by Python.
            loader = spec.loader
            if type(loader) is SourceFileLoader and not self.roots.isdisjoint(ancestors(canonical(loader.path))):
                spec.loader = _FreshLoader(loader.name, loader.path)
            return spec
        return None


class Backup:
    """Removes modules, and restores them if they cannot be replaced."""

    def __init__(self, names: Iterable[str]) -> None:
        """Remove modules, so that their next import loads them again.

        Args:
            names: names of the modules.
        """
        # The removed modules.
        self.modules = {name: sys.modules.pop(name) for name in names if name in sys.modules}
        # Modules that were attributes of their packages.
        self._bound: set[str] = set()
        for name, module in self.modules.items():
            # Package and own name of a submodule.
            package, _, item = name.rpartition(".")
            # A removed package is left as it is, since the running code may use it.
            parent = sys.modules.get(package) or self.modules.get(package)
            if parent is None or namespace(parent).get(item) is not module:
                continue
            self._bound.add(name)
            if package in sys.modules:
                # Otherwise `from package import item` would return the previous module.
                delattr(parent, item)

    def restore(self, names: Iterable[str]) -> None:
        """Put modules back.

        Args:
            names: names of the modules.
        """
        for name in names:
            if name in self.modules:
                sys.modules[name] = self.modules[name]
        self.bind()

    def bind(self) -> None:
        """Make the submodules attributes of their current packages, like a regular import does."""
        for name, module in list(sys.modules.items()):
            # Package and own name of a submodule.
            package, _, item = name.rpartition(".")
            parent = sys.modules.get(package) if package else None
            if not is_module(parent) or not is_module(module):
                continue
            # Current value of the attribute.
            value = namespace(parent).get(item)
            if value is module:
                continue
            if name in self.modules:
                # Another version of the module, or none.
                if name in self._bound and (value is None or is_module(value)):
                    setattr(parent, item, module)
            elif package in self.modules and value is None:
                # The package was replaced, while its submodule was not.
                setattr(parent, item, module)
