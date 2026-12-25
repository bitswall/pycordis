"""Codes of languages, and the language of the system."""

from __future__ import annotations

import functools
import locale
import os
import re
import sys

# Environment variable that forces a language.
VARIABLE = "PYCORDIS_LANG"
# Language used where a text is not translated.
DEFAULT = "en"
# A normalized code, such as `zh` or `zh-hans-cn`.
_CODE = re.compile(r"[a-z]{2,8}(-[a-z0-9]{1,8})*")


def parse_language(text: str) -> str:
    """Return the normalized code of a language, such as `zh-cn` for `zh_CN.UTF-8`.

    Args:
        text: code as written in options or environment variables.
    """
    # Code without encoding and variant.
    code = re.split(r"[.@]", text, maxsplit=1)[0].replace("_", "-").lower()
    if code in ("c", "posix"):
        return DEFAULT
    if not _CODE.fullmatch(code):
        raise ValueError(f'"{text}" is not a language, expected a code such as en or zh-CN')
    return code


@functools.lru_cache(maxsize=64)
def get_fallbacks(language: str) -> tuple[str, ...]:
    """Return the languages in which to look for a text, the best one first.

    Args:
        language: normalized code.
    """
    # Parts of the code, which are dropped from the end.
    parts = language.split("-")
    # Codes from the most specific to the most general one.
    codes = ["-".join(parts[:count]) for count in range(len(parts), 0, -1)]
    return tuple(codes if DEFAULT in codes else [*codes, DEFAULT])


def _get_system_language() -> str | None:
    """Return the language of the system in any form, or `None` if it is unknown."""
    if sys.platform == "win32":
        import ctypes  # calls Windows

        # Language in which Windows itself is displayed.
        return locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage())
    return next((os.environ[name] for name in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(name)), None)


def detect_language(preferred: str | None = None) -> str:
    """Return the language of `PYCORDIS_LANG`, or else the preferred one, that of the system, or English.

    Args:
        preferred: language from a config file, if any.
    """
    for get in (lambda: os.environ.get(VARIABLE), lambda: preferred, _get_system_language):
        try:
            # Language from this source.
            text = get()
            if text:
                return parse_language(text)
        except ValueError:
            continue
    return DEFAULT
