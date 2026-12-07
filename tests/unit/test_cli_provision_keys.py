"""Tests for :func:`meshprovision.cli.provision_keys.capture_proven_private_key`.

The happy paths (a proven key recorded, a stale alias filled, no alias
private row ever created) are covered end to end in
``tests/e2e/test_e2e_provision.py``; these pin the two guards those runs
cannot reach: a live key that does not prove the recorded public key, and
an alias whose public key is different material.

Every assertion on a private-key row checks its ``origin`` before its
secret, and compares secrets as :class:`~meshprovision.crypto.redact.SecretBytes`,
so a failure never prints raw private-key bytes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Final

import pytest

from meshprovision.cli.provision_keys import capture_proven_private_key, register_admin_alias
from meshprovision.db import observed_keys, schema
from meshprovision.db.keys import KeyRecord, KeyRepository
from meshprovision.db.nodes import NodeRecord, NodeRepository
from meshprovision.db.ods import OdsDatabase
from meshprovision.db.schema import KeyOrigin, KeyType
from meshprovision.nodeid import NodeId

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from meshprovision.crypto.keys import KeyPair
    from meshprovision.crypto.redact import SecretBytes

pytestmark = pytest.mark.unit

_NODE: Final = NodeId.from_hex("deadbe01")
_ALIAS: Final = "ADMIN2"
_NOW: Final = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def capture_db(empty_ods: Path) -> SimpleNamespace:
    """A stand-in for the CLI's ``DbSession``: the function only touches ``db.keys``."""
    session = OdsDatabase(empty_ods)
    session.load()
    return SimpleNamespace(keys=KeyRepository(session))


def _seed(keys: KeyRepository, owner: str, key_type: KeyType, raw: bytes | SecretBytes) -> None:
    keys.upsert(
        KeyRecord.from_material(owner, key_type, raw, origin=KeyOrigin.IMPORTED, created_ts=_NOW)
    )


def test_capture_proven_private_key_ignores_a_live_key_that_does_not_derive_the_recorded_public(
    capture_db: SimpleNamespace, keypair_factory: Callable[[], KeyPair]
) -> None:
    recorded, unrelated = keypair_factory(), keypair_factory()
    _seed(capture_db.keys, _NODE.hex, KeyType.ADMIN_PUBLIC, recorded.public)

    lines = capture_proven_private_key(
        capture_db,  # type: ignore[arg-type]
        node_id=_NODE,
        live_private_key=unrelated.private,
        now=_NOW,
    )

    assert lines == ()
    assert capture_db.keys.find(f"{_NODE.hex}_priv") is None


def test_capture_proven_private_key_never_fills_an_alias_holding_different_public_material(
    capture_db: SimpleNamespace, keypair_factory: Callable[[], KeyPair]
) -> None:
    node_pair, other_admin, other_stale = keypair_factory(), keypair_factory(), keypair_factory()
    _seed(capture_db.keys, _NODE.hex, KeyType.ADMIN_PUBLIC, node_pair.public)
    _seed(capture_db.keys, _ALIAS, KeyType.ADMIN_PUBLIC, other_admin.public)
    _seed(capture_db.keys, _ALIAS, KeyType.ADMIN_PRIVATE, other_stale.private)

    lines = capture_proven_private_key(
        capture_db,  # type: ignore[arg-type]
        node_id=_NODE,
        live_private_key=node_pair.private,
        now=_NOW,
    )

    alias_private = capture_db.keys.find(f"{_ALIAS}_priv")
    assert alias_private is not None
    assert alias_private.origin is KeyOrigin.IMPORTED
    assert alias_private.secret() == other_stale.private
    assert not any(_ALIAS in line for line in lines)
    assert len(lines) == 1
    assert "Recorded the device's private key for !deadbe01" in lines[0]


def test_capture_proven_private_key_leaves_an_alias_whose_private_key_already_derives(
    capture_db: SimpleNamespace, keypair: KeyPair
) -> None:
    _seed(capture_db.keys, _NODE.hex, KeyType.ADMIN_PUBLIC, keypair.public)
    _seed(capture_db.keys, _ALIAS, KeyType.ADMIN_PUBLIC, keypair.public)
    _seed(capture_db.keys, _ALIAS, KeyType.ADMIN_PRIVATE, keypair.private)

    lines = capture_proven_private_key(
        capture_db,  # type: ignore[arg-type]
        node_id=_NODE,
        live_private_key=keypair.private,
        now=_NOW,
    )

    alias_private = capture_db.keys.find(f"{_ALIAS}_priv")
    assert alias_private is not None
    assert alias_private.origin is KeyOrigin.IMPORTED
    assert not any(_ALIAS in line for line in lines)


# --- register_admin_alias ------------------------------------------------


class _WarnRecorder:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warn(self, message: str) -> None:
        self.warnings.append(message)


@pytest.fixture
def alias_db(empty_ods: Path) -> SimpleNamespace:
    """A stand-in for the CLI's ``DbSession`` with both repositories on one session."""
    session = OdsDatabase(empty_ods)
    session.load()
    return SimpleNamespace(nodes=NodeRepository(session), keys=KeyRepository(session))


def test_register_admin_alias_collapses_an_observed_ref_holding_the_same_key(
    alias_db: SimpleNamespace, keypair: KeyPair
) -> None:
    observed_owner = observed_keys.observed_owner(keypair.public)
    observed_ref = schema.ref_for(observed_owner, KeyType.ADMIN_PUBLIC)
    _seed(alias_db.keys, observed_owner, KeyType.ADMIN_PUBLIC, keypair.public)
    alias_db.nodes.upsert(NodeRecord(node_id="cafe0002", authorized_admin_keys=(observed_ref,)))

    register_admin_alias(
        _WarnRecorder(),  # type: ignore[arg-type]
        alias_db,  # type: ignore[arg-type]
        admin_ref=_ALIAS,
        node_id=_NODE,
        keypair=keypair,
        node_origin=KeyOrigin.GENERATED,
    )

    assert alias_db.keys.find(observed_ref) is None
    assert alias_db.nodes.get(NodeId.from_hex("cafe0002")).authorized_admin_keys == (
        f"{_ALIAS}_pub",
    )


@pytest.mark.parametrize("recorded", [KeyOrigin.IMPORTED, None], ids=["imported", "unknown"])
def test_register_admin_alias_without_a_key_change_copies_the_recorded_origin(
    alias_db: SimpleNamespace, keypair: KeyPair, recorded: KeyOrigin | None
) -> None:
    # No key change this run: the alias takes the node's own rows' recorded
    # origin (blank included), never node_origin, which was computed for a
    # key plan that did not apply.
    for record in KeyRecord.for_keypair(_NODE.hex, keypair, origin=KeyOrigin.CAPTURED):
        alias_db.keys.upsert(record.with_origin(recorded))

    register_admin_alias(
        _WarnRecorder(),  # type: ignore[arg-type]
        alias_db,  # type: ignore[arg-type]
        admin_ref=_ALIAS,
        node_id=_NODE,
        keypair=None,
        node_origin=KeyOrigin.GENERATED,
    )

    public = alias_db.keys.find(f"{_ALIAS}_pub")
    private = alias_db.keys.find(f"{_ALIAS}_priv")
    assert public is not None
    assert private is not None
    assert (public.origin, private.origin) == (recorded, recorded)
    assert alias_db.keys.public_key_map()[f"{_ALIAS}_pub"] == keypair.public
