"""``dm/parse.py``: reading the fork's replies, and leaving alone what it does not know."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import pytest

from meshprovision.dm.parse import RECOGNISERS, DmCommand, device_facts, parse_reply

pytestmark = pytest.mark.unit

_FIXTURES: Final[dict[str, dict[str, Any]]] = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((Path(__file__).parent / "dm_replies").glob("*.json"))
}
"""Replies as captured, anonymised: ``mesh dm fixture`` writes this format."""

_VERSION: Final = "2.8.4.2612262108"
_BUILD: Final = "seeed_solar-tiny-router-gps"
_FW: Final = f"FW {_VERSION} @b91ac37 {_BUILD}"


def _command(item: dict[str, Any]) -> DmCommand | None:
    return None if item["command"] is None else DmCommand(item["command"])


def _parts(name: str) -> list[str]:
    parts: list[str] = _FIXTURES[name]["parts"]
    return parts


@pytest.mark.parametrize("recogniser", RECOGNISERS, ids=lambda item: item.id)
def test_every_recogniser_has_a_captured_reply_it_reads_whole(recogniser: Any) -> None:
    """No recogniser without a fixture: a format nobody captured is a guess."""
    captured = [item for item in _FIXTURES.values() if item["parser"] == recogniser.id]

    assert captured
    assert recogniser.seen_on
    assert recogniser.id.split("/")[0] == (recogniser.command or "seed-result")
    for item in captured:
        parsed = parse_reply(_command(item), item["parts"])
        assert parsed.parser == recogniser.id
        assert parsed.unparsed == ()


def test_every_captured_reply_names_its_recogniser() -> None:
    known = {recogniser.id for recogniser in RECOGNISERS}

    assert len(known) == len(RECOGNISERS)
    assert {item["parser"] for item in _FIXTURES.values()} <= known


def test_ver() -> None:
    assert parse_reply(DmCommand.VER, _parts("ver-1")).fields == {
        "bootloader_version": "2.6.3",
        "bootloader_address": "0xf4000",
        "softdevice_fwid": "0x0123",
        "softdevice_version": "7.3.0",
        "firmware_version": _VERSION,
        "commit": "b91ac37",
        "build_env": _BUILD,
        "uptime_minutes": 1 * 24 * 60 + 2 * 60 + 6,
        "reset_reason": "soft",
        "ota_state": "installed",
        "ota_version": _VERSION,
        "ota_done": 277,
        "ota_total": 277,
        "ota_seedable": True,
    }


def test_ota() -> None:
    assert parse_reply(DmCommand.OTA, _parts("ota-1")).fields == {
        "ota_state": "installed",
        "ota_version": _VERSION,
        "ota_done": 277,
        "ota_total": 277,
        "ota_seedable": True,
        "seed_duty_percent": 2.0,
    }


def test_help_lists_the_commands_without_reading_their_arguments() -> None:
    assert parse_reply(DmCommand.HELP, _parts("help-1")).fields == {
        "commands": [
            "list_favorites",
            "list_ignored",
            "directs",
            "addfav",
            "unfav",
            "addign",
            "unignore",
            "nodeinfo",
            "ver",
            "ota",
        ]
    }


def test_directs_joins_its_pages() -> None:
    fields = parse_reply(DmCommand.DIRECTS, _parts("directs-1")).fields

    assert {key: value for key, value in fields.items() if key != "neighbors"} == {
        "pages": 2,
        "pages_received": [1, 2],
        "neighbor_count": 8,
        "complete": True,
    }
    neighbors = fields["neighbors"]
    assert isinstance(neighbors, list)
    assert len(neighbors) == 8
    assert neighbors[0] == {"node_id": "deadbe02", "short_name": "EX02", "snr": 14.3, "age": "4m"}
    assert neighbors[-1] == {"node_id": "deadbe09", "short_name": "EX08", "snr": -0.8, "age": "30m"}


def test_directs_pages_are_the_same_in_any_order_and_in_one_text() -> None:
    first, second = _parts("directs-1")
    expected = parse_reply(DmCommand.DIRECTS, [first, second])

    assert parse_reply(DmCommand.DIRECTS, [second, first]) == expected
    assert parse_reply(DmCommand.DIRECTS, [f"{first}\r\n\r\n{second}\r\n"]) == expected


def test_directs_with_a_page_missing_is_not_complete() -> None:
    fields = parse_reply(DmCommand.DIRECTS, _parts("directs-1")[1:]).fields

    assert (fields["pages"], fields["pages_received"], fields["complete"]) == (2, [2], False)


def test_directs_with_a_neighbor_missing_is_not_complete() -> None:
    first, second = _parts("directs-1")

    fields = parse_reply(DmCommand.DIRECTS, [first, second.rsplit("\n", 1)[0]]).fields

    assert (fields["pages_received"], fields["complete"]) == ([1, 2], False)


def test_directs_without_neighbors_still_needs_every_page() -> None:
    assert parse_reply(DmCommand.DIRECTS, ["DIR 1/1 n=0"]).fields["complete"] is True
    assert parse_reply(DmCommand.DIRECTS, ["DIR 1/2 n=0"]).fields["complete"] is False


def test_a_lone_carriage_return_ends_a_line() -> None:
    parsed = parse_reply(DmCommand.OTA, ["!seed duty 2.0%\rhi"])

    assert (parsed.fields, parsed.unparsed) == ({"seed_duty_percent": 2.0}, ("hi",))


def test_spaces_around_a_line_do_not_matter() -> None:
    parsed = parse_reply(DmCommand.OTA, ["  !seed duty 2.0% \n\t \n hi\t"])

    assert (parsed.fields, parsed.unparsed) == ({"seed_duty_percent": 2.0}, ("hi",))


@pytest.mark.parametrize(
    "parts",
    [
        ["DIR 1/2 n=8", "DIR 1/2 n=8"],
        ["DIR 1/2 n=8", "DIR 2/3 n=8"],
        ["DIR 1/2 n=8", "DIR 2/2 n=9"],
        ["DIR 3/2 n=8"],
        ["DIR 0/2 n=8"],
        ["!deadbe02 EX02 14.3 4m"],
    ],
    ids=["page twice", "other total", "other count", "page past the last", "page 0", "no heading"],
)
def test_directs_that_are_not_one_reply_are_not_read(parts: list[str]) -> None:
    parsed = parse_reply(DmCommand.DIRECTS, parts)

    assert (parsed.parser, parsed.fields, parsed.unparsed) == (None, {}, tuple(parts))


def test_a_neighbor_before_the_first_heading_belongs_to_no_page() -> None:
    line = "!deadbe02 EX02 14.3 4m"

    parsed = parse_reply(DmCommand.DIRECTS, [line, "DIR 1/1 n=0"])

    assert parsed.fields["neighbors"] == []
    assert parsed.unparsed == (line,)


@pytest.mark.parametrize("name", ["a b", "🦊", "1.0", "4m"])
def test_a_neighbors_name_may_hold_anything(name: str) -> None:
    parsed = parse_reply(DmCommand.DIRECTS, [f"DIR 1/1 n=1\n!deadbe02 {name} 14.3 4m"])

    [neighbor] = parsed.fields["neighbors"]  # type: ignore[misc]
    assert neighbor["short_name"] == name  # type: ignore[index]


@pytest.mark.parametrize(
    "line",
    [
        "!deadbe02 EX02 14.3 4 min",
        "!deadbe02 EX02 14 4m",
        "!deadbe02 EX02 14.3 2d",
        "!deadbe2 EX02 14.3 4m",
        "!deadbe02 TOOLONG 14.3 4m",
        "!deadbe02 EX02 \u0661.\u0663 4m",
    ],
)
def test_a_neighbor_line_of_another_shape_stays_raw(line: str) -> None:
    parsed = parse_reply(DmCommand.DIRECTS, [f"DIR 1/1 n=1\n{line}"])

    assert parsed.parser == "directs/1"
    assert parsed.fields["neighbors"] == []
    assert parsed.fields["complete"] is False
    assert parsed.unparsed == (line,)


@pytest.mark.parametrize(
    "line",
    [
        "BL 2.6.3 (0x020604) @0xf4000",
        "BL 0.0.0 (0x000000) @0xf4000",
        "BL 2.6.3",
        "SD FWID 0x0123",
        "up 0d 24h00m, reset soft",
        "up 0d 00h60m, reset soft",
        "up 0d 00h02m",
        "up 0d 00h02m, boots 12",
        "OTA receiving 2.8.4.2612262108 12/277",
        "OTA installed 2.8.4.2612262108 278/277 seed",
        "OTA installed 2.8.4.2612262108 0/0 seed",
        "OTA installed 2.8.4 277/277 seed",
        f"OTA installed {'9' * 5000}.8.4.2612262108 277/277 seed",
        "OTA installed 2.8.1234.2612262108 277/277 seed",
        "a new line",
    ],
)
def test_a_line_of_ver_that_is_not_known_stays_raw(line: str) -> None:
    parsed = parse_reply(DmCommand.VER, [f"{_FW}\n{line}"])

    assert parsed.parser == "ver/1"
    assert parsed.fields == {
        "firmware_version": _VERSION,
        "commit": "b91ac37",
        "build_env": _BUILD,
    }
    assert parsed.unparsed == (line,)


@pytest.mark.parametrize("reason", ["watchdog", "pin, low battery"])
def test_the_reset_reason_is_free_text(reason: str) -> None:
    fields = parse_reply(DmCommand.VER, [f"{_FW}\nup 12d 03h04m, reset {reason}"]).fields

    assert fields["reset_reason"] == reason


@pytest.mark.parametrize(
    "firmware",
    [
        f"FW 2.8.4.9634bd4 @b91ac37 {_BUILD}",
        f"FW 2.8.4 @b91ac37 {_BUILD}",
        f"FW 2.8.4.2613992108 @b91ac37 {_BUILD}",
        f"FW {_VERSION} b91ac37 {_BUILD}",
        f"FW {'9' * 5000}.1.1.2612262108 @b91ac37 {_BUILD}",
        f"FW 1234.8.4.2612262108 @b91ac37 {_BUILD}",
        f"FW 2.1234.4.2612262108 @b91ac37 {_BUILD}",
        f"FW 2.8.1234.2612262108 @b91ac37 {_BUILD}",
        f"FW v{_VERSION} @b91ac37 {_BUILD}",
        f"FW {_VERSION} @b91ac37",
        f"FW {_VERSION} @b91ac37 -{_BUILD}",
        f"FW {_VERSION} @b91ac37 {'x' * 65}",
        f"{_FW}\n{_FW}",
        "I am fine, thanks",
        "",
    ],
)
def test_without_one_firmware_line_ver_is_not_recognised(firmware: str) -> None:
    text = f"BL 2.6.3 (0x020603) @0xf4000\n{firmware}"

    parsed = parse_reply(DmCommand.VER, [text])

    assert (parsed.parser, parsed.fields) == (None, {})
    assert parsed.unparsed == tuple(line for line in text.split("\n") if line)
    assert device_facts(parsed) == {}


def test_ota_with_a_state_never_seen_keeps_that_line_raw() -> None:
    line = "OTA receiving 2.8.4.2612262108 12/277"

    parsed = parse_reply(DmCommand.OTA, [f"{line}\n!seed duty 2.0%"])

    assert (parsed.parser, parsed.fields) == ("ota/1", {"seed_duty_percent": 2.0})
    assert parsed.unparsed == (line,)


def test_the_help_text_of_ota_is_not_a_state() -> None:
    text = "!ota: image, seed and duty status\n!seed stop\n!install: install a ready image"

    assert parse_reply(DmCommand.OTA, [text]).parser is None


def test_a_reply_is_read_only_as_the_command_it_answers() -> None:
    """Except that a ver reply holds the whole first line of an ota reply."""
    for name, item in _FIXTURES.items():
        for command in DmCommand:
            if name == "seed-result-1":  # nobody asks for it, so it may come after any
                continue
            if command != item["command"] and (name, command) != ("ver-1", DmCommand.OTA):
                assert parse_reply(command, item["parts"]).parser is None, (name, command)


def test_the_question_pasted_with_its_answer_is_no_part_of_it() -> None:
    [text] = _parts("help-1")

    parsed = parse_reply(DmCommand.HELP, [f"!help\n{text}"])

    assert parsed.parser == "help/1"
    assert "help" not in parsed.fields["commands"]  # type: ignore[operator]
    assert parsed.unparsed == ("!help",)


def test_one_command_among_other_text_is_no_help_reply() -> None:
    assert parse_reply(DmCommand.HELP, ["try\n!ver"]).parser is None


def test_device_facts_are_those_of_a_recognised_ver_only() -> None:
    assert device_facts(parse_reply(DmCommand.VER, _parts("ver-1"))) == {
        "firmware_version": _VERSION,
        "build_env": _BUILD,
        "bootloader_version": "2.6.3",
    }
    assert device_facts(parse_reply(DmCommand.VER, [_FW])) == {
        "firmware_version": _VERSION,
        "build_env": _BUILD,
    }
    assert device_facts(parse_reply(DmCommand.OTA, _parts("ota-1"))) == {}


def test_huge_numbers_and_long_lines_are_only_text() -> None:
    lines = (f"DIR 1/{'9' * 5000} n=1", f"!deadbe02 {'x ' * 4000}14.3 4m")

    assert parse_reply(DmCommand.DIRECTS, ["\n".join(lines)]).unparsed == lines


@pytest.mark.parametrize(
    "path", sorted((Path(__file__).parent / "dm_replies").glob("*.json")), ids=lambda p: p.stem
)
def test_without_a_command_a_captured_reply_is_read_as_with_it(path: Path) -> None:
    reply = json.loads(path.read_text(encoding="utf-8"))

    assert parse_reply(None, reply["parts"]) == parse_reply(_command(reply), reply["parts"])


@pytest.mark.parametrize(
    "text",
    [
        "Hello, who is this?",
        # A ver reply of a changed format has a line that ota/1 knows.
        "FIRMWARE 2.9\nOTA installed 2.8.4.2612262108 277/277 seed",
    ],
)
def test_without_a_command_a_reply_read_only_in_part_is_not_guessed_at(text: str) -> None:
    parsed = parse_reply(None, [text])

    assert (parsed.parser, parsed.fields) == (None, {})
    assert parsed.unparsed == tuple(text.split("\n"))
