"""``dm/ask.py``: which packets are the reply, and when the wait is over."""

from __future__ import annotations

import pytest

from meshprovision.dm.ask import (
    CLOCK_TOLERANCE_SECONDS,
    MAX_RETRANSMIT,
    PAGE_QUIET_SECONDS,
    PAGES_EXTRA_SECONDS,
    QUIET_SECONDS,
    Answer,
    LiveGateway,
    Outcome,
    Peer,
    Rejected,
    live_findings,
    says_installing,
    says_none_running,
)
from meshprovision.dm.listen import GROUP_SIZE, ReceivedPacket
from meshprovision.dm.parse import DmCommand
from meshprovision.nodeid import NodeId

pytestmark = pytest.mark.unit

_KEY = bytes(range(32))
_GATEWAY = Peer(NodeId.from_hex("deadbe0a"), bytes(range(1, 33)))
_TARGET = Peer(NodeId.from_hex("deadbe01"), _KEY)
_SENT_AT = 1_800_000_000.9


def _answer() -> Answer:
    return Answer(gateway=_GATEWAY.node, target=_TARGET, sent_at=_SENT_AT, deadline=100.0)


def _packet(
    text: str = "x", *, rx_time: int = 1_800_000_001, packet_id: int = 0, key: bytes = _KEY
) -> ReceivedPacket:
    return ReceivedPacket(
        sender=0xDEADBE01,
        to=0xDEADBE0A,
        rx_time=rx_time,
        pki_encrypted=True,
        text=text,
        public_key=key,
        packet_id=packet_id,
    )


def test_the_wait_ends_at_the_deadline_without_a_reply() -> None:
    answer = _answer()

    assert answer.remaining(now=0.0) == 100.0
    assert answer.remaining(now=99.0) == 1.0
    assert answer.remaining(now=100.0) == 0.0
    assert answer.outcome is Outcome.NO_REPLY


def test_a_reply_is_complete_after_8_quiet_seconds() -> None:
    assert QUIET_SECONDS == 8.0
    answer = _answer()
    answer.add(_packet("one"), now=10.0)
    assert answer.remaining(now=11.0) == 7.0
    answer.add(_packet("two"), now=16.0)
    assert answer.remaining(now=18.0) == 6.0
    assert answer.remaining(now=24.0) == 0.0
    assert answer.parts == ["one", "two"]
    assert answer.outcome is Outcome.REPLY


def test_the_deadline_also_ends_a_reply_still_coming() -> None:
    answer = _answer()
    answer.add(_packet(), now=97.0)

    assert answer.remaining(now=98.0) == 2.0


def test_a_node_that_never_stops_is_cut_off() -> None:
    answer = _answer()
    answer.add(_packet("x" * GROUP_SIZE), now=1.0)

    assert answer.remaining(now=1.0) == 0.0


@pytest.mark.parametrize(("early", "taken"), [(0, True), (1, True), (2, True), (3, False)])
def test_a_gateway_clock_up_to_two_seconds_behind_loses_no_reply(early: int, taken: bool) -> None:
    assert CLOCK_TOLERANCE_SECONDS == 2
    answer = _answer()
    answer.add(_packet(rx_time=1_800_000_000 - early), now=1.0)

    assert bool(answer.parts) is taken
    assert answer.rejected[Rejected.TOO_OLD] == (0 if taken else 1)


@pytest.mark.parametrize(
    ("sender", "error", "over"),
    [
        (0xDEADBE0A, "PKI_FAILED", True),
        (0xDEADBE0A, MAX_RETRANSMIT, False),
        (0xDEADBE01, "NO_CHANNEL", False),
        (0xDEADBE99, "PKI_UNKNOWN_PUBKEY", False),
    ],
)
def test_only_an_error_of_the_gateway_itself_ends_the_wait(
    sender: int, error: str, over: bool
) -> None:
    answer = _answer()
    answer.add_routing(sender, error)

    assert (answer.remaining(now=0.0) == 0.0) is over
    assert (answer.outcome, answer.nak) == (Outcome.NAK, error)


def test_only_the_asked_node_can_acknowledge() -> None:
    answer = _answer()
    answer.add_routing(0xDEADBE0A, "NONE")  # the gateway heard a relay repeat it
    assert not answer.acknowledged
    answer.add_routing(0xDEADBE01, "NONE")
    answer.add_routing(0xDEADBE0A, "NONE")
    assert answer.acknowledged
    assert answer.outcome is Outcome.NO_REPLY


def test_a_matching_gateway_has_no_findings_and_no_key_is_in_a_repr() -> None:
    live = LiveGateway(0xDEADBE0A, _GATEWAY.key, True, _KEY, queue_full=False)

    assert live_findings(live, gateway=_GATEWAY, target=_TARGET) == ()
    assert "\\x" not in repr((live, _GATEWAY, _packet()))


def test_a_packet_delivered_again_is_counted_and_not_a_second_part() -> None:
    answer = _answer()
    answer.add(_packet("one", packet_id=5), now=1.0)
    answer.add(_packet("one", packet_id=5), now=4.0)
    answer.add(_packet("one", packet_id=6), now=5.0)  # the same text twice is no repeat

    assert answer.parts == ["one", "one"]
    assert answer.rejected == {Rejected.REPEATED: 1}


def test_a_repeat_does_not_make_the_wait_longer() -> None:
    answer = _answer()
    answer.add(_packet(packet_id=5), now=1.0)
    answer.add(_packet(packet_id=5), now=4.0)

    assert answer.remaining(now=4.0) == 5.0


