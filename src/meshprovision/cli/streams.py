"""Operator output that a dead STDERR can never turn into a failure.

``mesh provision --yes 2>&1 | head`` closes STDERR while the device is half
written. Rich's default on a broken pipe is ``SystemExit(1)``, and any other
``OSError`` (a terminal that went away) propagates from ``Console.print``:
either way a progress line would decide whether the device gets the rest of
its plan and whether the database gets its row. So every operator line goes
through :func:`print_operator_line`, which drops the line instead, and every
STDERR console is an :class:`OperatorConsole`.

STDOUT is deliberately left alone: a ``--json`` document or a report that
could not be written must still fail the command (see :func:`silence_stream`,
which :func:`~meshprovision.cli.common.echo_json` calls before re-raising).
Only a STDOUT whose encoding cannot hold every character (``LANG`` with
ISO-8859-2, say) is told to print ``?`` for those instead of raising
:class:`UnicodeEncodeError` (see :func:`replace_unencodable`).

Imports nothing from :mod:`meshprovision`.
"""

from __future__ import annotations

import codecs
import contextlib
import os
from typing import IO, Any

from rich.console import Console

__all__ = [
    "OperatorConsole",
    "encodes_unicode",
    "print_operator_line",
    "replace_unencodable",
    "silence_stream",
]


def encodes_unicode(stream: IO[str]) -> bool:
    """Whether a text stream can write every character (a UTF encoding).

    Args:
        stream: The stream to check.

    Returns:
        ``True`` for a UTF encoding, or a stream that reports none.
    """
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return True
    try:
        return codecs.lookup(encoding).name.startswith("utf")
    except LookupError:
        return False


def replace_unencodable(stream: IO[str]) -> None:
    """Make a stream that cannot write every character print ``?`` instead of raising.

    A UTF stream is left exactly as it is.

    Args:
        stream: The stream, normally ``sys.stdout``.
    """
    if encodes_unicode(stream):
        return
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return
    with contextlib.suppress(OSError, ValueError):
        reconfigure(errors="replace")


def silence_stream(stream: IO[str]) -> None:
    """Point a dead stream's file descriptor at ``os.devnull``.

    Whatever is still buffered for it, and anything printed later, then goes
    nowhere instead of failing again -- including the interpreter's own flush
    at exit, which would otherwise print ``Exception ignored ...`` and exit
    120. A stream with no real file descriptor (a test runner's capture) is
    left as it is.

    Args:
        stream: The stream that failed.
    """
    try:
        fd = stream.fileno()
    except (OSError, ValueError):
        return
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
    except OSError:
        return
    try:
        os.dup2(devnull, fd)
    except OSError:
        pass
    finally:
        os.close(devnull)


class OperatorConsole(Console):
    """A rich ``Console`` for operator lines: a broken pipe makes it quiet, not fatal."""

    def on_broken_pipe(self) -> None:
        """Go quiet and silence the stream, instead of rich's ``SystemExit(1)``."""
        self.quiet = True
        silence_stream(self.file)


def print_operator_line(console: Console, *objects: Any, **kwargs: Any) -> None:
    """Print to an operator console; a write that fails drops the line.

    After the first failure the console stays quiet for the rest of the run.

    Args:
        console: The STDERR console to print on.
        objects: Passed to ``Console.print``.
        kwargs: Passed to ``Console.print``.
    """
    try:
        console.print(*objects, **kwargs)
    except OSError:
        console.quiet = True
        silence_stream(console.file)
