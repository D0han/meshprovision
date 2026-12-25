"""The stores' missing directories: every one created owner-only, whatever the umask."""

from __future__ import annotations

import os
import stat
from typing import TYPE_CHECKING, cast

import pytest

from meshprovision.datasources.json_store import create_json, make_private_dirs, write_json
from meshprovision.network.store import RegionStore

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

pytestmark = pytest.mark.unit


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Path]:
    """A cache root made beforehand, readable by all, with a umask that hides nothing."""
    previous = os.umask(0)
    try:
        root = tmp_path / "cache"
        root.mkdir(mode=0o755)
        yield root
    finally:
        os.umask(previous)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _written(path: Path) -> None:
    assert write_json(path / "keys.json", {}, what="test file")


def _created(path: Path) -> None:
    assert create_json(path / "keys.json", {}, what="test file")


@pytest.mark.parametrize("make", [make_private_dirs, _written, _created])
def test_every_missing_directory_is_owner_only(root: Path, make: Callable[[Path], None]) -> None:
    """rs89 D89-1 (deps): mkdir gives its mode to the last directory only."""
    directory = root / "network" / "PL" / "deep"

    make(directory)

    made = (root / "network", root / "network" / "PL", directory)
    assert [_mode(path) for path in made] == [0o700] * 3
    assert _mode(root) == 0o755


def test_the_fetch_lock_makes_owner_only_directories(root: Path) -> None:
    store = RegionStore(root / "network")

    with store.fetch_lock("PL"):
        pass

    assert _mode(root / "network") == 0o700
    assert _mode(store.path_for("PL")) == 0o700


def test_an_existing_directory_is_left_as_it_is(root: Path) -> None:
    make_private_dirs(root)

    assert _mode(root) == 0o755


def test_a_file_in_the_way_is_an_error(root: Path) -> None:
    (root / "network").write_text("", encoding="utf-8")

    with pytest.raises(OSError):
        make_private_dirs(root / "network" / "PL")
    assert not write_json(root / "network" / "keys.json", {}, what="test file")


class _MissingRoot:
    """A drive that is gone: its own parent, no directory, and it cannot be made."""

    @property
    def parent(self) -> _MissingRoot:
        return self

    def is_dir(self) -> bool:
        return False

    def mkdir(self, **_kwargs: object) -> None:
        raise FileNotFoundError("no such drive")


def test_a_missing_root_is_an_error_every_writer_handles() -> None:
    """r89-check C1: endless recursion is no OSError, which the writers catch."""
    with pytest.raises(FileNotFoundError):
        make_private_dirs(cast("Path", _MissingRoot()))
