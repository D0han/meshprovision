"""A short name stands for exactly one node of the database, or for none.

And a suggested command has a name only where the command takes it and it leads back.
"""

from __future__ import annotations

import shlex
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, cast

import click
import pytest

from meshprovision.cli import node_words
from meshprovision.cli.common import new_node_id_callback
from meshprovision.cli.main import cli
from meshprovision.cli.node_names import ID_ONLY_COMMANDS, UnusableNameError, find_named, name_for
from meshprovision.cli.node_words import named_hint, named_line, takes_known_node
from meshprovision.db.nodes import NodeRecord
from meshprovision.hints import mesh_line
from meshprovision.nodeid import NodeId

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext

_HILL: Final = NodeId.from_hex("deadbe01")


def _row(node_id: str, name: str, *, is_archived: bool = False) -> NodeRecord:
    archived = datetime(2026, 12, 1, tzinfo=UTC) if is_archived else None
    return NodeRecord(node_id=node_id, short_name=name, archived_at=archived)


_ROWS: Final = (
    _row("deadbe01", "HILL"),
    _row("deadbe02", "Zażó"),
    _row("deadbe03", ""),
    _row("deadbe0a", "BASE"),
)


@pytest.mark.parametrize("typed", ["HILL", "hill", "Hill"])
def test_a_whole_name_is_its_node(typed: str) -> None:
    assert find_named(typed, _ROWS) == _HILL


def test_a_name_is_compared_in_its_composed_form() -> None:
    assert find_named("ZAZ\u0307o\u0301", _ROWS) == NodeId.from_hex("deadbe02")
    assert find_named("STRASSE", [_row("deadbe01", "straße")]) == _HILL


@pytest.mark.parametrize("typed", ["", "HIL", "ILL", "HILLS", " HILL", "Hilltop", "deadbe"])
def test_a_part_or_something_like_a_name_is_nobody(typed: str) -> None:
    assert find_named(typed, _ROWS) is None


@pytest.mark.parametrize(
    ("other", "ids"),
    [
        (_row("deadbe07", "hill"), "2 nodes: !deadbe01, !deadbe07; use the id"),
        (
            _row("deadbe07", "HILL", is_archived=True),
            "2 nodes: !deadbe01, !deadbe07 (archived); use the id",
        ),
    ],
)
def test_a_name_that_two_rows_have_is_refused_with_both(other: NodeRecord, ids: str) -> None:
    with pytest.raises(UnusableNameError, match="The name 'HILL' is used by") as caught:
        find_named("HILL", (*_ROWS, other))

    assert str(caught.value).endswith(ids)


def test_a_name_only_an_archived_row_has_is_refused() -> None:
    with pytest.raises(UnusableNameError, match="that of !deadbe07, which is archived"):
        find_named("OLD", (*_ROWS, _row("deadbe07", "OLD", is_archived=True)))


@pytest.mark.parametrize("name", ["HILL", "a.b_c-1", "x" * 24, "Z", ".Z"])
def test_a_plain_name_is_suggested(name: str) -> None:
    assert name_for(_HILL, [_row("deadbe01", name)]) == name


@pytest.mark.parametrize(
    "name",
    [
        "",
        "x" * 25,
        "-rf",
        ".",
        "..",
        "._-",
        "a b",
        "$(x)",
        "a;b",
        "=1+1",
        "@x",
        "<GW>",
        "HI\nLL",
        "\x1b[31m",
        "ab\u202ecd",
        "Zażó",
        "\U0001f99a",
        "BEEF",
        "be01",
        "1234",
        "deadbe02",
        "!deadbe02",
    ],
)
def test_any_other_name_is_not(name: str) -> None:
    assert name_for(_HILL, [_row("deadbe01", name)]) == "deadbe01"


@pytest.mark.parametrize("is_archived", [False, True])
def test_a_name_another_row_has_is_not_suggested(is_archived: bool) -> None:
    rows = (*_ROWS, _row("deadbe07", "hill", is_archived=is_archived))

    assert [name_for(row.node, rows) for row in rows if row.short_name.lower() == "hill"] == [
        "deadbe01",
        "deadbe07",
    ]


def test_an_archived_node_and_one_without_a_row_keep_the_id() -> None:
    assert name_for(_HILL, [_row("deadbe01", "HILL", is_archived=True)]) == "deadbe01"
    assert name_for(NodeId.from_hex("cafe0001"), _ROWS) == "cafe0001"


