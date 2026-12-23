"""``mesh db renumber OLD``: the new id worked out from OLD's key, end to end.

Firmware 2.8 gives a node the CRC-32 of its public key as its id, so the
database already knows the id a node it holds the key of comes back
under: the operator only names the old one.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import pytest

from meshprovision.crypto.keys import KeyPair, generate_keypair
from meshprovision.db import ods, pending_keys
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyOrigin, ManagementMode
from meshprovision.errors import ExitCode
from meshprovision.nodeid import NodeId, key_derived_id
from tests.e2e.conftest import db_fingerprint, invoke

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner

pytestmark = pytest.mark.e2e

_OLD: Final = NodeId.from_hex("deadbe01")


def _seed(seed_db: Callable[..., Path], node: NodeId, keypair: KeyPair | None) -> Path:
    """Seed one row, with ``keypair`` recorded when given."""
    keys = (
        []
        if keypair is None
        else list(KeyRecord.for_keypair(node.hex, keypair, origin=KeyOrigin.GENERATED))
    )
    return seed_db(
        nodes=[NodeRecord(node_id=node.hex, management=ManagementMode.TEMPLATE)], keys=keys
    )


def test_without_new_the_row_moves_to_the_id_of_its_recorded_key(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    db_path = _seed(seed_db, _OLD, keypair)
    new = key_derived_id(keypair.public)

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert f"Renumbered {_OLD.display} to {new.display}." in result.stderr
    document = json.loads(result.stdout)
    assert document["new"] == new.hex
    assert document["derived_from"] == "recorded-key"
    assert {row["node_id"] for row in ods.load_database(db_path).nodes} == {new.hex}


def test_the_prompt_names_the_evidence_for_a_derived_id(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    db_path = _seed(seed_db, _OLD, keypair)
    before = db_fingerprint(db_path)
    new = key_derived_id(keypair.public)

    result = invoke(runner, ["--interactive", "db", "renumber", _OLD.hex], env, input="n\n")

    assert result.exit_code == ExitCode.INTERRUPTED
    assert (
        f"{new.display} is the id firmware 2.8 derives from {_OLD.display}'s recorded key."
    ) in " ".join(result.stderr.split())
    assert db_fingerprint(db_path) == before


def test_an_explicit_new_asks_as_before_and_reports_no_derivation(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, _OLD, keypair)
    new = key_derived_id(keypair.public)

    asked = invoke(runner, ["--interactive", "db", "renumber", _OLD.hex, new.hex], env, input="n\n")
    result = invoke(runner, ["db", "renumber", _OLD.hex, new.hex, "--yes", "--json"], env)

    assert "derives from" not in asked.stderr
    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["derived_from"] is None


def test_without_new_or_a_recorded_key_the_pending_keypair_gives_the_id(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    db_path = _seed(seed_db, _OLD, None)
    pending = generate_keypair()
    pending_keys.write_pending(db_path, _OLD, pending, now=datetime.now(tz=UTC))
    new = key_derived_id(pending.public)

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["derived_from"] == "pending-keypair"
    assert pending_keys.load_pending(db_path, new) is not None


def test_without_new_or_any_key_it_is_refused_and_changes_nothing(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    db_path = _seed(seed_db, _OLD, None)
    before = db_fingerprint(db_path)

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes"], env)

    assert result.exit_code == ExitCode.DB
    assert "has no recorded public key" in result.stderr
    assert f"mesh db renumber {_OLD.hex} NEW --force" in " ".join(result.stderr.split())
    assert db_fingerprint(db_path) == before


def test_a_node_already_at_its_key_derived_id_has_nothing_to_renumber(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    current = key_derived_id(keypair.public)
    db_path = _seed(seed_db, current, keypair)
    before = db_fingerprint(db_path)

    result = invoke(runner, ["db", "renumber", current.hex, "--yes"], env)

    assert result.exit_code == ExitCode.DB
    assert "already at its key-derived id" in result.stderr
    assert db_fingerprint(db_path) == before


def test_a_derived_id_that_is_taken_is_refused_by_the_usual_guard(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    new = key_derived_id(keypair.public)
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    db_path = seed_db(
        nodes=[
            NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE),
            NodeRecord(node_id=new.hex, management=ManagementMode.TEMPLATE),
        ],
        keys=[pub, priv],
    )
    before = db_fingerprint(db_path)

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes"], env)

    assert result.exit_code == ExitCode.DB
    assert f"Node {new.display} already has a row" in result.stderr
    assert db_fingerprint(db_path) == before
