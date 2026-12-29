"""The answers to ``!seed``, ``!seed stop`` and ``!install``, and the result of a transfer."""

from __future__ import annotations

import pytest

from meshprovision.dm.answers import ACT_COMMANDS, act_answer
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.seed_lines import SeedResult, SeedState, seed_results

pytestmark = pytest.mark.unit

_STARTED = "OK seeding !deadbe02 at 2% airtime; result follows. !ota shows progress"
_NO_IMAGE = "NO IMAGE to seed (needs a ready or installed one, see !ota)"
_SEED_BUSY = "BUSY (another transfer or seed running, see !ota)"
_RESULT = "OTA seed !deadbe02 verified 277/277"

_ANSWERS = [
    (DmCommand.SEED, _STARTED, "ok", "deadbe02"),
    (DmCommand.SEED, "ALREADY seeding !deadbe02", "already", "deadbe02"),
    (DmCommand.SEED, "NOT DIRECT !deadbe02 (see !directs)", "not_direct", "deadbe02"),
    (DmCommand.SEED, "BAD ID !deadbe02", "bad_id", "deadbe02"),
    (DmCommand.SEED, "BAD ID nonsense", "bad_id", None),
    (DmCommand.SEED, "BAD ID ", "bad_id", None),
    (DmCommand.SEED, _NO_IMAGE, "no_image", None),
    (DmCommand.SEED, _SEED_BUSY, "busy", None),
    (DmCommand.SEED_STOP, "OK seed stopped", "ok", None),
    (DmCommand.SEED_STOP, "NO seed running", "none_running", None),
    (DmCommand.INSTALL, "OK installing, rebooting in a few seconds", "ok", None),
    (DmCommand.INSTALL, "ALREADY installed (running this image)", "already_installed", None),
    (
        DmCommand.INSTALL,
        "NOT READY (image incomplete or unverified, see !ota)",
        "not_ready",
        None,
    ),
    (DmCommand.INSTALL, "BUSY (transfer or seed running, see !ota)", "busy", None),
    (
        DmCommand.SEED,
        "NO PACKAGE #2 (see !ota for #n, or a unique sha8 prefix)",
        "no_image",
        None,
    ),
    (
        DmCommand.INSTALL,
        "NOT HERE: a LoRaOTA hub only stores packages for other boards",
        "not_supported",
        None,
    ),
    *(
        (command, text, "not_supported", None)
        for command in ACT_COMMANDS
        for text in ("LoRaOTA not running", "LoRaOTA not supported on this build")
    ),
]


@pytest.mark.parametrize(("command", "text", "answer", "target"), _ANSWERS)
def test_every_answer_of_the_firmware(
    command: DmCommand, text: str, answer: str, target: str | None
) -> None:
    parsed = parse_reply(command, [text])

    named: dict[str, object] = {} if target is None else {"seed_target": target}
    if text == _STARTED:
        named["seed_airtime_percent"] = 2.0
    assert (parsed.parser, parsed.unparsed) == (f"{command}/1", ())
    assert parsed.fields == {"answer": answer, **named}
    assert act_answer(command, [text], target="!deadbe02") == answer
    assert act_answer(command, [text, f" {text}\n"], target="!deadbe02") == answer


@pytest.mark.parametrize(("command", "text", "answer", "target"), _ANSWERS)
def test_an_answer_nobody_asked_mesh_for_is_known_by_its_words(
    command: DmCommand, text: str, answer: str, target: str | None
) -> None:
    """Except the ones other commands answer too."""
    parsed = parse_reply(None, [text])

    assert parsed.parser == (None if answer in ("bad_id", "not_supported") else f"{command}/1")


@pytest.mark.parametrize(
    ("command", "parts"),
    [
        (DmCommand.SEED, ["OK"]),
        (DmCommand.SEED, ["OK, cannot"]),
        (DmCommand.SEED, ["OK seeding !deadbe02 failed"]),
        (DmCommand.SEED, ["ok seeding !deadbe02 at 2% airtime"]),
        (DmCommand.SEED, [_STARTED.replace("deadbe02", "deadbe03")]),  # another transfer
        (DmCommand.SEED, ["ALREADY seeding !deadbe03"]),
        (DmCommand.SEED, [_STARTED, "hello"]),
        (DmCommand.SEED, [_STARTED, _SEED_BUSY]),  # not for us to choose between
        (DmCommand.SEED, ["NO seed running"]),
        (DmCommand.SEED, ["NO IMAGE"]),
        (DmCommand.SEED, ["LoRaOTA not running today"]),
        (DmCommand.SEED, [_RESULT]),
        (DmCommand.SEED_STOP, [_STARTED]),
        (DmCommand.SEED_STOP, ["NO seed running yet, starting"]),
        (DmCommand.SEED_STOP, ["NO seed running", "hello"]),
        (DmCommand.INSTALL, ["OK installing"]),
        (DmCommand.INSTALL, ["OK installing failed"]),
        (DmCommand.INSTALL, [_SEED_BUSY]),
        (DmCommand.INSTALL, ["not OK installing, rebooting in a few seconds"]),
    ],
)
def test_any_other_text_is_not_known(command: DmCommand, parts: list[str]) -> None:
    assert act_answer(command, parts, target="!deadbe02") == "unknown"


def test_no_answer_and_another_command_have_no_meaning() -> None:
    assert act_answer(DmCommand.SEED, [], target="!deadbe02") is None
    assert act_answer(DmCommand.VER, [_STARTED]) is None


def test_a_result_that_comes_with_the_answer_is_left_aside() -> None:
    parts = [_STARTED, "OTA seed !deadbe02 no-image 0/0"]

    assert act_answer(DmCommand.SEED, parts, target="!deadbe02") == "ok"


@pytest.mark.parametrize("command", [None, *DmCommand])
@pytest.mark.parametrize("state", list(SeedState))
def test_a_result_is_known_after_any_command(command: DmCommand | None, state: SeedState) -> None:
    parsed = parse_reply(command, [f"OTA seed !deadbe02 {state} 5/277"])

    assert (parsed.parser, parsed.unparsed) == ("seed-result/1", ())
    assert parsed.fields == {
        "seed_target": "deadbe02",
        "seed_state": state.value,
        "seed_done": 5,
        "seed_total": 277,
    }


@pytest.mark.parametrize(
    "text",
    [
        "OTA seed !deadbe02 paused 5/277",
        "OTA seed !deadbe02 verified 278/277",
        "OTA seed !deadbe02 verified 0/0",
        "OTA seed deadbe02 verified 277/277",
        f"so {_RESULT}",
    ],
)
def test_another_form_of_a_result_stays_raw(text: str) -> None:
    assert parse_reply(None, [text]).parser is None
    assert seed_results([text]) == ()


def test_results_are_found_beside_other_text() -> None:
    parts = ["DIR 1/1 n=0", f"hello\r\n {_RESULT}", _RESULT, "OTA seed !deadbe03 timeout 5/277"]

    assert seed_results(parts) == (
        SeedResult("!deadbe02", SeedState.VERIFIED, 277, 277),
        SeedResult("!deadbe03", SeedState.TIMEOUT, 5, 277),
    )
    assert parse_reply(DmCommand.DIRECTS, parts[:2]).parser == "directs/1"
