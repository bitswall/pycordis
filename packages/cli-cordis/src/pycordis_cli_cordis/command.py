"""Commands that run applications, ported from upstream `packages/cli-cordis/src/index.ts`."""

from __future__ import annotations

import importlib.util  # finds an optional package
import os  # passes the language on to the application
import sys
import sysconfig  # recognizes the free-threaded build
from types import ModuleType
from typing import Any

from pycordis import Component, Context
from pycordis_cli import Argv, CliSyntaxError, Input
from pycordis_i18n import VARIABLE, Pack, Translator, parse_language
from pycordis_include import ConfigFileError
from pycordis_market import Market
from pycordis_package_manager import PackageManager
from pycordis_skills import Skills

from . import __version__
from .config import RunSchema
from .main import fork
from .supervisor import supervise
from .worker import get_loaders, serve

# Seconds that an interrupted installation may take to undo its changes.
_UNDO_TIMEOUT = 120
# Texts of this package.
TEXTS = Pack(__file__)


def _is_supported() -> bool:
    """Return whether the MCP library supports this Python. It needs `pywin32`, which lacks a free-threaded version."""
    if sys.platform != "win32" or not sysconfig.get_config_var("Py_GIL_DISABLED"):
        return True
    return importlib.util.find_spec("pywintypes") is not None


def load_mcp(t: Translator) -> ModuleType:
    """Return the optional package `pycordis_mcp`, or explain how to get it.

    Args:
        t: returns the texts of this package.
    """
    if not _is_supported():
        raise CliSyntaxError(t("mcp.unsupported"))
    try:
        import pycordis_mcp
    except ModuleNotFoundError as error:
        if (error.name or "").partition(".")[0] not in ("pycordis_mcp", "mcp"):
            raise
        raise CliSyntaxError(t("mcp.missing")) from None
    return pycordis_mcp


def is_used(ctx: Context, component: Any) -> bool:
    """Return whether an application contains a component, even if the component failed or waits.

    Args:
        ctx: root context of the application.
        component: the component.
    """
    # Record of the component in the application.
    runtime = ctx[Context.components].get(component)
    return runtime is not None and bool(runtime.fibers)


async def add_control(ctx: Context, commands: Context) -> None:
    """Offer the tools of pycordis itself, if the optional package is installed and the application does not contain it.

    They manage the project of the application, with the options that the commands `pycordis plugin` use.

    Args:
        ctx: root context of the application.
        commands: context of the command line.
    """
    try:
        from pycordis_control import Control
    except ModuleNotFoundError as error:
        if error.name != "pycordis_control":
            raise
        return
    # Loader of the application.
    loader = next(iter(get_loaders(ctx)), None)
    # Services that the tools for plugins need, unless the application or the command line decides otherwise.
    path = (await loader).path if loader is not None else None
    for component, name, changes in (
        (PackageManager, "std:package_manager", {"base_dir": str(path.parent) if path else None}),
        (Market, "std:market", {"config_file": path.name if path else None}),
        (Control, None, None),
    ):
        if is_used(ctx, component) or (name is not None and ctx.get(name) is not None):
            continue
        if name is None:
            await ctx.use(component)
            continue
        # The same service of the command line.
        service = commands.get(name)
        if service is None or path is None:
            continue
        await ctx.use(component, {**service.config, **changes})


