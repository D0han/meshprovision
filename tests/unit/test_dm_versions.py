"""Which of two versions is older, and which one a node runs or holds by what is stored."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from meshprovision.dm.known_versions import held_version, running_version
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import StoredReply
from meshprovision.dm.versions import VersionOrder, compare_versions
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import KnownVersion, VersionSource

pytestmark = pytest.mark.unit

A = "2.8.4.2612010000"
B = "2.8.4.2612262108"
C = "2.8.4.2612281054"
_ROW_AT = datetime(2026, 12, 20, tzinfo=UTC)
_FLIPPED = {
    VersionOrder.OLDER: VersionOrder.NEWER,
    VersionOrder.NEWER: VersionOrder.OLDER,
    VersionOrder.EQUAL: VersionOrder.EQUAL,
    VersionOrder.UNKNOWN: VersionOrder.UNKNOWN,
}


@pytest.mark.parametrize(
    ("version", "other", "order"),
    [
        (A, B, "older"),
        (B, B, "equal"),
        (f" v{B} ", B, "equal"),
        # The commit time counts, not the number before it.
        ("2.8.5.2612010000", "2.8.4.2612281054", "older"),
        ("2.8.3", "2.8.4", "older"),
        ("2.8.9", "2.8.10", "older"),
        ("2.7.26.54e0d8d", B, "older"),
        ("2.8.4", "2.9.0.2701010000", "older"),
        ("2.8.4", "2.8.4", "equal"),
        ("v2.8.4", "2.8.4", "equal"),
        ("2.8.4.9634bd4", "2.8.4.9634bd4", "equal"),
        # The same three parts, and the rest says nothing.
        ("2.8.4", B, "unknown"),
        ("2.8.4.9634bd4", B, "unknown"),
        ("2.8.4.9634bd4", "2.8.4.54e0d8d", "unknown"),
        ("2.8.4.26122810541", B, "unknown"),
        # No date, so not the newest build there is.
        ("2.8.4.9999999999", B, "unknown"),
        ("", B, "unknown"),
        ("", "", "unknown"),
        ("  ", "  ", "unknown"),
        ("nightly", "nightly", "unknown"),
        ("2.8", "2.8.4", "unknown"),
        ("2.8.x", B, "unknown"),
        ("9" * 5000 + ".1.1", B, "unknown"),
        ("\ufffd\x00", B, "unknown"),
    ],
)
def test_the_order_of_two_versions_both_ways(version: str, other: str, order: str) -> None:
    assert compare_versions(version, other) == order
    assert compare_versions(other, version) == _FLIPPED[VersionOrder(order)]


def _reply(text: str, *, days: float = 1, command: DmCommand | None = DmCommand.OTA) -> StoredReply:
    """A reply stored so many days after the row was updated."""
    at = _ROW_AT + timedelta(days=days)
    return StoredReply("x", NodeId.from_hex("deadbe01"), command, at, (text,))


def _ver(version: str, *, days: float = 1, more: str = "") -> StoredReply:
    text = f"FW {version} @dc1a0f4 rak4631-tiny-router{more}"
    return _reply(text, days=days, command=DmCommand.VER)


def _known(version: str, source: str, days: float = 0, **more: object) -> KnownVersion:
    at = (_ROW_AT + timedelta(days=days)).timestamp()
    return KnownVersion(version, VersionSource(source), at, **more)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("replies", "expected"),
    [
        ([], _known(A, "database")),
        ([_ver(B)], _known(B, "ver", 1)),
        ([_ver(B, days=-1)], _known(A, "database")),
        ([_ver(B, days=0)], _known(A, "database")),
        ([_reply(f"OTA installed {B} 277/277 seed")], _known(B, "ota", 1)),
        # An image that waits is not what runs.
        ([_reply(f"OTA ready {B} 277/277 seed")], _known(A, "database")),
        ([_ver(B), _reply(f"OTA ready {C} 277/277 seed", days=2)], _known(B, "ver", 1)),
        ([_ver(B), _ver(C, days=2)], _known(C, "ver", 2)),
        ([_ver(B), _reply("what?", days=2)], _known(B, "ver", 1)),
    ],
)
def test_what_a_node_runs(replies: list[StoredReply], expected: KnownVersion) -> None:
    assert running_version(replies, A, _ROW_AT) == expected


def _installed(version: str, *, days: float) -> StoredReply:
    return _reply(f"OTA installed {version} 277/277 seed", days=days)


@pytest.mark.parametrize(
    ("replies", "recorded", "version", "disputed"),
    [
        # Older than the row or a ver answer: the state of the image, not what runs.
        ([_installed(A, days=1)], C, C, A),
        ([_ver(C), _installed(A, days=2)], B, C, A),
        ([_ver(C), _installed(A, days=2), _reply("what?", days=3)], B, C, A),
        # Newer, equal, or more exact than the row: it counts.
        ([_installed(C, days=1)], B, C, ""),
        ([_installed(B, days=1)], B, B, ""),
        ([_installed(B, days=1)], "2.8.4", B, ""),
        # Two of them: the newer version stands until ver or the row says otherwise.
        ([_installed(C, days=1), _installed(A, days=2)], B, C, A),
        ([_installed(A, days=1), _installed(C, days=2)], B, C, ""),
        # What was said before the last ver answer or the row is over, also a newer version.
        ([_installed(C, days=1), _ver(A, days=2)], B, A, ""),
        ([_installed(C, days=-1)], A, A, ""),
        # A row without a version hides nothing.
        ([_ver(B, days=-1)], "", B, ""),
    ],
)
def test_an_installed_image_never_hides_a_newer_version_that_runs(
    replies: list[StoredReply], recorded: str, version: str, disputed: str
) -> None:
    runs = running_version(replies, recorded, _ROW_AT)

    assert runs.version == version
    assert ("" if runs.disputed_by is None else runs.disputed_by.version) == disputed


def test_a_row_without_a_date_yields_to_any_answer() -> None:
    assert running_version([], A, None) == KnownVersion(A, VersionSource.DATABASE)
    assert running_version([_ver(B, days=-900)], A, None).version == B
    assert running_version([], "", None).version == ""


@pytest.mark.parametrize(
    ("replies", "expected"),
    [
        ([], _known(A, "database", is_assumed=True)),
        ([_ver(B)], _known(B, "ver", 1, is_assumed=True)),
        ([_reply(f"OTA ready {B} 277/277 seed")], _known(B, "ota", 1, state="ready")),
        # Also from before the row: the row says what runs, not what is held.
        (
            [_reply(f"OTA installed {B} 277/277 seed", days=-3)],
            _known(B, "ota", -3, state="installed"),
        ),
        (
            [
                _reply(f"OTA installed {B} 277/277 seed"),
                _ver(B, days=2, more=f"\nOTA ready {C} 277/277 seed"),
            ],
            _known(C, "ver", 2, state="ready"),
        ),
        ([_reply(f"OTA rx {B} 5/277")], _known("", "ota", 1, state="rx")),
        ([_reply(f"OTA failed {B} 277/277")], _known("", "ota", 1, state="failed")),
        (
            [_reply(f"OTA installed {B} 277/277")],
            _known("", "ota", 1, state="installed, but not that it can send it"),
        ),
        ([_reply("OTA none")], _known("", "ota", 1, state="none")),
    ],
)
def test_which_image_a_node_can_send(replies: list[StoredReply], expected: KnownVersion) -> None:
    assert held_version(replies, A, _ROW_AT) == expected
