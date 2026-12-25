"""Firmware >= 2.8 key-derived node ids, end to end.

Firmware 2.8 renumbers a node to the CRC-32 of its public key. These tests
cover what ``mesh provision`` does about it: a fresh key never derives an id
the database already uses, and ``mesh db renumber`` moves a row (keys, key
references, pending keypair, region memo) to the id the node now reports.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, NoReturn

import pytest

from meshprovision.cli import provision_keys
from meshprovision.crypto.keys import KeyPair, generate_keypair
from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME, RegionMemo
from meshprovision.db import ods, pending_keys
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyOrigin, KeyType, ManagementMode
from meshprovision.errors import AtomicWriteError, ExitCode
from meshprovision.health.history import NodeHistory
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.nodeid import NodeId, key_derived_id
from meshprovision.provisioning import apply as apply_mod
from meshprovision.provisioning import renumbered as renumbered_mod
from tests.e2e.conftest import FakeMeshInterface, db_fingerprint, invoke

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus, FakeNode

pytestmark = pytest.mark.e2e

_OLD: Final = NodeId.from_hex("deadbe01")


def _seed_keyed(seed_db: Callable[..., Path], keypair: KeyPair, **fields: object) -> Path:
    """Seed ``_OLD`` with ``keypair`` recorded, and a row that names its key as an admin key."""
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    return seed_db(
        nodes=[
            NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE, **fields),
            NodeRecord(
                node_id="cafe0003",
                management=ManagementMode.TEMPLATE,
                authorized_admin_keys=(f"{_OLD.hex}_pub",),
            ),
        ],
        keys=[pub, priv],
    )


@pytest.mark.parametrize(
    ("proof", "why"),
    [
        ("none", "moved by hand with --force"),
        ("recorded", "firmware 2.8 key-derived id"),
        ("pending", "firmware 2.8 key-derived id"),
    ],
)
def test_the_note_of_a_forced_move_calls_only_a_derived_id_key_derived(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    proof: str,
    why: str,
) -> None:
    db_path = _seed_keyed(seed_db, keypair, notes="roof")
    pending = generate_keypair()
    pending_keys.write_pending(db_path, _OLD, pending, now=datetime.now(tz=UTC))
    new = {
        "none": NodeId.from_hex("12345678"),
        "recorded": key_derived_id(keypair.public),
        "pending": key_derived_id(pending.public),
    }[proof]

    result = invoke(
        runner, ["db", "renumber", _OLD.hex, new.hex, "--force", "--yes", "--json"], env
    )

    assert result.exit_code == 0, result.stderr
    note = json.loads(result.stdout)["note"]
    assert note.endswith(f" ({why})")
    rows = {row["node_id"]: row for row in ods.load_database(db_path).nodes}
    assert rows[new.hex]["notes"] == f"roof; {note}"


def test_a_fresh_key_avoids_the_ids_of_the_other_rows_but_not_its_own(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_db(
        nodes=[
            NodeRecord(node_id="cafe0001", management=ManagementMode.TEMPLATE),
            NodeRecord(node_id="deadbe01", management=ManagementMode.TEMPLATE),
        ]
    )
    bus.use(FakeMeshInterface("deadbe01"))
    seen: list[Collection[NodeId]] = []

    def spy(taken: Collection[NodeId]) -> KeyPair:
        seen.append(taken)
        return generate_keypair()

    monkeypatch.setattr(provision_keys, "fresh_node_keypair", spy)

    result = invoke(
        runner,
        ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--force-regenerate-key"],
        env,
    )

    assert result.exit_code == 0, result.stderr
    assert seen == [frozenset({NodeId.from_hex("cafe0001")})]


def test_db_renumber_moves_the_row_keys_references_pending_keypair_and_region_memo(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    db_path = _seed_keyed(seed_db, keypair, short_name="AB01", notes="roof")
    new = key_derived_id(keypair.public)
    pending = generate_keypair()
    pending_keys.write_pending(db_path, _OLD, pending, now=datetime.now(tz=UTC))
    memo_path = Path(env["MESHPROVISION_CACHE_DIR"]) / REGION_MEMO_FILENAME
    RegionMemo(memo_path).remember(_OLD, "Zachód")

    result = invoke(runner, ["db", "renumber", _OLD.hex, new.display, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert f"Renumbered {_OLD.display} to {new.display}." in result.stderr
    # The template loads and its admin_nodes does not name the old id.
    assert "admin_nodes" not in result.stderr
    document = json.loads(result.stdout)
    assert document["template_admin_nodes"] is False
    assert document["old"] == _OLD.hex
    assert document["new"] == new.hex
    assert document["keys"] == [f"{new.hex}_pub", f"{new.hex}_priv"]
    assert document["referencing"] == ["cafe0003"]
    assert document["note"].startswith("node id was !deadbe01 until ")
    assert document["pending_keypair"] == str(pending_keys.pending_key_path(db_path, new))
    assert document["region_memo"] == "Zachód"

    loaded = ods.load_database(db_path)
    rows = {row["node_id"]: row for row in loaded.nodes}
    assert set(rows) == {new.hex, "cafe0003"}
    assert rows[new.hex]["short_name"] == "AB01"
    assert rows[new.hex]["notes"] == f"roof; {document['note']}"
    assert rows["cafe0003"]["authorized_admin_keys"] == f"{new.hex}_pub"
    assert {row["key_ref"] for row in loaded.keys} == {f"{new.hex}_pub", f"{new.hex}_priv"}
    moved = pending_keys.load_pending(db_path, new)
    assert moved is not None
    assert moved.matches(public=pending.public, private=pending.private)
    assert pending_keys.load_pending(db_path, _OLD) is None
    assert RegionMemo(memo_path).region_for(new) == "Zachód"
    assert RegionMemo(memo_path).region_for(_OLD) is None


def test_db_renumber_refuses_an_id_not_derived_from_the_key_and_changes_nothing(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    db_path = _seed_keyed(seed_db, keypair)
    before = db_fingerprint(db_path)

    result = invoke(runner, ["db", "renumber", _OLD.hex, "cafe0002", "--yes"], env)

    assert result.exit_code == ExitCode.DB
    assert f"({key_derived_id(keypair.public).display})" in result.stderr
    assert "--force" in result.stderr
    assert db_fingerprint(db_path) == before


def test_db_renumber_accepts_the_id_derived_from_the_pending_keypair(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    """An interrupted regenerate: the device holds the pending key, not the recorded one."""
    db_path = _seed_keyed(seed_db, keypair)
    pending = generate_keypair()
    pending_keys.write_pending(db_path, _OLD, pending, now=datetime.now(tz=UTC))
    new = key_derived_id(pending.public)

    result = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert {row["node_id"] for row in ods.load_database(db_path).nodes} == {new.hex, "cafe0003"}
    assert pending_keys.load_pending(db_path, new) is not None


def test_db_renumber_force_moves_a_row_to_an_id_the_key_does_not_prove(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    db_path = _seed_keyed(seed_db, keypair)

    result = invoke(runner, ["db", "renumber", _OLD.hex, "cafe0002", "--force", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert {row["node_id"] for row in ods.load_database(db_path).nodes} == {"cafe0002", "cafe0003"}


def test_db_renumber_refuses_without_confirmation_when_non_interactive(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    db_path = _seed_keyed(seed_db, keypair)
    before = db_fingerprint(db_path)

    result = invoke(runner, ["db", "renumber", _OLD.hex, key_derived_id(keypair.public).hex], env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert db_fingerprint(db_path) == before


@pytest.mark.parametrize("answer", ["n\n", "\n"], ids=["no", "bare_enter"])
def test_db_renumber_declined_at_the_prompt_changes_nothing(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    answer: str,
) -> None:
    db_path = _seed_keyed(seed_db, keypair)
    before = db_fingerprint(db_path)
    new = key_derived_id(keypair.public)

    result = invoke(
        runner, ["--interactive", "db", "renumber", _OLD.hex, new.hex], env, input=answer
    )

    assert result.exit_code == ExitCode.INTERRUPTED
    assert "Aborted." in result.stderr
    assert db_fingerprint(db_path) == before


def test_db_renumber_warns_when_the_pending_keypair_cannot_be_moved(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The row is already saved: a failed move warns and leaves the key where it was."""
    db_path = _seed_keyed(seed_db, keypair)
    pending_keys.write_pending(db_path, _OLD, generate_keypair(), now=datetime.now(tz=UTC))
    new = key_derived_id(keypair.public)

    def _disk_full(*_args: object, **_kwargs: object) -> NoReturn:
        raise AtomicWriteError("No space left on device", path=str(db_path))

    monkeypatch.setattr(pending_keys, "move_pending", _disk_full)

    result = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert (
        f"The pending keypair of {_OLD.display} could not be moved to {new.display} "
        "(No space left on device); it stays at "
        f"{pending_keys.pending_key_path(db_path, _OLD)}. The next `mesh provision` of "
        f"{new.display} recovers it from there when the device holds it."
    ) in " ".join(result.stderr.split())
    assert {row["node_id"] for row in ods.load_database(db_path).nodes} == {new.hex, "cafe0003"}
    assert pending_keys.load_pending(db_path, _OLD) is not None


