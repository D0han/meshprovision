"""The rate of a firmware transfer and the time left: what the stored answers allow to say."""

from __future__ import annotations

import pytest

from meshprovision.dm.estimate import (
    GAP_SECONDS,
    MIN_WAIT_SECONDS,
    STALL_SECONDS,
    Basis,
    Break,
    Estimate,
    Sample,
    ask_again_after,
    ask_again_text,
    estimate,
    estimate_text,
    percent,
    rate_text,
    span_text,
    speed_text,
)

pytestmark = pytest.mark.unit

HOUR = 3600.0
ASK = "mesh dm ask deadbe01 ota --gateway GW --transmit"


def _at(
    hours: float, done: int, *, total: int = 200, key: str = "a", running: bool = True
) -> Sample:
    return Sample(hours * HOUR, done, total, key, running)


def _found(*samples: Sample) -> Estimate:
    found = estimate(samples)
    assert found is not None
    return found


def test_no_answer_gives_nothing() -> None:
    assert estimate([]) is None


def test_two_answers_give_the_rate_and_the_time_left() -> None:
    found = _found(_at(0, 20), _at(4, 60))

    assert (found.basis, found.samples) == (Basis.RATE, 2)
    assert found.per_hour == pytest.approx(10.0)
    assert found.seconds_left == pytest.approx(14 * HOUR)
    assert found.span_seconds == 4 * HOUR
    assert (found.cut_off_by, found.has_wide_gap) == (None, False)


def test_the_rate_is_over_all_the_answers_and_not_only_the_last_two() -> None:
    found = _found(_at(0, 0), _at(1, 30), _at(4, 40))

    assert found.samples == 3
    assert found.per_hour == pytest.approx(10.0)


@pytest.mark.parametrize(
    ("samples", "basis", "count", "cut"),
    [
        # one answer
        ([_at(0, 5)], Basis.ONE_SAMPLE, 1, None),
        ([_at(0, 0, total=0, key="", running=False), _at(1, 5)], Basis.ONE_SAMPLE, 1, None),
        # the count went down
        ([_at(0, 50), _at(1, 5)], Basis.ONE_SAMPLE, 1, Break.RESTART),
        ([_at(0, 50), _at(1, 5), _at(2, 15)], Basis.RATE, 2, Break.RESTART),
        ([_at(0, 5), _at(1, 4), _at(2, 5)], Basis.RATE, 2, Break.RESTART),
        # it stopped in between, though the count only grew
        ([_at(0, 5), _at(1, 9, running=False), _at(2, 15)], Basis.ONE_SAMPLE, 1, Break.RESTART),
        # another version or receiver, another number of parts
        ([_at(0, 5, key="b"), _at(1, 15)], Basis.ONE_SAMPLE, 1, Break.OTHER_IMAGE),
        ([_at(0, 5, total=199), _at(1, 15)], Basis.ONE_SAMPLE, 1, Break.OTHER_IMAGE),
        ([_at(0, 5, key="b"), _at(1, 15), _at(2, 25)], Basis.RATE, 2, Break.OTHER_IMAGE),
        # no new part
        ([_at(0, 5), _at(0.25, 5)], Basis.NO_PROGRESS, 2, None),
        ([_at(0, 5), _at(0.5, 5)], Basis.STALLED, 2, None),
        ([_at(0, 5), _at(1, 15), _at(1.5, 15)], Basis.STALLED, 3, None),
        ([_at(0, 5), _at(1, 15), _at(1.4, 15)], Basis.RATE, 3, None),
        # pasted within a minute
        ([_at(0, 5), _at(59 / HOUR, 15)], Basis.TOO_CLOSE, 2, None),
        ([_at(0, 5), _at(0, 15)], Basis.TOO_CLOSE, 2, None),
        ([_at(0, 5), _at(60 / HOUR, 15)], Basis.RATE, 2, None),
        # all there, or over
        ([_at(0, 5), _at(1, 200)], Basis.ALL_PARTS, 2, None),
        ([_at(0, 5), _at(1, 200, running=False)], Basis.NOT_RUNNING, 1, None),
    ],
)
def test_what_each_row_of_answers_allows(
    samples: list[Sample], basis: Basis, count: int, cut: Break | None
) -> None:
    found = _found(*samples)

    assert (found.basis, found.samples, found.cut_off_by) == (basis, count, cut)
    assert (found.per_hour is None) is (basis is not Basis.RATE)
    assert (found.seconds_left is None) is (basis is not Basis.RATE)


def test_a_restart_does_not_change_the_rate_of_what_came_after() -> None:
    assert _found(_at(0, 100), _at(1, 5), _at(2, 15)).per_hour == pytest.approx(10.0)


@pytest.mark.parametrize(("hours", "is_wide"), [(6.0, False), (6.01, True)])
def test_answers_far_apart_are_told(hours: float, is_wide: bool) -> None:
    found = _found(_at(0, 20), _at(hours, 60), _at(hours + 1, 70))

    assert found.has_wide_gap is is_wide
    text = estimate_text(found, age=0.0, ask=ASK)
    assert ("a pause or a new start between them would not show" in text) is is_wide
    assert ("apart)" in speed_text(found)) is is_wide


