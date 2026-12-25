"""``RegionRefresher`` and region selection: the request budget, incremental fetches, outages."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import respx

from meshprovision.cache.http import DEFAULT_MAX_RETRIES, CachedHTTPClient
from meshprovision.datasources.lorastats import LORASTATS_BASE_URL
from meshprovision.datasources.lorastats_region import LorastatsRegionFeed
from meshprovision.datasources.models import NodeObservation
from meshprovision.db import locking
from meshprovision.errors import (
    DataSourceError,
    HttpError,
    InvalidResponseError,
    RateLimitError,
    ResponseTooLargeError,
    SettingsError,
)
from meshprovision.health.history import HOUR_SECONDS, floor_hour
from meshprovision.health.refresh import SINCE_MARGIN_SECONDS
from meshprovision.network import store as store_module
from meshprovision.network.freshness import KEY_DATA_MAX_AGE_SECONDS
from meshprovision.network.keystore import KEYS_FILENAME, KeyStore
from meshprovision.network.refresh import (
    NETWORK_DEFAULT_MAX_REGIONS,
    NETWORK_FORCED_REFRESH_INTERVAL_SECONDS,
    NETWORK_REFRESH_INTERVAL_SECONDS,
    NetworkRefresh,
    RegionFailure,
    RegionRefresher,
    select_regions,
)
from meshprovision.network.render_common import refresh_json, refresh_lines
from meshprovision.network.store import (
    FETCH_LOCK_FILENAME,
    RegionState,
    RegionStore,
    region_dirname,
)
from meshprovision.nodeid import NodeId
from tests.unit.network_fixtures import NOW, T0, node_info, packet, row

pytestmark = pytest.mark.unit

_MAX_FEED_CALLS = 100
"""Far more requests than any test makes; past it a retry loop never ends."""

_O = "ab446357"
_NODE = NodeObservation(
    node_id=NodeId.from_hex("c464e761"),
    source="lorastats",
    observed_at=datetime.fromtimestamp(NOW, tz=UTC),
)


@dataclass
class _Feed:
    """A stand-in for ``LorastatsRegionFeed`` that records every request."""

    rows: list[Any] = field(default_factory=lambda: [row(packet(0xAB446357, 1))])
    fail_for: dict[tuple[str, str], Exception] = field(default_factory=dict)
    calls: list[tuple[str, str, float | None]] = field(default_factory=list)

    def _check(self, kind: str, region: str, since: float | None) -> None:
        assert len(self.calls) < _MAX_FEED_CALLS, "the refresher keeps asking"
        self.calls.append((kind, region, since))
        error = self.fail_for.get((kind, region))
        if error is not None:
            raise error

    def raw(self, region: str, *, since: float | None) -> list[Any]:
        self._check("raw", region, since)
        return self.rows

    def nodes(self, region: str) -> tuple[NodeObservation, ...]:
        self._check("nodes", region, None)
        return (_NODE,)


def _setup(
    tmp_path: Path,
    *,
    force: bool = False,
    max_age: float | None = None,
    node_lists: bool = True,
) -> tuple[RegionRefresher, _Feed, RegionStore, list[float]]:
    now = [NOW]
    store = RegionStore(tmp_path / "network", clock=lambda: now[0])
    feed = _Feed()
    refresher = RegionRefresher(
        store,
        cast("LorastatsRegionFeed", feed),
        keys=KeyStore(tmp_path / "network", clock=lambda: now[0]),
        known_bad=frozenset(),
        force=force,
        max_age=max_age,
        node_lists=node_lists,
        clock=lambda: now[0],
    )
    return refresher, feed, store, now


def test_a_first_refresh_asks_for_everything_and_stores_it(tmp_path: Path) -> None:
    refresher, feed, store, _ = _setup(tmp_path)
    feed.rows = [*feed.rows, "not a row"]

    outcome = refresher.refresh(["Zachód"])

    assert feed.calls == [("raw", "Zachód", None), ("nodes", "Zachód", None)]
    assert outcome == NetworkRefresh(
        refreshed=("Zachód",), nodes={"Zachód": (_NODE,)}, skipped_rows=1
    )
    assert store.state("Zachód") == RegionState(fetched_at=NOW)
    hours = store.load("Zachód", start=0)
    assert [bucket.hour for bucket in hours] == [floor_hour(T0), floor_hour(NOW)]
    assert hours[0].traffic.packets == {_O: 1}


def test_key_data_that_cannot_be_written_leaves_the_fetch_unrecorded(tmp_path: Path) -> None:
    refresher, feed, store, now = _setup(tmp_path, node_lists=False)
    port, payload = node_info(0xAB446357, bytes(range(1, 33)))
    feed.rows = [row(packet(0xAB446357, 7, port=port, payload=payload))]
    # A directory in place of keys.json stands in for a full disk.
    (tmp_path / "network" / region_dirname("PL") / KEYS_FILENAME).mkdir(parents=True)

    outcome = refresher.refresh(["PL"])

    assert outcome.refreshed == ()
    (failure,) = outcome.failures
    assert failure.region == "PL"
    assert "key data" in failure.message
    assert "not recorded" in failure.message
    assert failure.hint is not None
    assert store.state("PL") == RegionState()
    assert store.load("PL", start=0) == ()
    now[0] += 60
    refresher.refresh(["PL"])
    assert feed.calls == [("raw", "PL", None), ("raw", "PL", None)]


def test_within_the_interval_only_the_node_list_is_asked(tmp_path: Path) -> None:
    refresher, feed, _, now = _setup(tmp_path)
    refresher.refresh(["Zachód"])
    feed.calls.clear()
    now[0] = NOW + NETWORK_REFRESH_INTERVAL_SECONDS - 1

    outcome = refresher.refresh(["Zachód"])

    assert feed.calls == [("nodes", "Zachód", None)]
    assert outcome.refreshed == ()


def test_after_the_interval_it_asks_from_an_hour_before_the_previous_fetchs_hour(
    tmp_path: Path,
) -> None:
    refresher, feed, store, now = _setup(tmp_path)
    refresher.refresh(["Zachód"])
    feed.calls.clear()
    now[0] = NOW + NETWORK_REFRESH_INTERVAL_SECONDS
    margin = [row(packet(0xAB446357, n), time=floor_hour(NOW) - 30) for n in (3, 4)]
    feed.rows = [*margin, row(packet(0xAB446357, 2), time=NOW + 60)]

    refresher.refresh(["Zachód"])

    assert feed.calls[0] == ("raw", "Zachód", floor_hour(NOW) - HOUR_SECONDS)
    hours = {bucket.hour: bucket.traffic for bucket in store.load("Zachód", start=0)}
    assert hours[floor_hour(T0)].packets == {_O: 1}
    assert hours[floor_hour(NOW)].packets == {_O: 1}


def test_a_refresh_replaces_the_hours_it_asked_for(tmp_path: Path) -> None:
    refresher, feed, store, now = _setup(tmp_path)
    feed.rows = [row(packet(0xAB446357, n), time=NOW + 10) for n in (1, 2)]
    refresher.refresh(["Zachód"])
    now[0] = NOW + NETWORK_REFRESH_INTERVAL_SECONDS

    refresher.refresh(["Zachód"])

    (hour,) = store.load("Zachód", start=NOW)
    assert hour.hour == floor_hour(NOW)
    assert hour.traffic.packets == {_O: 2}
    assert hour.traffic.direct[_O]["bbad0594"].receptions == 2


@pytest.mark.parametrize(
    ("force", "elapsed", "asked"),
    [
        (False, NETWORK_REFRESH_INTERVAL_SECONDS - 1, False),
        (False, NETWORK_REFRESH_INTERVAL_SECONDS, True),
        (True, NETWORK_FORCED_REFRESH_INTERVAL_SECONDS - 1, False),
        (True, NETWORK_FORCED_REFRESH_INTERVAL_SECONDS, True),
    ],
)
def test_the_interval_and_the_forced_interval(
    tmp_path: Path, force: bool, elapsed: float, asked: bool
) -> None:
    refresher, feed, _, now = _setup(tmp_path, force=force)
    refresher.refresh(["Zachód"])
    feed.calls.clear()
    now[0] = NOW + elapsed

    refresher.refresh(["Zachód"])

    assert ("raw" in {call[0] for call in feed.calls}) is asked


def test_a_fetch_stored_in_the_future_does_not_block_and_is_not_asked_from(
    tmp_path: Path,
) -> None:
    refresher, feed, store, _ = _setup(tmp_path)
    store.update("Zachód", [], fetched_at=NOW + 2 * HOUR_SECONDS)

    refresher.refresh(["Zachód"])

    assert feed.calls[0] == ("raw", "Zachód", floor_hour(NOW) - HOUR_SECONDS)


def test_a_fetch_stored_a_year_ahead_is_replaced_so_the_interval_holds_again(
    tmp_path: Path,
) -> None:
    refresher, feed, store, now = _setup(tmp_path)
    store.update("Zachód", [], fetched_at=NOW + 365 * 24 * HOUR_SECONDS)
    refresher.refresh(["Zachód"])
    feed.calls.clear()
    now[0] = NOW + NETWORK_FORCED_REFRESH_INTERVAL_SECONDS

    refresher.refresh(["Zachód"])

    assert store.state("Zachód").fetched_at == NOW
    assert feed.calls == [("nodes", "Zachód", None)]


def test_a_fetch_just_inside_the_future_skew_counts(tmp_path: Path) -> None:
    refresher, feed, store, _ = _setup(tmp_path)
    store.update("Zachód", [], fetched_at=NOW + 300)

    refresher.refresh(["Zachód"])

    assert feed.calls == [("nodes", "Zachód", None)]


def _transport_error() -> HttpError:
    try:
        raise HttpError("unreachable", url="u") from httpx.ConnectError("refused")
    except HttpError as exc:
        return exc


_DOWN = [
    pytest.param(HttpError("503", url="u", status_code=503, hint="later"), id="503"),
    pytest.param(_transport_error(), id="transport"),
    pytest.param(RateLimitError("slow", url="u", status_code=429), id="429"),
]
_ONE_ANSWER = [
    pytest.param(HttpError("gone", url="u", status_code=404, hint="h"), id="404"),
    pytest.param(InvalidResponseError("html", url="u", status_code=200), id="invalid"),
    pytest.param(HttpError("too large", url="u"), id="too-large"),
    pytest.param(DataSourceError("odd"), id="other"),
]


@pytest.mark.parametrize("error", _DOWN)
def test_lorastats_failing_for_one_region_stops_the_refresh(
    tmp_path: Path, error: DataSourceError
) -> None:
    refresher, feed, store, _ = _setup(tmp_path)
    feed.fail_for[("raw", "A")] = error

    outcome = refresher.refresh(["A", "B"])

    assert feed.calls == [("raw", "A", None)]
    not_asked = f"not asked: lorastats failed for A ({error.message})"
    assert outcome == NetworkRefresh(
        failures=(
            RegionFailure("A", error.message, error.hint),
            RegionFailure("A", not_asked),
            RegionFailure("B", not_asked),
            RegionFailure("B", not_asked),
        )
    )
    assert store.state("B") == RegionState()


@pytest.mark.parametrize("error", _ONE_ANSWER)
def test_a_failed_answer_is_reported_and_the_others_still_asked(
    tmp_path: Path, error: DataSourceError
) -> None:
    refresher, feed, store, _ = _setup(tmp_path)
    feed.fail_for[("raw", "A")] = error

    outcome = refresher.refresh(["A", "B"])

    assert [call[:2] for call in feed.calls] == [
        ("raw", "A"),
        ("nodes", "A"),
        ("raw", "B"),
        ("nodes", "B"),
    ]
    assert outcome.failures == (RegionFailure("A", error.message, error.hint),)
    assert outcome.refreshed == ("B",)
    assert store.state("A") == RegionState()


@respx.mock
def test_a_503_storm_costs_one_request_and_its_retries(tmp_path: Path) -> None:
    route = respx.get(url__startswith=f"{LORASTATS_BASE_URL}/API/").mock(
        return_value=httpx.Response(503)
    )
    slept: list[float] = []
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)", sleep=slept.append
    )
    refresher = RegionRefresher(
        RegionStore(tmp_path / "network"),
        LorastatsRegionFeed(client),
        keys=KeyStore(tmp_path / "network"),
        known_bad=frozenset(),
    )

    outcome = refresher.refresh(["A", "B", "C"])

    assert route.call_count == DEFAULT_MAX_RETRIES + 1
    assert len(slept) == DEFAULT_MAX_RETRIES
    assert len(outcome.failures) == 6


def test_a_failed_node_list_is_reported_and_its_region_left_without_one(
    tmp_path: Path,
) -> None:
    refresher, feed, _, _ = _setup(tmp_path)
    feed.fail_for[("nodes", "A")] = HttpError("gone", url="u", status_code=404)

    outcome = refresher.refresh(["A", "B"])

    assert outcome.refreshed == ("A", "B")
    assert dict(outcome.nodes) == {"B": (_NODE,)}
    assert outcome.failures == (RegionFailure("A", "gone"),)


def test_an_outage_on_the_node_list_stops_the_next_region(tmp_path: Path) -> None:
    refresher, feed, _, _ = _setup(tmp_path)
    feed.fail_for[("nodes", "A")] = RateLimitError("slow", url="u", status_code=429)

    outcome = refresher.refresh(["A", "B"])

    assert [call[:2] for call in feed.calls] == [("raw", "A"), ("nodes", "A")]
    assert outcome.refreshed == ("A",)
    assert len(outcome.failures) == 3


def test_selected_regions_are_validated_and_deduplicated() -> None:
    assert select_regions(["PL", " Zachód", "PL"], [None]) == ("PL", "Zachód")


@pytest.mark.parametrize("asked", [["../Nodes"], [str(n) for n in range(17)]])
def test_a_bad_region_list_is_refused(asked: list[str]) -> None:
    with pytest.raises(SettingsError):
        select_regions(asked, ["PL"])


def test_without_regions_asked_our_nodes_regions_are_used_busiest_first() -> None:
    fleet = ["B", None, "A", "A", "C", "B", "A", "D", "E", "../x", "Zachód"]

    assert select_regions([], fleet) == ("A", "B", "C", "D")
    assert NETWORK_DEFAULT_MAX_REGIONS == 4


def test_regions_are_ordered_by_nodes_not_by_name_and_a_tie_keeps_the_first_seen() -> None:
    assert select_regions([], ["B", "Z", "A", "Z"]) == ("Z", "B", "A")
    assert select_regions([], ["Z", "A"]) == ("Z", "A")


def test_without_any_region_known_the_hint_says_how_to_get_one() -> None:
    with pytest.raises(SettingsError) as error:
        select_regions([], [None, "../x"])

    assert error.value.hint is not None
    assert "--region" in error.value.hint


def test_without_active_nodes_the_error_says_so_instead_of_sending_to_status() -> None:
    with pytest.raises(SettingsError, match=r"^There are no active nodes in the database") as error:
        select_regions([], iter(()))

    assert error.value.hint == "Adopt or provision a node first, or pass --region."


def test_active_nodes_without_a_known_region_still_point_at_status() -> None:
    with pytest.raises(SettingsError, match=r"^No lorastats region is known") as error:
        select_regions([], iter([None]))

    assert error.value.hint is not None
    assert "`mesh status`" in error.value.hint


def _too_large() -> ResponseTooLargeError:
    return ResponseTooLargeError("the response body is larger than 5 bytes", url="u")


def test_a_first_refresh_too_large_for_everything_asks_for_the_last_day(tmp_path: Path) -> None:
    refresher, feed, store, _ = _setup(tmp_path)
    answers: list[object] = [_too_large(), feed.rows]

    def raw(region: str, *, since: float | None) -> list[Any]:
        feed.calls.append(("raw", region, since))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return cast("list[Any]", answer)

    feed.raw = raw  # type: ignore[method-assign]

    outcome = refresher.refresh(["Zachód"])

    asked = [since for kind, _, since in feed.calls if kind == "raw"]
    assert asked[0] is None
    assert asked[1] == floor_hour(NOW - 24 * HOUR_SECONDS) - HOUR_SECONDS
    assert outcome.failures == ()
    assert store.state("Zachód") == RegionState(fetched_at=NOW)


@pytest.mark.parametrize("days_ago", [1.25, 2.5, 7, 60])
def test_a_long_window_asks_only_the_last_day_and_halves_it_when_too_large(
    tmp_path: Path, days_ago: float
) -> None:
    refresher, feed, _store, now = _setup(tmp_path)
    refresher.refresh(["Zachód"])
    now[0] = NOW + days_ago * 24 * HOUR_SECONDS
    feed.calls.clear()
    feed.fail_for[("raw", "Zachód")] = _too_large()

    refresher.refresh(["Zachód"])

    asked = [since for kind, _, since in feed.calls if kind == "raw"]
    # The gap beyond a day is clamped up front (lorastats keeps about a
    # day), so no answer streams the whole gap up to the size cap first.
    assert asked == [
        now[0] - hours * HOUR_SECONDS - SINCE_MARGIN_SECONDS for hours in (24, 12, 6, 3)
    ]


def test_a_catch_up_after_weeks_asks_from_the_hour_a_day_ago(tmp_path: Path) -> None:
    refresher, feed, _store, now = _setup(tmp_path)
    refresher.refresh(["Zachód"])
    now[0] = NOW + 21 * 24 * HOUR_SECONDS + 1234
    feed.calls.clear()

    refresher.refresh(["Zachód"])

    asked = [since for kind, _, since in feed.calls if kind == "raw"]
    assert asked == [floor_hour(now[0] - 24 * HOUR_SECONDS) - SINCE_MARGIN_SECONDS]


@pytest.mark.parametrize(
    ("age", "asked"),
    [
        (None, True),
        (6 * 24 * HOUR_SECONDS, False),
        (KEY_DATA_MAX_AGE_SECONDS, False),
        (8 * 24 * HOUR_SECONDS, True),
    ],
)
def test_with_a_max_age_only_stale_regions_are_fetched(
    tmp_path: Path, age: float | None, asked: bool
) -> None:
    refresher, feed, store, _ = _setup(tmp_path, max_age=KEY_DATA_MAX_AGE_SECONDS)
    if age is not None:
        store.update("Zachód", [], fetched_at=NOW - age)

    outcome = refresher.refresh(["Zachód"])

    assert ("raw" in {call[0] for call in feed.calls}) is asked
    assert outcome.refreshed == (("Zachód",) if asked else ())


def test_a_max_age_ignores_the_fifteen_minute_interval(tmp_path: Path) -> None:
    refresher, feed, _, now = _setup(tmp_path, max_age=KEY_DATA_MAX_AGE_SECONDS)
    refresher.refresh(["Zachód"])
    feed.calls.clear()
    now[0] = NOW + 3 * NETWORK_REFRESH_INTERVAL_SECONDS

    refresher.refresh(["Zachód"])

    assert [call[0] for call in feed.calls] == ["nodes"]


def test_without_node_lists_no_nodes_request_is_sent(tmp_path: Path) -> None:
    refresher, feed, _, _ = _setup(tmp_path, node_lists=False)

    outcome = refresher.refresh(["A", "B"])

    assert feed.calls == [("raw", "A", None), ("raw", "B", None)]
    assert outcome.refreshed == ("A", "B")
    assert dict(outcome.nodes) == {}


def test_without_node_lists_a_fresh_region_costs_no_request(tmp_path: Path) -> None:
    refresher, feed, store, _ = _setup(tmp_path, max_age=KEY_DATA_MAX_AGE_SECONDS, node_lists=False)
    store.update("Zachód", [], fetched_at=NOW - 60)

    assert refresher.refresh(["Zachód"]) == NetworkRefresh()
    assert feed.calls == []


def test_force_and_max_age_cannot_both_be_set(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="force"):
        _setup(tmp_path, force=True, max_age=KEY_DATA_MAX_AGE_SECONDS)


def test_a_window_too_large_is_halved_until_it_is_too_short_to_try(tmp_path: Path) -> None:
    refresher, feed, store, now = _setup(tmp_path)
    refresher.refresh(["Zachód"])
    now[0] = NOW + 8.5 * HOUR_SECONDS
    feed.calls.clear()
    feed.fail_for[("raw", "Zachód")] = _too_large()

    outcome = refresher.refresh(["Zachód"])

    asked = [since for kind, _, since in feed.calls if kind == "raw"]
    # 8.5 h, then half of it from the hour before (4.25 h -> 4 h, 2.25 h
    # -> 6 h); 2.5 h left halves to 1.25 h, too short to try.
    assert asked == [NOW + hours * HOUR_SECONDS - SINCE_MARGIN_SECONDS for hours in (0, 4, 6)]
    assert [f.region for f in outcome.failures] == ["Zachód"]
    assert store.state("Zachód") == RegionState(fetched_at=NOW)


def test_a_plain_request_failure_is_not_retried_with_a_shorter_window(tmp_path: Path) -> None:
    refresher, feed, _, _ = _setup(tmp_path)
    feed.fail_for[("raw", "Zachód")] = HttpError("boom", url="u")

    outcome = refresher.refresh(["Zachód"])

    assert [call for call in feed.calls if call[0] == "raw"] == [("raw", "Zachód", None)]
    assert [f.region for f in outcome.failures] == ["Zachód"]


def test_an_unwritable_store_is_not_fetched_and_says_why(tmp_path: Path) -> None:
    """rs71 E2: without a recorded fetch every run would download the whole day again."""
    refresher, feed, store, _ = _setup(tmp_path)
    network = tmp_path / "network"
    network.mkdir()
    network.chmod(0o500)
    try:
        outcome = refresher.refresh(["Zachód"])
    finally:
        network.chmod(0o700)

    assert ("raw", "Zachód", None) not in feed.calls
    assert feed.calls == [("nodes", "Zachód", None)]
    assert outcome.refreshed == ()
    [failure] = outcome.failures
    assert failure.region == "Zachód"
    assert str(store.path_for("Zachód")) in failure.message
    assert "whole day" in failure.message
    assert not list(network.rglob("*.probe"))


def _fail_writes_of(monkeypatch: pytest.MonkeyPatch, failing: Callable[[str], bool]) -> None:
    """Make the store's writes of the files ``failing`` names fail, as on a full disk."""
    real_write_json = store_module.write_json

    def _write(path: Path, document: object, *, what: str) -> bool:
        return not failing(path.name) and real_write_json(path, document, what=what)

    monkeypatch.setattr(store_module, "write_json", _write)


