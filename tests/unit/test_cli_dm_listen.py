"""``cli/dm_listen.py``'s receive loop, without a connection."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from meshprovision.cli import dm_listen, dm_record, recording
from meshprovision.cli.dm_record import RecordMode
from meshprovision.dm.listen import ReplyCollector
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import CacheError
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


_FW = "FW 2.8.4.2612281054 @b91ac37 rak4631-tiny-router"


def _connected() -> SimpleNamespace:
    is_connected = threading.Event()
    is_connected.set()
    return SimpleNamespace(isConnected=is_connected)


def test_an_interrupt_while_recording_loses_no_reply_and_names_what_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both while listening goes on and, for the second node, at the end."""
    store, packets, lines = ReplyStore(tmp_path / REPLIES_DIRNAME), PacketLog(), []
    tries: list[int] = []

    def _interrupted(_: object) -> bool:
        tries.append(len(list((tmp_path / REPLIES_DIRNAME).iterdir())))
        raise KeyboardInterrupt

    monkeypatch.setattr(recording, "has_database", _interrupted)
    monkeypatch.setattr(ReplyCollector, "due", lambda self, **_: self.waiting())
    packets.add(text_packet(_FW))
    packets.add(text_packet(_FW, sender=int(_OTHER)))
    listener = _listener(tmp_path, packets, lines)

    with pytest.raises(KeyboardInterrupt):
        listener.run(_connected(), 5)  # type: ignore[arg-type]
    listener.finish()

    for node in (_NODE, _OTHER):
        assert [reply.parts for reply in store.of_node(node).replies] == [(_FW,)]
        assert len([line for line in lines if f"run `mesh dm record {node.hex}`" in line]) == 1
    assert len(tries) == 1  # who interrupted it is not made to wait again
    assert "Stored 2 reply(s). Ignored no packet." in lines


def test_an_interrupt_names_nothing_to_record_when_recording_is_off(tmp_path: Path) -> None:
    lines: list[str] = []
    ctx = SimpleNamespace(warn=lines.append)
    reply = ReplyStore(tmp_path).add(_NODE, None, (_FW,))

    dm_record.say_interrupted(ctx, reply, RecordMode(is_on=False))  # type: ignore[arg-type]
    assert lines == []
    dm_record.say_interrupted(ctx, reply, RecordMode())  # type: ignore[arg-type]
    assert len(lines) == 1


@pytest.mark.parametrize("is_at_the_end", [False, True])
def test_every_reply_is_stored_before_one_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_at_the_end: bool
) -> None:
    packets, lines, seen = PacketLog(), [], []

    def _record(*_: object, **__: object) -> None:
        seen.append(sum(1 for _ in (tmp_path / REPLIES_DIRNAME).rglob("*.json")))

    monkeypatch.setattr(dm_listen, "record_reply", _record)
    listener = _listener(tmp_path, packets, lines)
    for node in (_NODE, _OTHER):
        listener._collector.add(node, _FW, now=0.0)

    if is_at_the_end:
        listener.finish()
    else:
        listener.run(_connected(), 0.05)  # type: ignore[arg-type]

    assert seen == [2, 2]


@pytest.mark.parametrize("is_at_the_end", [False, True])
def test_what_was_stored_is_recorded_also_when_the_next_cannot_be_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_at_the_end: bool
) -> None:
    lines: list[str] = []
    recorded: list[NodeId] = []
    add = ReplyStore.add

    def _add(self: ReplyStore, node: NodeId, *more: object) -> object:
        if node == _OTHER:
            raise CacheError("full")
        return add(self, node, *more)  # type: ignore[arg-type]

    monkeypatch.setattr(ReplyStore, "add", _add)
    monkeypatch.setattr(
        dm_listen, "record_reply", lambda _c, _d, reply, _m, **_: recorded.append(reply.node)
    )
    listener = _listener(tmp_path, PacketLog(), lines)
    for node in (_NODE, _OTHER):
        listener._collector.add(node, _FW, now=0.0)

    with pytest.raises(CacheError):
        if is_at_the_end:
            listener.finish()
        else:
            listener.run(_connected(), 5)  # type: ignore[arg-type]

    assert recorded == [_NODE]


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
