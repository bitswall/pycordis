"""Tools that find and manage plugins."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pycordis import Context
from pycordis_i18n import Translator
from pycordis_market import Installation, MarketError, Offer
from pycordis_package_manager import PackageChange, RunError
from pycordis_tools import ToolError, report_progress

from .application import NOTICE, describe, reload

# Errors with a message for the user.
_EXPECTED = (MarketError, RunError, OSError)


def _describe_changes(changes: Sequence[PackageChange]) -> list[dict[str, Any]]:
    """Describe changed packages.

    Args:
        changes: added, updated and removed packages.
    """
    return [
        {
            "name": item.name,
            "before": item.before.version if item.before else None,
            "after": item.after.version if item.after else None,
        }
        for item in changes
    ]


def _describe_offer(offer: Offer, language: str) -> dict[str, Any]:
    """Describe a plugin of a marketplace.

    Args:
        offer: the plugin and its marketplace.
        language: code of the language of the description.
    """
    # The plugin.
    item = offer.listing
    # Everything that is known, where a search knows less.
    row = {
        "name": item.package, "market": offer.market, "version": item.version, "author": item.author,
        "description": item.describe(language), "homepage": item.homepage, "source": item.origin,
        "requires": list(item.requires), "versions": list(item.versions[:10]), "blocked": list(item.blocked),
    }  # fmt: skip
    return {key: value for key, value in row.items() if value}


def offer_plugin_tools(ctx: Context, t: Translator) -> None:
    """Offer the tools that find and manage plugins.

    Args:
        ctx: context with the services `std:tools` and `std:market`.
        t: returns the texts of this package.
    """
    # Service that knows the plugins.
    service = ctx.std.market

    async def run(work: Any) -> Any:
        """Load the marketplaces, and show expected errors without a traceback.

        Args:
            work: function that does the work.
        """
        try:
            await service.load()
            return await work()
        except _EXPECTED as error:
            raise ToolError(str(error)) from error

    async def apply(result: Installation) -> dict[str, Any]:
        """Let the running application follow a changed config file, and describe what was changed.

        Args:
            result: what was changed.
        """
        # Description of the changes.
        report: dict[str, Any] = {"packages": _describe_changes(result.packages), "entries": result.entries}
        if result.path is not None:
            report["file"] = result.path.name
            report_progress(t("step.apply"))
            # Loaders of the file, unless it belongs to another application.
            loaders = await reload(ctx, result.path)
            # New state of the components.
            report["components"] = [
                describe(loader, id) for loader in loaders for id in result.entries if id in loader.entries()
            ]
        # The code of an updated package is already in use.
        report["restart_needed"] = any(item.before and item.after for item in result.packages)
        return report

    @ctx.std.tools.tool(read_only=True)
    async def plugin_search(words: str = "", market: str | None = None) -> dict:
        """Search the marketplaces for pycordis plugins.

        Args:
            words: words that must all match, separated by spaces; without any, all plugins are returned.
            market: name of the only marketplace to search.
        """
        # Answers of the marketplaces.
        found = await run(lambda: service.search(words.split(), market))
        return {
            "notice": NOTICE,
            "plugins": [_describe_offer(offer, t.language) for offer in found.offers],
            "problems": {**await service.load(), **found.problems},
        }

    @ctx.std.tools.tool(read_only=True)
    async def plugin_info(name: str) -> dict:
        """Return the details of a pycordis plugin in each marketplace that offers it.

        Args:
            name: name of the plugin, with or without "pycordis-".
        """
        # Answers of the marketplaces.
        found = await run(lambda: service.find(name))
        if not found.offers:
            raise ToolError(t("not_offered", name=name, problems="; ".join(found.problems.values()) or "-"))
        return {"notice": NOTICE, "plugins": [_describe_offer(offer, t.language) for offer in found.offers], "problems": found.problems}

    @ctx.std.tools.tool(read_only=True)
    async def plugin_list() -> dict:
        """List the pycordis plugins installed in this project, with newer versions and whether they are blocked."""
        # Installed plugins compared with the marketplaces.
        status = await run(service.status)
        return {
            "plugins": [
                {
                    "name": item.package.name, "version": item.package.version, "update": item.update,
                    "blocked": item.blocked, "markets": item.markets,
                }
                for item in status.plugins
            ],
            "problems": status.problems,
        }  # fmt: skip

    @ctx.std.tools.tool(background=True)
    async def plugin_install(name: str, version: str | None = None, market: str | None = None) -> dict:
        """Install a pycordis plugin, add it to the config file, and start it.

        A plugin can do anything that the user can. Tell the user the name, the author and the marketplace, and ask first.

        Args:
            name: name of the plugin, with or without "pycordis-".
            version: version to install instead of the newest one.
            market: marketplace to use if several offer the plugin.
        """

        async def work() -> Installation:
            """Choose the marketplace, and install the plugin."""
            report_progress(t("step.find"))
            # Answers of the marketplaces.
            found = await service.find(name, market)
            if not found.offers:
                raise ToolError(t("not_offered", name=name, problems="; ".join(found.problems.values()) or "-"))
            if len(found.offers) > 1:
                raise ToolError(t("several", name=name, markets=", ".join(offer.market for offer in found.offers)))
            return await service.install(found.offers[0].listing, version, on_step=report_progress)

        return await apply(await run(work))

    @ctx.std.tools.tool(background=True)
    async def plugin_update(name: str | None = None) -> dict:
        """Update one pycordis plugin of this project, or all of them. The application must be restarted afterwards.

        Args:
            name: name of the plugin, with or without "pycordis-"; without it, all plugins are updated.
        """

        async def work() -> list[PackageChange]:
            """Find the newer versions, and install them."""
            report_progress(t("step.find"))
            # Name of the only package to update.
            only = None if name is None else (await service.resolve(name)).name
            # Newer version of each package.
            versions = {
                item.package.name: item.update
                for item in (await service.status()).plugins
                if item.update and only in (None, item.package.name)
            }
            return await service.update(versions, on_step=report_progress) if versions else []

        # Changed packages.
        changes = await run(work)
        return {"packages": _describe_changes(changes), "restart_needed": bool(changes)}

    @ctx.std.tools.tool(background=True)
    async def plugin_remove(name: str) -> dict:
        """Remove a pycordis plugin and its entries in the config file.

        Args:
            name: name of the plugin, with or without "pycordis-".
        """
        return await apply(await run(lambda: service.remove(name, on_step=report_progress)))