def _apply(ctx: Context, config: dict[str, Any]) -> None:
    """Register the options `--version` and `--lang`, and the commands `run` and `mcp`.

    Args:
        ctx: context of the component.
        config: default options of the applications, see `RunSchema`.
    """
    # Returns the texts of this package.
    t = TEXTS.bind(ctx)
    # Context of the command line, as opposed to that of an application.
    commands = ctx
    # Root command.
    root = ctx.std.cli.command("", t.lazy("description"))
    root.option("-v, --version", t.lazy("version"))
    # Shown in the help only, since `select_language()` removes it from the input of every command.
    root.option("--lang <language>", t.lazy("lang"), default=None)
    root.action(lambda argv: f"pycordis {__version__}" if argv.options.get("version") else None)

    def select_language(input: Input) -> None:
        """Follow the option `--lang`, which every command accepts, and prepare the output for the language.

        Args:
            input: tokens entered by the user.
        """
        # All other tokens, and the language.
        tokens, language = [], None
        while not input.is_empty():
            # The next token.
            token = input.next()
            if token.quotes is None and token.content == "--lang":
                if input.is_empty():
                    raise CliSyntaxError(t("lang_missing"))
                language = input.next().content
            elif token.quotes is None and token.content.startswith("--lang="):
                language = token.content.partition("=")[2]
            else:
                tokens.append(token)
        for token in reversed(tokens):
            input.unshift(token)
        if language is not None:
            try:
                # The normalized code, and the service, which a changed `cli.yml` may lack.
                code, service = parse_language(language), ctx.get("std:i18n")
                if service is None:
                    os.environ[VARIABLE] = code
                else:
                    service.use(code)
            except ValueError:
                raise CliSyntaxError(t("lang_invalid", language=language)) from None
        for stream in (sys.stdout, sys.stderr):
            try:
                t("description").encode(stream.encoding or "utf-8")
            except UnicodeEncodeError:
                # A redirected output on Windows, whose encoding lacks these characters.
                stream.reconfigure(encoding="utf-8")

    ctx.std.cli.on("execute", select_language, prepend=True)

    async def run(argv: Argv, path: str | None = None) -> None:
        """Run an application until it is stopped.

        Args:
            argv: parsed input.
            path: config file of the application.
        """
        # Options of this application.
        options = {**config, "path": path or config["path"], "watch": bool(argv.options.get("watch"))}
        # The application, and its process under supervision, use the same language.
        os.environ[VARIABLE] = t.language
        if argv.options.get("daemon"):
            raise SystemExit(supervise(options["daemon"], lambda: fork(options)))
        try:
            await serve(options)
        except (FileNotFoundError, ConfigFileError) as error:
            raise CliSyntaxError(str(error)) from error

    # Command that runs an application.
    command = ctx.std.cli.command("run [path]", t.lazy("run.description"))
    command.option("-d, --daemon", t.lazy("run.daemon"),
                   default=config["daemon"].get("enabled", False))  # fmt: skip
    command.option("-w, --watch", t.lazy("run.watch"), default=config["watch"])
    command.action(run)

    async def connect(argv: Argv, path: str | None = None) -> None:
        """Run an application for the AI program that has started this process.

        Args:
            argv: parsed input.
            path: config file of the application.
        """
        # Options of this application.
        options = {**config, "path": path or config["path"], "watch": bool(argv.options.get("watch"))}
        os.environ[VARIABLE] = t.language
        # The optional package.
        package = load_mcp(t)
        # Installations need time to undo their changes if the AI program leaves.
        options["daemon"] = {**options["daemon"], "exit_timeout": max(options["daemon"]["exit_timeout"], _UNDO_TIMEOUT)}
        try:
            async with package.open_stdio() as serve_connection:

                async def session(ctx: Context) -> None:
                    """Offer the tools of the application.

                    Args:
                        ctx: root context of the application.
                    """
                    await package.prepare(ctx)
                    if ctx.get("std:skills") is None and not is_used(ctx, Skills):
                        await ctx.use(Skills)
                    await add_control(ctx, commands)
                    await serve_connection(ctx)

                await serve(options, session=session)
        except (FileNotFoundError, ConfigFileError, package.McpError) as error:
            raise CliSyntaxError(str(error)) from error

    # Command that is started by an AI program.
    command = ctx.std.cli.command("mcp [path]", t.lazy("mcp.description"))
    command.option("-w, --watch", t.lazy("run.watch"), default=config["watch"])
    command.action(connect)


# The component.
CliCordis = Component.define(_apply, name="cli-cordis", inject=["std:cli"], Config=RunSchema)
