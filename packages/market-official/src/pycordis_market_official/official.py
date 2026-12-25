"""The built-in marketplace."""

from __future__ import annotations

import asyncio
import hashlib  # names the copies
import json
import logging
import os
import secrets
import sys
import threading
import time
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pycordis import Context, Result
from pycordis_i18n import Pack
from pycordis_market import Listing

from .download import download, is_secure
from .listing import add_versions, parse_list

# Receives warnings about the list.
logger = logging.getLogger("pycordis.market-official")

# Address of the list of approved plugins.
DEFAULT_URL = "https://raw.githubusercontent.com/bitswall/pycordis-market/main/plugins.yml"
# Address of the JSON interface of PyPI.
DEFAULT_INDEX = "https://pypi.org/pypi"
# Seconds for which a downloaded list is used again, so that one command downloads it once.
_FRESH = 60


def _get_cache_dir() -> Path:
    """Return the directory for copies of downloaded lists."""
    if sys.platform == "win32":
        # Directory of the user for data that need not be kept.
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    else:
        base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "pycordis" / "market"


class OfficialSchema:
    """Validator of the options of `OfficialMarket`."""

    # Defaults of the options.
    defaults = {"name": "official", "url": DEFAULT_URL, "index": DEFAULT_INDEX, "cache_dir": None, "timeout": 15}

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate the options and add the defaults.

        Args:
            value: raw options, all of which may be omitted.
        """
        if value is not None and not isinstance(value, dict):
            return Result(issues=[{"message": "expect a map of options", "path": ()}])
        # Options that are given.
        options = {key: item for key, item in (value or {}).items() if item is not None}
        # Problems found so far.
        issues = []
        for key, item in options.items():
            if key not in OfficialSchema.defaults:
                issues.append({"message": f'unknown key "{key}"', "path": (key,)})
            elif key == "timeout":
                if type(item) not in (int, float) or item <= 0:
                    issues.append({"message": "timeout must be a positive number", "path": (key,)})
            elif not isinstance(item, str):
                issues.append({"message": f"{key} must be a string", "path": (key,)})
            elif (key == "index" or "://" in item) and key != "cache_dir" and not is_secure(item):
                issues.append({"message": f"{key} must use https", "path": (key,)})
        return Result(issues=issues) if issues else Result({**OfficialSchema.defaults, **options})


class OfficialMarket:
    """Offers the plugins of a list that a person approves; their versions come from PyPI.

    Options:

    - `name`: name of the marketplace, `official` by default;
    - `url`: address or path of the list;
    - `index`: address of the JSON interface of PyPI;
    - `cache_dir`: directory of the copy that is used without a connection;
    - `timeout`: seconds to wait for a server, 15 by default.
    """

    # Service that receives the marketplace.
    inject = ["std:market"]
    # Validator of the options.
    Config = OfficialSchema

    def __init__(self, ctx: Context, config: dict[str, Any]) -> None:
        """Register the marketplace.

        Args:
            ctx: context of the component.
            config: options, see the class.
        """
        self.config = config
        # Returns the texts of this package.
        self.t = Pack(__file__).bind(ctx)
        # Directory of the copy.
        self.cache_dir = Path(config["cache_dir"]) if config["cache_dir"] else _get_cache_dir()
        # Plugins of the last download, the time at which they expire, and the lock of both.
        self._plugins: list[Listing] = []
        self._expires = float("-inf")
        self._lock = threading.Lock()
        ctx.std.market.register(config["name"], self)

    async def search(self, words: Sequence[str]) -> list[Listing]:
        """Return the plugins whose name, author or description contains all words.

        Args:
            words: words in any language.
        """
        return [
            item for item in await asyncio.to_thread(self._read_list)
            if "*" not in item.blocked
            and all(
                word.casefold() in " ".join([item.package, item.author, *item.description.values()]).casefold()
                for word in words
            )
        ]  # fmt: skip

    async def get(self, package: str) -> Listing | None:
        """Return a plugin with its versions.

        Args:
            package: normalized name of the package.
        """
        return await asyncio.to_thread(self._get, package)

    def _get(self, package: str) -> Listing | None:
        """Implement `get()` in a thread.

        Args:
            package: normalized name of the package.
        """
        # Entry of the list.
        item = next((item for item in self._read_list() if item.package == package), None)
        if item is None or "*" in item.blocked:
            return item
        # Data of PyPI, unless the package was never published.
        content = download(f"{self.config['index'].rstrip('/')}/{urllib.parse.quote(package)}/json", self.config["timeout"])
        return item if content is None else add_versions(item, json.loads(content))

    def _read_list(self) -> list[Listing]:
        """Return the plugins of the list. A file is read each time, a download is used for a minute."""
        # Address or path of the list.
        url = self.config["url"]
        if "://" not in url:
            return parse_list(Path(url).read_text(encoding="utf-8"))
        with self._lock:
            if time.monotonic() >= self._expires:
                self._plugins = self._download_list(url)
                self._expires = time.monotonic() + _FRESH
            return self._plugins

    def _download_list(self, url: str) -> list[Listing]:
        """Download the list, or read its last copy if the server cannot be reached.

        Args:
            url: address of the list.
        """
        # Last copy.
        copy = self.cache_dir / f"{hashlib.sha256(url.encode()).hexdigest()[:16]}.yml"
        try:
            # Current list.
            content = download(url, self.config["timeout"])
            if content is None:
                raise FileNotFoundError(self.t("unreachable", url=url))
            # Plugins of the list; a malformed one never replaces the copy.
            result = parse_list(content.decode("utf-8"))
        except (OSError, ValueError) as error:
            # Description for the user, with the technical reason.
            text = str(error) if isinstance(error, FileNotFoundError) else self.t("failed", error=error)
            if not copy.exists():
                raise OSError(text) from error
            # Age of the copy.
            hours = (time.time() - copy.stat().st_mtime) / 3600
            age = self.t("days", count=f"{hours / 24:.0f}") if hours >= 48 else self.t("hours", count=f"{hours:.0f}")
            logger.warning("%s", self.t("copy", error=text, age=age))
            return parse_list(copy.read_text(encoding="utf-8"))
        self._save(copy, content)
        return result

    @staticmethod
    def _save(copy: Path, content: bytes) -> None:
        """Keep a copy of the list, which is replaced at once.

        Args:
            copy: path of the copy.
            content: the list.
        """
        # New file that takes the place of the old one.
        temporary = copy.with_name(f"{copy.name}.{secrets.token_hex(4)}.tmp")
        try:
            copy.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_bytes(content)
            os.replace(temporary, copy)
        except OSError as error:
            # The list was read, so a missing copy only matters later.
            logger.debug("the list of plugins cannot be saved: %s", error)
            temporary.unlink(missing_ok=True)
