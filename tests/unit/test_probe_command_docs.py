"""What is said about node info once in 12 hours, which differs between firmware versions."""

from __future__ import annotations

from pathlib import Path

import pytest

from meshprovision.cli.main import cli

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
