"""docs/database.md names every command that writes to the database by itself, and no other.

Which commands do is read from the source: from a command's function along the names it calls
in ``meshprovision.cli`` to :func:`~meshprovision.cli.recording.record_observations` or
:func:`~meshprovision.cli.recording.save_changes`. Names that two modules define are followed in
both, so rather too much is found than too little.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

import click
import pytest

from meshprovision.cli.main import cli
from tests.unit.test_import_contracts import PACKAGE

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.unit

_ROOT: Final = Path(__file__).resolve().parents[2]
_DOCS: Final = (_ROOT / "docs" / "database.md").read_text(encoding="utf-8")
_HEADING: Final = "### What updates the database, and from where"
_WRITERS: Final = frozenset({"record_observations", "save_changes"})
_NO_FACTS: Final = frozenset({"dm seed", "dm seed-stop", "dm install"})
"""They share the code of ``dm ask``, but what is answered states no fact, so they hand over no
way to record it (see the test)."""
_OWN_READBACK: Final = frozenset({"provision", "adopt"})
"""They write a whole row from the device; ``cli/recording.py`` has no part in it."""


def _called(function: ast.expr) -> str:
    """Return the name a call goes by, for one through an attribute only that of a writer."""
    if isinstance(function, ast.Name):
        return function.id
    is_writer = isinstance(function, ast.Attribute) and function.attr in _WRITERS
    return function.attr if is_writer else ""


@functools.cache
def _calls() -> dict[str, frozenset[str]]:
    """Return the names each function and class of ``cli/`` calls, by its own name."""
    found: dict[str, set[str]] = {}
    for path in sorted((PACKAGE / "cli").glob("*.py")):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.FunctionDef | ast.ClassDef):
                calls = (part.func for part in ast.walk(node) if isinstance(part, ast.Call))
                names = {name for called in calls if (name := _called(called))}
                found.setdefault(node.name, set()).update(names)
    return {name: frozenset(names) for name, names in found.items()}


def _reaches_a_writer(function: str) -> bool:
    seen: set[str] = set()
    waiting = [function]
    while waiting:
        name = waiting.pop()
        if name in _WRITERS:
            return True
        if name not in seen:
            seen.add(name)
            waiting += _calls().get(name, ())
    return False


def _commands(group: click.Group, prefix: str = "") -> Iterator[tuple[str, click.Command]]:
    for name, command in group.commands.items():
        if isinstance(command, click.Group):
            yield from _commands(command, f"{prefix}{name} ")
        else:
            yield f"{prefix}{name}", command


def _writing() -> dict[str, click.Command]:
    found = {}
    for name, command in _commands(cli):
        assert command.callback is not None
        if name not in _NO_FACTS and _reaches_a_writer(command.callback.__name__):
            found[name] = command
    return found


def _rows(table: int = 0) -> list[list[str]]:
    section = _DOCS.partition(_HEADING)[2].partition("\n### ")[0]
    tables = [part for part in section.split("\n\n") if part.startswith("| ")]
    lines = [line for line in tables[table].splitlines() if line.startswith("| ")]
    return [[cell.strip() for cell in line.strip("|").split(" | ")] for line in lines[1:]]


def test_the_table_and_the_commands_that_write_are_the_same() -> None:
    named = {name for row in _rows() for name in re.findall(r"`mesh ([a-z -]+?)`", row[1])}

    assert named == set(_writing()) | _OWN_READBACK


def test_the_scan_is_named_for_the_device_itself_and_for_what_it_heard() -> None:
    assert [row[0] for row in _rows() if "`mesh db scan`" in row[1]] == [
        "The connected device, about itself",
        "The connected device, about the nodes it heard",
    ]


@pytest.mark.parametrize(
    ("call", "name"),
    [
        ("record_observations()", "record_observations"),
        ("recording.save_changes()", "save_changes"),
        ("table.add_row()", ""),
    ],
)
def test_a_writer_is_found_through_its_module_too(call: str, name: str) -> None:
    parsed = ast.parse(call, mode="eval").body
    assert isinstance(parsed, ast.Call)
    assert _called(parsed.func) == name


def test_every_command_that_connects_to_a_device_is_in_one_of_the_tables() -> None:
    connecting = {
        name
        for name, command in _commands(cli)
        if "ble_address" in {p.name for p in command.params}
    }
    cells = [row[1] for row in _rows()] + [row[0] for row in _rows(1)]
    named = {name for cell in cells for name in re.findall(r"`mesh ([a-z -]+?)`", cell)}

    assert {"provision", "peers", "dm listen", "db scan"} <= connecting
    assert connecting - named == set()
    assert named <= {name for name, _ in _commands(cli)}


def test_every_row_has_every_column() -> None:
    rows = _rows()

    assert len(rows) >= 6
    assert [row for row in rows if len(row) != 5 or not all(row)] == []


def test_every_command_that_records_can_be_told_not_to() -> None:
    """``dm record`` is how a person writes it after all."""
    without = {
        name
        for name, command in _writing().items()
        if "--no-record" not in {o for p in command.params for o in p.secondary_opts}
    }
    assert without == {"dm record"}


def test_starting_a_transfer_or_an_install_hands_over_no_way_to_record() -> None:
    calls = [
        node
        for name in ("dm_seed.py", "dm_install.py")
        for node in ast.walk(ast.parse((PACKAGE / "cli" / name).read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("run_command")
    ]
    assert len(calls) == len(_NO_FACTS)
    assert [call.lineno for call in calls if "record" in {k.arg for k in call.keywords}] == []


def test_the_search_finds_what_it_should() -> None:
    assert {"status", "dm listen", "db scan"} <= set(_writing())
    assert not {"next", "db learned", "peers", "dm show"} & set(_writing())


def test_every_command_that_sends_over_the_radio_is_named_and_says_so() -> None:
    def leaves(group: click.Group, path: tuple[str, ...] = ()) -> Iterator[tuple[str, str]]:
        for name, command in group.commands.items():
            if isinstance(command, click.Group):
                yield from leaves(command, (*path, name))
            elif any("--transmit" in option.opts for option in command.params):
                yield " ".join((*path, name)), command.help or ""

    found = dict(leaves(cli))
    [said] = re.findall(r"^Only five commands send .*?:(.*?)\. ", _DOCS, flags=re.S | re.M)
    named = [" ".join(name.split()) for name in re.findall(r"`mesh ([^`]+)`", said)]
    assert sorted(named) == sorted(found)
    assert [name for name, text in found.items() if "radio" not in text] == []
