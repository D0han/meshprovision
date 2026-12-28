"""``mesh db renumber`` without arguments: the nodes to renumber, from the stored key data.

Offline and read-only: the list comes from what ``mesh network`` stored,
nothing is fetched, and the database is never written.
"""

from __future__ import annotations

import json
import shlex
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

from meshprovision.cli.db_renumber_list import NOT_HEARD_NOTE
from meshprovision.crypto.keys import generate_keypair
from meshprovision.crypto.redact import fingerprint
from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME, RegionMemo
from meshprovision.db import pending_keys
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.renumber import DerivedId, IdSource
from meshprovision.db.schema import KeyOrigin, ManagementMode
from meshprovision.health import keys as health_keys
from meshprovision.health.history import DAY_SECONDS
from meshprovision.network.keys import KEY_DIGEST_CHARS, KeySeen
from meshprovision.network.keystore import KeyStore
from meshprovision.network.store import NETWORK_DIRNAME
from meshprovision.nodeid import NodeId, key_derived_id
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.key_fixtures import no_requests, seed_move, seed_region
from tests.unit.conftest import add_ods_sheet

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from meshprovision.crypto.keys import KeyPair

pytestmark = pytest.mark.e2e

_OLD: Final = NodeId.from_hex("cf1a2b18")


def _seed(seed_db: Callable[..., Path], keypair: KeyPair, *extra: NodeRecord) -> Path:
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    return seed_db(
        nodes=[
            NodeRecord(node_id=_OLD.hex, short_name="Nod4", management=ManagementMode.TEMPLATE),
            *extra,
        ],
        keys=[pub, priv],
    )


def _text(output: str) -> str:
    return " ".join(output.split())


def test_a_node_heard_on_its_key_derived_id_is_listed_with_the_command(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    db_path = _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)
    before = db_fingerprint(db_path)

    with no_requests() as route:
        result = invoke(runner, ["db", "renumber"], env)

    assert result.exit_code == 0, result.stderr
    text = _text(result.stderr)
    assert (
        f"!{_OLD.hex} Nod4: now {new.display} on firmware 2.8; run `mesh db renumber {_OLD.hex}`"
    ) in text
    assert f"`mesh db renumber {_OLD.hex}` ({new.display} last heard " in text
    assert ", PL)" in text
    assert _text(NOT_HEARD_NOTE) in text
    assert "Nothing" not in text
    assert "key data is" not in text
    assert not route.called
    assert db_fingerprint(db_path) == before


def test_the_json_lists_each_candidate_and_the_key_data(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)

    result = invoke(runner, ["db", "renumber", "--json"], env)

    assert result.exit_code == 0, result.stderr
    document = json.loads(result.stdout)
    (candidate,) = document["candidates"]
    assert candidate["old"] == _OLD.hex
    assert candidate["new"] == new.hex
    assert candidate["short_name"] == "Nod4"
    assert candidate["confirmed"] is True
    assert candidate["regions"] == ["PL"]
    assert candidate["command"] == f"mesh db renumber {_OLD.hex}"
    assert candidate["refused"] is None
    assert document["key_data"]["checked"] is True
    assert document["key_data"]["error"] is None
    assert [region["region"] for region in document["key_data"]["regions"]] == ["PL"]
    assert document["key_data"]["regions"][0]["stale"] is False
    assert keypair.public.hex() not in result.stdout


def test_the_json_command_carries_the_db_path_given_as_the_line_does(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    """rs88 D88-1: a script running ``command`` acts on the database that was listed."""
    db_path = _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)
    del env["MESHPROVISION_DB_PATH"]
    command = f"mesh --db-path {shlex.quote(str(db_path))} db renumber {_OLD.hex}"

    text = invoke(runner, ["--db-path", str(db_path), "db", "renumber"], env)
    listed = invoke(runner, ["--db-path", str(db_path), "db", "renumber", "--json"], env)

    assert f"run `{command}`" in _text(text.stderr)
    (candidate,) = json.loads(listed.stdout)["candidates"]
    assert candidate["command"] == command


