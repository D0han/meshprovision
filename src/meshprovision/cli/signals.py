"""SIGTERM and SIGHUP behave like Ctrl-C while a device is connected.

Without this, ``kill`` or a dropped SSH session ends the process at once:
no ``finally`` runs, so an open settings transaction is never committed (and
firmware 2.6/2.7 never expires one -- the next power cycle reverts the
device), the pending-keypair message is never printed and the connection is
never closed. :func:`terminate_as_interrupt` raises
:class:`TerminationSignal`, a ``KeyboardInterrupt``, instead, so every
Ctrl-C path runs and the command exits ``130`` (``INTERRUPTED``).

Imports nothing from :mod:`meshprovision`.
"""

from __future__ import annotations

import contextlib
import signal
import threading
import time
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import FrameType

__all__ = ["HANGUP_REPEAT_WINDOW", "TerminationSignal", "terminate_as_interrupt"]

_SIGNAL_NAMES: Final[tuple[str, ...]] = ("SIGTERM", "SIGHUP")
"""Looked up by name: Windows has no ``SIGHUP``."""

HANGUP_REPEAT_WINDOW: Final[float] = 2.0
"""Seconds after the first signal in which a repeated SIGHUP is ignored."""

_clock = time.monotonic
"""Replaced in tests."""


class TerminationSignal(KeyboardInterrupt):
    """A SIGTERM or SIGHUP, raised where a Ctrl-C would have been.

    Attributes:
        signum: The signal that was received.
    """

    def __init__(self, signum: int) -> None:
        """Record which signal arrived.

        Args:
            signum: The signal number.
        """
        super().__init__(signum)
        self.signum = signum

    @property
    def signal_name(self) -> str:
        """The signal's name, for example ``"SIGTERM"``."""
        return signal.Signals(self.signum).name


@contextlib.contextmanager
def terminate_as_interrupt() -> Iterator[None]:
    """Raise :class:`TerminationSignal` on SIGTERM or SIGHUP inside the block.

    The previous handlers come back when the block exits. They also come
    back as soon as the first signal arrives, so a second one still ends a
    process that hangs while cleaning up -- except a SIGHUP within
    :data:`HANGUP_REPEAT_WINDOW` seconds of the first signal, which is
    ignored: a dropped SSH session delivers SIGHUP twice (the shell passes
    its own on, then the kernel signals the foreground job), and the
    terminal is gone anyway. A signal that was ignored on entry (``nohup``
    ignores SIGHUP) stays ignored, and off the main thread -- where Python
    cannot set a handler -- nothing is installed.

    Yields:
        Nothing.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    previous: dict[int, signal._HANDLER] = {}
    hangup: int | None = getattr(signal, "SIGHUP", None)
    first_at = 0.0

    def _restore(keep: int | None = None) -> None:
        for signum, handler in list(previous.items()):
            if signum != keep:
                signal.signal(signum, handler)
                del previous[signum]

    def _repeat(signum: int, frame: FrameType | None) -> None:
        if _clock() - first_at < HANGUP_REPEAT_WINDOW:
            return
        handler = previous.get(signum, signal.SIG_DFL)
        _restore()
        if callable(handler):
            handler(signum, frame)
        else:
            signal.raise_signal(signum)

    def _raise(signum: int, _frame: FrameType | None) -> None:
        nonlocal first_at
        first_at = _clock()
        _restore(keep=hangup)
        if hangup in previous:
            signal.signal(hangup, _repeat)
        raise TerminationSignal(signum)

    for name in _SIGNAL_NAMES:
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        current = signal.getsignal(signum)
        # None: a handler set outside Python, which could not be put back.
        if current is None or current == signal.SIG_IGN:
            continue
        previous[signum] = current
        signal.signal(signum, _raise)
    try:
        yield
    finally:
        _restore()
