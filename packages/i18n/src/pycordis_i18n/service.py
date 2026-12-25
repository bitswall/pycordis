"""The service `std:i18n`."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from pycordis import Context, Disposer, Result, Service

from .language import detect_language, parse_language
from .pack import flatten, read_texts


class I18nSchema:
    """Validator of the options of `I18n`."""

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate the options.

        Args:
            value: raw options, all of which may be omitted.
        """
        # The options.
        options = {} if value is None else value
        if not isinstance(options, dict) or options.keys() - {"language"}:
            return Result(issues=[{"message": 'expect a map with the option "language" only', "path": ()}])
        # Language to force, if any.
        language = options.get("language")
        try:
            return Result({"language": None if language is None else parse_language(language)})
        except (TypeError, ValueError) as error:
            return Result(issues=[{"message": str(error), "path": ("language",)}])


class I18n(Service):
    """Selects the language, and collects texts that plugins add for others, as the service `std:i18n`.

    Its only option is `language`, a code such as `zh`. The environment variable
    `PYCORDIS_LANG` precedes it. Without both, the language is that of the system.
    """

    # Validator of the options.
    Config = I18nSchema

    def __init__(self, ctx: Context, config: dict[str, Any]) -> None:
        """Provide the service.

        Args:
            ctx: context of the component.
            config: options, see the class.
        """
        super().__init__(ctx, "std:i18n")
        # The current language.
        self._language = detect_language(config["language"])
        # Texts added by plugins, by the name of the described plugin and the language; the last ones come first.
        self._added: dict[tuple[str, str], list[dict[str, str]]] = {}

    @property
    def language(self) -> str:
        """Return the code of the current language."""
        return self._language

    def use(self, language: str) -> None:
        """Change the language for all plugins.

        Args:
            language: code of the language, such as `zh` or `zh_CN`.
        """
        self._language = parse_language(language)

    def add(self, name: str, language: str, texts: Mapping[str, Any] | str | Path) -> Disposer:
        """Add texts for a plugin until the calling component unloads. They precede its own ones.

        Args:
            name: name of the plugin's package directory, such as `pycordis_market`.
            language: code of the language.
            texts: texts by key, or the path of a YAML file.

        Returns:
            a disposer that removes them.
        """
        # Place of the texts, and the texts by complete key.
        place = (name, parse_language(language))
        content = flatten(texts) if isinstance(texts, Mapping) else read_texts(Path(texts))

        def setup() -> Callable[[], None]:
            """Add the texts, and return the inverse."""
            self._added[place] = [content, *self._added.get(place, ())]

            def remove() -> None:
                """Remove the texts."""
                # Texts of other components.
                rest = [item for item in self._added[place] if item is not content]
                if rest:
                    self._added[place] = rest
                else:
                    del self._added[place]

            return remove

        return self.ctx.effect(setup, f'ctx.std.i18n.add("{name}", "{language}")')

    def find(self, name: str, language: str, key: str) -> str | None:
        """Return a text that was added for a plugin, or `None`.

        Args:
            name: name of the plugin's package directory.
            language: normalized code of the language.
            key: key of the text.
        """
        return next((texts[key] for texts in self._added.get((name, language), ()) if key in texts), None)
