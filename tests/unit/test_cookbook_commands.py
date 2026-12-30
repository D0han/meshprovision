"""The commands docs/cookbook.md and the README show exist, and the cookbook covers them all.

Placeholders are written ``<ANGLE>``. Each has a value in ``tests.hint_lines``; one
without fails here, so that a reader never meets a placeholder nobody thought about.

Commands inside a sentence or a table may be cut short (``mesh fleet``), so what they
leave out is allowed there, but not a wrong name. Parsing runs nothing: rules that a
command checks at run time, such as ``--record`` without ``--transmit``, are not seen.
Whether the recipes work in their order is in ``tests/e2e/test_e2e_cookbook_order.py``.
"""

from __future__ import annotations

import contextlib
import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Final

import click
import pytest

from meshprovision.cli.main import cli
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.ods_write import write_database
from tests.hint_lines import require_runnable

if TYPE_CHECKING:
    from collections.abc import Iterator

_ROOT = Path(__file__).resolve().parents[2]
_COOKBOOK = (_ROOT / "docs" / "cookbook.md").read_text(encoding="utf-8")
_README = (_ROOT / "README.md").read_text(encoding="utf-8")

NOT_IN_THE_COOKBOOK: Final[dict[str, str]] = {
    "dm fixture": "for reporting an answer format mesh does not know, not a usual job",
    "remote diff": "an estimate for planning; it leads to nothing a user can do yet",
}
"""Commands the cookbook leaves out, each with the reason."""

_WRONG_ON_PURPOSE: Final = "mesh status --no-cache"
"""The README shows it as what not to type."""

_SPAN = re.compile(r"`([^`]+)`")
_FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.MULTILINE | re.DOTALL)
_IN_CRON = re.compile(r"\.venv/bin/(mesh .*?)(?= >| \|\||$)")
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_HEADING = re.compile(r"^#+ (.+)$", re.MULTILINE)


def _commands(text: str) -> list[str]:
    """Return every ``mesh`` command line of the fenced blocks, output blocks included."""
    found: list[str] = []
    for language, block in _FENCE.findall(text):
        for line in block.replace("\\\n", " ").splitlines():
            if language == "cron":
                found += _IN_CRON.findall(line)
            elif line.strip().startswith("mesh "):
                found.append(line.strip())
    return found


def _inline(text: str) -> list[str]:
    """Return every command in backticks outside the fenced blocks, wrapped ones on one line."""
    spans = (" ".join(span.split()) for span in _SPAN.findall(_FENCE.sub("", text)))
    return [span for span in spans if span.startswith("mesh ") and "..." not in span]


_NAMES: Final = {"deadbe01": "HILL", "deadbe02": "MILL", "deadbe0a": "BASE"}


@pytest.fixture(scope="module")
def example_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The nodes the cookbook invents, with the short names it gives them."""
    path = tmp_path_factory.mktemp("cookbook") / "nodes_db.ods"
    rows = [NodeRecord(node_id=node, short_name=name).to_row() for node, name in _NAMES.items()]
    write_database(path, nodes=rows, keys=[], backup=False)
    return path


def _require_known(line: str) -> None:
    """Like ``require_runnable``, for a command that may leave out what it needs."""
    with contextlib.suppress(click.MissingParameter, click.exceptions.NoArgsIsHelpError):
        require_runnable(line)


def _sent_to(line: str) -> str | None:
    """Return the node a line sends a command to over the radio, or ``None``."""
    words = shlex.split(line, comments=True)
    if "--transmit" not in words:
        return None
    return {"dm": words[3], "probe": words[2]}.get(words[1])


def _paths(group: click.Group, prefix: tuple[str, ...] = ()) -> Iterator[tuple[str, ...]]:
    """Yield the path of every command that is not a group."""
    for name, command in group.commands.items():
        if isinstance(command, click.Group):
            yield from _paths(command, (*prefix, name))
        else:
            yield (*prefix, name)


def _shown(path: tuple[str, ...], lines: list[str]) -> bool:
    """Whether a line runs the command, global options aside."""
    size = len(path)
    for line in lines:
        words = [word for word in shlex.split(line, comments=True) if not word.startswith("-")]
        if tuple(words[1 : size + 1]) == path:
            return True
    return False


def _anchors(text: str) -> set[str]:
    """Return the anchors GitHub makes of the headings."""
    prose = _FENCE.sub("", text)
    return {
        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        for heading in _HEADING.findall(prose)
    }


@pytest.mark.parametrize("line", sorted(set(_commands(_COOKBOOK) + _commands(_README))))
def test_every_command_shown_parses(line: str, example_db: Path) -> None:
    require_runnable(line, example_db)


@pytest.mark.parametrize("line", sorted({*_inline(_COOKBOOK), *_inline(_README)}))
def test_every_command_in_a_sentence_or_table_exists(line: str) -> None:
    if line == _WRONG_ON_PURPOSE:
        with pytest.raises(click.NoSuchOption):
            _require_known(line)
    else:
        _require_known(line)


@pytest.mark.parametrize(
    "line", ["mesh adoptt", "mesh initialise", "mesh db restor", "mesh provision --enrol-it"]
)
def test_a_wrong_name_in_a_sentence_does_not_pass(line: str) -> None:
    assert _inline(f"Run `{line}` first.") == [line]
    with pytest.raises(click.UsageError):
        _require_known(line)


def test_no_block_sends_two_commands_to_one_node() -> None:
    """Mesh refuses the second within 60 s, so a pasted block would fail."""
    for language, block in _FENCE.findall(_COOKBOOK):
        if language == "bash":
            nodes = [node for line in block.splitlines() if (node := _sent_to(line))]
            assert len(nodes) == len(set(nodes)), block


@pytest.mark.parametrize(("name", "text"), [("cookbook", _COOKBOOK), ("README", _README)])
def test_commands_are_found(name: str, text: str) -> None:
    assert _commands(text), name
    assert _inline(text), name


@pytest.mark.parametrize("path", sorted(_paths(cli)), ids=" ".join)
def test_every_command_is_in_the_cookbook_or_left_out_for_a_reason(path: tuple[str, ...]) -> None:
    shown = _shown(path, _commands(_COOKBOOK))
    assert shown != (" ".join(path) in NOT_IN_THE_COOKBOOK)


def test_what_is_left_out_exists() -> None:
    assert {" ".join(path) for path in _paths(cli)} >= set(NOT_IN_THE_COOKBOOK)


@pytest.mark.parametrize("page", ["README.md", "docs/cookbook.md"])
def test_links_lead_somewhere(page: str) -> None:
    source = _ROOT / page
    for link in _LINK.findall(_FENCE.sub("", source.read_text(encoding="utf-8"))):
        if link.startswith("http"):
            continue
        name, _, anchor = link.partition("#")
        target = source.parent / name if name else source
        assert target.exists(), link
        if anchor:
            assert anchor in _anchors(target.read_text(encoding="utf-8")), link


@pytest.mark.parametrize("line", ["mesh status --no-such", "mesh db nothing", "mesh status <WHO>"])
def test_a_wrong_line_does_not_pass(line: str) -> None:
    with pytest.raises((click.UsageError, AssertionError)):
        require_runnable(line)


@pytest.mark.parametrize("command", ["seed", "install"])
def test_no_recipe_pretends_a_typed_confirmation_can_be_skipped(command: str) -> None:
    lines = [line for line in _commands(_COOKBOOK) if f"mesh dm {command} " in line]
    assert any("--transmit" in line for line in lines)
    assert "--yes" not in " ".join(_commands(_COOKBOOK))
