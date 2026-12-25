"""Entry points of the processes, ported from upstream `packages/core/bin.js` and `packages/cli-cordis/src/worker/main.ts`."""

from __future__ import annotations

import asyncio
import multiprocessing
import os  # reads the environment
import sys
import traceback  # prints errors
from collections.abc import Coroutine, Mapping
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any

from pycordis import Context
from pycordis_i18n import Pack
from pycordis_include import ConfigFileError, Include

from .worker import serve

# Returns the texts of this package.
t = Pack(__file__).bind()

# Environment variable with the path of a config file that replaces `cli.yml`.
CONFIG_VARIABLE = "PYCORDIS_CLI_CONFIG"


def run(coroutine: Coroutine[Any, Any, Any]) -> int:
    """Run a coroutine as a program, and return its exit code.

    Any component may end the program with `sys.exit(code)`. The coroutine is
    then cancelled, so that it can unload the application first.

    Args:
        coroutine: the program.
    """
    with asyncio.Runner() as runner:
        # Event loop of the program.
        loop = runner.get_loop()
        # The program.
        task = loop.create_task(coroutine)
        try:
            loop.run_until_complete(task)
            return 0
        except (FileNotFoundError, ConfigFileError) as error:
            print(t("error", error=error), file=sys.stderr)
            return 1
        except Exception as error:
            traceback.print_exception(error)
            return 1
        except KeyboardInterrupt:
            # 128 and the number of `SIGINT`
            code = 130
        except SystemExit as error:
            if isinstance(error.code, str):
                print(error.code, file=sys.stderr)
            code = error.code if isinstance(error.code, int) else int(error.code is not None)
        if not task.done():
            task.cancel()
            try:
                loop.run_until_complete(task)
            except (asyncio.CancelledError, SystemExit):
                pass
            except Exception as error:
                traceback.print_exception(error)
        return code


async def _execute() -> None:
    """Load the config file of the command line, and wait for the command."""
    # The config file.
    path = os.environ.get(CONFIG_VARIABLE) or str(Path(__file__).with_name("cli.yml"))
    # Root context of the command line, which is separate from that of the application.
    ctx = Context()
    try:
        # Loader of the config file.
        include = await ctx.use(Include, {"path": path})
        await include.settle()
        # The command line service, which executes the arguments by itself.
        cli = ctx.get("std:cli")
        if cli is None:
            raise SystemExit(t("no_cli", path=path))
        await cli.execution
    finally:
        await ctx.fiber.dispose()


def main() -> int:
    """Run the command `pycordis`, and return its exit code."""
    return run(_execute())


def work(connection: Connection, config: Mapping[str, Any]) -> None:
    """Run an application in a supervised process.

    Args:
        connection: connection to the supervisor.
        config: options, see `RunSchema`.
    """
    sys.exit(run(serve(config, connection)))


def fork(config: Mapping[str, Any]) -> tuple[BaseProcess, Connection]:
    """Start a supervised process.

    Args:
        config: options, see `RunSchema`.

    Returns:
        the process and the connection to it.
    """
    # Starts a new interpreter on every system.
    context = multiprocessing.get_context("spawn")
    # Both ends of the connection.
    connection, remote = context.Pipe()
    # The process.
    process = context.Process(target=work, args=(remote, dict(config)), name="pycordis")
    process.start()
    # Without this copy, each process notices when the other one ends.
    remote.close()
    return process, connection