def test_the_printed_command_moves_the_row_and_the_list_is_then_empty(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)

    moved = invoke(runner, ["db", "renumber", _OLD.hex, "--yes"], env)
    after = invoke(runner, ["db", "renumber"], env)

    assert moved.exit_code == 0, moved.stderr
    assert f"Renumbered {_OLD.display} to {new.display}." in moved.stderr
    assert after.exit_code == 0, after.stderr
    assert "Nothing to renumber." in after.stderr


def test_the_list_leaves_a_missing_cache_directory_missing(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    """rs88 D88-2: the list changes nothing, the cache directory included."""
    _seed(seed_db, keypair)
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    assert not cache.exists()

    result = invoke(runner, ["db", "renumber"], env)

    assert result.exit_code == 0, result.stderr
    assert not cache.exists()


def test_without_key_data_it_says_so_and_lists_nothing(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)

    result = invoke(runner, ["db", "renumber"], env)
    document = json.loads(invoke(runner, ["db", "renumber", "--json"], env).stdout)

    assert result.exit_code == 0, result.stderr
    text = _text(result.stderr)
    assert "No key data from mesh network is stored" in text
    assert "Nothing known to renumber: no key data is stored." in text
    assert "Nothing to renumber." not in text
    assert document["candidates"] == []
    assert document["key_data"]["checked"] is False


def test_stored_key_data_without_a_move_lists_nothing_and_no_data_note(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    seed_region(env)

    result = invoke(runner, ["db", "renumber"], env)

    assert result.exit_code == 0, result.stderr
    assert "Nothing to renumber." in result.stderr
    assert "No key data from" not in result.stderr


def test_stale_key_data_is_named_with_its_age(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    seed_region(env, fetched_ago=9 * DAY_SECONDS)

    result = invoke(runner, ["db", "renumber"], env)

    document = json.loads(invoke(runner, ["db", "renumber", "--json"], env).stdout)

    assert result.exit_code == 0, result.stderr
    assert "PL key data is 9 days old: a move since then is not seen" in _text(result.stderr)
    assert (
        "Nothing known to renumber: the key data of PL is over a week old or was never fetched."
    ) in _text(result.stderr)
    assert "Nothing to renumber." not in result.stderr
    assert document["key_data"]["regions"][0]["stale"] is True


def test_unreadable_key_data_is_nothing_known_to_renumber(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    """rs87 L3, D4: the list never says there is nothing when it could not look."""
    _seed(seed_db, keypair)
    seed_region(env)
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.chmod(0o777)

    result = invoke(runner, ["db", "renumber"], env)

    assert result.exit_code == 0, result.stderr
    text = _text(result.stderr)
    assert "The stored key data could not be read: Refusing to use the cache directory" in text
    assert "Nothing known to renumber: the stored key data could not be read." in text
    assert "Nothing to renumber." not in text


def test_a_region_name_with_control_characters_is_shown_safely(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    """rs87 T2: region names come from lorastats; the stale note and the empty line escape them."""
    _seed(seed_db, keypair)
    seed_region(env, "PL\x1b[2J", fetched_ago=9 * DAY_SECONDS)

    result = invoke(runner, ["db", "renumber"], env)

    assert result.exit_code == 0, result.stderr
    assert "\x1b" not in result.stderr
    text = _text(result.stderr)
    assert "PL\\x1b[2J key data is 9 days old" in text
    assert "the key data of PL\\x1b[2J is over a week old" in text


def test_a_node_whose_old_id_was_never_heard_is_listed_as_unconfirmed(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public, old_heard=False)

    result = invoke(runner, ["db", "renumber", "--json"], env)
    text = _text(invoke(runner, ["db", "renumber"], env).stderr)

    assert json.loads(result.stdout)["candidates"][0]["confirmed"] is False
    assert f"!{_OLD.hex} Nod4: may now be {new.display}" in text
    assert "a clone looks like too" in text
    assert f"`mesh db renumber {_OLD.hex}` ({new.display} last heard " in text


def test_a_node_whose_old_id_went_quiet_weeks_before_is_listed_as_unconfirmed(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    """rs87 L1: 25 days of silence, then the key-derived id: a clone looks the same."""
    _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public, quiet=25 * DAY_SECONDS)

    listed = invoke(runner, ["db", "renumber", "--json"], env)
    text = _text(invoke(runner, ["db", "renumber"], env).stderr)
    keys = invoke(runner, ["network", "keys", "--region", "PL", "--no-fetch"], env)

    assert json.loads(listed.stdout)["candidates"][0]["confirmed"] is False
    assert f"!{_OLD.hex} Nod4: may now be {new.display}" in text
    assert keys.exit_code == 6, keys.stderr
    assert "first heard over a week after" in _text(keys.stdout + keys.stderr)
    assert f"`mesh db renumber {_OLD.hex}`" in _text(keys.stdout + keys.stderr)


def test_a_candidate_the_guards_would_refuse_says_why_instead_of_a_command(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    new = key_derived_id(keypair.public)
    archived = NodeRecord(node_id=new.hex, archived_at=datetime(2026, 1, 1, tzinfo=UTC))
    _seed(seed_db, keypair, archived)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)

    result = invoke(runner, ["db", "renumber"], env)
    document = json.loads(invoke(runner, ["db", "renumber", "--json"], env).stdout)

    assert result.exit_code == 0, result.stderr
    text = _text(result.stderr)
    assert f"heard as {new.display} on firmware 2.8" in text
    assert f"but a renumber is refused: Node {new.display} already has a row" in text
    assert "run `mesh db renumber" not in text
    assert document["candidates"][0]["refused"].startswith(f"Node {new.display} already has")


@pytest.mark.parametrize("flag", ["--force", "--yes", "--discard-extra-content"])
def test_a_moving_option_without_old_is_a_usage_error(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], flag: str
) -> None:
    seed_db()

    result = invoke(runner, ["db", "renumber", flag], env)

    assert result.exit_code == 2
    assert f"{flag} only applies to a move" in result.stderr


def test_a_candidate_whose_new_id_holds_a_pending_keypair_is_refused(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    db_path = _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)
    pending_keys.write_pending(db_path, new, generate_keypair(), now=datetime.now(tz=UTC))

    document = json.loads(invoke(runner, ["db", "renumber", "--json"], env).stdout)

    assert "pending keypair is already filed" in document["candidates"][0]["refused"]


def test_a_derived_id_other_than_the_one_heard_is_refused(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a digest collision gets here; the printed command must still be the one heard."""
    _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)
    elsewhere = NodeId.from_hex("abcdef12")
    monkeypatch.setattr(
        health_keys,
        "derive_new_id",
        lambda *_args, **_kwargs: DerivedId(elsewhere, IdSource.RECORDED_KEY),
    )

    document = json.loads(invoke(runner, ["db", "renumber", "--json"], env).stdout)

    assert document["candidates"][0]["refused"] == (
        f"the id derived from its recorded key is {elsewhere.display}, not {new.display}"
    )


def _remember_region(env: dict[str, str]) -> None:
    memo = Path(env["MESHPROVISION_CACHE_DIR"]) / REGION_MEMO_FILENAME
    RegionMemo(memo).remember(_OLD, "PL")


def test_a_known_region_never_fetched_is_no_key_data(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    _remember_region(env)

    document = json.loads(invoke(runner, ["db", "renumber", "--json"], env).stdout)

    assert [region["fetched_at"] for region in document["key_data"]["regions"]] == [None]
    assert document["key_data"]["checked"] is False


def test_sightings_without_a_recorded_fetch_still_count_as_key_data(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    _remember_region(env)
    now = datetime.now(tz=UTC).timestamp()
    hour = int(now // 3600 * 3600)
    digest = fingerprint(keypair.public, chars=KEY_DIGEST_CHARS)
    directory = Path(env["MESHPROVISION_CACHE_DIR"]) / NETWORK_DIRNAME
    KeyStore(directory).update("PL", [KeySeen("b0000001", digest, now - 60, now - 30, (hour,))])

    document = json.loads(invoke(runner, ["db", "renumber", "--json"], env).stdout)

    assert document["key_data"]["checked"] is True


def test_a_region_of_ours_never_fetched_is_named_beside_one_that_was(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    _remember_region(env)
    seed_region(env, "DE")

    text = _text(invoke(runner, ["db", "renumber"], env).stderr)

    assert "PL key data was never fetched (`mesh network keys` fetches it)." in text
    assert "DE key data" not in text
    assert "No key data from" not in text


def test_a_candidate_whose_pending_keypair_disagrees_with_its_key_is_refused(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    db_path = _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)
    pending_keys.write_pending(db_path, _OLD, generate_keypair(), now=datetime.now(tz=UTC))

    document = json.loads(invoke(runner, ["db", "renumber", "--json"], env).stdout)

    assert "the device may hold either" in document["candidates"][0]["refused"]


def test_the_list_reads_a_database_with_extra_content_and_leaves_it_alone(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    """rs87 T1: listing never opens the database for writing (no extra-content refusal)."""
    db_path = _seed(seed_db, keypair)
    add_ods_sheet(db_path, "Inventory", [["antenna"]])
    seed_move(env, old=_OLD, new=key_derived_id(keypair.public), public_key=keypair.public)
    before = db_fingerprint(db_path)

    result = invoke(runner, ["db", "renumber"], env)

    assert result.exit_code == 0, result.stderr
    assert f"run `mesh db renumber {_OLD.hex}`" in _text(result.stderr)
    assert db_fingerprint(db_path) == before


def test_a_second_renumber_names_where_to_find_the_id(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    """rs87 D7: OLD without a row (the new id, or a move already done) says what to run."""
    _seed(seed_db, keypair)
    invoke(runner, ["db", "renumber", _OLD.hex, "--yes"], env)

    again = invoke(runner, ["db", "renumber", _OLD.hex, "--yes"], env)

    assert again.exit_code == 3
    text = _text(again.stderr)
    assert f"Node {_OLD.display} not found in database" in text
    assert (
        "Name the id the database has: `mesh db list`; `mesh db renumber` lists the nodes "
        "that came back under a new id."
    ) in text


@pytest.mark.parametrize(
    ("argv", "says"),
    [
        pytest.param(
            ["db", "--help"],
            "renumber List firmware 2.8 renumbers, or move OLD to NEW (NEW optional).",
            id="db",
        ),
        pytest.param(["db", "renumber", "--help"], "(NEW optional)", id="renumber"),
        pytest.param(["status", "--help"], "gets a renumber hint below the table", id="status"),
        pytest.param(["health", "--help"], "gets a renumber hint below the Keys line", id="health"),
    ],
)
def test_the_help_says_how_renumbering_is_found(
    runner: CliRunner, env: dict[str, str], argv: list[str], says: str
) -> None:
    """rs87 D5, D6."""
    result = invoke(runner, argv, env)

    assert result.exit_code == 0, result.stderr
    assert says in _text(result.stdout)


def test_the_no_data_note_spells_only_the_command_to_run_with_the_options(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    """rs89 D89-3: a sentence about key data is no command."""
    db_path = _seed(seed_db, keypair)
    given = shlex.quote(str(db_path))

    text = _text(invoke(runner, ["--db-path", str(db_path), "db", "renumber"], env).stderr)

    assert (
        "No key data from mesh network is stored, so no move can be seen: "
        f"run `mesh --db-path {given} network keys` to collect it."
    ) in text


@pytest.mark.parametrize("archived", [False, True], ids=["empty", "all-archived"])
@pytest.mark.parametrize("fetched_ago", [None, 600.0, 54 * DAY_SECONDS])
def test_a_database_without_active_nodes_names_no_region(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    fetched_ago: float | None,
    archived: bool,
) -> None:
    """rs89 D89-6: the shared cache's key data may come from another setup."""
    gone = NodeRecord(node_id=_OLD.hex, archived_at=datetime(2026, 1, 1, tzinfo=UTC))
    seed_db(nodes=[gone] if archived else [])
    if fetched_ago is not None:
        seed_region(env, fetched_ago=fetched_ago)

    result = invoke(runner, ["db", "renumber"], env)

    assert result.exit_code == 0, result.stderr
    assert result.stderr.strip() == "Nothing to renumber: the database has no active nodes."
