"""``mesh health``'s fleet key summary: the stored key data, scanned like ``mesh network keys``."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import time
from pathlib import Path
from typing import Any

import pytest

from meshprovision.cache.http import CachedHTTPClient
from meshprovision.config.settings import Settings
from meshprovision.crypto.known_bad_keys import load_known_bad_keys
from meshprovision.crypto.redact import fingerprint
from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME, RegionMemo
from meshprovision.db import ods_write
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ref_for
from meshprovision.health import keys as health_keys
from meshprovision.health.keys import fleet_key_summary
from meshprovision.network.keydata import KeyData
from meshprovision.network.keys import KeySeen
from meshprovision.network.keystore import KeyStore
from meshprovision.network.store import NETWORK_DIRNAME, RegionStore
from meshprovision.nodeid import NodeId

pytestmark = pytest.mark.unit

_OURS = NodeId.from_hex("d0000a01")
_KEY = hashlib.sha256(b"our key").digest()


def _settings(tmp_path: Path, db: Path) -> Settings:
    return Settings(db_path=db, cache_dir=tmp_path / "cache", contact="d0hanzibi+t@gmail.com")


def _seed(tmp_path: Path, db: Path, *, elsewhere: bool, fetched_ago: float = 3600.0) -> Settings:
    ods_write.write_database(
        db,
        nodes=[NodeRecord(node_id=_OURS.hex, short_name="A", long_name="Alpha").to_row()],
        keys=[
            KeyRecord(
                key_ref=ref_for(_OURS.hex, KeyType.ADMIN_PUBLIC),
                owner_node_id=_OURS.hex,
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=base64.b64encode(_KEY).decode("ascii"),
            ).to_row()
        ],
        backup=False,
    )
    settings = _settings(tmp_path, db)
    cache = tmp_path / "cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    now = time.time()
    directory = cache / NETWORK_DIRNAME
    RegionStore(directory).update("PL", [], fetched_at=now - fetched_ago)
    if elsewhere:
        hour = int(now // 3600 * 3600)
        seen = KeySeen("b0000001", fingerprint(_KEY, chars=16), now - 7200, now - 600, (hour,))
        KeyStore(directory).update("PL", [seen])
    RegionMemo(cache / REGION_MEMO_FILENAME).remember(_OURS, "PL")
    return settings


def _client(settings: Settings) -> CachedHTTPClient:
    assert settings.cache_dir is not None
    return CachedHTTPClient(
        cache_dir=settings.cache_dir, user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )


def test_our_key_on_another_id_is_counted_critical(tmp_path: Path, empty_ods: Path) -> None:
    settings = _seed(tmp_path, empty_ods, elsewhere=True)

    summary, notes = fleet_key_summary(
        settings, active=(_OURS,), fetch=False, client=_client(settings), now=time.time()
    )

    assert summary is not None
    assert (summary.our_key_elsewhere, summary.critical, summary.checked) == (1, 1, True)
    assert notes == ()


def test_a_clean_fleet_counts_nothing(tmp_path: Path, empty_ods: Path) -> None:
    settings = _seed(tmp_path, empty_ods, elsewhere=False)

    summary, _ = fleet_key_summary(
        settings, active=(_OURS,), fetch=False, client=_client(settings), now=time.time()
    )

    assert summary is not None
    assert (summary.our_key_elsewhere, summary.critical) == (0, 0)


def test_without_fetching_stale_data_is_a_note(tmp_path: Path, empty_ods: Path) -> None:
    settings = _seed(tmp_path, empty_ods, elsewhere=False, fetched_ago=9 * 86400)

    summary, notes = fleet_key_summary(
        settings, active=(_OURS,), fetch=False, client=_client(settings), now=time.time()
    )

    assert summary is not None
    assert notes == (
        "PL key data is 9 days old (--no-fetch); a clone heard since then is not seen",
    )


def test_an_untrusted_cache_skips_the_summary_with_a_note(tmp_path: Path, empty_ods: Path) -> None:
    settings = _seed(tmp_path, empty_ods, elsewhere=True)
    (tmp_path / "cache").chmod(0o777)
    try:
        summary, notes = fleet_key_summary(
            settings, active=(_OURS,), fetch=False, client=_client(settings), now=time.time()
        )
    finally:
        (tmp_path / "cache").chmod(0o700)

    assert summary is None
    [note] = notes
    assert note.startswith("Key summary skipped: Refusing to use the cache directory")


def test_any_failure_is_a_note_never_raised(
    tmp_path: Path, empty_ods: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _seed(tmp_path, empty_ods, elsewhere=True)

    def boom(_db: Path) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(health_keys, "load_fleet", boom)

    summary, notes = fleet_key_summary(
        settings, active=(_OURS,), fetch=False, client=_client(settings), now=time.time()
    )

    assert summary is None
    assert notes == ("Key summary not available: unexpected error (boom)",)


def test_the_client_is_used_as_is_and_not_closed(tmp_path: Path, empty_ods: Path) -> None:
    settings = _seed(tmp_path, empty_ods, elsewhere=False)
    client = _client(settings)

    with contextlib.closing(client):
        fleet_key_summary(settings, active=(_OURS,), fetch=True, client=client, now=time.time())
        assert client.stats.network_requests == 0


# Round 84 pins (T11-T13): each kills a surviving mutant of health/keys.py.

_DAY = 86400.0
_SECOND = NodeId.from_hex("d00000bc")
_SECOND_KEY = hashlib.sha256(b"our second key").digest()


def _key_row(node: NodeId, key: bytes) -> dict[str, object]:
    return KeyRecord(
        key_ref=ref_for(node.hex, KeyType.ADMIN_PUBLIC),
        owner_node_id=node.hex,
        key_type=KeyType.ADMIN_PUBLIC,
        key_value=base64.b64encode(key).decode("ascii"),
    ).to_row()


def _elsewhere(key: bytes, ago: float, now: float) -> KeySeen:
    """``key`` advertised by an outsider, ``ago`` seconds before ``now``."""
    hour = int((now - ago) // 3600 * 3600)
    return KeySeen("b0000001", fingerprint(key, chars=16), now - ago - 600, now - ago, (hour,))


@pytest.mark.parametrize(("days_ago", "counted"), [(20, 1), (40, 0)])
def test_the_summary_window_is_thirty_days(
    tmp_path: Path, empty_ods: Path, days_ago: int, counted: int
) -> None:
    """A 7-day or zero window misses the 20-day sighting (40 days is past the store's too)."""
    settings = _seed(tmp_path, empty_ods, elsewhere=False)
    now = time.time()
    directory = tmp_path / "cache" / NETWORK_DIRNAME
    KeyStore(directory).update("PL", [_elsewhere(_KEY, days_ago * _DAY, now)])

    summary, _ = fleet_key_summary(
        settings, active=(_OURS,), fetch=False, client=_client(settings), now=now
    )

    assert summary is not None
    assert summary.our_key_elsewhere == counted


def test_every_region_and_every_fleet_key_is_scanned(tmp_path: Path, empty_ods: Path) -> None:
    ods_write.write_database(
        empty_ods,
        nodes=[
            NodeRecord(node_id=_OURS.hex, short_name="A", long_name="Alpha").to_row(),
            NodeRecord(node_id=_SECOND.hex, short_name="B", long_name="Bravo").to_row(),
        ],
        keys=[_key_row(_OURS, _KEY), _key_row(_SECOND, _SECOND_KEY)],
        backup=False,
    )
    settings = _settings(tmp_path, empty_ods)
    cache = tmp_path / "cache"
    cache.mkdir(mode=0o700)
    now = time.time()
    directory = cache / NETWORK_DIRNAME
    memo = RegionMemo(cache / REGION_MEMO_FILENAME)
    for node, region in ((_OURS, "PL"), (_SECOND, "Zachód")):
        RegionStore(directory).update(region, [], fetched_at=now - 3600)
        memo.remember(node, region)
    KeyStore(directory).update("Zachód", [_elsewhere(_SECOND_KEY, 3600, now)])

    summary, notes = fleet_key_summary(
        settings, active=(_OURS, _SECOND), fetch=False, client=_client(settings), now=now
    )

    assert summary is not None
    assert notes == ()
    assert [age.region for age in summary.ages] == ["PL", "Zachód"]
    assert (summary.our_key_elsewhere, summary.critical) == (1, 1)


def test_the_blocklist_reaches_the_key_data(
    tmp_path: Path, empty_ods: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _seed(tmp_path, empty_ods, elsewhere=False)
    real = health_keys.load_key_data
    passed: list[object] = []

    def spy(*args: Any, **kwargs: Any) -> KeyData:
        passed.append(kwargs["known_bad"])
        return real(*args, **kwargs)

    monkeypatch.setattr(health_keys, "load_key_data", spy)

    fleet_key_summary(
        settings, active=(_OURS,), fetch=False, client=_client(settings), now=time.time()
    )

    blocklist = load_known_bad_keys(db_path=settings.db_path)
    assert blocklist
    assert passed == [blocklist]
