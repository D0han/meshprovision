"""What a hint takes from the running command, and what the dm hints take from the notes."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import click
import pytest

from meshprovision.cli import dm_next
from meshprovision.cli.main import cli
from meshprovision.cli.next_steps import command_again, is_verbose, reach_options, typed_node
from meshprovision.dm.installs import is_installed, write_installs
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.seeds import write_seeds
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.hints_dm import LATER, SOON
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import InstallNote, SeedNote

if TYPE_CHECKING:
    from meshprovision.remote.dm_plan import DmPlan

pytestmark = pytest.mark.unit

_NODE = NodeId.from_hex("deadbe01")
_VERSION = "2.8.4.2612281054"
_REPLIES = Path(__file__).parent / "dm_replies"


def _running(*words: str) -> click.Context:
    """Parse a command line as the program does; the context is that of the subcommand."""
    context = cli.make_context("mesh", list(words))
    while isinstance(group := context.command, click.Group):
        name, command, rest = group.resolve_command(
            context, [*context._protected_args, *context.args]
        )
        assert command is not None
        context = command.make_context(name, rest, parent=context)
    return context


def test_the_line_is_repeated_as_typed_without_the_dry_run() -> None:
    with _running("--no-cache", "provision", "--port", "/dev/tty x", "--dry-run", "--rename"):
        assert command_again() == "mesh provision --port '/dev/tty x' --rename"
        assert command_again("--yes", before=("-v",)) == (
            "mesh -v provision --port '/dev/tty x' --rename --yes"
        )


def test_an_option_is_added_before_the_end_of_the_options() -> None:
    with _running("dm", "ask", "--gateway", "deadbe0a", "--dry-run", "--", "deadbe01", "ver"):
        assert command_again("--transmit") == (
            "mesh dm ask --gateway deadbe0a --transmit -- deadbe01 ver"
        )
    with _running("dm", "import", "deadbe01", "ver", "--", "--dry-run"):
        assert command_again("--record") == "mesh dm import deadbe01 ver --record -- --dry-run"


def test_verbose_is_read_from_the_program() -> None:
    with _running("-v", "dm", "listen", "--gateway", "deadbe0a"):
        assert is_verbose()
    with _running("dm", "listen", "--gateway", "deadbe0a"):
        assert not is_verbose()
    assert not is_verbose()


def test_a_node_is_named_as_typed_in_either_option_form() -> None:
    with _running("dm", "ask", "!deadbe01", "ver", "--gateway=deadbe0a", "--dry-run"):
        assert typed_node(_NODE) == "!deadbe01"
        assert typed_node(NodeId.from_hex("deadbe0a")) == "deadbe0a"
        assert typed_node(NodeId.from_hex("deadbe02")) == "deadbe02"
    with _running("dm", "ask", "deadbe01", "ver", "--gateway=!DEADBE0A", "--dry-run"):
        assert typed_node(NodeId.from_hex("deadbe0a")) == "!DEADBE0A"


def test_only_the_transport_options_given_are_repeated() -> None:
    with _running("peers", "--ble-scan", "--timeout", "90", "--apply"):
        assert reach_options() == ("--ble-scan", "--timeout", "90")
    with _running("peers"):
        assert reach_options() == ()


def test_outside_of_a_command_there_are_plain_values() -> None:
    assert command_again("--record") == "mesh --record"
    assert typed_node(_NODE) == "deadbe01"
    assert reach_options() == ()


@pytest.mark.parametrize(
    ("spent", "relay", "budget", "when"),
    [
        (0.0, 1.0, 36.0, SOON),
        (34.0, 1.0, 36.0, SOON),
        (34.5, 1.0, 36.0, LATER),
        (None, 1.0, 36.0, SOON),
        (99.0, 1.0, None, SOON),
    ],
)
def test_the_next_command_waits_for_the_budget(
    spent: float | None, relay: float, budget: float | None, when: str
) -> None:
    ledger = SimpleNamespace(relay_seconds=relay, budget_seconds=budget)
    plan = SimpleNamespace(estimate=SimpleNamespace(spent_seconds=spent, ledger=ledger))

    assert dm_next._next_command_when(cast("DmPlan", plan)) == when
    assert dm_next._next_command_when(cast("DmPlan", SimpleNamespace(estimate=None))) == SOON


@pytest.mark.parametrize(
    ("command", "text", "installed"),
    [
        (DmCommand.OTA, "OTA installed 2.8.4.2612281054 277/277 seed\n!seed duty 2.0%", True),
        (DmCommand.OTA, "OTA installed 2.8.4.2612262108 277/277 seed\n!seed duty 2.0%", False),
        (DmCommand.OTA, "OTA ready 2.8.4.2612281054 277/277 seed\n!seed duty 2.0%", False),
        (DmCommand.HELP, "what?", False),
    ],
)
def test_a_receiver_that_runs_the_image_is_known_from_its_newest_answer(
    tmp_path: Path, command: DmCommand, text: str, installed: bool
) -> None:
    store = ReplyStore(tmp_path / REPLIES_DIRNAME)
    assert not is_installed(tmp_path, _NODE, _VERSION, since=0.0)
    store.add(_NODE, command, [text])

    assert is_installed(tmp_path, _NODE, _VERSION, since=0.0) is installed
    assert not is_installed(tmp_path, NodeId.from_hex("deadbe02"), _VERSION, since=0.0)
    assert not is_installed(tmp_path, _NODE, "", since=0.0)

    store.add(_NODE, DmCommand.OTA, [f"OTA ready {_VERSION} 277/277 seed\n!seed duty 2.0%"])
    assert not is_installed(tmp_path, _NODE, _VERSION, since=0.0)


def test_an_image_left_over_from_before_is_not_what_runs(tmp_path: Path) -> None:
    store = ReplyStore(tmp_path / REPLIES_DIRNAME)
    image = f"OTA installed {_VERSION} 277/277 seed"
    store.add(_NODE, DmCommand.VER, [f"FW 2.8.3.2611010000 @b91ac37 rak4631-tiny-router\n{image}"])
    store.add(_NODE, DmCommand.OTA, [image])

    assert not is_installed(tmp_path, _NODE, _VERSION, since=0.0)


def test_a_ver_answer_tells_the_version_too(tmp_path: Path) -> None:
    parts = json.loads((_REPLIES / "ver-1.json").read_text(encoding="utf-8"))["parts"]
    version = parse_reply(DmCommand.VER, parts).fields["firmware_version"]
    ReplyStore(tmp_path / REPLIES_DIRNAME).add(_NODE, DmCommand.VER, parts)

    assert is_installed(tmp_path, _NODE, str(version), since=0.0)
    assert not is_installed(tmp_path, _NODE, _VERSION, since=0.0)


def test_an_install_noted_since_counts_as_seen_to(tmp_path: Path) -> None:
    assert write_installs(tmp_path, (InstallNote("!deadbe01", 100.0),))

    assert is_installed(tmp_path, _NODE, _VERSION, since=99.0)
    assert not is_installed(tmp_path, _NODE, _VERSION, since=101.0)
    assert not is_installed(tmp_path, NodeId.from_hex("deadbe02"), _VERSION, since=99.0)


def test_the_rate_comes_from_the_stored_answers_and_the_age_from_the_newest(
    tmp_path: Path,
) -> None:
    """When the transfer was asked for says nothing of it: it may have run before, or resumed."""
    now = time.time()
    note = SeedNote("!deadbe01", "!deadbe02", now - 40 * 3600, "2.8.4.2612281054")
    assert write_seeds(tmp_path, (note,))
    text = "OTA installed 2.8.4.2612281054 277/277 seed\nseed !deadbe02 sending {}/277"
    for hours_ago, done in ((3, 100), (1, 120)):
        then = datetime.fromtimestamp(now - hours_ago * 3600, tz=UTC)
        store = ReplyStore(tmp_path / REPLIES_DIRNAME, clock=lambda then=then: then)
        store.add(_NODE, DmCommand.OTA, [text.format(done)])
    fields = parse_reply(DmCommand.OTA, [text.format(120)]).fields

    state = dm_next.ota_state(tmp_path, _NODE, fields, told_at=now - 3600)

    assert state.sending is not None
    assert state.sending.per_hour == pytest.approx(10.0, abs=0.1)
    assert state.age == pytest.approx(3600, abs=5)
    assert not state.can_install
    assert dm_next.ota_state(tmp_path, _NODE, fields, told_at=now + 200).age == 0.0