def test_db_renumber_says_the_move_first_then_what_followed_it(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    """rs87 D3, T4: the headline, then keys, references, pending keypair and history."""
    db_path = _seed_keyed(seed_db, keypair)
    pending_keys.write_pending(db_path, _OLD, generate_keypair(), now=datetime.now(tz=UTC))
    new = key_derived_id(keypair.public)
    history = HistoryStore(Path(env["MESHPROVISION_CACHE_DIR"]) / HISTORY_DIRNAME)
    history.update(_OLD, lambda _stored: NodeHistory(node=_OLD, fetched_at=time.time() - 60))
    history.update(new, lambda _stored: NodeHistory(node=new, fetched_at=time.time() - 30))

    result = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes"], env)

    assert result.exit_code == 0, result.stderr
    text = " ".join(result.stderr.split())
    moved_to = pending_keys.pending_key_path(db_path, new)
    lines = [
        f"Renumbered {_OLD.display} to {new.display}.",
        f"Keys: {new.hex}_pub, {new.hex}_priv.",
        "Admin key references rewritten on: cafe0003.",
        f"Pending keypair moved to {moved_to}.",
        f"{new.display} already has a health history, so it is kept",
    ]
    at = [text.find(line) for line in lines]
    assert -1 not in at, (lines, text)
    assert at == sorted(at)


def test_db_renumber_of_an_archived_node_names_the_way_back(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[NodeRecord(node_id=_OLD.hex, archived_at=datetime(2026, 1, 1, tzinfo=UTC))])

    result = invoke(runner, ["db", "renumber", _OLD.hex, "cafe0002", "--force", "--yes"], env)

    assert result.exit_code == ExitCode.DB
    assert "was archived via `mesh db forget`" in result.stderr
    assert "edit the Nodes sheet's archived_at cell by hand" in " ".join(result.stderr.split())


def test_db_renumber_of_an_unknown_node_is_not_found(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db()

    result = invoke(runner, ["db", "renumber", _OLD.hex, "cafe0002", "--force", "--yes"], env)

    assert result.exit_code == ExitCode.DATASOURCE
    assert "not found" in result.stderr


def test_db_renumber_rejects_a_malformed_id_as_a_usage_error(
    runner: CliRunner, env: dict[str, str]
) -> None:
    result = invoke(runner, ["db", "renumber", _OLD.hex, "not-an-id"], env)

    assert result.exit_code == 2


def _device(node: NodeId, keypair: KeyPair, **kwargs: object) -> FakeMeshInterface:
    """A device reporting ``node`` and holding ``keypair``."""
    iface = FakeMeshInterface(node.hex, **kwargs)  # type: ignore[arg-type]
    iface.localNode.localConfig.security.public_key = keypair.public
    iface.localNode.localConfig.security.private_key = keypair.private.reveal()
    return iface


def test_the_renumber_command_in_the_refusal_names_this_runs_db_path(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    db_path = _seed_keyed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    bus.use(_device(new, keypair))
    without = {key: value for key, value in env.items() if key != "MESHPROVISION_DB_PATH"}

    result = invoke(
        runner,
        ["--db-path", str(db_path), "provision", "--port", "/dev/ttyFAKE0", "--yes"],
        without,
    )

    assert result.exit_code == ExitCode.PROVISIONING
    assert f"`mesh --db-path {db_path} db renumber {_OLD.hex}`" in result.stderr


@pytest.mark.parametrize("command", ["provision", "adopt"])
def test_a_node_reporting_the_id_derived_from_a_rows_key_is_refused_with_the_command(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    command: str,
) -> None:
    db_path = _seed_keyed(seed_db, keypair)
    before = db_fingerprint(db_path)
    new = key_derived_id(keypair.public)
    iface = bus.use(_device(new, keypair))

    result = invoke(runner, [command, "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert f"This is {_OLD.display} (same public key) now reporting {new.display}" in result.stderr
    assert f"`mesh db renumber {_OLD.hex}`" in result.stderr
    assert iface.localNode.written_sections == []
    assert db_fingerprint(db_path) == before


def test_our_key_on_an_id_not_derived_from_it_is_not_taken_for_a_renumber(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    _seed_keyed(seed_db, keypair)
    bus.use(_device(NodeId.from_hex("cafe0002"), keypair))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--dry-run"], env)

    assert "mesh db renumber" not in result.stderr


def test_an_interrupted_regenerate_is_followed_through_renumber_to_recovery(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    """The device took the pending key and renumbered; the database still has the old row."""
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    db_path = seed_db(
        nodes=[NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE)], keys=[pub, priv]
    )
    pending = generate_keypair()
    pending_keys.write_pending(db_path, _OLD, pending, now=datetime.now(tz=UTC))
    new = key_derived_id(pending.public)
    bus.use(_device(new, pending))

    refused = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert refused.exit_code == ExitCode.PROVISIONING
    assert "holds the keypair an interrupted `mesh provision` wrote to it" in refused.stderr
    assert f"mesh db renumber {_OLD.hex} {new.hex}" in refused.stderr

    moved = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes"], env)
    assert moved.exit_code == 0, moved.stderr

    recovered = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert recovered.exit_code == 0, recovered.stderr
    loaded = ods.load_database(db_path)
    assert [row["node_id"] for row in loaded.nodes] == [new.hex]
    records = {row["key_ref"]: KeyRecord.from_row(row) for row in loaded.keys}
    assert records[f"{new.hex}_pub"].material() == pending.public
    assert records[f"{new.hex}_pub"].origin is KeyOrigin.GENERATED
    assert pending_keys.load_pending(db_path, new) is None


def test_an_interrupted_factory_provisioning_is_recovered_under_the_new_id(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    searches: list[Path] = []
    search = pending_keys.find_pending_holding

    def _counted(path: Path, **kwargs: bytes) -> object:
        searches.append(path)
        return search(path, **kwargs)  # type: ignore[arg-type]

    # R82: refuse_renumbered's search is reused, never repeated.
    monkeypatch.setattr(pending_keys, "find_pending_holding", _counted)
    monkeypatch.setattr(renumbered_mod, "find_pending_holding", _counted)
    pending = generate_keypair()
    pending_keys.write_pending(db_path, _OLD, pending, now=datetime.now(tz=UTC))
    new = key_derived_id(pending.public)
    # The names landed before the key write, as an interrupted run leaves them.
    bus.use(_device(new, pending, short_name="MT00", long_name="Meshtastic MT00"))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert f"holds the pending keypair of {_OLD.display}" in result.stderr
    assert len(searches) == 1
    loaded = ods.load_database(db_path)
    assert [row["node_id"] for row in loaded.nodes] == [new.hex]
    records = {row["key_ref"]: KeyRecord.from_row(row) for row in loaded.keys}
    assert records[f"{new.hex}_pub"].material() == pending.public
    assert records[f"{new.hex}_pub"].origin is KeyOrigin.GENERATED
    assert pending_keys.load_pending(db_path, _OLD) is None
    assert pending_keys.load_pending(db_path, new) is None


def test_a_pending_keypair_whose_derived_id_the_device_does_not_report_is_left_alone(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    db_path: Path,
) -> None:
    pending = generate_keypair()
    pending_keys.write_pending(db_path, _OLD, pending, now=datetime.now(tz=UTC))
    bus.use(_device(NodeId.from_hex("cafe0002"), pending))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert "holds the pending keypair" not in result.stderr
    assert pending_keys.load_pending(db_path, _OLD) is not None


_FW_28 = "2.8.0.47db0e3"


def _device_28(node: str = _OLD.hex, **kwargs: object) -> FakeMeshInterface:
    """A firmware 2.8 device that renumbers after a key write, its region already set."""
    iface = FakeMeshInterface(node, firmware_version=_FW_28, derive_id_from_key=True, **kwargs)  # type: ignore[arg-type]
    iface.localNode.localConfig.lora.region = 3  # EU_868, as the example template wants
    return iface


def test_a_factory_provisioning_on_firmware_2_8_follows_the_node_to_its_new_id(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, db_path: Path
) -> None:
    iface = bus.use(_device_28())

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    new = iface.nid
    public = bytes(iface.localNode.localConfig.security.public_key)
    assert new == key_derived_id(public)
    assert new != _OLD
    assert "Applying this plan changes the node id of !deadbe01" in result.stderr
    assert (
        f"Node {_OLD.display} now reports {new.display} (firmware >= 2.8 derives the node id "
        "from the public key); the database follows it."
    ) in result.stderr
    loaded = ods.load_database(db_path)
    assert [row["node_id"] for row in loaded.nodes] == [new.hex]
    assert loaded.nodes[0]["notes"].startswith("node id was !deadbe01 until ")
    records = {row["key_ref"]: KeyRecord.from_row(row) for row in loaded.keys}
    assert set(records) == {f"{new.hex}_pub", f"{new.hex}_priv"}
    assert records[f"{new.hex}_pub"].material() == public
    assert pending_keys.load_pending(db_path, _OLD) is None
    assert pending_keys.load_pending(db_path, new) is None


def test_a_forced_regenerate_on_firmware_2_8_moves_the_row(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    """A node backing an admin key is refused a new key, so no reference ever moves here."""
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    row = NodeRecord(
        node_id=_OLD.hex,
        management=ManagementMode.TEMPLATE,
        short_name="MT00",
        long_name="Meshtastic MT00",
        notes="roof",
    )
    db_path = seed_db(nodes=[row], keys=[pub, priv])
    memo_path = Path(env["MESHPROVISION_CACHE_DIR"]) / REGION_MEMO_FILENAME
    RegionMemo(memo_path).remember(_OLD, "Zachód")
    history = HistoryStore(Path(env["MESHPROVISION_CACHE_DIR"]) / HISTORY_DIRNAME)
    history.update(_OLD, lambda _stored: NodeHistory(node=_OLD, fetched_at=time.time() - 60))
    iface = bus.use(_device_28(short_name="MT00", long_name="Meshtastic MT00"))
    iface.localNode.localConfig.security.public_key = keypair.public
    iface.localNode.localConfig.security.private_key = keypair.private.reveal()

    result = invoke(
        runner,
        ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--force-regenerate-key"],
        env,
    )

    assert result.exit_code == 0, result.stderr
    new = iface.nid
    assert new == key_derived_id(bytes(iface.localNode.localConfig.security.public_key))
    loaded = ods.load_database(db_path)
    assert [row["node_id"] for row in loaded.nodes] == [new.hex]
    assert loaded.nodes[0]["short_name"] == "MT00"
    assert loaded.nodes[0]["notes"].startswith("roof; node id was !deadbe01 until ")
    records = {row["key_ref"]: KeyRecord.from_row(row) for row in loaded.keys}
    assert set(records) == {f"{new.hex}_pub", f"{new.hex}_priv"}
    assert records[f"{new.hex}_pub"].material() != keypair.public
    assert RegionMemo(memo_path).region_for(new) == "Zachód"
    assert RegionMemo(memo_path).region_for(_OLD) is None
    assert f"Health history moved to {new.display}." in result.stderr
    assert not history.path_for(_OLD).exists()
    assert history.load(new).fetched_at is not None


def test_a_2_8_renumber_with_an_untrusted_cache_leaves_the_cache_alone(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    """rs87 D87-1: the provision path checks the cache directory as mesh db renumber does."""
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    row = NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE, short_name="MT00")
    db_path = seed_db(nodes=[row], keys=[pub, priv])
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    memo_path = cache / REGION_MEMO_FILENAME
    RegionMemo(memo_path).remember(_OLD, "Zachód")
    history = HistoryStore(cache / HISTORY_DIRNAME)
    history.update(_OLD, lambda _stored: NodeHistory(node=_OLD, fetched_at=time.time() - 60))
    cache.chmod(0o777)
    iface = bus.use(_device_28(short_name="MT00"))
    iface.localNode.localConfig.security.public_key = keypair.public
    iface.localNode.localConfig.security.private_key = keypair.private.reveal()

    result = invoke(
        runner,
        ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--force-regenerate-key"],
        env,
    )

    assert result.exit_code == 0, result.stderr
    new = iface.nid
    assert [row["node_id"] for row in ods.load_database(db_path).nodes] == [new.hex]
    text = " ".join(result.stderr.split())
    assert (
        f"The health history and region memo entry of {_OLD.display} were not moved to "
        f"{new.display}: Refusing to use the cache directory"
    ) in text
    assert "Health history moved" not in text
    assert history.path_for(_OLD).exists()
    assert not history.path_for(new).exists()
    assert RegionMemo(memo_path).region_for(_OLD) == "Zachód"


def test_a_2_8_renumber_whose_save_fails_is_finished_after_mesh_db_renumber(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    """The device moved, the database did not: the next runs find the key and follow it."""
    from meshprovision.db import ods_write

    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    db_path = seed_db(
        nodes=[
            NodeRecord(
                node_id=_OLD.hex,
                management=ManagementMode.TEMPLATE,
                short_name="MT00",
                long_name="Meshtastic MT00",
            )
        ],
        keys=[pub, priv],
    )
    iface = bus.use(_device_28(short_name="MT00", long_name="Meshtastic MT00"))
    iface.localNode.localConfig.security.public_key = keypair.public
    iface.localNode.localConfig.security.private_key = keypair.private.reveal()
    env["MESHPROVISION_LOG_LEVEL"] = "ERROR"

    def _raise(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    with pytest.MonkeyPatch.context() as save_fails:
        save_fails.setattr(ods_write, "write_database", _raise)
        first = invoke(
            runner,
            ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--force-regenerate-key"],
            env,
        )

    new = iface.nid
    assert first.exit_code == ExitCode.DB
    assert f"The node now reports {new.display}" in first.stderr
    assert [row["node_id"] for row in ods.load_database(db_path).nodes] == [_OLD.hex]

    bus.use(iface)
    refused = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)
    assert refused.exit_code == ExitCode.PROVISIONING
    assert f"mesh db renumber {_OLD.hex} {new.hex}" in refused.stderr

    moved = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes"], env)
    assert moved.exit_code == 0, moved.stderr

    bus.use(iface)
    finished = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert finished.exit_code == 0, finished.stderr
    assert iface.nid == new
    loaded = ods.load_database(db_path)
    assert [row["node_id"] for row in loaded.nodes] == [new.hex]
    records = {row["key_ref"]: KeyRecord.from_row(row) for row in loaded.keys}
    assert records[f"{new.hex}_pub"].material() == bytes(
        iface.localNode.localConfig.security.public_key
    )
    assert pending_keys.load_pending(db_path, new) is None


def test_a_2_8_renumber_with_an_unconfirmed_field_names_mesh_db_renumber(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    """The renumber is proven but the run is not: the row and pending keypair stay under OLD."""
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    row = NodeRecord(
        node_id=_OLD.hex,
        management=ManagementMode.TEMPLATE,
        short_name="MT00",
        long_name="Meshtastic MT00",
    )
    db_path = seed_db(nodes=[row], keys=[pub, priv])

    def _hop_limit_back_at_boot(node: FakeNode) -> None:
        node.localConfig.lora.hop_limit = 5

    iface = bus.use(
        _device_28(short_name="MT00", long_name="Meshtastic MT00", at_boot=_hop_limit_back_at_boot)
    )
    iface.localNode.localConfig.lora.hop_limit = 5
    iface.localNode.localConfig.security.public_key = keypair.public
    iface.localNode.localConfig.security.private_key = keypair.private.reveal()
    env["MESHPROVISION_LOG_LEVEL"] = "ERROR"

    result = invoke(
        runner,
        ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--force-regenerate-key"],
        env,
    )

    new = iface.nid
    assert result.exit_code == ExitCode.PROVISIONING
    assert "lora.hop_limit: unconfirmed" in result.stderr
    assert (
        f"Node {_OLD.display} now reports {new.display} (firmware >= 2.8 derives the node id "
        f"from the public key); the database was not updated: run `mesh db renumber "
        f"{_OLD.hex} {new.hex}` (it moves the row and this run's pending keypair), then "
        "`mesh provision` again."
    ) in result.stderr
    assert "recovers it automatically" not in result.stderr
    assert pending_keys.load_pending(db_path, _OLD) is not None

    moved = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes"], env)

    assert moved.exit_code == 0, moved.stderr
    assert [row["node_id"] for row in ods.load_database(db_path).nodes] == [new.hex]
    assert pending_keys.load_pending(db_path, _OLD) is None
    assert pending_keys.load_pending(db_path, new) is not None

    iface.at_boot = None
    bus.use(iface)
    finished = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert finished.exit_code == 0, finished.stderr
    assert iface.nid == new
    loaded = ods.load_database(db_path)
    records = {row["key_ref"]: KeyRecord.from_row(row) for row in loaded.keys}
    assert records[f"{new.hex}_pub"].material() == bytes(
        iface.localNode.localConfig.security.public_key
    )
    assert pending_keys.load_pending(db_path, new) is None


def test_an_interrupted_2_8_renumber_points_to_the_command_the_next_run_names(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Interrupted after the renumber was proven: the next run refuses and names the command."""
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    row = NodeRecord(
        node_id=_OLD.hex,
        management=ManagementMode.TEMPLATE,
        short_name="MT00",
        long_name="Meshtastic MT00",
    )
    db_path = seed_db(nodes=[row], keys=[pub, priv])
    iface = bus.use(_device_28(short_name="MT00", long_name="Meshtastic MT00"))
    iface.localNode.localConfig.security.public_key = keypair.public
    iface.localNode.localConfig.security.private_key = keypair.private.reveal()
    env["MESHPROVISION_LOG_LEVEL"] = "ERROR"
    original_apply_plan = apply_mod.apply_plan

    def _apply_then_interrupt(*args: object, **kwargs: object) -> object:
        outcome = original_apply_plan(*args, **kwargs)  # type: ignore[arg-type]
        assert outcome.previous_node_id == _OLD
        raise KeyboardInterrupt

    with monkeypatch.context() as interrupted:
        interrupted.setattr(apply_mod, "apply_plan", _apply_then_interrupt)
        first = invoke(
            runner,
            ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--force-regenerate-key"],
            env,
        )

    new = iface.nid
    assert new != _OLD
    assert first.exit_code == ExitCode.INTERRUPTED
    assert (
        f"The new keypair was saved to {pending_keys.pending_key_path(db_path, _OLD)} before "
        "the device write; the next `mesh provision` of this node recovers it. If that run "
        "names a `mesh db renumber` command instead (firmware >= 2.8 derives the "
        "node id from the key), run that first."
    ) in first.stderr
    assert "recovers it automatically" not in first.stderr

    bus.use(iface)
    refused = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert refused.exit_code == ExitCode.PROVISIONING
    assert f"mesh db renumber {_OLD.hex} {new.hex}" in refused.stderr


@pytest.mark.parametrize("dry_run", [False, True], ids=["apply", "dry-run"])
def test_a_firmware_2_8_device_without_a_region_is_refused_before_any_write(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, db_path: Path, dry_run: bool
) -> None:
    iface = FakeMeshInterface(_OLD.hex, firmware_version=_FW_28, derive_id_from_key=True)
    bus.use(iface)
    before = db_fingerprint(db_path)

    args = ["provision", "--port", "/dev/ttyFAKE0", "--yes", *(["--dry-run"] if dry_run else [])]
    result = invoke(runner, args, env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "has no LoRa region yet" in result.stderr
    assert "meshtastic --set lora.region EU_868" in result.stderr
    assert iface.localNode.written_sections == []
    assert iface.nid == _OLD
    assert db_fingerprint(db_path) == before


def test_a_fresh_key_avoids_an_id_that_only_owns_key_rows(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A key filed under a node id with no row would block the save after a 2.8 renumber."""
    orphan = KeyRecord.from_material(
        "cafe0002", KeyType.ADMIN_PUBLIC, generate_keypair().public, origin=KeyOrigin.IMPORTED
    )
    alias = KeyRecord.from_material(
        "ADMIN1", KeyType.ADMIN_PUBLIC, generate_keypair().public, origin=KeyOrigin.IMPORTED
    )
    seed_db(
        nodes=[NodeRecord(node_id="deadbe01", management=ManagementMode.TEMPLATE)],
        keys=[orphan, alias],
    )
    bus.use(FakeMeshInterface("deadbe01"))
    seen: list[Collection[NodeId]] = []

    def spy(taken: Collection[NodeId]) -> KeyPair:
        seen.append(taken)
        return generate_keypair()

    monkeypatch.setattr(provision_keys, "fresh_node_keypair", spy)

    result = invoke(
        runner,
        ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--force-regenerate-key"],
        env,
    )

    assert result.exit_code == 0, result.stderr
    assert seen == [frozenset({NodeId.from_hex("cafe0002")})]


def test_db_renumber_without_a_template_reminds_about_admin_nodes_when_the_key_moved(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    tmp_path: Path,
) -> None:
    """No template to read, no other row references the key yet: the template may name it."""
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    seed_db(
        nodes=[NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE)], keys=[pub, priv]
    )
    new = key_derived_id(keypair.public)
    env = {**env, "MESHPROVISION_TEMPLATE_PATH": str(tmp_path / "missing.yaml")}

    result = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert f"admin_nodes names {_OLD.hex}, change it to {new.hex}" in result.stderr
    assert "references rewritten" not in result.stderr


def test_db_renumber_without_a_public_key_gives_no_admin_nodes_reminder(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], tmp_path: Path
) -> None:
    """No template to read either: only a key that moved makes the general reminder."""
    seed_db(nodes=[NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE)])
    env = {**env, "MESHPROVISION_TEMPLATE_PATH": str(tmp_path / "missing.yaml")}

    result = invoke(runner, ["db", "renumber", _OLD.hex, "cafe0002", "--force", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert "admin_nodes" not in result.stderr


def test_db_renumber_never_overwrites_a_pending_keypair_filed_under_the_new_id(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    db_path = _seed_keyed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    theirs = generate_keypair()
    pending_keys.write_pending(db_path, new, theirs, now=datetime.now(tz=UTC))
    before = db_fingerprint(db_path)

    result = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes", "--force"], env)

    assert result.exit_code == ExitCode.DB
    assert f"A pending keypair is already filed under {new.display}" in result.stderr
    assert db_fingerprint(db_path) == before
    kept = pending_keys.load_pending(db_path, new)
    assert kept is not None
    assert kept.matches(public=theirs.public, private=theirs.private)


def _renumber_leaving_the_pending_file(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, KeyPair, NodeId]:
    """An interrupted regenerate, then a renumber whose pending-file move fails."""
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    db_path = seed_db(
        nodes=[NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE)], keys=[pub, priv]
    )
    pending = generate_keypair()
    pending_keys.write_pending(db_path, _OLD, pending, now=datetime.now(tz=UTC))
    new = key_derived_id(pending.public)

    def _disk_full(*_args: object, **_kwargs: object) -> NoReturn:
        raise AtomicWriteError("No space left on device", path=str(db_path))

    with monkeypatch.context() as patched:
        patched.setattr(pending_keys, "move_pending", _disk_full)
        moved = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes"], env)
    assert moved.exit_code == 0, moved.stderr
    assert pending_keys.load_pending(db_path, _OLD) is not None
    return db_path, pending, new


def test_a_pending_keypair_a_renumber_could_not_move_is_recovered_by_the_next_run(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path, pending, new = _renumber_leaving_the_pending_file(
        runner, env, seed_db, keypair, monkeypatch
    )
    bus.use(_device(new, pending))

    recovered = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert recovered.exit_code == 0, recovered.stderr
    assert f"recovering it for {new.display}" in " ".join(recovered.stderr.split())
    loaded = ods.load_database(db_path)
    assert [row["node_id"] for row in loaded.nodes] == [new.hex]
    records = {row["key_ref"]: KeyRecord.from_row(row) for row in loaded.keys}
    assert records[f"{new.hex}_pub"].material() == pending.public
    assert records[f"{new.hex}_pub"].origin is KeyOrigin.GENERATED
    assert pending_keys.load_pending(db_path, _OLD) is None
    assert pending_keys.load_pending(db_path, new) is None


def test_a_left_behind_pending_keypair_the_device_does_not_hold_is_neither_used_nor_cleared(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the public half matches: the private half is what proves the device."""
    db_path, pending, new = _renumber_leaving_the_pending_file(
        runner, env, seed_db, keypair, monkeypatch
    )
    impostor = _device(new, pending)
    impostor.localNode.localConfig.security.private_key = generate_keypair().private.reveal()
    bus.use(impostor)

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert "recovering it for" not in result.stderr
    assert pending_keys.load_pending(db_path, _OLD) is not None


def test_a_node_with_its_own_row_is_not_refused_for_another_rows_pending_keypair(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    """With a row of its own the node is provisioned as itself; only its own pending file counts."""
    pending = generate_keypair()
    new = key_derived_id(pending.public)
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    db_path = seed_db(
        nodes=[
            NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE),
            NodeRecord(
                node_id=new.hex,
                management=ManagementMode.TEMPLATE,
                short_name="MT00",
                long_name="Meshtastic MT00",
            ),
        ],
        keys=[pub, priv],
    )
    pending_keys.write_pending(db_path, _OLD, pending, now=datetime.now(tz=UTC))
    bus.use(_device(new, pending, short_name="MT00", long_name="Meshtastic MT00"))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert "mesh db renumber" not in result.stderr
    assert pending_keys.load_pending(db_path, _OLD) is not None


def test_adopt_refuses_a_device_holding_a_live_rows_pending_keypair(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    """Adopting it would record one device under two rows."""
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    db_path = seed_db(
        nodes=[NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE)], keys=[pub, priv]
    )
    pending = generate_keypair()
    pending_keys.write_pending(db_path, _OLD, pending, now=datetime.now(tz=UTC))
    new = key_derived_id(pending.public)
    bus.use(_device(new, pending, short_name="MT00", long_name="Meshtastic MT00"))
    before = db_fingerprint(db_path)

    result = invoke(runner, ["adopt", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "holds the keypair an interrupted `mesh provision` wrote to it" in result.stderr
    assert f"mesh db renumber {_OLD.hex} {new.hex}" in result.stderr
    assert db_fingerprint(db_path) == before


def test_adopt_ignores_a_pending_keypair_whose_id_has_no_row(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, db_path: Path
) -> None:
    pending = generate_keypair()
    pending_keys.write_pending(db_path, _OLD, pending, now=datetime.now(tz=UTC))
    new = key_derived_id(pending.public)
    bus.use(_device(new, pending, short_name="MT00", long_name="Meshtastic MT00"))

    result = invoke(runner, ["adopt", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert [row["node_id"] for row in ods.load_database(db_path).nodes] == [new.hex]


def test_a_2_8_node_that_lost_its_key_is_named_by_its_old_names_and_renumbered(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    """Its new key ties it to no row: only its names say which node it is.

    The warning's command is then run as named, and the re-run adopts the
    device's new key on the moved row: one row, not a second enrolment.
    """
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    db_path = seed_db(
        nodes=[
            NodeRecord(
                node_id=_OLD.hex,
                management=ManagementMode.TEMPLATE,
                short_name="MT01",
                long_name="Roof MT01",
            )
        ],
        keys=[pub, priv],
    )
    lost = generate_keypair()
    new = key_derived_id(lost.public)
    iface = _device(new, lost, short_name="MT01", long_name="Roof MT01", firmware_version=_FW_28)
    iface.localNode.localConfig.lora.region = 3  # EU_868, as the example template wants
    bus.use(iface)
    command = f"mesh db renumber {_OLD.hex} {new.hex} --force"

    preview = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--dry-run", "--json"], env)

    assert preview.exit_code == 0, preview.stderr
    warnings = [
        w["message"]
        for w in json.loads(preview.stdout)["plan"]["warnings"]
        if w["code"] == "name_matches_active_row"
    ]
    assert len(warnings) == 1
    assert f"of active database node {_OLD.display}" in warnings[0]
    assert f"`{command}`" in warnings[0]

    moved = invoke(runner, [*command.split()[1:], "--yes"], env)
    assert moved.exit_code == 0, moved.stderr

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert "name_matches_active_row" not in result.stdout
    loaded = ods.load_database(db_path)
    assert [(row["node_id"], row["short_name"]) for row in loaded.nodes] == [(new.hex, "MT01")]
    records = {row["key_ref"]: KeyRecord.from_row(row) for row in loaded.keys}
    assert records[f"{new.hex}_pub"].material() == lost.public
    assert records[f"{new.hex}_pub"].origin is KeyOrigin.CAPTURED


def test_a_factory_named_foreign_node_is_not_tied_to_a_row_by_its_name(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    """Every unnamed device has the factory short name form: no false match."""
    seed_db(
        nodes=[
            NodeRecord(
                node_id=_OLD.hex,
                management=ManagementMode.TEMPLATE,
                short_name="19e2",
                long_name="Roof MT01",
            )
        ]
    )
    iface = _device(
        NodeId.from_hex("3a7c19e2"), keypair, short_name="19e2", long_name="Somebody's radio"
    )
    bus.use(iface)

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--dry-run"], env)

    assert result.exit_code == 0, result.stderr
    assert "FOREIGN" in result.stderr
    assert "of active database node" not in result.output


def test_a_renumbered_node_whose_lost_key_was_an_admin_key_is_refused_after_the_move(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    """The move keeps the admin references; the re-run then refuses the new key."""
    db_path = _seed_keyed(seed_db, keypair, short_name="MT01", long_name="Roof MT01")
    lost = generate_keypair()
    new = key_derived_id(lost.public)
    iface = _device(new, lost, short_name="MT01", long_name="Roof MT01", firmware_version=_FW_28)
    iface.localNode.localConfig.lora.region = 3  # EU_868, as the example template wants
    bus.use(iface)

    moved = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--force", "--yes"], env)
    assert moved.exit_code == 0, moved.stderr
    before = db_fingerprint(db_path)

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert f"key would change while it backs authorized admin key(s): {new.hex}_pub" in (
        result.stderr
    )
    assert f"mesh admin import --overwrite {new.hex}=" in result.stderr
    assert db_fingerprint(db_path) == before
    assert iface.localNode.written_sections == []


@pytest.mark.parametrize("command", ["provision", "adopt"])
def test_a_device_holding_an_archived_rows_key_is_refused_with_the_way_back(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    command: str,
) -> None:
    """Not the admin-key clone refusal, and adopt records no second row with the key."""
    db_path = _seed_keyed(seed_db, keypair, archived_at=datetime(2026, 1, 1, tzinfo=UTC))
    before = db_fingerprint(db_path)
    new = key_derived_id(keypair.public)
    iface = _device(new, keypair, firmware_version=_FW_28)
    iface.localNode.localConfig.lora.region = 3  # EU_868, as the example template wants
    bus.use(iface)

    result = invoke(runner, [command, "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == ExitCode.PROVISIONING, result.stderr
    assert (
        f"reporting {new.display}, has the public key recorded for {_OLD.display}, whose row "
        "was archived via `mesh db forget`"
    ) in " ".join(result.stderr.split())
    assert "archived_at" in result.stderr
    assert f"`mesh db renumber {_OLD.hex} {new.hex}`" in " ".join(result.stderr.split())
    assert "backs authorized admin" not in result.stderr
    assert iface.localNode.written_sections == []
    assert db_fingerprint(db_path) == before


@pytest.mark.parametrize("command", ["provision", "adopt"])
def test_a_renumbered_node_back_on_older_firmware_is_refused_with_the_way_back(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    command: str,
) -> None:
    """Moved to its key's derived id, then reporting its old id again on 2.7."""
    db_path = _seed_keyed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    moved = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes"], env)
    assert moved.exit_code == 0, moved.stderr
    before = db_fingerprint(db_path)
    iface = bus.use(_device(_OLD, keypair, firmware_version="2.7.15.567b8ea"))

    result = invoke(runner, [command, "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == ExitCode.PROVISIONING, result.stderr
    assert (
        f"reporting {_OLD.display}, has the public key recorded for {new.display}, the id "
        f"firmware >= 2.8 derives from that key: it is {new.display} on firmware < 2.8"
    ) in " ".join(result.stderr.split())
    hinted = f"mesh db renumber {new.hex} {_OLD.hex} --force"
    assert hinted in result.stderr
    assert "backs authorized admin" not in result.stderr
    assert iface.localNode.written_sections == []
    assert db_fingerprint(db_path) == before
    back = invoke(runner, [*hinted.split()[1:], "--yes"], env)
    assert back.exit_code == 0, back.stderr


def test_db_renumber_without_a_cache_directory_moves_the_row_and_no_memo(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No HOME and no MESHPROVISION_CACHE_DIR: there is no memo to move."""
    from meshprovision.config import settings as settings_module

    def _no_home(*_args: object, **_kwargs: object) -> str:
        raise RuntimeError("could not determine the home directory")

    _seed_keyed(seed_db, keypair)
    monkeypatch.setattr(settings_module.platformdirs, "user_cache_dir", _no_home)
    monkeypatch.delenv("MESHPROVISION_CACHE_DIR", raising=False)
    homeless = {key: value for key, value in env.items() if key != "MESHPROVISION_CACHE_DIR"}
    new = key_derived_id(keypair.public)

    result = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes", "--json"], homeless)

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["region_memo"] is None


# ---------------------------------------------------------------------------
# R82 L1: a 2.8 renumber of an id admin_nodes names says to change the entry.
# ---------------------------------------------------------------------------

_ADMIN_NODES_LINE = (
    f"Your template's admin_nodes names {_OLD.hex}, this node's id before the renumber: "
    "change it to {new}, or `mesh db verify` and the next `mesh provision` of any node refuse."
)


def _last_json(stdout: str) -> dict[str, object]:
    decoder = json.JSONDecoder()
    documents, index = [], 0
    while index < len(stdout):
        document, index = decoder.raw_decode(stdout, index)
        documents.append(document)
        index = len(stdout) - len(stdout[index:].lstrip())
    return documents[-1]  # type: ignore[no-any-return]


def test_bootstrap_ref_of_the_own_id_on_firmware_2_8_names_the_new_id_to_list(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    db_path: Path,
    write_template: Callable[..., Path],
) -> None:
    """It said only "this bootstrap registers it"; verify then failed with no hint why."""
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=[_OLD.hex]))
    iface = bus.use(_device_28())
    bootstrap = ["admin", "bootstrap", "--port", "/dev/ttyFAKE0", "--ref", _OLD.hex, "--yes"]

    result = invoke(runner, [*bootstrap, "--json"], env)

    assert result.exit_code == 0, result.stderr
    new = iface.nid
    assert new != _OLD
    assert _last_json(result.stdout)["ref"] == new.hex
    assert _ADMIN_NODES_LINE.format(new=new.hex) in result.stderr
    # R82 check 2: the plan-time note says where the keys go, not "registers it".
    stderr = " ".join(result.stderr.split())
    assert "this bootstrap registers it" not in stderr
    assert (
        f"{_OLD.hex} is this node's id; firmware 2.8 changes it when this bootstrap writes "
        "the new key, and the keys are filed under the new id the run prints at the end, "
        f"not under {_OLD.hex}: change admin_nodes to that id."
    ) in stderr
    # No key row under the old id: it would be a second node holding this key.
    refs = {row["key_ref"] for row in ods.load_database(db_path).keys}
    assert refs == {f"{new.hex}_pub", f"{new.hex}_priv"}
    assert invoke(runner, ["db", "verify"], env).exit_code == ExitCode.DB

    # R82 check 1: following the old hint (bootstrap --ref OLD again, now on the
    # renumbered device) is refused before any write instead of filing OLD_pub.
    before = db_fingerprint(db_path)
    again = invoke(runner, bootstrap, env)
    assert again.exit_code == ExitCode.PROVISIONING
    assert f"--ref {_OLD.hex} is a node id" in again.stderr
    assert db_fingerprint(db_path) == before
    assert invoke(runner, ["db", "verify"], env).exit_code == ExitCode.DB

    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=[new.hex]))
    verify = invoke(runner, ["db", "verify"], env)

    assert verify.exit_code == 0, verify.stdout + verify.stderr


def test_a_2_8_renumber_of_a_listed_id_says_to_change_admin_nodes(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, write_template: Callable[..., Path]
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1", _OLD.hex]))
    iface = bus.use(_device_28())

    result = invoke(
        runner, ["admin", "bootstrap", "--port", "/dev/ttyFAKE0", "--ref", "ADMIN1", "--yes"], env
    )

    assert result.exit_code == 0, result.stderr
    assert _ADMIN_NODES_LINE.format(new=iface.nid.hex) in result.stderr


def test_a_2_8_renumber_of_an_unlisted_id_says_nothing_about_admin_nodes(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(_device_28())

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert "admin_nodes names" not in result.stderr


def test_bootstrap_ref_of_another_node_s_id_is_refused_before_any_write(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, db_path: Path
) -> None:
    """R82 check 1: it filed deadbe01_pub, which verify then reported as a key clone."""
    iface = bus.use(FakeMeshInterface("cafe0002"))
    before = db_fingerprint(db_path)

    result = invoke(
        runner, ["admin", "bootstrap", "--port", "/dev/ttyFAKE0", "--ref", _OLD.hex, "--yes"], env
    )

    assert result.exit_code == ExitCode.PROVISIONING
    stderr = " ".join(result.stderr.split())
    assert f"--ref {_OLD.hex} is a node id, and the connected device is !cafe0002" in stderr
    assert "List this device's own id (cafe0002) in the template's admin_nodes" in stderr
    assert "On firmware >= 2.8" in stderr
    assert db_fingerprint(db_path) == before
    assert iface.admin_keys == ()


def test_an_unresolved_admin_nodes_node_id_is_not_sent_to_bootstrap_another_device(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    """R82 check 1: the hint said `mesh admin bootstrap --ref deadbe01` for any device."""
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=[_OLD.hex]))
    bus.use(FakeMeshInterface("cafe0002"))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == ExitCode.PROVISIONING
    stderr = " ".join(result.stderr.split())
    assert "Register it with" not in stderr
    assert f"{_OLD.hex} is a node id" in stderr
    assert "list its current id (`mesh db list`) in admin_nodes" in stderr
