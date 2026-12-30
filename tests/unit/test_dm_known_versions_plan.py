"""What the plan of ``!seed`` and ``!install`` takes a node to run."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import pytest

from meshprovision.cli import dm_inputs
from meshprovision.db.nodes import NodeRecord
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.unit

_OLD: Final = "2.8.3.2611010000"
_NEW: Final = "2.8.4.2612281054"
_LATER: Final = datetime(2100, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("build", "runs"), [("rak4631-tiny-router", _NEW), ("rak4631-ota-hub", _OLD)]
)
def test_the_images_of_a_hub_are_not_what_it_runs(tmp_path: Path, build: str, runs: str) -> None:
    then = datetime(2026, 12, 20, tzinfo=UTC)
    row = NodeRecord(
        node_id="deadbe01", firmware_version=_OLD, build_env=build, last_updated_ts=then
    )
    reply = f"OTA installed {_NEW} 277/277 seed"
    ReplyStore(tmp_path / REPLIES_DIRNAME).add(row.node, DmCommand.OTA, [reply])

    found = dm_inputs._runs(tmp_path, row.node, row, (), _LATER.timestamp())

    assert found.version == runs
    assert found.disputed_by is None
