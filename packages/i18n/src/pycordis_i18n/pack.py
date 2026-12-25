"""Texts of a plugin."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pycordis import Context

from .language import detect_language, get_fallbacks

if TYPE_CHECKING:
    from .service import I18n

# Receives the mistakes in the files.
logger = logging.getLogger("pycordis.i18n")
# Parser written in C, if there is one.
_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
# Place of a value in a text.
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def flatten(texts: Any, prefix: str = "") -> dict[str, str]:
    """Convert nested maps to one map, whose keys are joined with dots.

    Args:
        texts: a map of texts and further maps.
        prefix: start of the keys.
    """
    if not isinstance(texts, Mapping):
        raise ValueError(f'expected a map of texts{f" at {prefix[:-1]}" if prefix else ""}')
    # Texts by their complete key.
    result: dict[str, str] = {}
    for key, value in texts.items():
        if isinstance(value, Mapping):
            result.update(flatten(value, f"{prefix}{key}."))
        elif isinstance(key, str) and isinstance(value, str):
            result[prefix + key] = value
        else:
            raise ValueError(f'"{prefix}{key}" must be a text; words such as yes and no need quotes')
    return result


def read_texts(path: Path) -> dict[str, str]:
    """Read a file with texts.

    Args:
        path: path of the YAML file.
    """
    try:
        return flatten(yaml.load(path.read_text(encoding="utf-8"), _Loader) or {})
    except (yaml.YAMLError, ValueError) as error:
        raise ValueError(f"{path}: {error}") from error


class Pack:
    """The texts of one plugin, read from `locales/<language>.yml` when they are needed."""

    def __init__(self, file: str | Path) -> None:
        """Describe the texts.

        Args:
            file: path of a module of the plugin, usually `__file__`. The texts are in the
                directory `locales` next to it, and its directory names the plugin.
        """
        # Directory of the texts, and the name under which other plugins add languages.
        self.directory = Path(file).parent / "locales"
        self.name = Path(file).parent.name
        # Texts by language, so far.
        self._texts: dict[str, dict[str, str]] = {}

    def get_texts(self, language: str) -> dict[str, str]:
        """Return the texts of a language, which are empty if the plugin does not have it.

        Args:
            language: normalized code.
        """
        # Texts that were read before.
        texts = self._texts.get(language)
        if texts is None:
            try:
                texts = read_texts(self.directory / f"{language}.yml")
            except FileNotFoundError:
                texts = {}
            except (OSError, ValueError) as error:
                logger.warning("texts are not used: %s", error)
                texts = {}
            self._texts[language] = texts
        return texts

    def bind(self, ctx: Context | None = None, language: str | None = None) -> Translator:
        """Return a function that translates the texts.

        Args:
            ctx: context whose service `std:i18n` selects the language. Without
                it, or without the service, the language is that of the system.
            language: language to use in any case.
        """
        return Translator(self, ctx, language)


class Translator:
    """Returns the texts of a plugin in the current language: `t("key", name=value)`."""

    # Attributes, which keeps these objects small.
    __slots__ = ("_ctx", "_language", "_pack")

    def __init__(self, pack: Pack, ctx: Context | None, language: str | None) -> None:
        """Create the function, see `Pack.bind()`.

        Args:
            pack: texts of the plugin.
            ctx: context with the service, if any.
            language: language to use in any case.
        """
        self._pack = pack
        self._ctx = ctx
        self._language = language

    def _get_service(self) -> I18n | None:
        """Return the service `std:i18n`, if there is one."""
        return None if self._ctx is None else self._ctx.get("std:i18n")

    @property
    def language(self) -> str:
        """Return the code of the current language."""
        if self._language is not None:
            return self._language
        # Service that knows the language.
        service = self._get_service()
        return detect_language() if service is None else service.language

    def __call__(self, key: str, **values: Any) -> str:
        """Return a text.

        Args:
            key: key of the text. It is returned itself if there is no such text.
            values: values of the placeholders, such as `{name}`.
        """
        # Service with texts of other plugins.
        service = self._get_service()
        for language in get_fallbacks(self.language):
            # Text in this language.
            text = service.find(self._pack.name, language, key) if service is not None else None
            if text is None:
                text = self._pack.get_texts(language).get(key)
            if text is not None:
                return _PLACEHOLDER.sub(lambda match: str(values.get(match[1], match[0])), text)
        return key

    def lazy(self, key: str, **values: Any) -> Text:
        """Return an object whose text follows the language, for texts that are registered early.

        Args:
            key: key of the text.
            values: values of the placeholders.
        """
        return Text(self, key, values)


class Text:
    """A text that is translated when it is converted with `str()` or formatted."""

    # Attributes, which keeps these objects small.
    __slots__ = ("_key", "_translator", "_values")

    def __init__(self, translator: Translator, key: str, values: Mapping[str, Any]) -> None:
        """Create the text, see `Translator.lazy()`.

        Args:
            translator: function that translates the text.
            key: key of the text.
            values: values of the placeholders.
        """
        self._translator = translator
        self._key = key
        self._values = values

    def __str__(self) -> str:
        """Return the text in the current language."""
        return self._translator(self._key, **self._values)

    def __format__(self, spec: str) -> str:
        """Format the text like a string."""
        return format(str(self), spec)
