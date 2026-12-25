"""Descriptions of plugins in a marketplace."""

from __future__ import annotations

import unicodedata  # recognizes control characters
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from pycordis_i18n import get_fallbacks

# Longest text that is kept.
_LIMIT = 500


def clean(text: Any) -> str:
    """Return a text on one line that cannot control the terminal, or reverse the order of its characters.

    Args:
        text: text written by someone else.
    """
    # Text with single spaces.
    line = " ".join(str(text)[: 4 * _LIMIT].split(" ")).replace("\n", " ").replace("\t", " ")
    return "".join(char for char in line if unicodedata.category(char) not in ("Cc", "Cf", "Zl", "Zp", "Cs"))[:_LIMIT]


def _parse_blocked(text: str) -> SpecifierSet | None:
    """Parse a range of blocked versions, or return `None` for all of them.

    Args:
        text: a version, a specifier such as `<1.2`, or `*`.
    """
    if text == "*":
        return None
    try:
        return SpecifierSet(f"=={Version(text)}")
    except InvalidVersion:
        pass
    try:
        # A range must not be empty, since that would allow anything.
        result = SpecifierSet(text)
    except InvalidSpecifier:
        result = SpecifierSet()
    if not list(result):
        raise ValueError(f'invalid blocked version "{clean(text)}"')
    return result


@dataclass(frozen=True, slots=True, kw_only=True)
class Listing:
    """A plugin as described by a marketplace. The texts are cleaned, since others wrote them."""

    # Name of the package.
    package: str
    # Newest suitable version, or `None` if it is unknown, as in the results of a search.
    version: str | None = None
    # Suitable versions, the newest first.
    versions: tuple[str, ...] = ()
    # Who answers for the plugin.
    author: str = ""
    # Short description by language.
    description: Mapping[str, str] = field(default_factory=dict)
    # Address with more information.
    homepage: str = ""
    # Place from which the package is downloaded.
    origin: str = "PyPI"
    # Requirements of the package.
    requires: tuple[str, ...] = ()
    # Versions that must not be installed: a version, a specifier such as `<1.2`, or `*`.
    blocked: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Check the names and versions, and clean the texts."""
        try:
            object.__setattr__(self, "package", canonicalize_name(self.package, validate=True))
        except (TypeError, ValueError):
            raise ValueError(f'invalid package name "{clean(self.package)}"') from None
        for text in (*self.versions, *(() if self.version is None else (self.version,))):
            try:
                Version(text)
            except (InvalidVersion, TypeError):
                raise ValueError(f'invalid version "{clean(text)}" of {self.package}') from None
        for text in self.blocked:
            _parse_blocked(text)
        for name in ("author", "homepage", "origin"):
            object.__setattr__(self, name, clean(getattr(self, name)))
        # Cleaned descriptions.
        description = {clean(language).replace("_", "-").lower(): clean(text) for language, text in self.description.items()}
        object.__setattr__(self, "description", description)
        object.__setattr__(self, "requires", tuple(map(clean, self.requires)))

    def is_blocked(self, version: str) -> bool:
        """Return whether a version must not be installed.

        Args:
            version: version of the package.
        """
        # Blocked ranges.
        ranges = [_parse_blocked(text) for text in self.blocked]
        return any(item is None or item.contains(version, prereleases=True) for item in ranges)

    def describe(self, language: str = "en") -> str:
        """Return the description in a language, or a more general one, or else in English or any other one.

        Args:
            language: code of the language, such as `zh`.
        """
        # Descriptions in suitable languages, the best one first.
        texts = [self.description[code] for code in get_fallbacks(language) if self.description.get(code)]
        return next(iter([*texts, *self.description.values()]), "")
