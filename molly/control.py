"""The stop control.

Stop is latched: it cancels everything in progress and refuses new work until
the user resumes. Work holds a Token taken when the request was accepted; a
token from before a stop stays cancelled even after resuming, so nothing that
was halted can quietly continue.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable

log = logging.getLogger(__name__)


class Stopped(Exception):
    """Raised when work is attempted while stopped, or after it was cancelled."""


class Token:
    def __init__(self, control: "StopControl", epoch: int):
        self._control, self._epoch = control, epoch

    @property
    def cancelled(self) -> bool:
        return self._control.stopped or self._control.epoch != self._epoch

    def check(self) -> None:
        if self.cancelled:
            raise Stopped()


class StopControl:
    def __init__(self, stopped: bool = False):
        self.stopped = stopped
        self.epoch = 0
        self._lock = threading.RLock()
        self._listeners: list[Callable[[bool], None]] = []

    def subscribe(self, listener: Callable[[bool], None]) -> None:
        """listener(stopped) runs on the thread that pressed stop or resume."""
        self._listeners.append(listener)

    def token(self) -> Token:
        with self._lock:
            return Token(self, self.epoch)

    def stop(self) -> None:
        with self._lock:
            self.stopped = True
            self.epoch += 1
        self._notify()

    def interrupt(self) -> None:
        """Cancel everything in progress, but stay ready for the next request."""
        with self._lock:
            self.epoch += 1

    def resume(self) -> None:
        with self._lock:
            if not self.stopped:
                return
            self.stopped = False
        self._notify()

    def _notify(self) -> None:
        for listener in self._listeners:
            try:  # one failing listener must not keep others from stopping
                listener(self.stopped)
            except Exception:
                log.exception("Stop listener failed")