def _assert_traffic_unrecorded(outcome: NetworkRefresh, store: RegionStore) -> None:
    assert outcome.refreshed == ()
    (failure,) = outcome.failures
    assert failure.region == "Zachód"
    assert "traffic data" in failure.message
    assert "not recorded" in failure.message
    assert str(store.path_for("Zachód")) in failure.message
    assert failure.hint is not None
    assert store.state("Zachód") == RegionState()


def test_a_state_file_that_cannot_be_written_is_reported_as_not_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rs72 T4: the day files and the probe are written; only state.json fails."""
    refresher, _, store, _ = _setup(tmp_path)
    _fail_writes_of(monkeypatch, lambda name: name == "state.json")

    _assert_traffic_unrecorded(refresher.refresh(["Zachód"]), store)


def test_a_day_file_that_cannot_be_written_leaves_the_fetch_unrecorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rs91 L91-2: the probe and state.json fit on a nearly full disk, the day files do not."""
    refresher, feed, store, now = _setup(tmp_path, node_lists=False)
    with monkeypatch.context() as patch:
        _fail_writes_of(patch, lambda name: name[:4].isdigit())
        _assert_traffic_unrecorded(refresher.refresh(["Zachód"]), store)
    assert store.load("Zachód", start=0) == ()

    now[0] += 60
    assert refresher.refresh(["Zachód"]).refreshed == ("Zachód",)

    # The whole window was asked for again, and is stored now.
    assert feed.calls == [("raw", "Zachód", None), ("raw", "Zachód", None)]
    assert store.load("Zachód", start=0) != ()


