"""``mesh adopt``'s warning before it overwrites recorded key material."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

import pytest

from meshprovision.cli.adopt import _key_overwrite_warnings, _own_keypair_warnings
from meshprovision.db.keys import KeyRecord
from meshprovision.db.schema import KeyOrigin
from tests.unit.conftest import make_security

if TYPE_CHECKING:
    from collections.abc import Callable

    from meshprovision.crypto.keys import KeyPair
    from meshprovision.db.keys import KeyRepository
    from meshprovision.provisioning.detect import LiveConfig

pytestmark = pytest.mark.unit

_NODE = "deadbe01"


@pytest.mark.parametrize("same", [True, False], ids=["same_material", "different_material"])
def test_adopt_warns_only_when_the_recorded_key_differs(
    keys: KeyRepository, keypair_factory: Callable[[], KeyPair], same: bool
) -> None:
    recorded = keypair_factory()
    live = recorded if same else keypair_factory()
    for record in KeyRecord.for_keypair(_NODE, recorded, origin=KeyOrigin.CAPTURED):
        keys.upsert(record)

    warnings = _key_overwrite_warnings(
        keys,
        node_id_hex=_NODE,
        node_public=live.public,
        node_private=live.private.reveal(),
        channel=None,
    )

    if same:
        assert warnings == ()
    else:
        assert [w.split(" ", 1)[0] for w in warnings] == [f"{_NODE}_pub", f"{_NODE}_priv"]


def test_own_keypair_on_the_blocklist_is_warned_about(
    factory_live: LiveConfig, keypair_factory: Callable[[], KeyPair]
) -> None:
    """rs71 T2: adopt audits the node's own keypair against the loaded blocklist."""
    kp = keypair_factory()
    live = dataclasses.replace(factory_live, security=make_security(keypair=kp))

    [warning] = _own_keypair_warnings(live, known_bad=frozenset({kp.public}))

    assert "own keypair failed the weak-key audit" in warning
    assert "blocklist" in warning
    assert _own_keypair_warnings(live, known_bad=frozenset()) == ()