@pytest.mark.parametrize(
    ("line", "named"),
    [
        (
            "mesh dm ask deadbe01 ota --gateway deadbe0a --dry-run",
            "mesh dm ask HILL ota --gateway BASE --dry-run",
        ),
        ("mesh -v dm show '!deadbe01'", "mesh -v dm show HILL"),
        ("mesh --log-level INFO dm show deadbe01", "mesh --log-level INFO dm show HILL"),
        (
            "mesh dm seed deadbe0a deadbe01 --gateway <GATEWAY>",
            "mesh dm seed deadbe0a deadbe01 --gateway <GATEWAY>",
        ),
        (
            "mesh fleet set deadbe01 deadbe0a cafe0001 --fleet deadbe01",
            "mesh fleet set HILL BASE cafe0001 --fleet deadbe01",
        ),
        ("mesh probe -- deadbe01", "mesh probe -- HILL"),
        ("mesh fleet set -- --fleet deadbe01", "mesh fleet set -- --fleet HILL"),
        ("mesh probe --gateway=deadbe0a deadbe01", "mesh probe --gateway=BASE HILL"),
        ("mesh dm import deadbe01 ver deadbe0a", "mesh dm import HILL ver deadbe0a"),
        ("mesh dm import deadbe01 ver -", "mesh dm import HILL ver -"),
        ("mesh db renumber deadbe01 deadbe0a", "mesh db renumber deadbe01 deadbe0a"),
        (
            "mesh -v dm seed-stop deadbe01 --gateway=deadbe0a",
            "mesh -v dm seed-stop deadbe01 --gateway=deadbe0a",
        ),
        (
            "mesh dm install deadbe01 --gateway deadbe0a",
            "mesh dm install deadbe01 --gateway deadbe0a",
        ),
        (
            "mesh dm ask deadbe01 ota --gateway <GATEWAY>",
            "mesh dm ask HILL ota --gateway <GATEWAY>",
        ),
        ("mesh db forget deadbe01 --yes", "mesh db forget deadbe01 --yes"),
        ("mesh fleet add deadbe01", "mesh fleet add deadbe01"),
        ("mesh fleet list deadbe01", "mesh fleet list deadbe01"),
        ("mesh no-such deadbe01", "mesh no-such deadbe01"),
        (
            "mesh status --node deadbe01 --db-path 'a  deadbe01'",
            "mesh status --node HILL --db-path 'a  deadbe01'",
        ),
        ("mesh health deadbe03 deadbe02 --no-fetch", "mesh health deadbe03 deadbe02 --no-fetch"),
    ],
)
def test_only_the_words_that_are_nodes_of_the_database_get_a_name(line: str, named: str) -> None:
    with click.Context(cli, info_name="mesh"):
        found = named_line(line, _ROWS)

    assert found == named
    assert len(shlex.split(found)) == len(shlex.split(line))


@pytest.mark.parametrize(
    ("typed", "gateway"),
    [
        (("--gateway=deadbe0a",), "deadbe0a"),
        (("--gateway=!deadbe0a",), "!deadbe0a"),
        (("--gateway", "deadbe0a"), "deadbe0a"),
        ((), "deadbe0a"),
    ],
)
def test_an_id_that_was_typed_stays_in_either_form_of_the_option(
    monkeypatch: pytest.MonkeyPatch, typed: tuple[str, ...], gateway: str
) -> None:
    monkeypatch.setattr(node_words, "node_rows", lambda _: _ROWS)
    monkeypatch.setattr(node_words, "typed_arguments", lambda _: typed)
    line = mesh_line("probe", "deadbe01", "--gateway", gateway)

    with click.Context(cli, info_name="mesh"):
        found = named_hint(cast("CliContext", None), line)

    kept = gateway if typed else "BASE"
    assert found == mesh_line("probe", "HILL", "--gateway", kept)


def _node_params(command: click.Command, path: str = "") -> Iterator[tuple[str, click.Parameter]]:
    if isinstance(command, click.Group):
        for name, sub in command.commands.items():
            yield from _node_params(sub, f"{path} {name}".strip())
        return
    for param in command.params:
        yield path, param


def test_which_parameters_take_a_name() -> None:
    """One that is missing here takes an id only, or is no node: decide which, and say so."""
    known = {
        f"{path} {param.opts[0]}" for path, param in _node_params(cli) if takes_known_node(param)
    }

    assert known == {
        "db forget node_id",
        "db renumber old",
        "dm ask --gateway",
        "dm ask node_id",
        "dm import node_id",
        "dm install --gateway",
        "dm install node_id",
        "dm listen --gateway",
        "dm progress node_id",
        "dm record node_id",
        "dm seed --gateway",
        "dm seed node_id",
        "dm seed target",
        "dm seed-stop --gateway",
        "dm seed-stop node_id",
        "dm show node_id",
        "fleet set node_ids",
        "health nodes",
        "network impact nodes",
        "probe --gateway",
        "probe nodes",
        "remote diff --gateway",
        "remote diff node",
        "status --node",
    }


def test_which_commands_take_ids_only() -> None:
    """Add one that could leave a node without working firmware, or that cannot be taken back."""
    assert (
        frozenset(
            {
                ("dm", "seed"),
                ("dm", "seed-stop"),
                ("dm", "install"),
                ("db", "forget"),
                ("db", "renumber"),
            }
        )
        == ID_ONLY_COMMANDS
    )
    assert {tuple(path.split()) for path, _ in _node_params(cli)} >= ID_ONLY_COMMANDS


def test_the_id_of_a_node_that_may_be_new_takes_no_name() -> None:
    new = {
        f"{path} {param.opts[0]}"
        for path, param in _node_params(cli)
        if param.callback is new_node_id_callback
    }

    assert new == {"db renumber new", "adopt --node-id"}  # and `fleet add`, through its own
    for path, param in _node_params(cli):
        if path == "fleet add" and param.name == "node_id":
            assert not takes_known_node(param)


def test_an_argument_that_takes_many_words_is_the_last() -> None:
    """The words of a line are told apart by that."""
    for path, _ in _node_params(cli):
        command: click.Command = cli
        for name in path.split():
            assert isinstance(command, click.Group)
            command = command.commands[name]
        many = [param.nargs for param in command.params if isinstance(param, click.Argument)]
        assert all(count == 1 for count in many[:-1]), path
