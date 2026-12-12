"""Tests for how ``handle_cli_errors`` flushes STDOUT after a command, also when that fails."""

from __future__ import annotations

import io
import sys
from typing import NoReturn

import pytest

from meshprovision.cli import common
from meshprovision.cli.common import handle_cli_errors

pytestmark = pytest.mark.unit

_FULL: OSError = OSError(28, "No space left on device")


class _FullStdout(io.StringIO):
    """A STDOUT whose flush fails, as on a full disk; it has no real file descriptor."""

    def flush(self) -> NoReturn:
        raise _FULL


@pytest.fixture
def silenced(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Record what ``silence_stream`` is asked to silence."""
    calls: list[object] = []
    monkeypatch.setattr(common, "silence_stream", calls.append)
    return calls


def _fill_stdout(monkeypatch: pytest.MonkeyPatch) -> _FullStdout:
    """Install the failing STDOUT; in the test body, where pytest's capture is already set."""
    stream = _FullStdout()
    monkeypatch.setattr(sys, "stdout", stream)
    return stream


def test_a_command_that_returns_but_cannot_flush_exits_one_with_stdout_silenced(
    silenced: list[object], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    @handle_cli_errors
    def _command() -> str:
        return "done"

    stream = _fill_stdout(monkeypatch)
    with pytest.raises(SystemExit) as caught:
        _command()

    assert caught.value.code == 1
    assert silenced
    assert all(silenced_stream is stream for silenced_stream in silenced)
    assert "No space left on device" in capsys.readouterr().err


def test_a_deliberate_exit_whose_flush_fails_exits_one(
    silenced: list[object], monkeypatch: pytest.MonkeyPatch
) -> None:
    @handle_cli_errors
    def _command() -> NoReturn:
        raise SystemExit(2)

    _fill_stdout(monkeypatch)
    with pytest.raises(SystemExit) as caught:
        _command()

    assert caught.value.code == 1
    assert silenced


def test_a_command_os_error_with_an_unflushable_stdout_is_no_traceback(
    silenced: list[object], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    @handle_cli_errors
    def _command() -> NoReturn:
        raise PermissionError(13, "Permission denied")

    _fill_stdout(monkeypatch)
    with pytest.raises(SystemExit) as caught:
        _command()

    assert caught.value.code == 1
    assert "PermissionError: [Errno 13] Permission denied" in capsys.readouterr().err


def test_no_stdout_at_all_is_not_flushed(monkeypatch: pytest.MonkeyPatch) -> None:
    """``sys.stdout`` is None under pythonw or with fd 1 closed at startup."""
    monkeypatch.setattr(sys, "stdout", None)

    @handle_cli_errors
    def _command() -> str:
        return "done"

    assert _command() == "done"
