"""The shared staleness rule for stored region key data, and the catch-up window bound."""

from __future__ import annotations

import pytest

from meshprovision.health.history import DAY_SECONDS, HOUR_SECONDS, floor_hour
from meshprovision.health.packets import FUTURE_SKEW_SECONDS
from meshprovision.network.freshness import (
    CATCHUP_MAX_SPAN_SECONDS,
    KEY_DATA_MAX_AGE_SECONDS,
    RegionAge,
    age_text,
    catchup_since,
    is_stale,
    region_ages,
)
from tests.unit.network_fixtures import NOW

pytestmark = pytest.mark.unit


def test_the_limits_are_a_week_and_a_day() -> None:
    assert KEY_DATA_MAX_AGE_SECONDS == 7 * DAY_SECONDS
    assert CATCHUP_MAX_SPAN_SECONDS == 24 * HOUR_SECONDS


def test_never_fetched_is_stale() -> None:
    assert is_stale(None, now=NOW)


def test_exactly_a_week_old_is_not_stale() -> None:
    assert not is_stale(NOW - KEY_DATA_MAX_AGE_SECONDS, now=NOW)


def test_a_week_and_a_second_old_is_stale() -> None:
    assert is_stale(NOW - KEY_DATA_MAX_AGE_SECONDS - 1, now=NOW)


def test_a_fresh_fetch_is_not_stale() -> None:
    assert not is_stale(NOW - 60, now=NOW)


def test_a_fetch_dated_beyond_the_clock_skew_is_stale() -> None:
    assert is_stale(NOW + FUTURE_SKEW_SECONDS + 1, now=NOW)


def test_a_fetch_dated_just_inside_the_clock_skew_is_not_stale() -> None:
    assert not is_stale(NOW + FUTURE_SKEW_SECONDS, now=NOW)


def test_max_age_is_a_parameter() -> None:
    assert is_stale(NOW - 61, now=NOW, max_age=60)
    assert not is_stale(NOW - 60, now=NOW, max_age=60)


def test_a_future_fetch_inside_the_skew_is_fresh_even_for_a_short_max_age() -> None:
    max_age = FUTURE_SKEW_SECONDS // 5

    assert not is_stale(NOW + 2 * max_age, now=NOW, max_age=max_age)


def test_region_ages_keeps_the_order_and_marks_the_stale_ones() -> None:
    ages = region_ages({"PL": NOW - 8 * DAY_SECONDS, "DE": NOW - 60, "CZ": None}, now=NOW)

    assert ages == (
        RegionAge("PL", NOW - 8 * DAY_SECONDS, stale=True),
        RegionAge("DE", NOW - 60, stale=False),
        RegionAge("CZ", None, stale=True),
    )


def test_catchup_since_is_none_for_a_first_fetch() -> None:
    assert catchup_since(None, now=NOW) is None


def test_catchup_since_within_a_day_is_the_previous_fetch_hour() -> None:
    previous = NOW - 5 * HOUR_SECONDS

    assert catchup_since(previous, now=NOW) == floor_hour(previous)


def test_catchup_since_exactly_a_day_back_is_unchanged() -> None:
    previous = NOW - CATCHUP_MAX_SPAN_SECONDS

    assert catchup_since(previous, now=NOW) == floor_hour(previous)


def test_catchup_since_after_three_weeks_is_clamped_to_the_last_day() -> None:
    assert catchup_since(NOW - 21 * DAY_SECONDS, now=NOW) == floor_hour(
        NOW - CATCHUP_MAX_SPAN_SECONDS
    )


def test_catchup_since_from_the_future_is_now() -> None:
    assert catchup_since(NOW + 3600, now=NOW) == floor_hour(NOW)


@pytest.mark.parametrize(
    ("fetched_at", "text"),
    [
        (None, "never fetched"),
        (NOW - 60, "less than 1 h old"),
        (NOW - 3 * HOUR_SECONDS - 5, "3 h old"),
        (NOW - DAY_SECONDS - 5, "1 day old"),
        (NOW - 9 * DAY_SECONDS - 5, "9 days old"),
        (NOW + FUTURE_SKEW_SECONDS + 1, "dated in the future"),
    ],
)
def test_age_text(fetched_at: float | None, text: str) -> None:
    assert age_text(fetched_at, now=NOW) == text


@pytest.mark.parametrize(
    ("fetched_at", "text"),
    [
        (NOW + FUTURE_SKEW_SECONDS, "less than 1 h old"),
        (NOW + 60, "less than 1 h old"),
        (NOW - HOUR_SECONDS + 1, "less than 1 h old"),
        (NOW - HOUR_SECONDS, "1 h old"),
        (NOW - DAY_SECONDS, "1 day old"),
        (NOW - 13 * HOUR_SECONDS, "13 h old"),
        (NOW - 3 * HOUR_SECONDS - 40 * 60, "3 h old"),
        (NOW - 1.6 * DAY_SECONDS, "1 day old"),
    ],
    ids=[
        "at-the-skew-allowance",
        "a-minute-ahead",
        "a-second-short-of-an-hour",
        "exactly-an-hour",
        "exactly-a-day",
        "past-half-a-day",
        "hours-round-down",
        "days-round-down",
    ],
)
def test_age_text_edges(fetched_at: float, text: str) -> None:
    assert age_text(fetched_at, now=NOW) == text
