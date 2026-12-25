"""Import of components by name, ported from upstream `packages/spec/src/import.ts`."""

from __future__ import annotations

import asyncio  # lets the event loop run between imports
import hashlib  # derives module names from paths
import importlib
import importlib.util
import os
import sys
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import Any


class ComponentNotFoundError(ModuleNotFoundError):
    """The module named by a declaration does not exist, as opposed to a module that it imports."""


def _split(name: str) -> tuple[str, str]:
    """Split `module:attribute` into its parts; the attribute may be empty.

    Args:
        name: name written in a declaration.
    """
    # Text before and after the last colon.
    module, _, attribute = name.rpartition(":")
    # The colon of a drive letter, as in `C:/app/component.py`, is not a separator.
    if module and all(part.isidentifier() for part in attribute.split(".")):
        return module, attribute
    return name, ""


class _FileFinder:
    """Finds the modules that were declared by file, so that they are imported like any other."""

    def __init__(self) -> None:
        """Create a finder without files."""
        # File of each module name.
        self.files: dict[str, Path] = {}

    def find_spec(self, name: str, path: Any = None, target: ModuleType | None = None) -> ModuleSpec | None:
        """Describe how a module is loaded, or return `None` for other modules.

        Args:
            name: name of the module.
            path: search path of a submodule, which is not used.
            target: module that is reloaded, which is not used.
        """
        # File of the module, if it was declared by file.
        file = self.files.get(name)
        if file is None:
            return None
        # Directory of a package, which enables its relative imports.
        locations = [str(file.parent)] if file.name == "__init__.py" else None
        return importlib.util.spec_from_file_location(name, file, submodule_search_locations=locations)


# Finder shared by all applications of the process.
_finder = _FileFinder()
sys.meta_path.append(_finder)


def _load_file(name: str, path: Path) -> ModuleType:
    """Import a module from a file, once per file.

    Args:
        name: name written in the declaration.
        path: path of the module, whose extension may be omitted, or of a package.
    """
    for file in (path, path.with_name(path.name + ".py"), path / "__init__.py"):
        if file.is_file():
            break
    else:
        raise ComponentNotFoundError(f"cannot find component {name!r}", name=name, path=str(path))
    # Identity of the file, whatever the way in which it is written.
    key = os.path.normcase(os.path.realpath(file))
    # Name under which the module is registered.
    module_name = "_pycordis_file_" + hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    if module_name in sys.modules:
        return sys.modules[module_name]
    if importlib.util.spec_from_file_location(module_name, file) is None:
        raise ImportError(f"cannot import component {name!r}: not a Python file", name=name, path=str(file))
    _finder.files[module_name] = file
    return importlib.import_module(module_name)


def _load_module(name: str, module_name: str) -> ModuleType:
    """Import an installed module.

    Args:
        name: name written in the declaration.
        module_name: dotted name of the module.
    """
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError as error:
        # The module itself or one of its parents is missing, rather than a module that it imports.
        if error.name and f"{module_name}.".startswith(f"{error.name}."):
            raise ComponentNotFoundError(f"cannot find component {name!r}", name=error.name) from None
        raise


async def import_component(name: str, base_dir: str | os.PathLike[str] | None = None) -> Any:
    """Import a component.

    The name is a module (`package.module`), a file (`./component.py`, or an
    absolute path), or an attribute of either (`package.module:Component`).
    Without attribute, a module provides its `default` attribute if there is
    one, or is itself the component if it defines `apply`.

    Args:
        name: name of the component.
        base_dir: directory of relative paths, by default the working directory.
    """
    # An import blocks the event loop, so several of them are spread over its turns.
    await asyncio.sleep(0)
    # Module and attribute parts of the name.
    target, attribute = _split(name)
    # The imported module.
    module: ModuleType
    if target.startswith((".", "/", "\\")) or os.path.isabs(target):
        module = _load_file(name, Path(base_dir or ".", target))
    else:
        module = _load_module(name, target)
    if attribute:
        # Object reached by following the attributes.
        value: Any = module
        for part in attribute.split("."):
            value = getattr(value, part)
        return value
    # Component provided by the module.
    component = getattr(module, "default", module)
    if component is module and not callable(getattr(module, "apply", None)):
        raise TypeError(f'module {name!r} does not define a component, expect "apply" or "default"')
    return component
