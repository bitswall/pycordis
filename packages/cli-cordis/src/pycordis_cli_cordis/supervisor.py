"""Supervision of an application by a second process, ported from upstream `packages/cli-cordis/src/supervisor.ts`."""

from __future__ import annotations

import sys  # standard error
import time
from collections.abc import Callable, Mapping
from multiprocessing.connection import Connection, wait
from multiprocessing.process import BaseProcess
from typing import Any

from pycordis_i18n import Pack

from .config import DEFAULT_EXIT_TIMEOUT, DEFAULT_MAX_RESTART_DELAY, DEFAULT_RESTART_DELAY
from .signals import handle_signals

# Returns the texts of this package.
t = Pack(__file__).bind()

# Exit code with which an application asks to be started again, and one that prevents it.
RESTART, STOP = 51, 52
# Exit code of a process killed by the supervisor: 128 and the number of `SIGKILL`.
_KILLED = 137
# Longest wait in seconds, after which signals are handled.
_TICK = 0.2


def supervise(config: Mapping[str, Any], fork: Callable[[], tuple[BaseProcess, Connection]]) -> int:
    """Run an application in another process, and start it again after a failure.

    - An application without heartbeat for `heartbeat_timeout` seconds is killed.
    - It is started again if `auto_restart` is set and it failed or was killed for
      that reason, or if it exits with the code `RESTART`. An application that
      failed before it finished loading is not started again.
    - After a failure, the next start is delayed, see `next_delay()`.
    - A signal to this process stops the application, and a second one kills it.
      While waiting for the next start, it ends the supervision.

    The messages of the application are maps whose `type` is `start`,
    `heartbeat`, or `exit` when it was asked to stop. This function sends `stop`.

    Args:
        config: options `daemon` of the application, see `RunSchema`.
        fork: starts the process, and returns it with the connection to it.

    Returns:
        exit code of the application, or 128 plus the number of the signal that ended it.
    """
    # Signals received so far.
    signals: list[str] = []
    # Seconds before the latest restart.
    delay = 0.0
    with handle_signals(signals.append):
        while True:
            # Time at which the process was started.
            begin = time.monotonic()
            # Outcome of one process.
            code, restart = _watch(config, *fork(), signals)
            if not restart:
                return code
            if code == RESTART:
                # Requested by the application, rather than the result of a failure.
                delay = 0.0
                continue
            delay = next_delay(config, delay, time.monotonic() - begin)
            print(t("daemon.restarting", code=code, delay=f"{delay:g}"), file=sys.stderr, flush=True)
            # Time of the next start.
            resume = time.monotonic() + delay
            while (remaining := resume - time.monotonic()) > 0 and not signals:
                time.sleep(min(_TICK, remaining))
            if signals:
                return code


def next_delay(config: Mapping[str, Any], previous: float, uptime: float) -> float:
    """Return how many seconds to wait before starting a failed application again.

    The delay starts at `restart_delay` and doubles with each failure, up to
    `max_restart_delay`. It starts over once the application has run for longer
    than `max_restart_delay`.

    Args:
        config: options of the supervision.
        previous: previous delay, or `0` if there is none.
        uptime: seconds for which the application ran.
    """
    # Shortest and longest delay.
    first = config.get("restart_delay", DEFAULT_RESTART_DELAY)
    longest = max(first, config.get("max_restart_delay", DEFAULT_MAX_RESTART_DELAY))
    return first if not previous or uptime > longest else min(previous * 2, longest)


def _watch(
    config: Mapping[str, Any], process: BaseProcess, connection: Connection, signals: list[str]
) -> tuple[int, bool]:
    """Wait for a process to exit, and return its exit code and whether to start it again.

    Args:
        config: options of the supervision.
        process: the process.
        connection: connection to the process.
        signals: signals received so far, which may change.
    """
    # Seconds without heartbeat after which the process is killed, if any.
    timeout = config.get("heartbeat_timeout")
    # Whether the application has loaded, is unloading on request, and has stopped responding.
    started = exiting = unresponsive = False
    # Whether the process was killed here.
    killed = False
    # Number of signals passed on.
    passed = 0
    # Time at which the process is killed.
    deadline = float("inf")
    # Whether the connection is open.
    connected = True

    def kill(reason: str) -> None:
        """Kill the process.

        Args:
            reason: reason shown to the user.
        """
        nonlocal killed, deadline
        print(reason, file=sys.stderr, flush=True)
        killed, deadline = True, float("inf")
        process.kill()

    while True:
        # Objects that are ready.
        ready = wait([process.sentinel, *([connection] if connected else [])], max(0, min(_TICK, deadline - time.monotonic())))
        if connection in ready:
            # Any message is a sign of life.
            try:
                # Kind of the message.
                type = connection.recv()["type"]
            except (EOFError, OSError):
                connected, type = False, None
            if type == "start":
                started = True
            elif type == "exit":
                exiting = True
                # It exits by itself within `exit_timeout`, unless its event loop is blocked.
                deadline = time.monotonic() + config.get("exit_timeout", DEFAULT_EXIT_TIMEOUT) + (timeout or 1)
            if type is not None and timeout and started and not exiting and not killed:
                deadline = time.monotonic() + timeout
        elif process.sentinel in ready:
            # All messages have been read.
            break
        if time.monotonic() >= deadline:
            unresponsive = not exiting
            kill(t("daemon.exit_timeout") if exiting else t("daemon.heartbeat_timeout"))
        while passed < len(signals) and not killed:
            passed += 1
            if passed > 1:
                kill(t("daemon.killed"))
            elif connected:
                try:
                    connection.send({"type": "stop"})
                except OSError:
                    connected = False

    process.join()
    connection.close()
    # Exit code, which is negative after a signal.
    code = process.exitcode or 0
    process.close()
    if killed:
        return _KILLED, unresponsive and not signals and bool(config.get("auto_restart"))
    if not started or exiting or signals or code in (0, STOP):
        return code if code >= 0 else 128 - code, False
    if code < 0:
        # Someone else ended the process on purpose.
        return 128 - code, False
    return code, code == RESTART or bool(config.get("auto_restart"))
