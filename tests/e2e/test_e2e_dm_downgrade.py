"""``mesh dm seed`` and ``install`` warn of a downgrade, and still ask for the name."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.cli.common import CliContext
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import ExitCode
from meshprovision.nodeid import NodeId
from tests.e2e.test_e2e_dm_seed import (
    _OK,
    _assert_nothing_happened,
    _cache,
    _flat,
    nodes,
    run,
    seed_nodes,
    terminal,
)
from tests.e2e.test_e2e_dm_transmit import _daemon, _document, _packets, _reply, _short_waits

if TYPE_CHECKING:
    from click.testing import Result

pytestmark = pytest.mark.e2e

__all__ = [  # fixtures
    "_short_waits",
    "nodes",
    "run",
    "seed_nodes",
    "terminal",
]

Run = Callable[..., "Result"]

_A = "2.8.4.2612010000"
_B = "2.8.4.2612262108"
_C = "2.8.4.2612281054"
_INSTALL = ("install", "deadbe01")


def _told(env: dict[str, str], node: str, minutes: float, text: str) -> None:
    clock = datetime.fromtimestamp(time.time() - minutes * 60 - 5, tz=UTC)
    store = ReplyStore(_cache(env) / REPLIES_DIRNAME, clock=lambda: clock)
    command = DmCommand.VER if text.startswith("FW ") else DmCommand.OTA
    store.add(NodeId.from_hex(node), command, [text])


def _ver(version: str) -> str:
    return f"FW {version} @dc1a0f4 rak4631-tiny-router"


def _holds(version: str, state: str = "installed") -> str:
    return f"OTA {state} {version} 277/277 seed"


@pytest.fixture
def newer_target(seed_nodes: Callable[..., Path], nodes: Path) -> None:
    """TARGET's row is newer than NODE's, and was written two days ago."""
    updated = datetime.now(tz=UTC) - timedelta(days=2, minutes=1)
    seed_nodes(firmware_version=_C, last_updated_ts=updated)


_SEED_WARNING = (
    f"his is a downgrade: the image !deadbe01 holds is {_B} (its answer to !ota, 3 h ago), older "
    f"than what !deadbe02 runs now, {_C} (the database, updated 2 d ago)."
)
_INSTALL_WARNING = (
    f"his is a downgrade: the image !deadbe01 holds is {_A} (its answer to !ota, 2 min ago), "
    f"older than what !deadbe01 runs now, {_C} (its answer to !ver, 50 min ago)."
)


@pytest.mark.usefixtures("newer_target")
def test_a_dry_run_of_a_seed_warns_in_the_plan_and_in_the_hint(
    run: Run, env: dict[str, str]
) -> None:
    _told(env, "deadbe01", 180, _holds(_B))
    daemon = _daemon()

    result = run(daemon, mode="--dry-run", typed=None)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert f"  image_older: t{_SEED_WARNING}\n" in result.stdout
    assert "Verdict: allowed offline" in result.stdout
    assert (
        f"Next: - T{_SEED_WARNING} If you want that, send it over the radio. It first asks you to "
        "type the short name of !deadbe02, at a terminal: mesh dm seed deadbe01 deadbe02 "
        "--gateway deadbe0a --host 192.0.2.1 --transmit"
    ) in _flat(result)
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("newer_target")
def test_the_document_has_the_warning(run: Run, env: dict[str, str]) -> None:
    _told(env, "deadbe01", 180, _holds(_B))

    document = _document(run(_daemon(), "--json", mode="--dry-run", typed=None))

    notes = {note["code"]: note["message"] for note in document["notes"]}
    assert notes["image_older"] == f"t{_SEED_WARNING}"
    assert (document["verdict"], document["refusals"]) == ("allowed", [])


@pytest.mark.usefixtures("terminal", "newer_target")
def test_the_warning_stands_before_the_question_and_does_not_answer_it(
    run: Run, env: dict[str, str]
) -> None:
    _told(env, "deadbe01", 180, _holds(_B))
    daemon = _daemon(_reply(_OK))

    result = run(daemon, typed="no\n")

    assert result.exit_code == ExitCode.INTERRUPTED
    lines = result.stderr.splitlines()
    assert lines[:2] == [
        "warning: !deadbe01 (EX01) is to send the firmware image it holds to !deadbe02 (EX02) "
        "over the radio.",
        f"warning: t{_SEED_WARNING}",
    ]
    assert result.stderr.index("downgrade") < result.stderr.index("Type EX02 to start it")
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal", "newer_target")
def test_the_name_typed_after_the_warning_sends_it(run: Run, env: dict[str, str]) -> None:
    daemon = _daemon(_reply(_OK))

    result = run(daemon)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "warning: this is a downgrade" in result.stderr
    assert [packet.decoded.payload for packet in _packets(daemon)] == [b"!seed !deadbe02"]


@pytest.mark.usefixtures("terminal", "newer_target")
def test_assuming_yes_does_not_get_past_the_warning(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    build = CliContext.build
    monkeypatch.setattr(CliContext, "build", lambda **kw: build(**kw).with_assume_yes(True))
    daemon = _daemon(_reply(_OK))

    assert run(daemon, typed="\n").exit_code == ExitCode.INTERRUPTED
    assert run(daemon, "--yes", typed=None).exit_code == ExitCode.CONFIG
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize(
    ("node", "text", "code", "said"),
    [
        ("deadbe02", _ver(_C), "image_older", "its answer to !ver, 1 h ago"),
        ("deadbe02", _holds(_C), "image_older", "its answer to !ota, 1 h ago"),
        ("deadbe02", _ver(_B), "image_same", "same version, nothing to gain"),
        ("deadbe01", _holds(_A, "ready"), "image_same", "same version, nothing to gain"),
        ("deadbe01", "OTA none", "image_age_unknown", "mesh dm ask deadbe01 ota"),
        ("deadbe01", _holds(_C, "ready"), "", ""),
        ("deadbe02", _holds(_C, "ready"), "", ""),
        ("deadbe02", "hello", "", ""),
    ],
)
def test_the_answers_of_both_nodes_count_in_the_plan_and_before_the_question(
    run: Run, env: dict[str, str], node: str, text: str, code: str, said: str
) -> None:
    """By the rows alone, NODE runs a newer version than TARGET."""
    _told(env, node, 60, text)

    dry = run(_daemon(), mode="--dry-run", typed=None)
    asked = run(_daemon(), typed="no\n")

    found = [c for c in ("image_older", "image_same", "image_age_unknown") if c in dry.stdout]
    assert found == ([code] if code else [])
    assert said in dry.stdout
    assert said in asked.stderr
    assert ("downgrade" in _flat(dry)) is (code == "image_older")


def test_an_unknown_version_names_the_command_that_records_it(
    run: Run, seed_nodes: Callable[..., Path]
) -> None:
    seed_nodes(firmware_version="")

    result = run(_daemon(), mode="--dry-run", typed=None)

    assert result.exit_code == ExitCode.OK
    assert (
        "  image_age_unknown: mesh cannot tell whether this is a downgrade: what !deadbe02 runs is "
        "not known. To learn it: `mesh dm ask deadbe02 ver --gateway deadbe0a --transmit --record`."
    ) in result.stdout


@pytest.mark.usefixtures("terminal")
def test_an_install_of_an_older_image_is_warned_of_and_still_asked(
    run: Run, env: dict[str, str]
) -> None:
    _told(env, "deadbe01", 50, _ver(_C))
    _told(env, "deadbe01", 2, _holds(_A, "ready"))
    options: dict[str, Any] = {"command": _INSTALL}

    dry = run(_daemon(), mode="--dry-run", typed=None, **options)
    daemon = _daemon(_reply("OK installing, rebooting in a few seconds"))
    stopped = run(daemon, typed="no\n", **options)
    assert daemon.received == []
    sent = run(daemon, typed="EX01\n", **options)

    assert dry.exit_code == ExitCode.OK, dry.stderr
    assert f"  image_older: t{_INSTALL_WARNING}\n" in dry.stdout
    assert f"T{_INSTALL_WARNING} If you want that" in _flat(dry)
    assert stopped.exit_code == ExitCode.INTERRUPTED
    assert f"warning: t{_INSTALL_WARNING}\n" in stopped.stderr
    assert sent.exit_code == ExitCode.OK, sent.stderr
    assert [packet.decoded.payload for packet in _packets(daemon)] == [b"!install"]


def test_the_docs_quote_the_warning_as_it_is(repo_root: Path) -> None:
    for name in ("commands.md", "cookbook.md"):
        text = (repo_root / "docs" / name).read_text(encoding="utf-8")
        assert f"\nwarning: t{_SEED_WARNING}\n" in text


def test_an_install_of_a_newer_image_warns_of_nothing(run: Run, env: dict[str, str]) -> None:
    _told(env, "deadbe01", 2, _holds(_C, "ready"))

    result = run(_daemon(), command=_INSTALL, mode="--dry-run", typed=None)

    assert result.exit_code == ExitCode.OK
    assert "image_" not in result.stdout
    assert "downgrade" not in _flat(result)
