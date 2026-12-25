"""The service `std:market`."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from packaging.utils import canonicalize_name
from packaging.version import Version
from pycordis import Context, Result, Service
from pycordis_i18n import Pack, Translator
from pycordis_include import Include, edit_file
from pycordis_package_manager import PackageChange, PackageState
from pycordis_spec import Spec, SpecHost

from .config_file import Change, add_entries, find_entries, remove_entries
from .listing import Listing
from .plugin import PREFIX, Contents, inspect, is_plugin

# Receives the problems of marketplaces.
logger = logging.getLogger("pycordis.market")
# Texts of this package.
TEXTS = Pack(__file__)


class MarketError(Exception):
    """A request cannot be fulfilled, as described by the message."""


class Marketplace(Protocol):
    """A source of plugins. It only describes them; installing is the task of `Market`."""

    async def search(self, words: Sequence[str]) -> Iterable[Listing]:
        """Return the plugins that match all words, or every plugin without words.

        Args:
            words: words in any language.
        """

    async def get(self, package: str) -> Listing | None:
        """Return the complete description of a plugin, including its version.

        Args:
            package: normalized name of the package.
        """


@dataclass(frozen=True, slots=True)
class Offer:
    """A plugin in a certain marketplace."""

    # Name of the marketplace.
    market: str
    # Description of the plugin.
    listing: Listing


@dataclass(slots=True)
class Found:
    """Answers of the marketplaces."""

    # Plugins that were found.
    offers: list[Offer] = field(default_factory=list)
    # Error of each marketplace that did not answer.
    problems: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class Installation:
    """What changed for one plugin."""

    # Name of the package.
    package: str
    # Config file that has, or had, the entries of the plugin; `None` if it was left alone.
    path: Path | None = None
    # Identifiers of these entries.
    entries: list[str] = field(default_factory=list)
    # Whether the entries are new.
    added: bool = False
    # Added, updated and removed packages.
    packages: list[PackageChange] = field(default_factory=list)


@dataclass(slots=True)
class PluginStatus:
    """An installed plugin, compared with the marketplaces."""

    # The installed package.
    package: PackageState
    # Marketplaces that offer it.
    markets: list[str] = field(default_factory=list)
    # Newer version, if there is one.
    update: str | None = None
    # Whether the installed version is blocked.
    blocked: bool = False


@dataclass(slots=True)
class Status:
    """All installed plugins."""

    # State of each plugin, by name.
    plugins: list[PluginStatus] = field(default_factory=list)
    # Error of each marketplace that did not answer.
    problems: dict[str, str] = field(default_factory=dict)


class MarketSchema:
    """Validator of the options of `Market`."""

    # Defaults of the options.
    defaults = {"config_file": "cordis.yml", "market_file": "market.yml", "builtin": [], "timeout": 60}
    # Description and type of each option.
    fields = {
        "config_file": ("a string", lambda value: isinstance(value, str)),
        "market_file": ("a string", lambda value: isinstance(value, str)),
        "builtin": (
            "a list of entries with id and name",
            lambda value: isinstance(value, list)
            and all(isinstance(item, dict) and {"id", "name"} <= item.keys() for item in value),
        ),
        "timeout": ("a positive number", lambda value: type(value) in (int, float) and value > 0),
    }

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
            if key not in MarketSchema.fields:
                issues.append({"message": f'unknown key "{key}"', "path": (key,)})
            elif not MarketSchema.fields[key][1](item):
                issues.append({"message": f"{key} must be {MarketSchema.fields[key][0]}", "path": (key,)})
        return Result(issues=issues) if issues else Result({**MarketSchema.defaults, **options})


class Market(Service):
    """Finds plugins in all marketplaces, and manages the installed ones, as the service `std:market`.

    Options:

    - `config_file`: config file of the application, `cordis.yml` by default;
    - `market_file`: config file with further marketplaces, `market.yml` by default;
    - `builtin`: declarations of the marketplaces that are always there, unless
      `market_file` has an entry with the same `id`;
    - `timeout`: seconds to wait for the answer of a marketplace, 60 by default.

    The files are relative to the directory of `std:package_manager`.
    """

    # Services used by the methods.
    inject = ["std:package_manager"]
    # Validator of the options.
    Config = MarketSchema

    def __init__(self, ctx: Context, config: dict[str, Any]) -> None:
        """Provide the service.

        Args:
            ctx: context of the component.
            config: options, see the class.
        """
        super().__init__(ctx, "std:market")
        self.config = config
        # Returns the texts of this package.
        self.t = TEXTS.bind(ctx)
        # Context that owns the marketplaces of the files, whoever loads them.
        self._owner = ctx
        # Registered marketplaces by name.
        self._markets: dict[str, Marketplace] = {}
        # Problems of `load()`, once it was called.
        self._loaded: dict[str, str] | None = None
        # Lets changes run one at a time.
        self._lock = asyncio.Lock()

    # ----------------------------------------------------------------------
    # Marketplaces
    # ----------------------------------------------------------------------

    def register(self, name: str, marketplace: Marketplace) -> Any:
        """Add a marketplace until the calling component unloads.

        Args:
            name: unique name shown to the user.
            marketplace: object with the methods `search()` and `get()`.

        Returns:
            a disposer that removes it.
        """

        def setup() -> Callable[[], None]:
            """Add the marketplace, and return the inverse."""
            if name in self._markets:
                raise ValueError(f'marketplace "{name}" is already registered')
            self._markets[name] = marketplace
            return lambda: self._markets.pop(name) and None

        return self.ctx.effect(setup, f'ctx.std.market.register("{name}")')

    def names(self) -> list[str]:
        """Return the names of the marketplaces."""
        return list(self._markets)

    def _path(self, option: str) -> Path:
        """Return the path of a config file.

        Args:
            option: name of the option with the path.
        """
        return Path(self.ctx["std:package_manager"].base_dir) / self.config[option]

    async def load(self) -> dict[str, str]:
        """Load the built-in marketplaces and those of `market_file`, once.

        An application that declares marketplaces in its own config file does not need this.

        Returns:
            the problem of each source that could not be loaded completely.
        """
        async with self._lock:
            if self._loaded is None:
                self._loaded = await self._load()
        return self._loaded

    async def _load(self) -> dict[str, str]:
        """Load the marketplaces, see `load()`."""
        # Problems by source.
        problems: dict[str, str] = {}
        # File with further marketplaces, and the identifiers in it.
        path = self._path("market_file")
        declared: set[str] = set()
        if path.exists():
            # Loader of the file.
            include = await self._owner.use(Include, {"path": str(path)})
            try:
                await include.settle()
            except BaseExceptionGroup as error:
                problems[path.name] = "; ".join(str(item) for item in error.exceptions)
            declared = {id for id, item in include.entries().items() if item.parent is None}
        # Context of the built-in declarations.
        hosted = self._owner.extend({Spec.host_key: SpecHost(self._owner)})
        for entry in self.config["builtin"]:
            if entry["id"] in declared:
                continue
            try:
                await (await hosted.use(Spec, entry))
            except Exception as error:
                problems[entry["id"]] = str(error)
        return problems

    async def _ask(
        self, market: str | None, request: Callable[[Marketplace], Any]
    ) -> tuple[list[tuple[str, Any]], dict[str, str]]:
        """Send a request to the marketplaces at the same time.

        Args:
            market: name of the only marketplace to ask, or `None` for all.
            request: calls a method of a marketplace.

        Returns:
            the answers and the problems, by marketplace.
        """
        if market is not None and market not in self._markets:
            raise MarketError(self.t("error.no_market", market=market, markets=", ".join(self._markets) or self.t("error.none")))
        # Marketplaces to ask.
        names = [market] if market is not None else list(self._markets)

        async def ask(name: str) -> Any:
            """Ask one marketplace.

            Args:
                name: name of the marketplace.
            """
            async with asyncio.timeout(self.config["timeout"]):
                return await request(self._markets[name])

        # Answers and errors in the same order.
        results = await asyncio.gather(*map(ask, names), return_exceptions=True)
        # Answers and problems.
        answers: list[tuple[str, Any]] = []
        problems: dict[str, str] = {}
        for name, result in zip(names, results, strict=True):
            if isinstance(result, TimeoutError):
                problems[name] = self.t("error.timeout", seconds=f"{self.config['timeout']:g}")
            elif isinstance(result, Exception):
                logger.debug("marketplace %s failed", name, exc_info=result)
                problems[name] = str(result) or type(result).__name__
            elif isinstance(result, BaseException):
                raise result
            else:
                answers.append((name, result))
        return answers, problems

    async def search(self, words: Sequence[str], market: str | None = None) -> Found:
        """Search all marketplaces.

        Args:
            words: words that must all match; without any, every plugin is returned.
            market: name of the only marketplace to search.
        """
        # Answers and problems of the marketplaces.
        answers, problems = await self._ask(market, lambda item: item.search(list(words)))
        return Found([Offer(name, listing) for name, result in answers for listing in result], problems)

    async def find(self, name: str, market: str | None = None) -> Found:
        """Find a plugin by its name, with or without the prefix `pycordis-`.

        Args:
            name: name of the package.
            market: name of the only marketplace to ask.
        """
        # Answers for the last name that was tried.
        found = Found()
        for package in _candidates(name, self.t):
            # Answers and problems of the marketplaces.
            answers, problems = await self._ask(market, lambda item, package=package: item.get(package))
            found = Found([Offer(source, listing) for source, listing in answers if listing is not None], problems)
            if found.offers:
                break
        return found

    # ----------------------------------------------------------------------
    # Plugins
    # ----------------------------------------------------------------------

    async def _edit(self, option: str, change: Change) -> tuple[Path, list[str]]:
        """Change a config file.

        Args:
            option: name of the option with the path.
            change: computes the new text and the identifiers of the entries concerned.

        Returns:
            the path of the file, and the identifiers.
        """
        # Path of the file, and the identifiers of the last attempt.
        path = self._path(option)
        entries: list[str] = []

        def edit(text: str | None) -> str:
            """Return the new text.

            Args:
                text: current text.
            """
            nonlocal entries
            # The new text.
            result, entries = change(text)
            return result

        try:
            if path.exists() or change(None)[0]:
                await asyncio.to_thread(edit_file, path, edit)
        except ValueError as error:
            raise MarketError(self.t("error.file", path=path, error=error)) from error
        return path, entries

    def _check_files(self) -> None:
        """Raise if a config file could not be changed later."""
        for option in ("config_file", "market_file"):
            # Path of the file.
            path = self._path(option)
            try:
                find_entries(path.read_text(encoding="utf-8") if path.exists() else None, ())
            except ValueError as error:
                raise MarketError(self.t("error.file", path=path, error=error)) from error

    def _name_step(self, step: str) -> str:
        """Return the text for a step of the package manager.

        Args:
            step: name of the step.
        """
        # Texts by the name of the step.
        texts = {
            "wait": self.t("step.wait"), "plan": self.t("step.plan"), "save": self.t("step.save"),
            "install": self.t("step.install"), "check": self.t("step.check"), "restore": self.t("step.restore"),
        }  # fmt: skip
        return texts.get(step, step)

    async def install(
        self,
        listing: Listing,
        version: str | None = None,
        *,
        configure: bool = True,
        allow_source: bool | None = None,
        on_step: Callable[[str], Any] = lambda text: None,
    ) -> Installation:
        """Install a plugin, and add it to the config file.

        The caller is responsible for the consent of the user, since the plugin
        can do anything that the user can.

        Args:
            listing: description of the plugin.
            version: version to install instead of the newest one.
            configure: whether to add the example entry of the plugin.
            allow_source: whether the package may be built from source; by
                default, the package manager decides.
            on_step: called with a text for the user at each step.
        """
        version = version or listing.version
        if version is None:
            raise MarketError(self.t("error.no_version", package=listing.package))
        on_step(self.t("step.ask"))
        # Marketplaces that block this version, whichever one offers the plugin.
        answers, _ = await self._ask(None, lambda item: item.get(listing.package))
        blocking = [name for name, item in answers if item is not None and item.is_blocked(version)]
        if blocking or listing.is_blocked(version):
            # Names for the message.
            markets = ", ".join(blocking) or self.t("error.the_market")
            raise MarketError(self.t("error.blocked", version=version, package=listing.package, markets=markets))
        async with self._lock:
            if configure:
                await asyncio.to_thread(self._check_files)
            # Service that installs the package.
            manager = self.ctx["std:package_manager"]
            changed = await manager.install(
                {listing.package: f"=={version}"}, allow_source=allow_source, on_step=lambda step: on_step(self._name_step(step))
            )
            # Description of the changes.
            result = Installation(listing.package, packages=[*changed.added, *changed.updated, *changed.removed])
            if not configure:
                return result
            on_step(self.t("step.configure"))
            # Contents of the installed plugin.
            contents = await asyncio.to_thread(inspect, (await manager.installed())[listing.package], listing)
            if contents.example is not None:
                await self._configure(contents, result)
            return result

    async def _configure(self, contents: Contents, result: Installation) -> None:
        """Add the example of a plugin to its config file, unless the plugin is already there.

        Args:
            contents: contents of the plugin.
            result: receives the path and the identifiers.
        """

        def change(text: str | None) -> tuple[str, list[str]]:
            """Return the new text and the identifiers of the entries.

            Args:
                text: current text.
            """
            # Existing entries of the plugin.
            existing = find_entries(text, contents.modules)
            result.added = not existing
            return (text or "", existing) if existing else add_entries(text, contents.example)

        result.path, result.entries = await self._edit("market_file" if contents.is_market else "config_file", change)

    async def plugins(self) -> list[PackageState]:
        """Return the installed plugins that the project lists, by name."""
        # Service that knows the packages.
        manager = self.ctx["std:package_manager"]
        installed, declared = await manager.installed(), await manager.declared()
        return [package for name, package in sorted(installed.items()) if name in declared and is_plugin(package)]

    async def status(self) -> Status:
        """Compare the installed plugins with the marketplaces.

        A version counts as blocked if any marketplace blocks it.
        """
        # The result.
        status = Status()
        # Installed plugins, and the answers for each of them.
        packages = await self.plugins()
        answers = await asyncio.gather(
            *(self._ask(None, lambda item, name=package.name: item.get(name)) for package in packages)
        )
        for package, found in zip(packages, answers, strict=True):
            # Descriptions of this plugin.
            offers = [(name, listing) for name, listing in found[0] if listing is not None]
            status.problems.update(found[1])
            # Versions offered by any marketplace.
            versions = {version for _, listing in offers for version in (listing.version, *listing.versions) if version}
            # Newer ones that no marketplace blocks.
            newer = [
                version for version in versions
                if Version(version) > Version(package.version) and not any(item.is_blocked(version) for _, item in offers)
            ]  # fmt: skip
            status.plugins.append(PluginStatus(
                package, [name for name, _ in offers], max(newer, key=Version, default=None),
                any(item.is_blocked(package.version) for _, item in offers),
            ))  # fmt: skip
        return status

    async def update(
        self,
        versions: Mapping[str, str],
        *,
        allow_source: bool | None = None,
        on_step: Callable[[str], Any] = lambda text: None,
    ) -> list[PackageChange]:
        """Update installed plugins in one step, so that either all or none of them change.

        Args:
            versions: new version of each package, as given by `status()`.
            allow_source: whether packages may be built from source; by default, the package manager decides.
            on_step: called with a text for the user at each step.
        """
        async with self._lock:
            # Changes of the packages.
            changed = await self.ctx["std:package_manager"].install(
                {name: f"=={version}" for name, version in versions.items()},
                allow_source=allow_source,
                on_step=lambda step: on_step(self._name_step(step)),
            )
        return [*changed.updated, *changed.added, *changed.removed]

    async def remove(self, name: str, *, on_step: Callable[[str], Any] = lambda text: None) -> Installation:
        """Remove a plugin and its entries in the config files.

        A running application that watches its config file unloads the plugin first.

        Args:
            name: name of the package, with or without the prefix `pycordis-`.
            on_step: called with a text for the user at each step.
        """
        async with self._lock:
            # The installed plugin.
            package = await self.resolve(name)
            # Modules of the plugin.
            contents = await asyncio.to_thread(inspect, package)
            await asyncio.to_thread(self._check_files)
            # Description of the changes, and the previous text of each changed file.
            result = Installation(package.name)
            undo: list[tuple[Path, str, str]] = []

            def edit(path: Path) -> list[str]:
                """Remove the entries of the plugin from a file, and return their identifiers.

                Args:
                    path: path of the file.
                """
                if not path.exists():
                    return []
                # Identifiers of the removed entries.
                removed: list[str] = []

                def change(text: str | None) -> str:
                    """Return the text without the entries.

                    Args:
                        text: current text.
                    """
                    nonlocal removed
                    new, removed = remove_entries(text, contents.modules)
                    return new

                # Texts before and after the change.
                old, new = edit_file(path, change)
                if removed:
                    undo.append((path, old or "", new))
                return removed

            def restore() -> None:
                """Bring the entries back, unless a file was changed by someone else."""
                for path, old, new in undo:
                    edit_file(path, lambda text, old=old, new=new: old if text == new else text or "")

            on_step(self.t("step.configure"))
            for option in ("config_file", "market_file"):
                # Path of the file, and the entries that were in it.
                path = self._path(option)
                entries = await asyncio.to_thread(edit, path)
                if entries:
                    result.path = path
                    result.entries += entries
            try:
                # Changes of the packages.
                changed = await self.ctx["std:package_manager"].install(
                    {package.name: None}, on_step=lambda step: on_step(self._name_step(step))
                )
            except BaseException:
                restore()
                raise
            result.packages = [*changed.removed, *changed.updated, *changed.added]
            return result

    async def resolve(self, name: str) -> PackageState:
        """Return an installed plugin by its name, with or without the prefix `pycordis-`.

        Args:
            name: name of the package.
        """
        # Installed plugins.
        plugins = {package.name: package for package in await self.plugins()}
        for package in _candidates(name, self.t):
            if package in plugins:
                return plugins[package]
        raise MarketError(self.t("error.not_installed", name=name))


def _candidates(name: str, t: Translator) -> list[str]:
    """Return the package names that a user may mean, the most likely one first.

    Args:
        name: name as it was entered.
        t: returns the texts of this package.
    """
    try:
        # Normalized name.
        package = canonicalize_name(name, validate=True)
    except ValueError:
        raise MarketError(t("error.invalid_name", name=name)) from None
    return [package] if package.startswith(PREFIX) else [package, PREFIX + package]
