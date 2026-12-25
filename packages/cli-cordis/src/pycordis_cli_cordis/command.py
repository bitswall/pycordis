"""Commands that run applications, ported from upstream `packages/cli-cordis/src/index.ts`."""

from __future__ import annotations

import os  # passes the language on to the application
import sys
from typing import Any

from pycordis import Component, Context
from pycordis_cli import Argv, CliSyntaxError, Input
from pycordis_i18n import VARIABLE, Pack, parse_language
from pycordis_include import ConfigFileError

from . import __version__
from .config import RunSchema
from .main import fork
from .supervisor import supervise
from .worker import serve


# Texts of this package.
TEXTS = Pack(__file__)


def _apply(ctx: Context, config: dict[str, Any]) -> None:
    """Register the options `--version` and `--lang`, and the command `run`.

    Args:
        ctx: context of the component.
        config: default options of the applications, see `RunSchema`.
    """
    # Returns the texts of this package.
    t = TEXTS.bind(ctx)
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


# The component.
CliCordis = Component.define(_apply, name="cli-cordis", inject=["std:cli"], Config=RunSchema)
