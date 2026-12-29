"""``cli/dm_listen.py``'s receive loop, without a connection."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from meshprovision.cli import dm_listen
from meshprovision.cli.dm_record import RecordMode
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.nodeid import NodeId
from meshprovision.provisioning.fromradio_capture import PacketLog
from tests.e2e.fake_daemon import text_packet

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.unit

_NODE = NodeId.from_hex("deadbe01")
_OTHER = NodeId.from_hex("deadbe02")


def _listener(cache_dir: Path, packets: PacketLog, lines: list[str]) -> dm_listen._Listener:
    ctx = SimpleNamespace(info=lines.append, success=lines.append, warn=lines.append)
    return dm_listen._Listener(
        ctx,  # type: ignore[arg-type]
        packets=packets,
        cache_dir=cache_dir,
        gateway=NodeId.from_hex("deadbe0a"),
        known={int(_NODE): _NODE, int(_OTHER): _OTHER},
        keys={},
        since=time.time(),
        record=RecordMode(),
    )


def test_what_is_received_but_not_looked_at_yet_is_kept_at_the_end(tmp_path: Path) -> None:
    store, packets, lines = ReplyStore(tmp_path / REPLIES_DIRNAME), PacketLog(), []
    for text in ("one", "two"):
        packets.add(text_packet(text))

    _listener(tmp_path, packets, lines).finish()

    assert [reply.parts for reply in store.of_node(_NODE).replies] == [("one", "two")]
    assert lines[-1] == "Stored 1 reply(s). Ignored no packet."


def test_a_long_backlog_at_the_end_is_cut_into_replies_the_store_takes(tmp_path: Path) -> None:
    store, packets, lines = ReplyStore(tmp_path / REPLIES_DIRNAME), PacketLog(), []
    for _ in range(80):
        packets.add(text_packet("x" * 230))
    packets.add(text_packet("other", sender=int(_OTHER)))

    _listener(tmp_path, packets, lines).finish()

    replies = store.of_node(_NODE).replies
    assert len(replies) > 1
    assert sum(len(reply.parts) for reply in replies) == 80
    assert [reply.parts for reply in store.of_node(_OTHER).replies] == [("other",)]


def test_the_end_does_not_wait_for_a_sender_that_never_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dm_listen, "MAX_PACKETS", 3)
    store, packets, lines = ReplyStore(tmp_path / REPLIES_DIRNAME), PacketLog(), []
    for _ in range(5):
        packets.add(text_packet("text"))

    _listener(tmp_path, packets, lines).finish()

    assert [len(reply.parts) for reply in store.of_node(_NODE).replies] == [3]
    assert "2 packet(s) came faster" in lines[-1]


def test_only_an_unbroken_outage_counts_as_a_lost_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Up for longer than the limit, then down for less: the run goes on to its end."""
    monkeypatch.setattr(dm_listen, "LOST_AFTER_SECONDS", 0.8)
    monkeypatch.setattr(dm_listen, "_POLL_SECONDS", 0.05)
    connected = threading.Event()
    connected.set()
    timer = threading.Timer(1.0, connected.clear)
    timer.start()

    listener = _listener(tmp_path, PacketLog(), [])
    listener.run(SimpleNamespace(isConnected=connected), 1.3)  # type: ignore[arg-type]

    timer.join()
    assert not connected.is_set()