def test_a_writable_store_leaves_no_probe_behind(tmp_path: Path) -> None:
    refresher, _, _, _ = _setup(tmp_path)

    refresher.refresh(["Zachód"])

    assert not list((tmp_path / "network").rglob("*.probe"))


# ---------------------------------------------------------------------------
# rs78 L2: two processes never send the raw request for a region at once.
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _held_by_another_process(store: RegionStore, region: str) -> Iterator[None]:
    """Hold ``region``'s fetch lock on its own open file, as another process would."""
    assert locking.fcntl is not None
    directory = store.path_for(region)
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory / FETCH_LOCK_FILENAME, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        locking.fcntl.flock(fd, locking.fcntl.LOCK_EX | locking.fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def test_a_region_another_process_is_fetching_is_not_asked_and_says_so(tmp_path: Path) -> None:
    refresher, feed, store, _ = _setup(tmp_path)

    with _held_by_another_process(store, "Zachód"):
        outcome = refresher.refresh(["Zachód", "Gdańsk"])

    assert feed.calls == [
        ("nodes", "Zachód", None),
        ("raw", "Gdańsk", None),
        ("nodes", "Gdańsk", None),
    ]
    assert outcome.busy == ("Zachód",)
    assert outcome.refreshed == ("Gdańsk",)
    assert outcome.failures == ()
    assert store.state("Zachód") == RegionState()
    lines = [line.plain for line in refresh_lines(outcome)]
    assert lines == [
        "Zachód: another mesh process is fetching its raw packets right now; "
        "not fetched by this run."
    ]
    assert refresh_json(outcome) == {
        "refreshed": ["Gdańsk"],
        "failures": [],
        "skipped_rows": 0,
        "busy": ["Zachód"],
    }


def test_the_fetch_lock_is_held_while_asking_and_released_after(tmp_path: Path) -> None:
    refresher, feed, store, _ = _setup(tmp_path)
    seen: list[bool] = []
    real_raw = feed.raw

    def _raw(region: str, *, since: float | None) -> list[Any]:
        with store.fetch_lock(region) as busy:
            seen.append(busy)
        return real_raw(region, since=since)

    feed.raw = _raw  # type: ignore[method-assign]

    refresher.refresh(["Zachód"])

    assert seen == [True]
    with store.fetch_lock("Zachód") as busy:
        assert busy is False


def test_the_fetch_lock_is_released_when_the_request_fails(tmp_path: Path) -> None:
    refresher, feed, store, _ = _setup(tmp_path)
    feed.fail_for[("raw", "Zachód")] = HttpError("boom", url="u", status_code=404)

    outcome = refresher.refresh(["Zachód"])

    assert [f.region for f in outcome.failures] == ["Zachód"]
    with store.fetch_lock("Zachód") as busy:
        assert busy is False


def test_a_fetch_recorded_by_another_process_before_the_lock_is_not_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The due check is made again under the lock: the other process just finished."""
    refresher, feed, store, _ = _setup(tmp_path)
    real_lock = store.fetch_lock

    @contextlib.contextmanager
    def _other_process_just_fetched(region: str) -> Iterator[bool]:
        store.update(region, (), fetched_at=NOW)
        with real_lock(region) as busy:
            yield busy

    monkeypatch.setattr(store, "fetch_lock", _other_process_just_fetched)

    outcome = refresher.refresh(["Zachód"])

    assert feed.calls == [("nodes", "Zachód", None)]
    assert outcome.refreshed == ()
    assert outcome.busy == ()


def test_a_region_is_fetched_as_before_when_its_lock_cannot_be_taken(tmp_path: Path) -> None:
    refresher, feed, store, _ = _setup(tmp_path)
    (store.path_for("Zachód") / FETCH_LOCK_FILENAME).mkdir(parents=True)

    outcome = refresher.refresh(["Zachód"])

    assert ("raw", "Zachód", None) in feed.calls
    assert outcome.refreshed == ("Zachód",)
    assert outcome.busy == ()


def test_an_outage_reports_a_due_region_without_taking_its_lock(tmp_path: Path) -> None:
    refresher, feed, store, _ = _setup(tmp_path)
    feed.fail_for[("raw", "Zachód")] = HttpError("down", url="u", status_code=503)

    with _held_by_another_process(store, "Gdańsk"):
        outcome = refresher.refresh(["Zachód", "Gdańsk"])

    assert outcome.busy == ()
    assert {f.region for f in outcome.failures} == {"Zachód", "Gdańsk"}


def test_a_busy_region_name_is_made_terminal_safe() -> None:
    """r79 tests: the busy line printed the region name as lorastats gave it."""
    lines = [line.plain for line in refresh_lines(NetworkRefresh(busy=("Ev\x1b[31mil",)))]

    assert lines == [
        "Ev\\x1b[31mil: another mesh process is fetching its raw packets right now; "
        "not fetched by this run."
    ]
