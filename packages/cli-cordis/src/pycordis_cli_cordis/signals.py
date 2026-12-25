"""Requests of the operating system to stop."""

from __future__ import annotations

import signal
import threading  # finds the main thread
from collections.abc import Callable, Iterator
from contextlib import contextmanager

# Names of the signals that request a stop; `SIGBREAK` only exists on Windows.
_NAMES = ("SIGINT", "SIGTERM", "SIGBREAK")


@contextmanager
def handle_signals(callback: Callable[[str], None]) -> Iterator[None]:
    """Call `callback` instead of terminating the process.

    Python only handles signals in the main thread, so this does nothing in others.

    Args:
        callback: called in the main thread with the name of the signal.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    # Previous handlers.
    previous = {}
    try:
        for name in _NAMES:
            # Number of the signal, if the system has it.
            number = getattr(signal, name, None)
            if number is not None:
                previous[number] = signal.signal(number, lambda number, frame: callback(signal.Signals(number).name))
        yield
    finally:
        for number, handler in previous.items():
            # A handler that was not installed by Python cannot be restored.
            signal.signal(number, signal.SIG_DFL if handler is None else handler)
