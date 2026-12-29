"""Which neighbours a node last listed, and when that is not known."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from meshprovision.dm.directs import last_directs
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.nodeid import NodeId

pytestmark = pytest.mark.unit

_NODE = NodeId.from_hex("deadbe01")
_LISTED = "!deadbe02 MILL 14.3 4m"
_THEN = datetime(2026, 12, 28, 20, tzinfo=UTC)

Store = Callable[..., None]


@pytest.fixture
def store(tmp_path: Path) -> Store:
    replies = ReplyStore(tmp_path / REPLIES_DIRNAME, clock=lambda: _THEN)

    def _add(*parts: str, command: DmCommand | None = DmCommand.DIRECTS) -> None:
        replies.add(_NODE, command, parts)

    return _add


def test_a_whole_list_is_read_with_its_time(store: Store, tmp_path: Path) -> None:
    store(f"DIR 1/2 n=2\n{_LISTED}", "DIR 2/2 n=2\n!deadbe03 EX03 -3.0 ?")
    store("OTA none", command=DmCommand.OTA)

    found = last_directs(tmp_path, _NODE)

    assert found is not None
    assert found.nodes == {"!deadbe02", "!deadbe03"}
    assert found.stored_at == _THEN.timestamp()


def test_nothing_is_known_without_a_list(store: Store, tmp_path: Path) -> None:
    assert last_directs(tmp_path, _NODE) is None
    store("OTA none", command=DmCommand.OTA)
    store("BUSY, try again later")
    assert last_directs(tmp_path, _NODE) is None


def _full(count: int) -> str:
    lines = [f"!deadbe{number:02x} EX -1.0 1m" for number in range(count)]
    return "\n".join([f"DIR 1/1 n={count}", *lines])


@pytest.mark.parametrize(
    "text",
    [
        f"DIR 1/2 n=2\n{_LISTED}",  # a page is missing
        f"DIR 1/1 n=2\n{_LISTED}",  # a line is missing
        f"DIR 1/1 n=1\n{_LISTED}\n!deadbe03 what is this",
        _full(64),  # as many as a node lists at most
    ],
)
def test_a_list_that_may_lack_a_neighbour_says_nothing_and_no_older_one_does(
    store: Store, tmp_path: Path, text: str
) -> None:
    store(f"DIR 1/1 n=1\n{_LISTED}")
    store(text)

    assert last_directs(tmp_path, _NODE) is None


def test_a_list_just_below_the_most_a_node_names_counts(store: Store, tmp_path: Path) -> None:
    store(_full(63))

    found = last_directs(tmp_path, _NODE)

    assert found is not None
    assert len(found.nodes) == 63
