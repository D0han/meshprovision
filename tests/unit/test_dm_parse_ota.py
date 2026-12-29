"""``ota/1`` during and after a transfer, and which pages of ``directs`` are missing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

import pytest

from meshprovision.dm.parse import DmCommand, device_facts, missing_pages, parse_reply

pytestmark = pytest.mark.unit

_REPLIES: Final[Path] = Path(__file__).parent / "dm_replies"
_COPY: Final = "OTA installed 2.8.4.2612281054 277/277 seed"
_COPY_FIELDS: Final[dict[str, object]] = {
    "ota_state": "installed",
    "ota_version": "2.8.4.2612281054",
    "ota_done": 277,
    "ota_total": 277,
    "ota_seedable": True,
}


def _parts(name: str) -> list[str]:
    parts: list[str] = json.loads((_REPLIES / f"{name}.json").read_text(encoding="utf-8"))["parts"]
    return parts


def test_a_node_sending_its_image() -> None:
    assert parse_reply(DmCommand.OTA, _parts("ota-1-sending")).fields == {
        **_COPY_FIELDS,
        "seed_target": "deadbe02",
        "seed_state": "sending",
        "seed_done": 274,
        "seed_total": 277,
        "seed_duty_percent": 2.0,
    }


def test_a_node_whose_image_was_verified_by_the_other() -> None:
    assert parse_reply(DmCommand.OTA, _parts("ota-1-verified")).fields == {
        **_COPY_FIELDS,
        "seed_target": "deadbe02",
        "seed_state": "verified",
        "seed_done": 277,
        "seed_total": 277,
        "seed_duty_percent": 2.0,
    }


def test_a_node_ready_to_install() -> None:
    assert parse_reply(DmCommand.OTA, _parts("ota-1-ready")).fields == {
        **_COPY_FIELDS,
        "ota_state": "ready",
        "node_phase": "ready",
        "resumes_seed": 0,
        "resumes_nodeinfo": 0,
        "resumes_rx": 1,
        "keys_restored": 0,
        "seed_duty_percent": 2.0,
    }


@pytest.mark.parametrize(
    "line",
    [
        "seed !deadbe02 sending 278/277",
        "seed !deadbe02 sending 0/0",
        f"seed !deadbe02 sending 274/277 {'x' * 5000}",
        f"seed !deadbe02 sending {'9' * 5000}/277",
        "seed !deadbe02 verified 278/277",
        "seed !deadbe02 verified 277/277 suffix",
        "seed !deadbe02 paused 3/277",
        "OTA seed !deadbe02 verified 277/277",
        "OTA none at all",
        "OTA paused 2.8.4.2612281054 3/277",
        "OTA rx 2.8.4.2612281054 3/277 other",
        "seed deadbe02 verified 277/277",
        "seed !deadbe2 verified 277/277",
        "node waiting",
        "node ready soon",
        "resumes: seed 0, rx 1; keys restored 0",
        f"resumes: seed {'9' * 5000} (nodeinfo 0), rx 1; keys restored 0",
        "OTA waiting 2.8.4.2612281054 277/277 seed",
        "OK installing, rebooting in a few seconds",
    ],
)
def test_a_line_of_another_form_stays_raw_beside_the_ones_read(line: str) -> None:
    parsed = parse_reply(DmCommand.OTA, [f"{line}\n!seed duty 2.0%"])

    assert (parsed.parser, parsed.fields) == ("ota/1", {"seed_duty_percent": 2.0})
    assert parsed.unparsed == (line,)


@pytest.mark.parametrize("state", ["none", "rx", "verify", "ready", "failed", "installed"])
def test_every_state_of_the_held_image(state: str) -> None:
    fields = parse_reply(DmCommand.OTA, [f"OTA {state} 2.8.4.2612281054 3/277"]).fields

    assert fields == {
        "ota_state": state,
        "ota_version": "2.8.4.2612281054",
        "ota_done": 3,
        "ota_total": 277,
        "ota_seedable": False,
    }


def test_a_node_without_an_image() -> None:
    parsed = parse_reply(DmCommand.OTA, _parts("ota-1-none"))

    assert parsed.fields == {"ota_state": "none", "seed_duty_percent": 2.0}


@pytest.mark.parametrize(
    "phase", ["idle", "receiving", "verifying", "ready", "failed", "installing"]
)
def test_every_phase_of_the_node(phase: str) -> None:
    parsed = parse_reply(DmCommand.OTA, [f"{_COPY}\nnode {phase}"])

    assert parsed.fields == {**_COPY_FIELDS, "node_phase": phase}


@pytest.mark.parametrize(
    "state",
    [
        "idle",
        "starting",
        "sending",
        "sent",
        "verified",
        "failed",
        "aborted",
        "timeout",
        "refused",
        "no-image",
        "stopped",
        "busy",
    ],
)
def test_every_state_of_a_plain_transfer(state: str) -> None:
    parsed = parse_reply(DmCommand.OTA, [f"{_COPY}\nseed !deadbe02 {state} 5/277"])

    assert parsed.unparsed == ()
    assert parsed.fields == {
        **_COPY_FIELDS,
        "seed_target": "deadbe02",
        "seed_state": state,
        "seed_done": 5,
        "seed_total": 277,
    }


@pytest.mark.parametrize("state", ["starting", "no-image", "busy"])
def test_a_transfer_that_sent_nothing_may_have_no_parts(state: str) -> None:
    fields = parse_reply(DmCommand.OTA, [f"seed !deadbe02 {state} 0/0"]).fields

    assert (fields["seed_state"], fields["seed_total"]) == (state, 0)


def test_a_suffix_of_a_running_transfer_is_ignored_and_names_no_field() -> None:
    plain = parse_reply(DmCommand.OTA, [f"{_COPY}\nseed !deadbe02 sending 5/277"])

    assert parse_reply(DmCommand.OTA, [f"{_COPY}\nseed !deadbe02 sending 5/277 zz 1%"]) == plain


def test_two_transfers_in_one_reply_are_not_chosen_between() -> None:
    lines = (_COPY, "seed !deadbe02 verified 277/277", "seed !deadbe03 verified 277/277")

    parsed = parse_reply(DmCommand.OTA, ["\n".join(lines)])

    assert (parsed.parser, parsed.unparsed) == (None, lines)


@pytest.mark.parametrize("line", ["node ready", "seed !deadbe02 verified 277/277"])
def test_a_transfer_line_is_no_part_of_a_ver_reply(line: str) -> None:
    firmware = "FW 2.8.4.2612281054 @b91ac37 rak4631-tiny-router"

    parsed = parse_reply(DmCommand.VER, [f"{firmware}\n{line}"])

    assert (parsed.parser, parsed.unparsed) == ("ver/1", (line,))


def test_no_ota_reply_states_device_facts() -> None:
    assert device_facts(parse_reply(DmCommand.OTA, _parts("ota-1-ready"))) == {}


@pytest.mark.parametrize(
    ("parts", "missing"),
    [
        (["DIR 1/1 n=0"], ()),
        (["DIR 2/3 n=0"], (1, 3)),
        (["DIR 1/3 n=0", "DIR 2/3 n=0"], (3,)),
        (["DIR 2/2 n=0", "DIR 1/2 n=0"], ()),
        (["DIR 1/2 n=0", "hello"], (2,)),
        (["hello"], None),
        (["DIR 1/2 n=0", "DIR 1/2 n=0"], None),
    ],
)
def test_the_missing_pages(parts: list[str], missing: tuple[int, ...] | None) -> None:
    assert missing_pages(parse_reply(DmCommand.DIRECTS, parts)) == missing


def test_another_reply_has_no_pages() -> None:
    assert missing_pages(parse_reply(DmCommand.OTA, [_COPY])) is None


@pytest.mark.parametrize("command", [None, DmCommand.OTA])
def test_node_ready_on_its_own_is_as_likely_a_persons_text(command: DmCommand | None) -> None:
    assert parse_reply(command, ["node ready"]).parser is None
