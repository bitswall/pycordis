"""The commands `pycordis plugin`."""

from __future__ import annotations

import asyncio
import functools
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from pycordis import Component, Context
from pycordis_cli import Argv, CliSyntaxError, Input, measure, pad
from pycordis_i18n import Text, Translator
from pycordis_package_manager import PackageChange, RunError

from .market import TEXTS, MarketError, Offer
from .progress import ProgressLine

# Answers that count as consent.
_YES = ("y", "yes", "是")


def _input(question: str) -> str:
    """Read an answer from the terminal.

    Args:
        question: text shown before the answer.
    """
    return input(question)


def _ask(t: Translator, question: str, hint: str) -> str:
    """Ask the user, and return the answer in lower case.

    Args:
        t: returns the texts of this package.
        question: text shown before the answer.
        hint: option that makes the question unnecessary, for programs without a terminal.
    """
    try:
        return _input(question).strip().lower()
    except (EOFError, RuntimeError):
        raise CliSyntaxError(t("error.no_terminal", option=hint)) from None


def _confirm(t: Translator, question: str, argv: Argv) -> bool:
    """Ask for consent, unless it was given on the command line.

    Args:
        t: returns the texts of this package.
        question: a question to answer with yes or no.
        argv: parsed input.
    """
    return bool(argv.options.get("yes")) or _ask(t, t("answer", question=question), "--yes") in _YES


def _table(rows: Sequence[Sequence[str]]) -> str:
    """Align the columns of a table.

    Args:
        rows: cells of each row.
    """
    # Width of each column but the last one.
    widths = [max(map(measure, column)) for column in zip(*rows, strict=True)][:-1]
    return "\n".join(
        "  ".join([*(pad(cell, width) for cell, width in zip(row, widths, strict=False)), row[-1]]).rstrip() for row in rows
    )


def _warn(t: Translator, problems: Mapping[str, str]) -> None:
    """Print the problems of marketplaces to the standard error.

    Args:
        t: returns the texts of this package.
        problems: descriptions by marketplace.
    """
    for name, problem in problems.items():
        print(t("warning", market=name, problem=problem), file=sys.stderr)


def _describe_changes(t: Translator, changes: Sequence[PackageChange]) -> str:
    """Describe changed packages, one per line.

    Args:
        t: returns the texts of this package.
        changes: added, updated and removed packages.
    """
    # Version before and after each change.
    rows = [
        (item.name, item.before.version if item.before else t("change.new"), "->",
         item.after.version if item.after else t("change.removed"))
        for item in changes
    ]
    return _table(rows) if rows else ""


def _choose(t: Translator, offers: Sequence[Offer], name: str, argv: Argv) -> Offer:
    """Return the offer to use, asking the user if several marketplaces have the plugin.

    Args:
        t: returns the texts of this package.
        offers: offers of the plugin.
        name: name as it was entered.
        argv: parsed input.
    """
    if not offers:
        raise CliSyntaxError(t("error.not_offered", name=name))
    if len(offers) == 1:
        return offers[0]
    if argv.options.get("yes"):
        raise CliSyntaxError(t("choose.option", name=name, markets=", ".join(offer.market for offer in offers)))
    print(t("choose.several"))
    print(_table([(f"  {i}.", o.market, o.listing.version or "", o.listing.author) for i, o in enumerate(offers, 1)]))
    # Number entered by the user.
    answer = _ask(t, t("choose.which", count=len(offers)), "--market")
    if not answer.isdecimal() or not 1 <= int(answer) <= len(offers):
        raise CliSyntaxError(t("choose.number", count=len(offers)))
    return offers[int(answer) - 1]


