"""Contents of installed plugins."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from pycordis_package_manager import PackageState

from .config_file import is_example
from .listing import Listing, clean

# Files with example entries: of an ordinary plugin, and of a marketplace.
ENTRY, MARKET = "entry.yml", "market.yml"
# Start of the names of most plugins, which may be omitted.
PREFIX = "pycordis-"


@dataclass(frozen=True, slots=True)
class Contents:
    """The parts of a plugin that matter for config files."""

    # Importable modules without a dot.
    modules: frozenset[str]
    # Entries to add, or `None` if the module to use is unknown.
    example: str | None
    # Whether the plugin is a marketplace.
    is_market: bool


def is_plugin(package: PackageState) -> bool:
    """Return whether a package is a plugin, that is, requires a package of pycordis.

    Args:
        package: installed package.
    """
    for line in (package.distribution.requires if package.distribution is not None else None) or ():
        try:
            # Name of a required package.
            name = canonicalize_name(Requirement(line).name)
        except InvalidRequirement:
            continue
        if f"{name}-".startswith(PREFIX):
            return True
    return False


def inspect(package: PackageState, listing: Listing | None = None) -> Contents:
    """Read the modules and the example of a plugin, without running its code.

    Args:
        package: installed package.
        listing: description used if the plugin has no example.
    """
    # Installed files, relative to the package directory.
    files = [Path(str(item)) for item in (package.distribution.files if package.distribution is not None else None) or ()]
    # Modules without a dot.
    modules = {path.parts[0] for path in files if len(path.parts) == 2 and path.name == "__init__.py"}
    modules |= {path.stem for path in files if len(path.parts) == 1 and path.suffix == ".py"}
    # Example files by name.
    examples = {path.name: path for path in files if len(path.parts) == 2 and path.parts[0] in modules}
    for name in (MARKET, ENTRY):
        if name not in examples:
            continue
        # Text of the example.
        text = Path(str(package.distribution.locate_file(examples[name]))).read_text(encoding="utf-8", errors="replace")
        if is_example(text, modules):
            return Contents(frozenset(modules), text, name == MARKET)
    # Module that probably has the component.
    module = package.name.replace("-", "_")
    if module not in modules:
        module = next(iter(modules)) if len(modules) == 1 else ""
    return Contents(frozenset(modules), _write_example(package.name, module, listing) if module else None, MARKET in examples)


def _write_example(name: str, module: str, listing: Listing | None) -> str:
    """Write an entry for a plugin without an example.

    Args:
        name: name of the package.
        module: module with the component.
        listing: description of the plugin.
    """
    # First comment.
    title = clean((listing.describe() if listing is not None else "") or name)
    # Identifier of the entry.
    identifier = re.sub(r"[^a-z0-9-]", "-", name.removeprefix(PREFIX))
    # A number or a word such as `on` needs quotes.
    quoted = identifier if re.fullmatch(r"[a-z]{4,}(-[a-z0-9]+)*", identifier) and identifier not in ("true", "null", "false") else f'"{identifier}"'
    return f"# {title}\n- id: {quoted}\n  # the component of the package {name}\n  name: {module}\n"
