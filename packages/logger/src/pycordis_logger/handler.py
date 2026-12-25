"""Bridge from the `logging` module, which has no counterpart upstream."""

from __future__ import annotations

import logging
import threading  # recognizes records of other threads
from contextvars import ContextVar

from pycordis import unwrap

from .logger import LoggerService

# Whether a record is being passed on. Tasks started meanwhile inherit the value,
# so an exporter that uses the `logging` module itself does not cause a loop.
_active: ContextVar[bool] = ContextVar("pycordis_logging_active", default=False)


class LoggingHandler(logging.Handler):
    """Passes the records of the `logging` module to a `LoggerService`.

    Records may come from any thread; the messages are always sent in the
    thread of the application.
    """

    def __init__(self, service: LoggerService, level: int = logging.NOTSET) -> None:
        """Create a handler; this requires the running event loop of the application.

        Args:
            service: receiver of the messages.
            level: lowest level of the records to pass on.
        """
        super().__init__(level)
        self.service = unwrap(service)
        # Event loop and thread of the application.
        self._loop = self.service.ctx._get_loop()
        self._thread = threading.get_ident()

    def emit(self, record: logging.LogRecord) -> None:
        """Pass on a record.

        Args:
            record: record of the `logging` module.
        """
        if _active.get():
            return
        try:
            if threading.get_ident() == self._thread:
                self._send(record)
            else:
                # Formatted now, since the arguments may change before the loop runs.
                record.msg, record.args = record.getMessage(), None
                self._loop.call_soon_threadsafe(self._send, record)
        except Exception:
            self.handleError(record)

    def _send(self, record: logging.LogRecord) -> None:
        """Send a record in the thread of the application.

        Args:
            record: record of the `logging` module.
        """
        # Restores the flag afterwards.
        token = _active.set(True)
        try:
            # Logger with the name of the original one.
            logger = self.service(record.name)
            # Method for the level of the record.
            method = (
                logger.error if record.levelno >= logging.ERROR
                else logger.warn if record.levelno >= logging.WARNING
                else logger.info if record.levelno >= logging.INFO
                else logger.debug
            )  # fmt: skip
            method("%s", record.getMessage())
            if record.exc_info and record.exc_info[1] is not None:
                method(record.exc_info[1])
        finally:
            _active.reset(token)