def _apply(ctx: Context) -> None:
    """Register the commands.

    Args:
        ctx: context of the component.
    """
    # Returns the texts of this package.
    t = TEXTS.bind(ctx)
    # Running commands, which are cancelled when the component unloads.
    tasks: set[asyncio.Task[Any]] = set()

    async def stop() -> None:
        """Cancel the running commands, and wait until they have cleaned up."""
        # Commands other than the one that unloads the component.
        running = tasks - {asyncio.current_task()}
        for task in running:
            task.cancel()
        if running:
            await asyncio.wait(running)

    ctx.effect(lambda: stop, "market.commands")

    def action(function: Callable[..., Awaitable[str | None]]) -> Callable[..., Awaitable[str | None]]:
        """Load the marketplaces before a command, and show expected errors without a traceback.

        Args:
            function: the action of the command.
        """

        @functools.wraps(function)
        async def run(*args: Any) -> str | None:
            """Run the action.

            Args:
                args: parsed input and arguments.
            """
            # The current command.
            task = asyncio.current_task()
            tasks.add(task)
            try:
                if function is not remove:
                    _warn(t, await ctx.std.market.load())
                return await function(*args)
            except (MarketError, RunError, OSError) as error:
                raise CliSyntaxError(str(error)) from error
            finally:
                tasks.discard(task)

        return run

    async def search(argv: Argv, *words: str) -> str:
        """Print the matching plugins.

        Args:
            argv: parsed input.
            words: words to search for.
        """
        # Answers of the marketplaces.
        found = await ctx.std.market.search(words, argv.options.get("market"))
        _warn(t, found.problems)
        if not found.offers:
            return t("search.none")
        return _table([(o.listing.package, o.market, o.listing.author, o.listing.describe(t.language)) for o in found.offers])

    async def info(argv: Argv, name: str) -> str:
        """Print the details of a plugin.

        Args:
            argv: parsed input.
            name: name of the plugin.
        """
        # Answers of the marketplaces.
        found = await ctx.std.market.find(name, argv.options.get("market"))
        _warn(t, found.problems)
        if not found.offers:
            raise CliSyntaxError(t("error.not_offered", name=name))
        # Description of each offer.
        parts = []
        for offer in found.offers:
            # The plugin.
            item = offer.listing
            # Titles and values, which are omitted if they are empty.
            rows = [
                (t("info.name"), item.package), (t("info.version"), item.version or ""), (t("info.author"), item.author),
                (t("info.summary"), item.describe(t.language)), (t("info.homepage"), item.homepage),
                (t("info.market"), offer.market),
                (t("info.origin"), item.origin), (t("info.requires"), ", ".join(item.requires)),
                (t("info.versions"), ", ".join(item.versions[:10])), (t("info.blocked"), ", ".join(item.blocked)),
            ]  # fmt: skip
            parts.append(_table([(title, value) for title, value in rows if value]))
        return "\n\n".join(parts)

    async def install(argv: Argv, name: str, version: str | None = None) -> str:
        """Install a plugin after asking.

        Args:
            argv: parsed input.
            name: name of the plugin.
            version: version to install instead of the newest one.
        """
        # Answers of the marketplaces.
        found = await ctx.std.market.find(name, argv.options.get("market"))
        _warn(t, found.problems)
        # The chosen marketplace and its description.
        offer = _choose(t, found.offers, name, argv)
        item = offer.listing
        # Version that will be installed.
        target = version or item.version
        if target is not None and item.is_blocked(target):
            raise MarketError(t("error.blocked", version=target, package=item.package, markets=offer.market))
        print(t("install.by", package=item.package, version=target or "", author=item.author or t("install.unknown_author")))
        # Description in the language of the user.
        summary = item.describe(t.language)
        if summary:
            print(summary)
        print(t("install.from", market=offer.market, origin=item.origin))
        print(t("install.warning"))
        if not _confirm(t, t("install.confirm"), argv):
            return t("unchanged")
        async with ProgressLine(t) as progress:
            # What was changed.
            result = await ctx.std.market.install(
                item,
                version,
                configure=not argv.options.get("no_config"),
                allow_source=False if argv.options.get("no_source") else None,
                on_step=progress.step,
            )
        # Lines of the output.
        lines = [_describe_changes(t, result.packages) or t("install.already", package=item.package, version=target)]
        # Identifiers of the entries.
        entries = ", ".join(result.entries)
        if result.path is not None:
            # Name of the config file.
            file = result.path.name
            lines.append(t("install.added", file=file, entries=entries) if result.added else t("install.present", file=file, entries=entries))
        elif not argv.options.get("no_config"):
            lines.append(t("install.no_entry"))
        return "\n".join(lines)

    async def update(argv: Argv, name: str | None = None) -> str:
        """Update one plugin or all of them after asking.

        Args:
            argv: parsed input.
            name: name of the plugin.
        """
        # Name of the only package to update.
        only = None if name is None else (await ctx.std.market.resolve(name)).name
        # State of the installed plugins.
        status = await ctx.std.market.status()
        _warn(t, status.problems)
        # Plugins with a newer version.
        updates = [item for item in status.plugins if item.update and only in (None, item.package.name)]
        if not updates:
            return t("update.none") if only is None else t("update.current", package=only)
        print(_table([(item.package.name, item.package.version, "->", item.update) for item in updates]))
        if not _confirm(t, t("update.confirm"), argv):
            return t("unchanged")
        async with ProgressLine(t) as progress:
            # Changed packages.
            changes = await ctx.std.market.update(
                {item.package.name: item.update for item in updates},
                allow_source=False if argv.options.get("no_source") else None,
                on_step=progress.step,
            )
        return f"{_describe_changes(t, changes)}\n{t("update.restart")}"

    async def remove(argv: Argv, name: str) -> str:
        """Remove a plugin after asking.

        Args:
            argv: parsed input.
            name: name of the plugin.
        """
        # The installed plugin.
        package = await ctx.std.market.resolve(name)
        if not _confirm(t, t("remove.confirm", package=package.name, version=package.version), argv):
            return t("unchanged")
        async with ProgressLine(t) as progress:
            # What was changed.
            result = await ctx.std.market.remove(package.name, on_step=progress.step)
        # Lines of the output.
        lines = [_describe_changes(t, result.packages)]
        if result.path is not None:
            lines.append(t("remove.entries", file=result.path.name, entries=", ".join(result.entries)))
        return "\n".join(lines)

    async def show(argv: Argv) -> str:
        """Print the installed plugins.

        Args:
            argv: parsed input.
        """
        # State of the installed plugins.
        status = await ctx.std.market.status()
        _warn(t, status.problems)
        if not status.plugins:
            return t("list.none")
        # Cells of the table.
        rows = []
        for item in status.plugins:
            # Remarks on the installed version.
            notes = [t("list.blocked")] if item.blocked else []
            if item.update:
                notes.append(t("list.update", version=item.update))
            if not item.markets and not status.problems:
                notes.append(t("list.unknown"))
            rows.append((item.package.name, item.package.version, "; ".join(notes)))
        return _table(rows)

    # Declaration, description, action, and options of each command.
    commands: list[tuple[str, Text, Callable[..., Awaitable[str | None]], str]] = [
        ("search [...words]", t.lazy("search.description"), search, "market"),
        ("info <name>", t.lazy("info.description"), info, "market"),
        ("install <name> [version]", t.lazy("install.description"), install, "market yes config source"),
        ("update [name]", t.lazy("update.description"), update, "yes source"),
        ("remove <name>", t.lazy("remove.description"), remove, "yes"),
        ("list", t.lazy("list.description"), show, ""),
    ]
    # Arguments that declare each option.
    options = {
        "market": ("-m, --market <name>", t.lazy("option.market")),
        "yes": ("-y, --yes", t.lazy("option.yes")),
        "config": ("--no-config", t.lazy("option.no_config")),
        "source": ("--no-source", t.lazy("option.no_source")),
    }
    # Command without a name of its own, which shows the others.
    parent = ctx.std.cli.command("plugin", t.lazy("plugin.description"))
    parent.action(lambda argv: ctx.std.cli.execute(Input.Argv(["help", "plugin"])))
    for declaration, description, function, names in commands:
        # The command.
        command = ctx.std.cli.command(f"plugin.{declaration}", description)
        for key in names.split():
            command.option(*options[key], **({"default": None} if key == "market" else {}))
        command.action(action(function))


# The component.
MarketCommands = Component.define(_apply, name="market-commands", inject=["std:cli", "std:market"])
