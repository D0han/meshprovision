"""``directs/1`` with the token after the count and ages the node does not know."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import pytest

from meshprovision.dm.parse import DmCommand, missing_pages, parse_reply

pytestmark = pytest.mark.unit

_PARTS: Final[list[str]] = json.loads(
    (Path(__file__).parent / "dm_replies" / "directs-1-clock.json").read_text(encoding="utf-8")
)["parts"]


def _neighbors(*parts: str) -> list[dict[str, Any]]:
    neighbors = parse_reply(DmCommand.DIRECTS, parts).fields["neighbors"]
    assert isinstance(neighbors, list)
    return neighbors


def test_both_pages_are_read_whole() -> None:
    parsed = parse_reply(DmCommand.DIRECTS, _PARTS)

    assert (parsed.parser, parsed.unparsed) == ("directs/1", ())
    assert {key: value for key, value in parsed.fields.items() if key != "neighbors"} == {
        "pages": 2,
        "pages_received": [1, 2],
        "neighbor_count": 10,
        "complete": True,
        "header_tokens": ["clk?"],
    }
    assert missing_pages(parsed) == ()


def test_an_age_the_node_does_not_know_is_none() -> None:
    neighbors = _neighbors(*_PARTS)

    assert len(neighbors) == 10
    assert neighbors[0] == {"node_id": "0000aaaa", "short_name": "NodA", "snr": 13.8, "age": None}
    assert neighbors[1] == {"node_id": "0000bbbb", "short_name": "NodB", "snr": 13.3, "age": "0m"}
    assert neighbors[-1] == {"node_id": "0001dddd", "short_name": "NodI", "snr": -1.5, "age": None}


@pytest.mark.parametrize(("index", "missing"), [(0, (2,)), (1, (1,))])
def test_one_page_alone_misses_the_other(index: int, missing: tuple[int, ...]) -> None:
    parsed = parse_reply(DmCommand.DIRECTS, [_PARTS[index]])

    assert missing_pages(parsed) == missing
    assert parsed.fields["complete"] is False


@pytest.mark.parametrize("token", ["clk?", "clkOK", "12:34", "x", "~" * 16])
def test_the_token_is_kept_as_written(token: str) -> None:
    fields = parse_reply(DmCommand.DIRECTS, [f"DIR 1/1 n=0 {token}"]).fields

    assert (fields["header_tokens"], fields["complete"]) == ([token], True)


def test_tokens_that_differ_are_all_kept_in_page_order() -> None:
    parts = ["DIR 3/3 n=0 clkOK", "DIR 2/3 n=0", "DIR 1/3 n=0 clk?"]

    assert parse_reply(DmCommand.DIRECTS, parts).fields["header_tokens"] == ["clk?", "clkOK"]


def test_without_a_token_there_is_no_such_field() -> None:
    assert "header_tokens" not in parse_reply(DmCommand.DIRECTS, ["DIR 1/1 n=0"]).fields


@pytest.mark.parametrize(
    "heading",
    [
        "DIR 1/1 n=0 clk? more",
        f"DIR 1/1 n=0 {'x' * 17}",
        "DIR 1/1 n=0 \x1b[2J",
        "DIR 1/1 n=0 \u202eklc",
        "DIR 1/1 n=0 zegar\u0105",
        "DIR 1/1 n=0clk?",
        "DIR 1/1 n=0  clk?",
        "DIR 1/1 clk? n=0",
        f"DIR 1/1 n={'9' * 5000} clk?",
    ],
)
def test_a_heading_of_another_form_is_none(heading: str) -> None:
    parsed = parse_reply(DmCommand.DIRECTS, [heading])

    assert (parsed.parser, parsed.fields, parsed.unparsed) == (None, {}, (heading,))


@pytest.mark.parametrize(
    "line",
    [
        "!0000aaaa NodA 13.8 ??",
        "!0000aaaa NodA 13.8 ?m",
        "!0000aaaa NodA 13.8 0m?",
        "!0000aaaa NodA 13.8 ? !0000bbbb",
        "!0000aaaa NodA 13.8",
        "!0000aaaa NodA ? 0m",
        "!0000aaaa NodAB 13.8 ?",
        "!0000aaaa  13.8 ?",
        "0000aaaa NodA 13.8 ?",
        "!0000aaaa NodA 13.8 \u061f",
    ],
)
def test_a_neighbor_line_of_another_form_stays_raw(line: str) -> None:
    parsed = parse_reply(DmCommand.DIRECTS, [f"DIR 1/1 n=1 clk?\n{line}"])

    assert (parsed.parser, parsed.fields["neighbors"]) == ("directs/1", [])
    assert (parsed.fields["complete"], parsed.unparsed) == (False, (line,))


@pytest.mark.parametrize("name", ["?", "a ?", "1.0", "\U0001f98a"])
def test_a_name_like_another_column_is_still_the_name(name: str) -> None:
    [neighbor] = _neighbors(f"DIR 1/1 n=1 clk?\n!0000aaaa {name} 13.8 ?")

    assert (neighbor["short_name"], neighbor["snr"], neighbor["age"]) == (name, 13.8, None)
