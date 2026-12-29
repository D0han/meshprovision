"""``dm/anonymise.py``: no id and no known name is left, and the shape is."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from meshprovision.dm.anonymise import anonymise
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.nodeid import NodeId

pytestmark = pytest.mark.unit

_NODE = NodeId.from_hex("0a1b2c3d")
_OTHER = NodeId.from_hex("4e5f6071")


def _run(*parts: str, names: tuple[str, ...] = (), known: tuple[NodeId, ...] = ()) -> list[str]:
    return list(anonymise(parts, node=_NODE, names=names, known=known))


def test_an_id_gets_the_same_replacement_everywhere() -> None:
    assert _run("!4e5f6071 !0a1b2c3d", "!4E5F6071 then !99aabbcc") == [
        "!deadbe02 !deadbe01",
        "!deadbe02 N01 !deadbe03",
    ]


def test_the_replying_node_is_always_the_first() -> None:
    assert _run("!4e5f6071") == ["!deadbe02"]


def test_an_id_already_of_that_form_is_not_mixed_up_with_another() -> None:
    assert _run("!deadbe01 !0a1b2c3d") == ["!deadbe02 !deadbe01"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("node 4e5f6071.", "N01 deadbe02."),
        ("node 0x4e5f6071", "N01 0xdeadbe02"),
        (f"num {_OTHER.num}", f"num {0xDEADBE02}"),
        (f"num {_NODE.num}", f"num {0xDEADBE01}"),
        ("node 6071", "node be02"),
        ("Meshtastic 2C3D", "Meshtastic be01"),
        ("SD FWID 0x6071", "SD FWID 0x6071"),
        ("xyz4e5f6071", "xyz4e5f6071"),
    ],
)
def test_the_other_spellings_of_an_id(text: str, expected: str) -> None:
    assert _run(text, known=(_OTHER,)) == [expected]


def test_the_short_form_of_an_id_that_only_the_text_names() -> None:
    assert _run("6071 is !4e5f6071") == ["be02 N01 !deadbe02"]


def test_known_names_go_the_longest_first_and_consistently() -> None:
    names = ("ANNA", "ANNA on the hill", "")

    assert _run("ANNA on the hill, ANNA, (ANNA) JOANNA", names=names) == ["N01, N02, (N02) JOANNA"]


def test_a_name_of_symbols_is_replaced_and_one_of_digits_is_not() -> None:
    assert _run("x🦊y n=8 12.5", names=("🦊", "8", "12.5")) == ["xN01y n=8 12.5"]


def test_a_name_is_replaced_as_a_whole_word_only() -> None:
    assert _run("ANNA JOANN ANN", names=("ANN",)) == ["ANNA JOANN N01"]


def test_a_name_that_is_an_id_does_not_break_the_id() -> None:
    assert _run("!4e5f6071", names=("4e5f6071",)) == ["!deadbe02"]


def test_a_firmware_version_is_not_taken_for_a_node_number() -> None:
    node = NodeId.from_int(2612262108)

    assert _run("FW 2.8.4.2612262108", known=(node,)) == ["FW 2.8.4.2612262108"]


def test_an_indented_neighbor_line_is_one_too() -> None:
    assert _run("  !4e5f6071 ZOE 14.3 4m ") == ["!deadbe02 N01 14.3 4m"]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("!4e5f6071 ZOE 14.3 2d", "!deadbe02 N01 14.3 2d"),
        ("!4e5f6071 ZOE 14.3 1w", "!deadbe02 N01 14.3 1w"),
        ("!4e5f6071 ZOE 14.3 1d2h", "!deadbe02 N01 14.3 1d2h"),
        ("!4e5f6071 ZOE 14 4m", "!deadbe02 N01 14 4m"),
        ("!4E5F6071 ZOE 14.3 4m", "!deadbe02 N01 14.3 4m"),
        ("4e5f6071 ZOE 14.3 4m", "deadbe02 N01 14.3 4m"),
        ("!4e5f6071 ZOE -7dB 50%", "!deadbe02 N01 -7dB 50%"),
        ("!4e5f6071 ZOE 14.3", "!deadbe02 N01 14.3"),
        ("!4e5f6071 ZOE", "!deadbe02 N01"),
        ("!4e5f6071ZOE 14.3 4m", "!deadbe02N01 14.3 4m"),
        ("!4e5f6071 (ZOE) 14.3", "!deadbe02 (N01) 14.3"),
        ("!4e5f6071,ZOE,14.3,2d", "!deadbe02,N01,14.3,2d"),
        ("!4e5f6071 ZOE snr=14.3 age:2d", "!deadbe02 N01 N02=14.3 N03:2d"),
        ("1. ZOE !4e5f6071 14.3 2d", "1. N01 !deadbe02 N02 2d"),
        ("!4e5f6071 ZOE of the hill 14.3 2d", "!deadbe02 N01 N02 N03 N04 14.3 2d"),
        ("4e5f6071 8 14.3 2d", "deadbe02 N01 14.3 2d"),
        ("!4e5f6071. 8 14.3 2d", "!deadbe02. N01 14.3 2d"),
        ("!4e5f6071 🦊 14.3 2d", "!deadbe02 N01 14.3 2d"),
        ("!4e5f6071 4m 14.3 2d", "!deadbe02 N01 14.3 2d"),
        ("!4e5f6071 8 14.3 2d", "!deadbe02 N01 14.3 2d"),
        ("!4e5f6071 ZOE 3dom 2d", "!deadbe02 N01 N02 2d"),
        ("!4e5f6071 ZOE | !0a1b2c3d ANNA", "!deadbe02 N01 | !deadbe01 N02"),
    ],
)
def test_no_word_beside_an_id_survives_whatever_the_line_looks_like(
    line: str, expected: str
) -> None:
    """A format the parser does not know is the main reason to make a fixture."""
    assert _run(line) == [expected]


def test_a_neighbor_of_unknown_age_is_a_known_line() -> None:
    assert _run("DIR 1/1 n=1 clk?\n!4e5f6071 a b 14.3 ?") == [
        "DIR 1/1 n=1 clk?\n!deadbe02 N01 14.3 ?"
    ]


def test_a_commit_or_an_address_is_no_node_id() -> None:
    line = "FW 2.8.4.2612262108 @{} rak4631 at @0x000f4000"

    assert _run(line.format("4e5f6071")) == [
        "FW 2.8.4.2612262108 @deadbe02 rak4631 at @0xdeadbe03",
    ]


@pytest.mark.parametrize(
    "key",
    ["Ab+/" * 10 + "Abc=", "Ab-_" * 10 + "Abc", "4e5f6071" * 8, "AB" * 20],
    ids=["base64", "url-safe", "hex", "40 characters"],
)
def test_text_that_looks_like_a_key_is_replaced(key: str) -> None:
    assert _run(f"key {key}, !4e5f6071 {key}\n!{key}") == ["N01 [key], !deadbe02 [key]\n![key]"]


def test_text_too_short_for_a_key_is_not() -> None:
    assert _run("AB" * 19 + "A") == ["AB" * 19 + "A"]


def test_a_name_is_text_not_a_pattern() -> None:
    assert _run("a.c abc", names=("a.c",)) == ["N01 abc"]


def test_a_neighbors_name_goes_even_if_the_database_does_not_know_it() -> None:
    text = "DIR 1/1 n=3\r\n!4e5f6071 ZOE 14.3 4m\r\n!0a1b2c3d 8 1.0 2h\n!99aabbcc ZOE 1.0 0m"

    assert _run(text) == [
        "DIR 1/1 n=3\r\n!deadbe02 N01 14.3 4m\r\n!deadbe01 N02 1.0 2h\n!deadbe03 N01 1.0 0m"
    ]


def test_every_captured_reply_reads_the_same_once_anonymised() -> None:
    """The point of a fixture: ids and names differ, everything else does not."""
    for path in (Path(__file__).parent / "dm_replies").glob("*.json"):
        item = json.loads(path.read_text(encoding="utf-8"))
        command = None if item["command"] is None else DmCommand(item["command"])
        before = parse_reply(command, item["parts"])

        after = parse_reply(command, _run(*item["parts"]))

        assert (after.parser, after.unparsed) == (before.parser, ())
        assert _without_names(dict(after.fields)) == _without_names(dict(before.fields))


def _without_names(fields: dict[str, object]) -> dict[str, object]:
    neighbors = fields.get("neighbors")
    if isinstance(neighbors, list):
        fields["neighbors"] = [(entry["snr"], entry["age"]) for entry in neighbors]
    return fields


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "seed !4e5f6071 sending 274/277",
            "seed !deadbe02 sending 274/277",
        ),
        (" seed !4e5f6071 verified 277/277", "seed !deadbe02 verified 277/277"),
        # Not a line mesh knows, so any word of it may be a name.
        ("seed !4e5f6071 ZOE 277/277", "N01 !deadbe02 N02 277/277"),
        # A suffix mesh ignores is no word of a known line: it does not leave this computer.
        ("seed !4e5f6071 sending 274/277 ZOE 9%", "seed !deadbe02 sending 274/277 N01 9%"),
        ("ALREADY seeding !4e5f6071", "ALREADY seeding !deadbe02"),
        ("NOT DIRECT !4e5f6071 (see !directs)", "NOT DIRECT !deadbe02 (see !directs)"),
        ("BAD ID !4e5f6071", "BAD ID !deadbe02"),
        ("BAD ID ZOE !4e5f6071", "N01 N02 N03 !deadbe02"),
        ("OTA seed !4e5f6071 no-image 0/277", "OTA seed !deadbe02 no-image 0/277"),
        (
            "OK seeding !4e5f6071 at 2% airtime; result follows. !ota shows progress",
            "OK seeding !deadbe02 at 2% airtime; result follows. !ota shows progress",
        ),
        (
            "OK seeding !4e5f6071 ZOE at 2% airtime; result follows. !ota shows progress",
            "OK seeding !deadbe02 N01 at 2% airtime; result follows. !ota shows progress",
        ),
    ],
)
def test_a_known_transfer_line_keeps_its_words(line: str, expected: str) -> None:
    assert _run(line) == [expected]
