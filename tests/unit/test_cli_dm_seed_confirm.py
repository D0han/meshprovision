"""The question of ``mesh dm seed`` when the terminal is gone, or goes away while it is asked."""

from __future__ import annotations

import sys
from typing import Any

import click
import pytest

from meshprovision.cli.common import CliContext
from meshprovision.cli.dm_seed_confirm import confirm_seed
from meshprovision.config.settings import Settings
from meshprovision.errors import NonInteractiveError
from tests.unit.test_remote_dm_seed import _seed

pytestmark = pytest.mark.unit


class _Terminal:
    def isatty(self) -> bool:
        return True


class _Broken:
    def isatty(self) -> bool:
        raise ValueError("I/O operation on closed file")


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every question put, each answered as it wants to be."""
    questions: list[str] = []

    def _prompt(question: str, **_: Any) -> str:
        questions.append(question)
        return "EX02"

    monkeypatch.setattr(click, "prompt", _prompt)
    monkeypatch.setattr(sys, "stdin", _Terminal())
    monkeypatch.setattr("sys.stderr.isatty", lambda: True, raising=False)
    return questions


def _context() -> CliContext:
    return CliContext.build(settings=Settings(), non_interactive=False, force_refresh=False)


def _confirm(ctx: CliContext) -> None:
    confirm_seed(ctx, _seed(), node_name="EX01", target_name="EX02")


def test_the_right_name_goes_on(asked: list[str]) -> None:
    _confirm(_context())

    assert asked == ["Type EX02 to start it, anything else to stop"]


def test_a_closed_stderr_is_no_terminal(asked: list[str]) -> None:
    ctx = _context()
    ctx.err.quiet = True

    with pytest.raises(NonInteractiveError):
        _confirm(ctx)
    assert asked == []


@pytest.mark.parametrize("stdin", [None, _Broken()])
def test_a_closed_stdin_is_no_terminal(
    asked: list[str], monkeypatch: pytest.MonkeyPatch, stdin: object
) -> None:
    monkeypatch.setattr(sys, "stdin", stdin)

    with pytest.raises(NonInteractiveError):
        _confirm(_context())
    assert asked == []


def test_a_cost_that_could_not_be_shown_is_not_asked_about(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _context()
    monkeypatch.setattr(CliContext, "info", lambda self, _: setattr(self.err, "quiet", True))

    with pytest.raises(BrokenPipeError):
        _confirm(ctx)
    assert asked == []
