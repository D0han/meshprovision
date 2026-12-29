"""Messages about transfers with a mode suffix or flags: read by their shape, not by the words.

The words here are invented.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from meshprovision.dm.answers import act_answer
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.seed_lines import SeedResult, SeedState, seed_results
from meshprovision.dm.seeds import end_state
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.hints_dm import OtaState, Route, after_ota, airtime_text
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import SeedNote

pytestmark = pytest.mark.unit

_VERSION = "2.8.4.2612281054"
_HEAD = f"OTA installed {_VERSION} 277/277 seed"
_MODES: list[tuple[str, dict[str, object]]] = [
    ("", {}),
    (" zig 9% x1", {"seed_mode": "zig", "seed_airtime_percent": 9.0, "seed_repeat": 1}),
    (" zig 40% x3", {"seed_mode": "zig", "seed_airtime_percent": 40.0, "seed_repeat": 3}),
    (" zag 0.5%", {"seed_mode": "zag", "seed_airtime_percent": 0.5}),
]
_FLAGS: list[tuple[str, dict[str, object]]] = [
    ("", {}),
    (" loud", {"seed_flags": ["loud"]}),
    (" not loud yet", {"seed_flags": ["not loud yet"]}),
]


@pytest.mark.parametrize("command", [None, DmCommand.OTA])
@pytest.mark.parametrize("state", ["starting", "sending", "sent"])
@pytest.mark.parametrize(("mode", "mode_fields"), _MODES)
@pytest.mark.parametrize(("flag", "flag_fields"), _FLAGS)
def test_every_shape_of_a_running_transfer(
    command: DmCommand | None,
    state: str,
    mode: str,
    mode_fields: dict[str, object],
    flag: str,
    flag_fields: dict[str, object],
) -> None:
    text = f"{_HEAD}\nseed !deadbe02 {state} 5/277{mode}{flag}\n!seed duty 2.0%"

    parsed = parse_reply(command, [text])

    assert (parsed.parser, parsed.unparsed) == ("ota/1", ())
    seed = {k: v for k, v in parsed.fields.items() if k.startswith("seed_")}
    assert seed == {
        "seed_target": "deadbe02",
        "seed_state": state,
        "seed_done": 5,
        "seed_total": 277,
        "seed_duty_percent": 2.0,
        **mode_fields,
        **flag_fields,
    }


@pytest.mark.parametrize(
    ("words", "percent", "flags"),
    [
        ("", 2.0, []),
        (" loud", 2.0, ["loud"]),
        ("", 0.5, []),
        (" loud", 0.5, ["loud"]),
        (" zig", 9.0, ["zig"]),
        (" zig loud", 9.0, ["zig", "loud"]),
        (" zig", 40.0, ["zig"]),
        (" zig loud", 40.0, ["zig", "loud"]),
    ],
)
def test_every_shape_of_the_answer_that_a_transfer_starts(
    words: str, percent: float, flags: list[str]
) -> None:
    text = (
        f"OK seeding !deadbe02{words} at {percent:g}% airtime; result follows. !ota shows progress"
    )

    for command in (None, DmCommand.SEED):
        parsed = parse_reply(command, [text])
        assert (parsed.parser, parsed.unparsed) == ("seed/1", ())
        assert parsed.fields == {
            "answer": "ok",
            "seed_target": "deadbe02",
            "seed_airtime_percent": percent,
            **({"seed_flags": flags} if flags else {}),
        }
    assert act_answer(DmCommand.SEED, [text], target="!deadbe02") == "ok"


def test_the_other_messages_may_have_a_suffix_too() -> None:
    already = "ALREADY seeding !deadbe02 zig 9% x1 loud"
    result = "OTA seed !deadbe02 verified 277/277 zig 9% x1"

    assert parse_reply(DmCommand.SEED, [already]).fields["seed_flags"] == ["loud"]
    assert act_answer(DmCommand.SEED, [already], target="!deadbe02") == "already"
    assert parse_reply(None, [result]).fields["seed_airtime_percent"] == 9.0
    assert seed_results([result]) == (SeedResult("!deadbe02", SeedState.VERIFIED, 277, 277),)


@pytest.mark.parametrize(
    ("suffix", "fields"),
    [
        (
            "zigzag 12.25% x2 loud not quiet yet",
            {
                "seed_mode": "zigzag",
                "seed_airtime_percent": 12.25,
                "seed_repeat": 2,
                "seed_flags": ["loud", "not quiet yet"],
            },
        ),
        ("not yet", {"seed_flags": ["not", "yet"]}),
        ("Zig-3 ?", {"seed_suffix": "Zig-3 ?"}),
        ("zig 9% x1 Zig-3", {"seed_suffix": "zig 9% x1 Zig-3"}),
    ],
)
def test_words_of_a_later_build_are_kept(suffix: str, fields: dict[str, object]) -> None:
    parsed = parse_reply(DmCommand.OTA, [f"{_HEAD}\nseed !deadbe02 sending 5/277 {suffix}"])

    assert parsed.unparsed == ()
    more = ("seed_mode", "seed_airtime_percent", "seed_repeat", "seed_flags", "seed_suffix")
    assert {name: parsed.fields[name] for name in more if name in parsed.fields} == fields


@pytest.mark.parametrize(
    ("suffix", "said"),
    [
        (" zig 9% x1", "at 9 % airtime, not the usual 2 %, so it takes more"),
        (" zig 40% x1 loud", "at 40 % airtime, not the usual 2 %, so it takes more"),
        (" zag 0.5%", "at 0.5 % airtime, not the usual 2 %, so it takes less"),
        ("", None),
        (" loud", None),
    ],
)
def test_another_share_of_the_channel_is_told(suffix: str, said: str | None) -> None:
    text = f"{_HEAD}\nseed !deadbe02 sending 5/277{suffix}\n!seed duty 2.0%"
    fields = parse_reply(DmCommand.OTA, [text]).fields

    hint = after_ota("deadbe01", Route("deadbe0a"), OtaState(fields), _VERSION)[0].text

    assert ("airtime" in hint) is (said is not None)
    assert said is None or said in hint


def test_a_running_transfer_with_a_suffix_does_not_end_its_note(tmp_path: Path) -> None:
    note = SeedNote("!deadbe01", "!deadbe02", 0.0, _VERSION)
    store = ReplyStore(tmp_path / REPLIES_DIRNAME)
    text = f"{_HEAD}\nseed !deadbe02 sending 5/277 zig 9% x1 loud"

    reply = store.add(NodeId.from_hex("deadbe01"), DmCommand.OTA, [text])

    assert end_state(note, reply) is None


def test_the_share_is_told_only_of_a_transfer_that_runs_now() -> None:
    fields = parse_reply(DmCommand.OTA, [f"{_HEAD}\nseed !deadbe02 sending 5/277 zig 9% x1"]).fields

    [old, _] = after_ota("deadbe01", Route("deadbe0a"), OtaState(fields, age=3e5), _VERSION)

    assert "airtime" not in old.text
    assert airtime_text(fields)
    assert airtime_text({**fields, "seed_state": "failed"}) == ""
