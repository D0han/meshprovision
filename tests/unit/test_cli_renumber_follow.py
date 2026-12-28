"""``follow_renumber``: the region memo entry and health history follow a renumbered node."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from meshprovision.cache.http import check_cache_root
from meshprovision.cli.renumber_follow import Followed, follow_renumber
from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME, RegionMemo
from meshprovision.health.history import NodeHistory
from meshprovision.health.store import (
    HISTORY_DIRNAME,
    HISTORY_MAX_FILE_BYTES,
    HistoryMove,
    HistoryStore,
)
from meshprovision.nodeid import NodeId

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext

pytestmark = pytest.mark.unit

_OLD = NodeId.from_hex("cf1a2b18")
_NEW = NodeId.from_hex("081a2b05")


@dataclass
class _Settings:
    cache_dir: Path | None


@dataclass
class _Context:
    settings: _Settings
    said: list[str] = field(default_factory=list)
    warned: list[str] = field(default_factory=list)

    def info(self, message: str) -> None:
        self.said.append(message)

    def warn(self, message: str) -> None:
        self.warned.append(message)

    def trusted_cache_dir(self, *, create: bool = True) -> Path:
        assert self.settings.cache_dir is not None
        check_cache_root(self.settings.cache_dir, create=create)
        return self.settings.cache_dir


def _follow(ctx: _Context) -> Followed:
    return follow_renumber(cast("CliContext", ctx), _OLD, _NEW)


def test_without_a_cache_directory_nothing_moves_and_nothing_is_said() -> None:
    ctx = _Context(_Settings(cache_dir=None))

    assert _follow(ctx) == Followed()
    assert (ctx.said, ctx.warned) == ([], [])


def test_the_region_and_the_history_follow_the_node(tmp_path: Path) -> None:
    ctx = _Context(_Settings(cache_dir=tmp_path))
    RegionMemo(tmp_path / REGION_MEMO_FILENAME).remember(_OLD, "PL")
    HistoryStore(tmp_path / HISTORY_DIRNAME).update(_OLD, lambda _: NodeHistory(node=_OLD))

    followed = _follow(ctx)

    assert followed == Followed(region="PL", history=HistoryMove.MOVED)
    assert ctx.said == [f"Health history moved to {_NEW.display}."]
    assert ctx.warned == []


def test_nothing_to_move_says_nothing(tmp_path: Path) -> None:
    ctx = _Context(_Settings(cache_dir=tmp_path))

    assert _follow(ctx) == Followed(region=None, history=HistoryMove.NOTHING)
    assert (ctx.said, ctx.warned) == ([], [])


def test_a_missing_cache_directory_is_not_created(tmp_path: Path) -> None:
    """rs88 D88-2: nothing to move, nothing written."""
    ctx = _Context(_Settings(cache_dir=tmp_path / "cache"))

    assert _follow(ctx) == Followed(region=None, history=HistoryMove.NOTHING)
    assert not (tmp_path / "cache").exists()
    assert (ctx.said, ctx.warned) == ([], [])


def test_an_untrusted_cache_directory_moves_nothing_and_says_why(tmp_path: Path) -> None:
    """rs87 D87-1: the shared trust check, as every other store reader."""
    memo = RegionMemo(tmp_path / REGION_MEMO_FILENAME)
    memo.remember(_OLD, "PL")
    store = HistoryStore(tmp_path / HISTORY_DIRNAME)
    store.update(_OLD, lambda _: NodeHistory(node=_OLD))
    tmp_path.chmod(0o777)
    ctx = _Context(_Settings(cache_dir=tmp_path))

    try:
        followed = _follow(ctx)
    finally:
        tmp_path.chmod(0o700)

    assert followed == Followed()
    assert ctx.said == []
    (warning,) = ctx.warned
    assert warning.startswith(
        f"The health history and region memo entry of {_OLD.display} were not moved to "
        f"{_NEW.display}: Refusing to use the cache directory {tmp_path}"
    )
    assert memo.region_for(_OLD) == "PL"
    assert store.path_for(_OLD).exists()
    assert not store.path_for(_NEW).exists()


def test_a_history_the_new_id_already_has_is_kept_with_a_warning(tmp_path: Path) -> None:
    """rs88 S10: the operator is warned, not merely told."""
    store = HistoryStore(tmp_path / HISTORY_DIRNAME)
    store.update(_OLD, lambda _: NodeHistory(node=_OLD))
    store.update(_NEW, lambda _: NodeHistory(node=_NEW))
    ctx = _Context(_Settings(cache_dir=tmp_path))

    assert _follow(ctx).history is HistoryMove.KEPT
    assert ctx.said == []
    assert ctx.warned == [
        f"{_NEW.display} already has a health history, so it is kept. "
        f"{_OLD.display}'s is left at {store.path_for(_OLD)} for reference only: it cannot "
        "be attached to the new id later, because the database no longer has "
        f"{_OLD.display} to renumber."
    ]


def test_a_history_that_cannot_be_moved_is_a_warning(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / HISTORY_DIRNAME)
    store.update(_OLD, lambda _: NodeHistory(node=_OLD))
    store.path_for(_OLD).write_bytes(b" " * (HISTORY_MAX_FILE_BYTES + 1))
    ctx = _Context(_Settings(cache_dir=tmp_path))

    assert _follow(ctx).history is HistoryMove.FAILED
    assert ctx.said == []
    assert ctx.warned == [
        f"The health history of {_OLD.display} could not be moved to {_NEW.display}, "
        f"whose own starts empty. {_OLD.display}'s stays at {store.path_for(_OLD)} for "
        "reference only: renaming the file does not attach it to the new id, and the "
        f"database no longer has {_OLD.display} to renumber again."
    ]
