"""Supervised processes that follow the protocol in a particular way, like upstream `tests/fixtures/worker.mjs`."""

import multiprocessing
import os
import signal
import sys
import time


def beat(connection, seconds):
    """Send heartbeats for a while."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        connection.send({"type": "heartbeat"})
        time.sleep(0.05)


def run(connection, name):
    """Run the scenario `name`."""
    if name != "broken":
        connection.send({"type": "start"})
    match name:
        case "broken":
            sys.exit(3)
        case "silent":
            time.sleep(30)
        case "done":
            sys.exit(0)
        case "crash":
            beat(connection, 0.1)
            sys.exit(1)
        case "restart":
            sys.exit(51)
        case "stop":
            sys.exit(52)
        case "alive":
            beat(connection, 1.5)
        case "unload":
            # takes longer than the heartbeat timeout, without heartbeats
            connection.send({"type": "exit"})
            time.sleep(1.2)
            sys.exit(1)
        case "block":
            connection.send({"type": "exit"})
            time.sleep(30)
        case "killed":
            os.kill(os.getpid(), signal.SIGKILL)
        case "obedient":
            while not connection.poll(0.05):
                connection.send({"type": "heartbeat"})
            sys.exit(7 if connection.recv() == {"type": "stop"} else 8)


def fork(name):
    """Start a process with the scenario `name`."""
    context = multiprocessing.get_context("spawn")
    connection, remote = context.Pipe()
    process = context.Process(target=run, args=(remote, name))
    process.start()
    remote.close()
    return process, connection
