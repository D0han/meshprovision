"""What ``mesh probe`` says once for a node when nothing came back for a request."""

from __future__ import annotations

from typing import Any

import pytest

from meshprovision.cli.gateway_link import _heard_at
from meshprovision.nodeid import NodeId
from meshprovision.probe.collect import Ignored, Outcome, ProbeReply, ProbeResult
from meshprovision.probe.silence import RECENT_SECONDS, silence_text
from meshprovision.remote.probe_plan import ProbeKind

pytestmark = pytest.mark.unit

_NOTHING = ProbeReply(ProbeKind.NODE_INFO, Outcome.NO_ANSWER)
_LOST = ProbeReply(ProbeKind.POSITION, Outcome.NO_ANSWER, reason="MAX_RETRANSMIT")
_CONFIRMED = ProbeReply(ProbeKind.POSITION, Outcome.NO_ANSWER, is_acknowledged=True)
_ANSWERED = ProbeReply(ProbeKind.TELEMETRY, Outcome.ANSWERED, is_acknowledged=True)
_CONFLICT = ProbeReply(ProbeKind.POSITION, Outcome.OTHER_KEY, is_acknowledged=True)
_NOT_SENT = ProbeReply(ProbeKind.POSITION, Outcome.NOT_SENT, reason="mesh was interrupted")
_GATEWAY = ProbeReply(ProbeKind.POSITION, Outcome.REFUSED, reason="TOO_LARGE")


def _said(
    *replies: ProbeReply,
    heard_ago: float | None = None,
    ignored: tuple[str, ...] = (),
    is_link_lost: bool = False,
) -> str:
    node, gateway = NodeId.from_hex("deadbe01"), NodeId.from_hex("deadbe0a")
    result = ProbeResult(node, gateway, replies, dict.fromkeys(ignored, 1))
    return silence_text(
        "Hilltop", result, is_link_lost=is_link_lost, heard_ago=heard_ago, scan="mesh db scan"
    )


def test_a_silent_node_brings_the_usual_reasons_and_a_command_that_sends_nothing() -> None:
    said = _said(_NOTHING, _LOST)
    assert said.startswith("Nothing came back from Hilltop for any request. Likely: ")
    for reason in ("out of range", "too many hops", "asleep or off", "busy", "channel or key"):
        assert reason in said
    assert "`mesh db scan` (sends nothing)" in said


@pytest.mark.parametrize("ago", [-20.0, 0.0, 720.0, float(RECENT_SECONDS)])
def test_a_node_the_gateway_heard_lately_is_probably_in_range(ago: float) -> None:
    said = _said(_NOTHING, heard_ago=ago)
    assert "probably in range; it may not answer requests" in said
    assert "out of range" not in said


def test_the_time_the_gateway_heard_it_is_said() -> None:
    assert "The gateway had heard it 20 min before" in _said(_NOTHING, heard_ago=1200.0)


@pytest.mark.parametrize("ago", [None, RECENT_SECONDS + 1.0, -3600.0])
def test_an_old_unknown_or_future_time_says_nothing_about_now(ago: float | None) -> None:
    assert _said(_NOTHING, heard_ago=ago) == _said(_NOTHING)


@pytest.mark.parametrize("other", [_CONFIRMED, _ANSWERED])
def test_a_node_that_reacted_to_another_request_is_in_range(other: ProbeReply) -> None:
    said = _said(_NOTHING, other)
    assert "so it is in range" in said
    assert "Nothing came back" not in said


@pytest.mark.parametrize("other", [_NOT_SENT, _GATEWAY])
def test_what_the_node_never_got_shows_nothing_of_it(other: ProbeReply) -> None:
    assert "Nothing came back" in _said(_NOTHING, other)


@pytest.mark.parametrize("replies", [(), (_ANSWERED,), (_CONFIRMED,), (_GATEWAY,), (_NOT_SENT,)])
def test_without_a_silent_request_there_is_nothing_to_say(replies: tuple[ProbeReply, ...]) -> None:
    assert _said(*replies) == ""


@pytest.mark.parametrize("replies", [(_NOTHING,), (_NOTHING, _ANSWERED), (_NOTHING, _NOT_SENT)])
def test_a_lost_link_says_nothing_about_the_node(replies: tuple[ProbeReply, ...]) -> None:
    said = _said(*replies, heard_ago=720.0, is_link_lost=True)
    assert said.startswith("The connection to the gateway was lost while Hilltop was being asked")
    assert "range" not in said


def test_a_lost_link_needs_no_word_when_everything_was_answered() -> None:
    assert _said(_ANSWERED, is_link_lost=True) == ""


@pytest.mark.parametrize("why", [Ignored.NOT_ENCRYPTED, Ignored.UNREADABLE, Ignored.OTHER_PORT])
@pytest.mark.parametrize("replies", [(_NOTHING,), (_NOTHING, _ANSWERED)])
def test_a_packet_that_could_not_be_used_is_not_called_silence(
    why: Ignored, replies: tuple[ProbeReply, ...]
) -> None:
    assert _said(*replies, ignored=(why,)) == ""


@pytest.mark.parametrize("why", [Ignored.OTHER_NODE, Ignored.REPEATED])
def test_packets_that_answer_no_silent_request_change_nothing(why: Ignored) -> None:
    assert _said(_NOTHING, ignored=(why,)) == _said(_NOTHING)


def test_a_key_conflict_is_explained_by_its_own_warning() -> None:
    assert _said(_NOTHING, _CONFLICT) == ""


@pytest.mark.parametrize(
    ("entry", "at"),
    [
        ({"lastHeard": 1_790_000_000}, 1_790_000_000),
        ({"lastHeard": 1_790_000_000, "viaMqtt": True}, None),
        ({"lastHeard": 1_790_000_000, "lastReceived": {"viaMqtt": True}}, None),
        ({"lastHeard": 1_790_000_000, "lastReceived": {"rxSnr": 5.5}}, 1_790_000_000),
        ({"lastHeard": 0}, None),
        ({"lastHeard": True}, None),
        ({"lastHeard": "soon"}, None),
        ({}, None),
    ],
)
def test_only_a_time_heard_by_radio_counts(entry: dict[str, Any], at: int | None) -> None:
    assert _heard_at(entry) == at
