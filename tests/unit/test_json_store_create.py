"""``create_json``: write a small JSON file only when nothing is at its path yet."""

from __future__ import annotations

import errno
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from meshprovision.datasources import json_store
from meshprovision.datasources.json_store import create_json

pytestmark = pytest.mark.unit


def _leftovers(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir() if ".tmp-" in path.name)


def test_a_new_file_is_written_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "a.json"

    assert create_json(path, {"a": 1}, what="test") is True

    assert json.loads(path.read_text()) == {"a": 1}
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert _leftovers(path.parent) == []


def test_an_existing_file_is_never_replaced(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    path.write_text('{"theirs": true}')

    assert create_json(path, {"a": 1}, what="test") is None

    assert path.read_text() == '{"theirs": true}'
    assert _leftovers(tmp_path) == []


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_a_link_at_the_path_is_never_followed(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    path = tmp_path / "a.json"
    path.symlink_to(target)

    assert create_json(path, {"a": 1}, what="test") is None

    assert not target.exists()


def _no_hard_links(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_source: object, _target: object) -> None:
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(json_store.os, "link", refuse)


def test_without_hard_links_the_file_is_created_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_hard_links(monkeypatch)
    path = tmp_path / "a.json"

    assert create_json(path, [1, 2], what="test") is True

    assert json.loads(path.read_text()) == [1, 2]
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert _leftovers(tmp_path) == []


def test_without_hard_links_an_existing_file_is_still_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_hard_links(monkeypatch)
    path = tmp_path / "a.json"
    path.write_text("[]")

    assert create_json(path, [1], what="test") is None

    assert path.read_text() == "[]"


def test_without_hard_links_a_failed_write_leaves_no_half_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_hard_links(monkeypatch)
    path = tmp_path / "a.json"
    real_fdopen = os.fdopen
    calls: list[int] = []

    def fdopen(fd: int, *args: object, **kwargs: object) -> object:
        calls.append(fd)
        if len(calls) == 2:  # the in-place file, after the temp file
            os.close(fd)
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_fdopen(fd, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(json_store.os, "fdopen", fdopen)

    assert create_json(path, [1], what="test") is False

    assert not path.exists()
    assert _leftovers(tmp_path) == []


def test_an_unwritable_directory_is_a_failure(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("")

    assert create_json(blocker / "a.json", [1], what="test") is False
