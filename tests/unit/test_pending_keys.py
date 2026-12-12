"""Tests for meshprovision.db.pending_keys."""

from __future__ import annotations

import base64
import json
import os
import stat
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from meshprovision.crypto.keys import KeyPair
from meshprovision.db import pending_keys
from meshprovision.errors import AtomicWriteError
from meshprovision.nodeid import NodeId

pytestmark = pytest.mark.unit

_NODE = NodeId.from_hex("deadbe01")
_OTHER_NODE = NodeId.from_hex("cafe0002")


def test_pending_key_path_is_in_the_targets_backup_dir_and_never_collides(tmp_path: Path) -> None:
    db_path = tmp_path / "nodes_db.ods"
    path = pending_keys.pending_key_path(db_path, _NODE)

    assert path.parent == tmp_path / "backups"
    assert path.name == "nodes_db.pending-deadbe01.json"

    # Never matches atomic_writer's timestamped-backup regex/glob (stem
    # immediately followed by "." here, never the "-" a backup name
    # requires) -- see pending_key_path's own docstring.
    from meshprovision.db.backups import _backup_name_re

    assert _backup_name_re(db_path).fullmatch(path.name) is None


def test_write_then_load_round_trips(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    kp = keypair_factory()
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    pending_keys.write_pending(db_path, _NODE, kp, now=now)
    loaded = pending_keys.load_pending(db_path, _NODE)

    assert loaded is not None
    assert loaded.node_id == _NODE
    assert loaded.public == kp.public
    assert loaded.private.reveal() == kp.private.reveal()
    assert loaded.created_ts == now


def test_write_pending_creates_the_file_at_mode_0600(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    pending_keys.write_pending(db_path, _NODE, keypair_factory(), now=datetime.now(tz=UTC))

    path = pending_keys.pending_key_path(db_path, _NODE)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_write_pending_creates_the_backup_directory_owner_only_under_any_umask(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    """The first file in it holds a private key."""
    db_path = tmp_path / "nodes_db.ods"
    previous = os.umask(0)
    try:
        pending_keys.write_pending(db_path, _NODE, keypair_factory(), now=datetime.now(tz=UTC))
    finally:
        os.umask(previous)

    assert stat.S_IMODE((tmp_path / "backups").stat().st_mode) == 0o700


def test_write_pending_into_a_file_where_the_backup_directory_goes_is_a_write_error(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    (tmp_path / "backups").write_bytes(b"")

    with pytest.raises(AtomicWriteError, match="Failed to create directory"):
        pending_keys.write_pending(db_path, _NODE, keypair_factory(), now=datetime.now(tz=UTC))


def test_load_pending_is_none_when_absent(tmp_path: Path) -> None:
    assert pending_keys.load_pending(tmp_path / "nodes_db.ods", _NODE) is None


def test_load_pending_is_none_and_warns_when_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    path = pending_keys.pending_key_path(db_path, _NODE)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"irrelevant")

    def _raise_permission_error(self: Path) -> bytes:
        raise PermissionError("Permission denied")

    monkeypatch.setattr(Path, "read_bytes", _raise_permission_error)

    with caplog.at_level("WARNING"):
        assert pending_keys.load_pending(db_path, _NODE) is None
    assert "Could not read pending keypair" in caplog.text
    assert str(path) in caplog.text


def test_load_pending_is_none_and_warns_when_path_is_a_directory(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    path = pending_keys.pending_key_path(db_path, _NODE)
    path.mkdir(parents=True)

    with caplog.at_level("WARNING"):
        assert pending_keys.load_pending(db_path, _NODE) is None
    assert "Could not read pending keypair" in caplog.text
    assert str(path) in caplog.text


@pytest.mark.parametrize("raw", [b"not json", b"[" * 200_000], ids=["not-json", "too-deep"])
def test_load_pending_is_none_and_warns_on_malformed_json(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, raw: bytes
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    path = pending_keys.pending_key_path(db_path, _NODE)
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)

    with caplog.at_level("WARNING"):
        assert pending_keys.load_pending(db_path, _NODE) is None
    assert "Malformed pending keypair" in caplog.text


def test_load_pending_is_none_and_warns_on_unrecognized_format(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    path = pending_keys.pending_key_path(db_path, _NODE)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"format": 99, "node_id": _NODE.hex}))

    with caplog.at_level("WARNING"):
        assert pending_keys.load_pending(db_path, _NODE) is None
    assert "unrecognized format" in caplog.text


@pytest.mark.parametrize(
    "payload",
    [
        {"format": 1, "node_id": "deadbe01"},
        {
            "format": 1,
            "node_id": "deadbe01",
            "public": "!!!not-b64",
            "private": "AA==",
            "created_ts": "2026-01-01T00:00:00+00:00",
        },
        {
            "format": 1,
            "node_id": "deadbe01",
            "public": "AA==",
            "private": "AA==",
            "created_ts": "not-a-date",
        },
    ],
    ids=["missing_fields", "bad_base64", "bad_timestamp"],
)
def test_load_pending_is_none_and_warns_on_malformed_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, payload: dict[str, object]
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    path = pending_keys.pending_key_path(db_path, _NODE)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(payload))

    with caplog.at_level("WARNING"):
        assert pending_keys.load_pending(db_path, _NODE) is None
    assert "Malformed pending keypair" in caplog.text


@pytest.mark.parametrize(
    "created_ts",
    ["9999-12-31T23:59:59-05:00", "0001-01-01T00:00:00+01:00", 1767225600],
    ids=["past_max_in_utc", "before_min_in_utc", "not_a_string"],
)
def test_load_pending_is_none_and_warns_on_an_unusable_timestamp(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    keypair_factory: Callable[[], KeyPair],
    created_ts: object,
) -> None:
    """A timestamp past the datetime range once shifted to UTC raised OverflowError.

    ``mesh provision`` calls ``load_pending`` unprotected, so that crashed
    every provisioning run of the node until the file was deleted by hand.
    """
    db_path = tmp_path / "nodes_db.ods"
    pending_keys.write_pending(db_path, _NODE, keypair_factory(), now=datetime.now(tz=UTC))
    path = pending_keys.pending_key_path(db_path, _NODE)
    payload = json.loads(path.read_text())
    payload["created_ts"] = created_ts
    path.write_text(json.dumps(payload))

    with caplog.at_level("WARNING"):
        assert pending_keys.load_pending(db_path, _NODE) is None
    assert "Malformed pending keypair" in caplog.text


def test_load_pending_is_none_and_warns_on_wrong_length_key(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import base64

    db_path = tmp_path / "nodes_db.ods"
    path = pending_keys.pending_key_path(db_path, _NODE)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "format": 1,
                "node_id": _NODE.hex,
                "public": base64.b64encode(b"too short").decode("ascii"),
                "private": base64.b64encode(b"\x00" * 32).decode("ascii"),
                "created_ts": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    with caplog.at_level("WARNING"):
        assert pending_keys.load_pending(db_path, _NODE) is None
    assert "wrong-length key" in caplog.text


def test_load_pending_is_none_and_warns_when_node_id_does_not_match(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair], caplog: pytest.LogCaptureFixture
) -> None:
    """Defense in depth: the path is already keyed by node id, but content is checked too."""
    db_path = tmp_path / "nodes_db.ods"
    pending_keys.write_pending(db_path, _NODE, keypair_factory(), now=datetime.now(tz=UTC))

    # Overwrite the file at _NODE's own path with a payload naming a
    # different node -- simulating a hand-edited or corrupted sidecar.
    path = pending_keys.pending_key_path(db_path, _NODE)
    data = json.loads(path.read_bytes())
    data["node_id"] = _OTHER_NODE.hex
    path.write_text(json.dumps(data))

    with caplog.at_level("WARNING"):
        assert pending_keys.load_pending(db_path, _NODE) is None
    assert "names node" in caplog.text


def test_clear_pending_removes_the_file(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    pending_keys.write_pending(db_path, _NODE, keypair_factory(), now=datetime.now(tz=UTC))
    path = pending_keys.pending_key_path(db_path, _NODE)
    assert path.is_file()

    pending_keys.clear_pending(db_path, _NODE)

    assert not path.exists()


def test_clear_pending_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "nodes_db.ods"
    pending_keys.clear_pending(db_path, _NODE)
    pending_keys.clear_pending(db_path, _NODE)  # does not raise


def test_a_rewritten_pending_keypair_leaves_no_copy_behind_once_cleared(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    """A regenerate run overwrites the file; no timestamped backup may keep the old private key."""
    db_path = tmp_path / "nodes_db.ods"
    first, second = keypair_factory(), keypair_factory()
    pending_keys.write_pending(db_path, _NODE, first, now=datetime.now(tz=UTC))
    pending_keys.write_pending(db_path, _NODE, second, now=datetime.now(tz=UTC))

    pending_keys.clear_pending(db_path, _NODE)

    backup_dir = pending_keys.pending_key_path(db_path, _NODE).parent
    secrets = [base64.b64encode(kp.private.reveal()) for kp in (first, second)]
    leftovers = [path for path in backup_dir.rglob("*") if path.is_file()]
    leaked = any(secret in path.read_bytes() for path in leftovers for secret in secrets)
    assert not leaked
    assert [path.name for path in leftovers if ".pending-" in path.name] == []


def test_matches_requires_both_halves_to_match(keypair_factory: Callable[[], KeyPair]) -> None:
    kp = keypair_factory()
    other = keypair_factory()
    pending = pending_keys.PendingKeypair(
        node_id=_NODE,
        public=kp.public,
        private=kp.private,
        created_ts=datetime.now(tz=UTC),
        path=Path("nodes_db.pending-deadbe01.json"),
    )

    assert pending.matches(public=kp.public, private=kp.private) is True
    assert pending.matches(public=kp.public, private=kp.private.reveal()) is True
    assert pending.matches(public=other.public, private=kp.private) is False
    assert pending.matches(public=kp.public, private=other.private) is False
    assert pending.matches(public=other.public, private=other.private) is False


def _linked_db(tmp_path: Path) -> tuple[Path, Path]:
    """Build ``ws/fleet.ods`` -> ``shared/nodes_db.ods``: one database, two spellings."""
    real = tmp_path / "shared" / "nodes_db.ods"
    real.parent.mkdir()
    real.write_bytes(b"db")
    link = tmp_path / "ws" / "fleet.ods"
    link.parent.mkdir()
    link.symlink_to(real)
    return real, link


def _older_spelling_file(real: Path, name: str, node_id: NodeId, keypair: KeyPair) -> Path:
    """Write a pending file the way a version naming it after the path as given did."""
    pending_keys.write_pending(real, node_id, keypair, now=datetime.now(tz=UTC))
    current = pending_keys.pending_key_path(real, node_id)
    older = current.with_name(f"{name}.pending-{node_id.hex}.json")
    current.rename(older)
    return older


@pytest.mark.parametrize(
    "write_via_link", [True, False], ids=["written-via-link", "written-via-real"]
)
def test_pending_keypair_is_found_under_either_spelling_of_a_symlinked_db(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair], write_via_link: bool
) -> None:
    """Interrupted via one spelling, re-run via the other: the key must be recovered."""
    real, link = _linked_db(tmp_path)
    kp = keypair_factory()
    writer, reader = (link, real) if write_via_link else (real, link)

    pending_keys.write_pending(writer, _NODE, kp, now=datetime.now(tz=UTC))
    loaded = pending_keys.load_pending(reader, _NODE)

    assert loaded is not None
    assert loaded.public == kp.public
    assert loaded.path.name == f"nodes_db.pending-{_NODE.hex}.json"
    assert pending_keys.pending_key_path(link, _NODE) == pending_keys.pending_key_path(real, _NODE)


def test_load_pending_finds_a_file_named_after_the_symlink(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    real, link = _linked_db(tmp_path)
    kp = keypair_factory()
    older = _older_spelling_file(real, "fleet", _NODE, kp)

    loaded = pending_keys.load_pending(link, _NODE)

    assert loaded is not None
    assert loaded.public == kp.public
    assert loaded.path == older


def test_load_pending_prefers_the_real_files_name_when_both_exist(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    real, link = _linked_db(tmp_path)
    _older_spelling_file(real, "fleet", _NODE, keypair_factory())
    newer = keypair_factory()
    pending_keys.write_pending(real, _NODE, newer, now=datetime.now(tz=UTC))

    loaded = pending_keys.load_pending(link, _NODE)

    assert loaded is not None
    assert loaded.public == newer.public
    assert loaded.path == pending_keys.pending_key_path(real, _NODE)


def test_write_pending_removes_a_superseded_older_spelling(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    real, link = _linked_db(tmp_path)
    older = _older_spelling_file(real, "fleet", _NODE, keypair_factory())

    pending_keys.write_pending(link, _NODE, keypair_factory(), now=datetime.now(tz=UTC))

    assert not older.exists()
    assert pending_keys.pending_key_path(real, _NODE).exists()


def test_clear_pending_removes_both_spellings(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    real, link = _linked_db(tmp_path)
    older = _older_spelling_file(real, "fleet", _NODE, keypair_factory())
    current = pending_keys.pending_key_path(real, _NODE)
    current.write_bytes(older.read_bytes())

    pending_keys.clear_pending(link, _NODE)

    assert not older.exists()
    assert not current.exists()
    assert pending_keys.load_pending(link, _NODE) is None


def test_older_spelling_is_left_to_the_database_that_owns_that_name(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    """``shared/fleet.ods`` is a different database: ``fleet.pending-*`` files are its own."""
    real, link = _linked_db(tmp_path)
    (real.parent / "fleet.ods").write_bytes(b"another fleet")
    theirs = _older_spelling_file(real, "fleet", _NODE, keypair_factory())

    assert pending_keys.load_pending(link, _NODE) is None
    pending_keys.clear_pending(link, _NODE)
    assert theirs.exists()


def test_move_pending_refiles_the_keypair_under_the_new_id_keeping_its_time(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    kp = keypair_factory()
    created = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    pending_keys.write_pending(db_path, _NODE, kp, now=created)

    moved_to = pending_keys.move_pending(db_path, _NODE, _OTHER_NODE)

    assert moved_to == pending_keys.pending_key_path(db_path, _OTHER_NODE)
    assert pending_keys.load_pending(db_path, _NODE) is None
    assert not pending_keys.pending_key_path(db_path, _NODE).exists()
    loaded = pending_keys.load_pending(db_path, _OTHER_NODE)
    assert loaded is not None
    assert loaded.matches(public=kp.public, private=kp.private)
    assert loaded.created_ts == created


def test_move_pending_without_a_pending_keypair_does_nothing(tmp_path: Path) -> None:
    db_path = tmp_path / "nodes_db.ods"

    assert pending_keys.move_pending(db_path, _NODE, _OTHER_NODE) is None
    assert pending_keys.load_pending(db_path, _OTHER_NODE) is None


def test_move_pending_keeps_the_old_file_when_the_new_one_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keypair_factory: Callable[[], KeyPair]
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    kp = keypair_factory()
    pending_keys.write_pending(db_path, _NODE, kp, now=datetime.now(tz=UTC))

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise AtomicWriteError("disk full", path="x")

    monkeypatch.setattr(pending_keys, "write_bytes_atomic", _fail)

    with pytest.raises(AtomicWriteError):
        pending_keys.move_pending(db_path, _NODE, _OTHER_NODE)
    loaded = pending_keys.load_pending(db_path, _NODE)
    assert loaded is not None
    assert loaded.matches(public=kp.public, private=kp.private)


def test_find_pending_holding_finds_the_keypair_filed_under_another_id(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    held, other = keypair_factory(), keypair_factory()
    pending_keys.write_pending(db_path, _OTHER_NODE, other, now=datetime.now(tz=UTC))
    pending_keys.write_pending(db_path, _NODE, held, now=datetime.now(tz=UTC))

    found = pending_keys.find_pending_holding(db_path, public=held.public, private=held.private)

    assert found is not None
    assert found.node_id == _NODE
    assert found.path == pending_keys.pending_key_path(db_path, _NODE)


def test_find_pending_holding_needs_both_halves(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    held, other = keypair_factory(), keypair_factory()
    pending_keys.write_pending(db_path, _NODE, held, now=datetime.now(tz=UTC))

    assert (
        pending_keys.find_pending_holding(db_path, public=held.public, private=other.private)
        is None
    )


def test_find_pending_holding_skips_odd_names_and_bad_files(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    held = keypair_factory()
    pending_keys.write_pending(db_path, _NODE, held, now=datetime.now(tz=UTC))
    real = pending_keys.pending_key_path(db_path, _NODE)
    for token in ("DEADBE01", "beef", "not-hex!"):
        (real.parent / f"nodes_db.pending-{token}.json").write_bytes(real.read_bytes())
    (real.parent / f"nodes_db.pending-{_OTHER_NODE.hex}.json").write_text("{", encoding="utf-8")

    found = pending_keys.find_pending_holding(db_path, public=held.public, private=held.private)

    assert found is not None
    assert found.path == real


def test_find_pending_holding_reads_at_most_the_scan_limit(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair], monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "nodes_db.ods"
    held = keypair_factory()
    pending_keys.write_pending(db_path, _OTHER_NODE, keypair_factory(), now=datetime.now(tz=UTC))
    pending_keys.write_pending(db_path, _NODE, held, now=datetime.now(tz=UTC))
    assert pending_keys.MAX_PENDING_SCANNED == 256

    monkeypatch.setattr(pending_keys, "MAX_PENDING_SCANNED", 1)

    # Sorted by name, cafe0002's file is read first; deadbe01's never is.
    assert (
        pending_keys.find_pending_holding(db_path, public=held.public, private=held.private) is None
    )


def test_find_pending_holding_without_a_backup_directory_is_none(
    tmp_path: Path, keypair_factory: Callable[[], KeyPair]
) -> None:
    held = keypair_factory()
    db_path = tmp_path / "nodes_db.ods"

    assert (
        pending_keys.find_pending_holding(db_path, public=held.public, private=held.private) is None
    )