def test_a_long_row_without_a_wide_gap_is_not_called_one() -> None:
    assert not _found(*(_at(5 * n, 10 * n) for n in range(5))).has_wide_gap


@pytest.mark.parametrize(
    ("per_hour", "left", "total", "wait"),
    [
        (None, None, 200, HOUR),
        (10.0, 14 * HOUR, 200, 2 * HOUR),  # a tenth of 20 h
        (10.0, HOUR, 200, HOUR),  # what is left
        (10.0, 60.0, 200, MIN_WAIT_SECONDS),
        (1000.0, 600.0, 200, MIN_WAIT_SECONDS),
        (1.0, 150 * HOUR, 200, GAP_SECONDS),
    ],
)
def test_the_wait_suggested_has_a_floor_and_a_ceiling(
    per_hour: float | None, left: float | None, total: int, wait: float
) -> None:
    assert ask_again_after(per_hour, left, total) == pytest.approx(wait)
    assert MIN_WAIT_SECONDS == 15 * 60


def test_the_wait_counts_from_the_answer() -> None:
    found = _found(_at(0, 20), _at(4, 60))

    assert ask_again_text(found, 0.0) == "Ask again in about 2 h"
    assert ask_again_text(found, HOUR) == "Ask again in about 1 h"
    assert ask_again_text(found, 2 * HOUR) == "Ask again"
    assert ask_again_text(None, 0.0) == "Ask again in about 1 h"


@pytest.mark.parametrize(
    ("done", "total", "share"),
    [(0, 277, 0), (100, 277, 36), (276, 277, 99), (277, 277, 100), (0, 0, 0)],
)
def test_a_share_is_never_rounded_up(done: int, total: int, share: int) -> None:
    assert percent(done, total) == share


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0, "1 min"),
        (100, "2 min"),
        (599, "10 min"),
        (43 * 60, "45 min"),
        (58 * 60, "1 h"),
        (90 * 60, "90 min"),
        (119 * 60, "2 h"),
        (2 * HOUR, "2 h"),
        (71 * HOUR, "71 h"),
        (72 * HOUR, "3 days"),
        (10 * 24 * HOUR, "10 days"),
    ],
)
def test_a_time_is_rounded_to_what_it_is_worth(seconds: float, text: str) -> None:
    assert span_text(seconds) == text


@pytest.mark.parametrize(
    ("rate", "text"),
    [(0.04, "under 0.1"), (0.1, "0.1"), (9.34, "9.3"), (9.96, "10"), (10.0, "10"), (81.6, "82")],
)
def test_a_rate_in_words(rate: float, text: str) -> None:
    assert rate_text(rate) == f"{text} parts per hour"


def test_the_full_text_with_an_estimate() -> None:
    text = estimate_text(_found(_at(0, 50), _at(1, 20), _at(5, 60)), age=1200.0, ask=ASK)

    assert text == (
        "About 14 h left at the newest answer, 20 min ago, at 10 parts per hour: by 2 answers over "
        "4 h. Older answers do not count: the transfer stopped or its count went back."
    )


@pytest.mark.parametrize(
    ("samples", "said"),
    [
        ([_at(0, 5)], "a rate needs a second answer"),
        ([_at(0, 5, key="b"), _at(1, 5)], "about another image or transfer"),
        ([_at(0, 5), _at(0, 9)], "within a minute"),
        ([_at(0, 5), _at(0.25, 5)], "no new part in the 15 min between the 2 answers"),
        ([_at(0, 5), _at(2, 5)], "no new part in the last 2 h"),
    ],
)
def test_the_full_text_without_one_says_why_and_how_to_get_one(
    samples: list[Sample], said: str
) -> None:
    text = estimate_text(_found(*samples), age=0.0, ask=ASK)

    assert text.startswith("No estimate: ")
    assert said in text
    assert text.endswith(f"Ask again in about 1 h: `{ASK}`.")


def test_nothing_is_estimated_of_a_transfer_that_is_over() -> None:
    over, whole = _found(_at(0, 5, running=False)), _found(_at(0, 200))

    assert (estimate_text(over, age=0.0, ask=ASK), speed_text(over)) == ("", "")
    assert "checks the image next" in estimate_text(whole, age=0.0, ask=ASK)
    assert speed_text(whole) == ""


def test_the_short_text() -> None:
    assert speed_text(None) == ""
    assert speed_text(_found(_at(0, 5))) == ""
    assert speed_text(_found(_at(0, 20), _at(4, 60))) == ", about 14 h more at 10 parts per hour"
    stalled = speed_text(_found(_at(0, 5), _at(2, 5)))
    assert stalled == ", no new part in 2 h: it may have stalled"
    assert STALL_SECONDS == 1800
