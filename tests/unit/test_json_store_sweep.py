"""``sweep_temps``: the temp files a killed ``write_json``/``create_json`` left behind."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final

import pytest

from meshprovision.datasources.json_store import TEMP_MAX_AGE_SECONDS, sweep_temps

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.unit

_NOW: Final = 1_800_000_000.0
_UUID: Final = "0123456789abcdef0123456789abcdef"


def _file(directory: Path, name: str, age: float) -> Path:
    path = directory / name
    path.write_text("{}", encoding="utf-8")
    os.utime(path, (_NOW - age, _NOW - age))
    return path


def test_a_temp_an_hour_old_is_removed_and_a_younger_one_kept(tmp_path: Path) -> None:
    """rs88 D88-1 deps: another process may still be writing a younger one."""
    old = _file(tmp_path, f"ab446357.json.tmp-123-{_UUID}", TEMP_MAX_AGE_SECONDS)
    young = _file(tmp_path, f"ab446357.json.tmp-124-{_UUID}", TEMP_MAX_AGE_SECONDS - 1)

    sweep_temps(tmp_path, now=_NOW)

    assert not old.exists()
    assert young.exists()


def test_the_hour_is_the_bound() -> None:
    assert TEMP_MAX_AGE_SECONDS == 3600.0


@pytest.mark.parametrize(
    "name",
    [
        "ab446357.json",
        f"ab446357.json.tmp-123-{_UUID}.keep",
        "ab446357.json.tmp-123-short",
        f"ab446357.txt.tmp-123-{_UUID}",
        f".nodes.ods.tmp-123-{_UUID}",
        "notes.txt",
    ],
)
def test_other_files_are_left_alone_however_old(tmp_path: Path, name: str) -> None:
    other = _file(tmp_path, name, 30 * 24 * 3600.0)

    sweep_temps(tmp_path, now=_NOW)

    assert other.exists()


def test_a_link_named_as_a_temp_is_removed_not_followed(tmp_path: Path) -> None:
    target = _file(tmp_path, "target.txt", 0)
    link = tmp_path / f"ab446357.json.tmp-1-{_UUID}"
    link.symlink_to(target)
    os.utime(link, (_NOW - 2 * TEMP_MAX_AGE_SECONDS,) * 2, follow_symlinks=False)

    sweep_temps(tmp_path, now=_NOW)

    assert not link.is_symlink()
    assert target.read_text(encoding="utf-8") == "{}"


def test_a_missing_directory_is_no_error(tmp_path: Path) -> None:
    sweep_temps(tmp_path / "missing", now=_NOW)
