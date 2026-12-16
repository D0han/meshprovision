"""``load_key_data``: the stored key data, refreshed when more than a week old; never raises."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest

from meshprovision.cache.http import CachedHTTPClient
from meshprovision.datasources.lorastats_region import LorastatsRegionFeed
from meshprovision.datasources.models import NodeObservation
from meshprovision.datasources.region_memo import RegionMemo
from meshprovision.db import locking
from meshprovision.errors import HttpError, MissingContactError, SettingsError
from meshprovision.health.history import DAY_SECONDS, HOUR_SECONDS, floor_hour
from meshprovision.network import keydata as keydata_module
from meshprovision.network.freshness import RegionAge
from meshprovision.network.keydata import KeyData, load_key_data
from meshprovision.network.keys import KeySeen
from meshprovision.network.keystore import KEYS_FILENAME, KeyStore
from meshprovision.network.refresh import NetworkRefresh
from meshprovision.network.store import FETCH_LOCK_FILENAME, RegionStore, region_dirname
from meshprovision.nodeid import NodeId
from tests.unit.network_fixtures import NOW, node_info, packet, row

pytestmark = pytest.mark.unit

_OURS = NodeId.from_hex("d0000a01")
_SEEN = KeySeen("b0000001", "sha256:" + "1" * 16, NOW - 7200, NOW - 3600, (floor_hour(NOW),))


@dataclass
class _Feed:
    """A stand-in for ``LorastatsRegionFeed`` that records every request."""

    fail: Exception | None = None
    keys: bool = False
    calls: list[tuple[str, str, float | None]] = field(default_factory=list)

    def raw(self, region: str, *, since: float | None) -> list[Any]:
        self.calls.append(("raw", region, since))
        if self.fail is not None:
            raise self.fail
        if self.keys:
            port, payload = node_info(0xAB446357, bytes(range(1, 33)))
            return [row(packet(0xAB446357, 7, port=port, payload=payload))]
        return [row(packet(0xAB446357, 1))]

    def nodes(self, region: str) -> tuple[NodeObservation, ...]:
        self.calls.append(("nodes", region, None))
        return ()


@dataclass
class _Env:
    directory: Path
    memo: RegionMemo
    feed: _Feed
    built: list[int]
    announced: list[tuple[RegionAge, ...]]

    def store(self) -> RegionStore:
        return RegionStore(self.directory, clock=lambda: NOW)

    def seed(self, region: str, *, age: float | None, seen: tuple[KeySeen, ...] = ()) -> None:
        if age is not None:
            self.store().update(region, [], fetched_at=NOW - age)
        KeyStore(self.directory, clock=lambda: NOW).update(region, seen)

    def client(self) -> contextlib.AbstractContextManager[CachedHTTPClient]:
        self.built.append(1)
        return contextlib.nullcontext(cast("CachedHTTPClient", object()))

    def load(
        self,
        *,
        fetch: bool = True,
        client: Callable[[], contextlib.AbstractContextManager[CachedHTTPClient]] | None = None,
        use_client: bool = True,
        fleet: tuple[NodeId, ...] = (_OURS,),
    ) -> KeyData:
        return load_key_data(
            self.directory,
            fleet=fleet,
            memo=self.memo,
            fetch=fetch,
            client=(client or self.client) if use_client else None,
            known_bad=frozenset(),
            clock=lambda: NOW,
            feed=lambda _client: cast("LorastatsRegionFeed", self.feed),
            announce=self.announced.append,
        )


@pytest.fixture
def env(tmp_path: Path) -> _Env:
    memo = RegionMemo(tmp_path / "memo.json", clock=lambda: NOW)
    memo.remember(_OURS, "PL")
    return _Env(tmp_path / "network", memo, _Feed(), [], [])


def test_a_fresh_store_asks_nothing(env: _Env) -> None:
    env.seed("PL", age=2 * DAY_SECONDS, seen=(_SEEN,))

    data = env.load()

    assert env.feed.calls == []
    assert env.built == []
    assert data.refresh is None
    assert data.notes == ()
    assert data.seen == {"PL": (_SEEN,)}
    assert data.ages == (RegionAge("PL", NOW - 2 * DAY_SECONDS, stale=False),)
    assert env.announced == []


def test_a_stale_store_is_fetched_once_without_a_node_list(env: _Env) -> None:
    env.seed("PL", age=9 * DAY_SECONDS, seen=(_SEEN,))

    data = env.load()

    assert env.feed.calls == [
        ("raw", "PL", floor_hour(NOW - 24 * HOUR_SECONDS) - HOUR_SECONDS),
    ]
    assert data.refresh is not None
    assert data.refresh.refreshed == ("PL",)
    assert data.notes == ()
    assert data.ages == (RegionAge("PL", NOW, stale=False),)
    assert env.announced == [(RegionAge("PL", NOW - 9 * DAY_SECONDS, stale=True),)]


def test_a_never_fetched_region_is_fetched(env: _Env) -> None:
    data = env.load()

    assert env.feed.calls == [("raw", "PL", None)]
    assert data.ages == (RegionAge("PL", NOW, stale=False),)


def test_without_fetching_a_stale_region_gets_a_note_and_no_request(env: _Env) -> None:
    env.seed("PL", age=9 * DAY_SECONDS, seen=(_SEEN,))

    data = env.load(fetch=False)

    assert env.feed.calls == []
    assert env.built == []
    assert data.notes == (
        "PL key data is 9 days old (--no-fetch); a clone heard since then is not seen",
    )
    assert data.seen == {"PL": (_SEEN,)}


def test_without_a_client_a_stale_region_gets_a_note(env: _Env) -> None:
    data = env.load(use_client=False)

    assert env.feed.calls == []
    assert data.notes == (
        "PL key data is never fetched (not fetched); a clone heard since then is not seen",
    )


def test_an_outage_keeps_the_stored_data_and_says_so(env: _Env) -> None:
    env.seed("PL", age=9 * DAY_SECONDS, seen=(_SEEN,))
    env.feed.fail = HttpError("lorastats.pl answered 503", url="u", status_code=503)

    data = env.load()

    assert data.seen == {"PL": (_SEEN,)}
    assert data.notes == (
        "PL: key data not refreshed: lorastats.pl answered 503",
        "PL key data is 9 days old (fetch failed); a clone heard since then is not seen",
    )


def test_key_data_that_cannot_be_recorded_is_a_note_and_the_region_stays_stale(
    env: _Env,
) -> None:
    env.seed("PL", age=9 * DAY_SECONDS)
    env.feed.keys = True
    # A directory in place of keys.json stands in for a full disk.
    (env.directory / region_dirname("PL") / KEYS_FILENAME).mkdir(parents=True)

    data = env.load()

    assert data.ages == (RegionAge("PL", NOW - 9 * DAY_SECONDS, stale=True),)
    assert len(data.notes) == 2
    assert data.notes[0].startswith("PL: key data not refreshed: ")
    assert "not recorded" in data.notes[0]
    assert data.notes[1] == (
        "PL key data is 9 days old (fetch failed); a clone heard since then is not seen"
    )
    env.load()
    assert [call[0] for call in env.feed.calls] == ["raw", "raw"]


def test_a_missing_contact_is_a_note_and_no_request(env: _Env) -> None:
    def client() -> contextlib.AbstractContextManager[CachedHTTPClient]:
        raise MissingContactError

    data = env.load(client=client)

    assert env.feed.calls == []
    assert data.notes == (
        "MESHPROVISION_CONTACT is not set: key data not refreshed",
        "PL key data is never fetched (no contact); a clone heard since then is not seen",
    )


def test_an_untrusted_cache_is_a_note(env: _Env) -> None:
    def client() -> contextlib.AbstractContextManager[CachedHTTPClient]:
        raise SettingsError("The cache directory is writable by others.")

    data = env.load(client=client)

    assert data.notes[0] == ("key data not refreshed: The cache directory is writable by others.")


def test_an_unexpected_failure_is_a_note_never_raised(
    env: _Env, caplog: pytest.LogCaptureFixture
) -> None:
    def client() -> contextlib.AbstractContextManager[CachedHTTPClient]:
        raise RuntimeError("boom")

    with caplog.at_level("DEBUG"):
        data = env.load(client=client)

    assert data.notes[0] == "key data not refreshed: unexpected error (boom)"
    assert "Traceback" in caplog.text


def test_a_keyboard_interrupt_is_not_swallowed(env: _Env) -> None:
    def client() -> contextlib.AbstractContextManager[CachedHTTPClient]:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        env.load(client=client)


def test_no_region_known_is_a_note_and_stored_regions_are_still_looked_up(tmp_path: Path) -> None:
    env = _Env(tmp_path / "network", RegionMemo(tmp_path / "memo.json"), _Feed(), [], [])
    env.seed("DE", age=HOUR_SECONDS, seen=(_SEEN,))

    data = env.load()

    assert env.feed.calls == []
    assert data.notes == (
        "no lorastats region is known for our nodes (run `mesh status` once): "
        "key data not refreshed",
    )
    assert data.seen == {"DE": (_SEEN,)}
    assert data.ages == (RegionAge("DE", NOW - HOUR_SECONDS, stale=False),)


def test_with_no_region_of_ours_every_stale_stored_region_gets_a_note(tmp_path: Path) -> None:
    env = _Env(tmp_path / "network", RegionMemo(tmp_path / "memo.json"), _Feed(), [], [])
    env.seed("DE", age=9 * DAY_SECONDS, seen=(_SEEN,))
    env.seed("CZ", age=HOUR_SECONDS)

    data = env.load()

    assert env.feed.calls == []
    assert data.notes == (
        "no lorastats region is known for our nodes (run `mesh status` once): "
        "key data not refreshed",
        "DE key data is 9 days old (not fetched); a clone heard since then is not seen",
    )


def test_an_empty_fleet_is_not_sent_to_mesh_status(env: _Env) -> None:
    env.seed("PL", age=9 * DAY_SECONDS, seen=(_SEEN,))

    data = env.load(fleet=())

    assert env.feed.calls == []
    assert data.notes == (
        "no active node is in the database, so no lorastats region is ours: key data not refreshed",
        "PL key data is 9 days old (not fetched); a clone heard since then is not seen",
    )
    assert data.seen == {"PL": (_SEEN,)}


def test_stored_regions_outside_the_selection_are_looked_up_after_it(env: _Env) -> None:
    env.seed("PL", age=HOUR_SECONDS)
    env.seed("CZ", age=20 * DAY_SECONDS, seen=(_SEEN,))

    data = env.load()

    assert env.feed.calls == []
    assert list(data.seen) == ["PL", "CZ"]
    assert data.seen["CZ"] == (_SEEN,)
    assert [age.region for age in data.ages] == ["PL", "CZ"]
    assert data.notes == ()


@contextlib.contextmanager
def _held_by_another_process(store: RegionStore, region: str) -> Iterator[None]:
    assert locking.fcntl is not None
    directory = store.path_for(region)
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory / FETCH_LOCK_FILENAME, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        locking.fcntl.flock(fd, locking.fcntl.LOCK_EX | locking.fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def test_a_region_another_process_is_fetching_is_a_busy_note(env: _Env) -> None:
    env.seed("PL", age=9 * DAY_SECONDS)

    with _held_by_another_process(env.store(), "PL"):
        data = env.load()

    assert env.feed.calls == []
    assert data.notes == (
        "PL key data is 9 days old (another process is fetching it); "
        "a clone heard since then is not seen",
    )


def test_a_region_that_is_not_valid_text_leaves_the_good_ones_checked(env: _Env) -> None:
    env.seed("PL", age=2 * DAY_SECONDS, seen=(_SEEN,))
    planted = env.directory / "r-0123456789abcdef"
    planted.mkdir()
    (planted / "state.json").write_text('{"version": 1, "region": "\\ud800", "fetched_at": 1}')

    data = env.load()

    assert data.notes == ()
    assert data.seen == {"PL": (_SEEN,)}
    assert data.ages == (RegionAge("PL", NOW - 2 * DAY_SECONDS, stale=False),)


# Round 84 pins (T14-T17): each kills a surviving mutant of network/keydata.py.

_SECOND = NodeId.from_hex("d00000bc")


def test_every_fleet_node_region_is_selected_and_fetched(env: _Env) -> None:
    env.memo.remember(_SECOND, "DE")
    env.seed("PL", age=9 * DAY_SECONDS)
    env.seed("DE", age=9 * DAY_SECONDS)

    data = load_key_data(
        env.directory,
        fleet=(_OURS, _SECOND),
        memo=env.memo,
        fetch=True,
        client=env.client,
        known_bad=frozenset(),
        clock=lambda: NOW,
        feed=lambda _client: cast("LorastatsRegionFeed", env.feed),
        announce=env.announced.append,
    )

    assert sorted(call[1] for call in env.feed.calls) == ["DE", "PL"]
    assert data.refresh is not None
    assert sorted(data.refresh.refreshed) == ["DE", "PL"]
    assert sorted(age.region for age in data.ages) == ["DE", "PL"]
    assert data.notes == ()


@pytest.mark.parametrize(
    ("failure", "first_note", "why"),
    [
        (
            SettingsError("The cache directory is writable by others."),
            "key data not refreshed: The cache directory is writable by others.",
            "not fetched",
        ),
        (RuntimeError("boom"), "key data not refreshed: unexpected error (boom)", "fetch failed"),
    ],
)
def test_a_client_that_cannot_be_built_says_why_the_region_is_stale(
    env: _Env, failure: Exception, first_note: str, why: str
) -> None:
    def client() -> contextlib.AbstractContextManager[CachedHTTPClient]:
        raise failure

    data = env.load(client=client)

    assert data.refresh is None
    assert data.notes == (
        first_note,
        f"PL key data is never fetched ({why}); a clone heard since then is not seen",
    )


def test_an_unexpected_failure_keeps_the_notes_made_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _Env(tmp_path / "network", RegionMemo(tmp_path / "memo.json"), _Feed(), [], [])

    def boom(_self: RegionStore) -> tuple[str, ...]:
        raise RuntimeError("boom")

    monkeypatch.setattr(RegionStore, "regions", boom)

    data = env.load()

    assert data.seen == {}
    assert data.notes == (
        "no lorastats region is known for our nodes (run `mesh status` once): "
        "key data not refreshed",
        "key data not refreshed: unexpected error (boom)",
    )


def test_a_region_the_refresh_left_unfetched_without_a_reason_is_not_fetched(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Idle:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def refresh(self, _regions: tuple[str, ...]) -> NetworkRefresh:
            return NetworkRefresh()

    monkeypatch.setattr(keydata_module, "RegionRefresher", _Idle)
    env.seed("PL", age=9 * DAY_SECONDS)

    data = env.load()

    assert data.refresh == NetworkRefresh()
    assert data.notes == (
        "PL key data is 9 days old (not fetched); a clone heard since then is not seen",
    )


def test_a_remembered_region_that_is_not_valid_text_is_skipped(env: _Env) -> None:
    """r84 C2: the memo is read from JSON, which accepts a lone surrogate."""
    env.memo.remember(_SECOND, "XX")
    env.seed("PL", age=2 * DAY_SECONDS, seen=(_SEEN,))
    path = env.memo.path
    path.write_text(path.read_text(encoding="utf-8").replace('"XX"', '"\\ud800"'))

    data = load_key_data(
        env.directory,
        fleet=(_OURS, _SECOND),
        memo=RegionMemo(path, clock=lambda: NOW),
        fetch=False,
        client=None,
        known_bad=frozenset(),
        clock=lambda: NOW,
    )

    assert data.notes == ()
    assert data.seen == {"PL": (_SEEN,)}
