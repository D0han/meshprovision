"""``mesh adopt``'s warning before it overwrites recorded key material."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from meshprovision.cli.adopt import _key_overwrite_warnings
from meshprovision.db.keys import KeyRecord
from meshprovision.db.schema import KeyOrigin

if TYPE_CHECKING:
    from collections.abc import Callable

    from meshprovision.crypto.keys import KeyPair
    from meshprovision.db.keys import KeyRepository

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
