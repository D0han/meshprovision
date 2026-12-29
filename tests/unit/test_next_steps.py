"""What a hint takes from the running command, and what the dm hints take from the notes."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import click
import pytest

from meshprovision.cli import dm_next
from meshprovision.cli.main import cli
from meshprovision.cli.next_steps import command_again, reach_options, typed_node
from meshprovision.dm.seeds import write_seeds
from meshprovision.hints_dm import LATER, SOON
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import SeedNote

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.remote.dm_plan import DmPlan

pytestmark = pytest.mark.unit

_NODE = NodeId.from_hex("deadbe01")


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


def test_the_rate_of_a_transfer_is_that_of_the_answer_not_of_today(tmp_path: Path) -> None:
    now = time.time()
    note = SeedNote("!deadbe01", "!deadbe02", now - 7200, "2.8.4.2612281054")
    assert write_seeds(tmp_path, (note,))
    fields: dict[str, Any] = {"ota_state": "installed", "seed_target": "deadbe02"}

    then = dm_next.ota_state(tmp_path, _NODE, fields, told_at=now - 3600)
    today = dm_next.ota_state(tmp_path, _NODE, fields)
    other = dm_next.ota_state(tmp_path, _NODE, {**fields, "seed_target": "deadbe03"})

    assert then.elapsed == pytest.approx(3600, abs=1)
    assert today.elapsed == pytest.approx(7200, abs=5)
    assert other.elapsed is None
    assert not then.can_install
