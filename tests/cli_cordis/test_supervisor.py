"""Tests of the supervision, ported from upstream `packages/cli-cordis/tests/supervisor.spec.ts`."""

import signal
import sys
import threading
import time

import pytest
import scenarios
from pycordis_cli_cordis import supervise
from pycordis_cli_cordis.supervisor import next_delay

# The heartbeat timeout is generous, since a busy machine may delay a process.
CONFIG = {"heartbeat_timeout": 0.8, "exit_timeout": 0.5, "restart_delay": 0.01}


@pytest.mark.parametrize(
    ("names", "restart", "code"),
    [
        (["done"], True, 0),
        (["crash"], False, 1),
        (["crash", "alive"], True, 0),
        (["silent"], False, 137),
        (["silent", "done"], True, 0),
        # a process that never loaded would fail again
        (["broken"], True, 3),
        (["restart", "done"], False, 0),
        (["stop"], True, 52),
        # a process that exits on request is not started again
        (["unload"], True, 1),
        (["block"], True, 137),
        pytest.param(["killed"], True, 137, marks=pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")),
    ],
)
def test_supervise(names, restart, code):
    """The processes run in order, and the exit code is that of the last one."""
    remaining = list(names)
    assert supervise({**CONFIG, "auto_restart": restart}, lambda: scenarios.fork(remaining.pop(0))) == code
    assert remaining == []


@pytest.mark.parametrize(("name", "count", "code"), [("obedient", 1, 7), ("silent", 2, 137)])
def test_signals(name, count, code):
    """The first signal asks the process to stop, and the second one kills it; it is not started again."""
    started = []

    def fork():
        """Start the process, and send signals to this one."""
        started.append(name)
        process, connection = scenarios.fork(name)
        for index in range(count):
            timer = threading.Timer(0.6 + 0.3 * index, signal.raise_signal, [signal.SIGTERM])
            timer.daemon = True
            timer.start()
        return process, connection

    previous = signal.getsignal(signal.SIGTERM)
    assert supervise({"heartbeat_timeout": 20, "auto_restart": True}, fork) == code
    assert started == [name]
    assert signal.getsignal(signal.SIGTERM) is previous


def test_next_delay():
    """The delay doubles up to the limit, and starts over after a stable run."""
    config = {"restart_delay": 1, "max_restart_delay": 5}
    delays = [0]
    for _ in range(5):
        delays.append(next_delay(config, delays[-1], 0.1))
    assert delays[1:] == [1, 2, 4, 5, 5]
    # an application that ran for longer than the limit is considered stable
    assert next_delay(config, 5, 6) == 1


def test_restart_delay(capsys):
    """A failed application is started again after the delay, which is announced."""
    names, times = ["crash", "crash", "done"], []

    def fork():
        """Start the next process."""
        times.append(time.monotonic())
        return scenarios.fork(names.pop(0))

    config = {**CONFIG, "auto_restart": True, "restart_delay": 1, "max_restart_delay": 60}
    begin = time.monotonic()
    assert supervise(config, fork) == 0
    assert time.monotonic() - begin >= 3
    assert times[1] - times[0] >= 1 and times[2] - times[1] >= 2
    error = capsys.readouterr().err
    assert "exited with code 1, restarting in 1 seconds" in error and "restarting in 2 seconds" in error


def test_requested_restart_has_no_delay():
    """An application that asks to be started again does not wait."""
    names = ["restart", "done"]
    begin = time.monotonic()
    assert supervise({**CONFIG, "restart_delay": 60, "max_restart_delay": 60}, lambda: scenarios.fork(names.pop(0))) == 0
    assert time.monotonic() - begin < 30


def test_signal_during_the_delay():
    """A signal ends the supervision while it waits, with the exit code of the failure."""
    names = ["crash"]

    def fork():
        """Start the process, and send a signal after it has failed."""
        process, connection = scenarios.fork(names.pop(0))

        def interrupt():
            """Wait for the failure."""
            time.sleep(4)
            signal.raise_signal(signal.SIGTERM)

        threading.Thread(target=interrupt, daemon=True).start()
        return process, connection

    begin = time.monotonic()
    assert supervise({**CONFIG, "auto_restart": True, "restart_delay": 60, "max_restart_delay": 60}, fork) == 1
    assert time.monotonic() - begin < 30