def test_packets_without_an_id_are_not_compared() -> None:
    answer = _answer()
    answer.add(_packet("one"), now=1.0)
    answer.add(_packet("two"), now=2.0)

    assert answer.parts == ["one", "two"]


def test_a_forged_packet_does_not_use_up_the_id_of_the_real_one() -> None:
    answer = _answer()
    answer.add(_packet("forged", packet_id=5, key=bytes(32)), now=1.0)
    answer.add(_packet("real", packet_id=5), now=2.0)

    assert answer.parts == ["real"]
    assert answer.rejected == {Rejected.WRONG_KEY: 1}


def _pages(command: DmCommand = DmCommand.DIRECTS) -> Answer:
    return Answer(
        gateway=_GATEWAY.node, target=_TARGET, sent_at=_SENT_AT, deadline=100.0, command=command
    )


def test_a_paged_reply_is_over_at_once_when_every_page_is_there_in_any_order() -> None:
    answer = _pages()
    answer.add(_packet("DIR 2/2 n=0"), now=10.0)
    assert answer.missing_pages == (1,)
    assert answer.remaining(now=10.0) == 20.0
    answer.add(_packet("DIR 1/2 n=0"), now=16.0)

    assert answer.missing_pages == ()
    assert answer.remaining(now=16.0) == 0.0


def test_a_missing_page_is_waited_for_also_past_the_deadline() -> None:
    assert PAGE_QUIET_SECONDS == 20.0
    answer = _pages()
    answer.add(_packet("DIR 1/3 n=0"), now=95.0)
    assert answer.remaining(now=100.0) == 15.0
    answer.add(_packet("DIR 2/3 n=0"), now=110.0)

    assert answer.remaining(now=129.0) == 1.0
    assert answer.remaining(now=130.0) == 0.0
    assert answer.missing_pages == (3,)
    assert answer.outcome is Outcome.REPLY


def test_other_texts_do_not_prolong_the_wait_for_a_page() -> None:
    answer = _pages()
    answer.add(_packet("DIR 1/2 n=0"), now=95.0)
    for second in range(96, 115):
        answer.add(_packet("hello"), now=float(second))

    assert answer.remaining(now=115.0) == 0.0


def test_without_a_page_directs_is_waited_for_like_any_reply() -> None:
    answer = _pages()
    answer.add(_packet("not a page"), now=10.0)

    assert answer.missing_pages is None
    assert answer.remaining(now=11.0) == 7.0


def test_only_directs_has_pages() -> None:
    answer = _pages(DmCommand.HELP)
    answer.add(_packet("DIR 1/2 n=0"), now=10.0)

    assert answer.missing_pages is None
    assert answer.remaining(now=10.0) == 8.0


def test_a_node_that_never_stops_sending_pages_is_cut_off_a_minute_after_the_deadline() -> None:
    assert PAGES_EXTRA_SECONDS == 60.0
    answer = _pages()
    now, page = 90.0, 0
    while answer.remaining(now=now) > 0 and page < 999:
        page += 1
        answer.add(_packet(f"DIR {page}/999 n=0"), now=now)
        assert answer.remaining(now=now) <= 160.0 - now
        now += 19.0

    assert now < 180.0
    assert answer.remaining(now=159.0) == 1.0
    assert answer.remaining(now=160.0) == 0.0


def test_the_same_page_under_another_id_is_a_repeat() -> None:
    answer = _pages()
    answer.add(_packet("DIR 1/2 n=0", packet_id=5), now=10.0)
    answer.add(_packet("DIR 1/2 n=0", packet_id=6), now=20.0)

    assert answer.parts == ["DIR 1/2 n=0"]
    assert answer.rejected == {Rejected.REPEATED: 1}
    assert answer.missing_pages == (2,)
    assert answer.remaining(now=20.0) == 10.0


def test_a_text_that_is_no_page_may_come_twice() -> None:
    answer = _pages()
    answer.add(_packet("hello"), now=10.0)
    answer.add(_packet("hello"), now=11.0)

    assert answer.parts == ["hello", "hello"]


def test_the_page_count_is_kept_when_the_reply_can_no_longer_be_read() -> None:
    answer = _pages()
    assert answer.pages == 0
    answer.add(_packet("DIR 1/5 n=0"), now=10.0)
    answer.add(_packet("DIR 1/5 n=0\nchanged"), now=11.0)

    assert answer.missing_pages is None
    assert answer.pages == 5


@pytest.mark.parametrize(
    ("parts", "stopped", "installing"),
    [
        (["NO seed running"], True, False),
        ([" NO seed running\n"], True, False),
        (["NO seed running", "NO seed running"], True, False),
        (["no seed running"], False, False),
        (["NO seed running yet, starting"], False, False),
        (["Is there NO seed running"], False, False),
        (["NO seed running", "hello"], False, False),
        (["OK installing, rebooting in a few seconds"], False, True),
        (["OK installing"], False, True),
        (["OK installingx"], False, False),
        (["OK"], False, False),
        (["OK, cannot install"], False, False),
        (["not OK installing"], False, False),
        (["OK installing", "hello"], False, False),
        ([], False, False),
    ],
)
def test_the_captured_answers_to_seed_stop_and_install(
    parts: list[str], stopped: bool, installing: bool
) -> None:
    assert (says_none_running(parts), says_installing(parts)) == (stopped, installing)
