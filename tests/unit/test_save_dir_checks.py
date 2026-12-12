"""Tests for the pre-save directory checks a write-locked command runs before a device."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from meshprovision.db import backups
from meshprovision.db.fs_primitives import refuse_unwritable_dir
from meshprovision.errors import AtomicWriteError

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(os.geteuid() == 0, reason="root writes into any directory"),
]


def _read_only_backups(tmp_path: Path) -> tuple[Path, Path]:
    target = tmp_path / "nodes_db.ods"
    target.write_bytes(b"db")
    directory = tmp_path / "backups"
    directory.mkdir()
    directory.chmod(0o555)
    return target, directory


def test_a_writable_directory_passes_and_keeps_no_temp(tmp_path: Path) -> None:
    refuse_unwritable_dir(tmp_path, "nodes_db.ods", path="db")

    assert list(tmp_path.iterdir()) == []


def test_a_read_only_directory_is_refused_with_the_save_hint(tmp_path: Path) -> None:
    tmp_path.chmod(0o555)
    try:
        with pytest.raises(AtomicWriteError) as caught:
            refuse_unwritable_dir(tmp_path, "nodes_db.ods", path="db")
    finally:
        tmp_path.chmod(0o755)

    assert (
        caught.value.message
        == f"Cannot write to {tmp_path} (Permission denied); nothing was changed."
    )
    assert caught.value.hint == "Fix the write problem (free space, permissions) and re-run."
    assert caught.value.exit_code == 4


def test_the_users_own_read_only_backup_directory_is_left_to_mend_itself(
    tmp_path: Path,
) -> None:
    """create_backup makes it 0700 again before it copies."""
    target, directory = _read_only_backups(tmp_path)
    try:
        backups.refuse_unwritable_backup_dir(target, path="db")
        backups.create_backup(target)
    finally:
        directory.chmod(0o755)


def test_another_users_read_only_backup_directory_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, directory = _read_only_backups(tmp_path)
    monkeypatch.setattr(backups.os, "geteuid", lambda: directory.stat().st_uid + 1)
    try:
        with pytest.raises(AtomicWriteError, match=f"Cannot write to {directory}"):
            backups.refuse_unwritable_backup_dir(target, path="db")
    finally:
        directory.chmod(0o755)


def test_a_missing_backup_directory_is_not_refused(tmp_path: Path) -> None:
    backups.refuse_unwritable_backup_dir(tmp_path / "nodes_db.ods", path="db")

    assert not (tmp_path / "backups").exists()
