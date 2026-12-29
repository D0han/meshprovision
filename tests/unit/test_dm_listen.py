"""``dm/listen.py``: which received packet is a reply, and which packets make one reply."""

from __future__ import annotations

import dataclasses

import pytest

from meshprovision.dm.listen import (
    GROUP_SIZE,
    QUIET_SECONDS,
    IgnoreReason,
    ReceivedPacket,
    ReplyCollector,
    ignore_reason,
)
from meshprovision.nodeid import NodeId

pytestmark = pytest.mark.unit

_NODE = NodeId.from_hex("deadbe01")
_OTHER = NodeId.from_hex("deadbe02")
_GATEWAY = NodeId.from_hex("deadbe0a")
_SINCE = 1_800_000_000.9
_KEY = b"k" * 32
_REPLY = ReceivedPacket(
    sender=int(_NODE),
    to=int(_GATEWAY),
    rx_time=1_800_000_005,
    pki_encrypted=True,
    text="!ver",
    public_key=_KEY,
)


def _reason(**changes: object) -> IgnoreReason | None:
    packet = dataclasses.replace(_REPLY, **changes)  # type: ignore[arg-type]
    return ignore_reason(
        packet, gateway=_GATEWAY, known={int(_NODE)}, keys={int(_NODE): _KEY}, since=_SINCE
    )


def test_a_private_text_from_a_database_node_to_the_gateway_is_a_reply() -> None:
    assert _reason() is None


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"text": None}, IgnoreReason.NOT_TEXT),
        ({"text": " \n"}, IgnoreReason.NOT_TEXT),
        ({"pki_encrypted": False}, IgnoreReason.NOT_PKI),
        ({"to": 0xFFFFFFFF}, IgnoreReason.NOT_TO_GATEWAY),
        ({"to": int(_NODE)}, IgnoreReason.NOT_TO_GATEWAY),
        ({"sender": int(_OTHER)}, IgnoreReason.NOT_IN_DATABASE),
        ({"public_key": b"x" * 32}, IgnoreReason.WRONG_KEY),
        ({"public_key": b""}, IgnoreReason.WRONG_KEY),
        ({"rx_time": 1_799_999_999}, IgnoreReason.TOO_OLD),
        ({"rx_time": 0}, IgnoreReason.NO_TIME),
        # The first reason that applies is the one counted.
        ({"text": None, "pki_encrypted": False, "rx_time": 1}, IgnoreReason.NOT_TEXT),
    ],
)
def test_every_other_packet_has_a_reason(changes: dict[str, object], reason: IgnoreReason) -> None:
    assert _reason(**changes) is reason


def test_a_node_without_a_recorded_key_is_not_judged_by_it() -> None:
    packet = dataclasses.replace(_REPLY, public_key=b"")

    reason = ignore_reason(packet, gateway=_GATEWAY, known={int(_NODE)}, keys={}, since=_SINCE)

    assert reason is None


def test_the_second_listening_began_in_still_counts() -> None:
    """The receive time has whole seconds."""
    assert _reason(rx_time=1_800_000_000) is None


def test_messages_are_one_reply_until_the_node_is_quiet() -> None:
    collector = ReplyCollector()
    collector.add(_NODE, "one", now=100.0)
    collector.add(_OTHER, "other", now=101.0)
    collector.add(_NODE, "two", now=100.0 + QUIET_SECONDS - 1)

    assert collector.due(now=100.0 + QUIET_SECONDS) == ()
    assert collector.due(now=101.0 + QUIET_SECONDS) == (_OTHER,)
    assert collector.parts(_NODE) == ("one", "two")
    assert collector.waiting() == (_NODE, _OTHER)


def test_a_closed_reply_is_gone_and_the_next_message_starts_another() -> None:
    collector = ReplyCollector()
    collector.add(_NODE, "one", now=1.0)
    collector.close(_NODE)

    assert collector.waiting() == ()
    collector.add(_NODE, "two", now=2.0)
    assert collector.parts(_NODE) == ("two",)


def test_a_node_that_never_stops_is_cut_before_the_store_refuses_the_size() -> None:
    collector = ReplyCollector()
    collector.add(_NODE, "x" * (GROUP_SIZE - 1), now=1.0)
    assert collector.due(now=1.0) == ()

    collector.add(_NODE, "x", now=1.0)

    assert collector.due(now=1.0) == (_NODE,)
