"""What the docs of ``mesh probe`` say about node info, ``--ver`` and silence."""

from __future__ import annotations

from pathlib import Path

import pytest

from meshprovision.cli.main import cli
from meshprovision.probe.silence import RECENT_SECONDS

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]


def _words(name: str) -> str:
    return " ".join((_ROOT / name).read_text(encoding="utf-8").split())


def test_a_forced_request_is_said_to_begin_the_time_again_before_2_8_4() -> None:
    commands = _words("docs/commands.md")
    assert "Up to firmware 2.8.3 any request the node gets begins the 12 h again" in commands
    assert "does not make the 12 h begin again" not in commands
    [option] = [one for one in cli.commands["probe"].params if one.name == "force_node_info"]
    assert "up to 2.8.3 it then stays silent for 12 hours more" in (option.help or "")


@pytest.mark.parametrize(
    "name", ["docs/configuration.md", "src/meshprovision/examples/env.example"]
)
def test_mesh_next_is_named_as_a_reader_of_the_gateway(name: str) -> None:
    text = _words(name).replace(" # ", " ")
    assert "goes by" in text
    assert "mesh next" in text
    assert "No other command reads" not in text


def test_ver_of_several_nodes_is_said_to_leave_out_those_that_cannot_answer() -> None:
    commands = _words("docs/commands.md")
    assert "With `--ver`, `!ver` goes only to the nodes that can answer it." in commands
    assert "refuses the whole probe" not in commands
    [option] = [one for one in cli.commands["probe"].params if one.name == "version"]
    assert "With several, or without --ver, !ver is left out for that node" in (option.help or "")


@pytest.mark.parametrize("name", ["docs/commands.md", "docs/troubleshooting.md"])
def test_the_docs_say_what_silence_may_mean(name: str) -> None:
    text = _words(name)
    start = text.index("`no answer and no acknowledgement` means")
    said = text[start : start + 900]
    for part in ("asleep", "busy", "probably in range", "`mesh db scan`"):
        assert part in said


def test_the_docs_state_the_time_a_node_counts_as_heard_lately() -> None:
    assert f"in the {RECENT_SECONDS // 3600} h before" in _words("docs/commands.md")
