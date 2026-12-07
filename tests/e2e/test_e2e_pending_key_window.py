"""A recovered pending keypair is this host's own key, on CVE-2025-52464 window firmware too.

The device holds the keypair an interrupted run generated and wrote to
its pending file. On firmware before 2.6.11 a key the database does not
yet record as ``generated`` is otherwise judged device-generated and
regenerated; the matching pending file is what proves it is not.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from meshprovision.db import ods, pending_keys
from meshprovision.db.keys import KeyRecord
from meshprovision.db.schema import KeyOrigin
from tests.e2e.conftest import FakeMeshInterface, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from meshprovision.crypto.keys import KeyPair
    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e


def test_a_matching_pending_keypair_is_recorded_not_regenerated_on_window_firmware(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    keypair_factory: Callable[[], KeyPair],
) -> None:
    """rs72 T2: dropping ``or pending_matches`` regenerates the key here."""
    held = keypair_factory()
    # Named by the interrupted run, so not a factory device (whose key is always replaced).
    dev = bus.use(
        FakeMeshInterface(
            "deadbe01", short_name="MT00", long_name="Meshtastic MT00", firmware_version="2.6.0"
        )
    )
    dev.localNode.localConfig.security.public_key = held.public
    dev.localNode.localConfig.security.private_key = held.private.reveal()
    db_path = Path(env["MESHPROVISION_DB_PATH"])
    pending_keys.write_pending(db_path, dev.nid, held, now=datetime(2026, 12, 1, tzinfo=UTC))
    env["MESHPROVISION_LOG_LEVEL"] = "ERROR"

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert bytes(dev.localNode.localConfig.security.public_key) == held.public
    assert bytes(dev.localNode.localConfig.security.private_key) == held.private.reveal()
    rows = {row["key_ref"]: row for row in ods.load_database(db_path).keys}
    public = KeyRecord.from_row(rows["deadbe01_pub"])
    assert public.material() == held.public
    assert public.origin is KeyOrigin.GENERATED
    assert not pending_keys.pending_key_path(db_path, dev.nid).exists()
