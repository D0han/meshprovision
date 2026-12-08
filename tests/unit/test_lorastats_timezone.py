"""The Europe/Warsaw zone is loaded only when a lorastats time needs it."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, NoReturn
from zoneinfo import ZoneInfoNotFoundError

import pytest

import meshprovision
from meshprovision.datasources import models
from meshprovision.datasources.lorastats_packets import since_param
from meshprovision.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.unit

_NO_TZDATA: Final[str] = textwrap.dedent(
    """
    import sys, zoneinfo

    def _missing(key):
        raise zoneinfo.ZoneInfoNotFoundError(f"No time zone found with key {key}")

    zoneinfo.ZoneInfo = _missing
    from meshprovision.cli.main import cli
    cli(sys.argv[1:], prog_name="mesh")
    """
)


@pytest.fixture
def no_tzdata(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def _missing(key: str) -> NoReturn:
        raise ZoneInfoNotFoundError(f"No time zone found with key {key}")

    models.lorastats_naive_tz.cache_clear()
    monkeypatch.setattr(models, "ZoneInfo", _missing)
    yield
    models.lorastats_naive_tz.cache_clear()


@pytest.mark.usefixtures("no_tzdata")
def test_a_naive_lorastats_time_without_tzdata_names_the_os_package() -> None:
    with pytest.raises(ConfigError) as caught:
        models.parse_iso8601("2026-08-25T03:14:10")

    assert "Europe/Warsaw" in caught.value.message
    assert caught.value.hint is not None
    assert "tzdata" in caught.value.hint
    with pytest.raises(ConfigError):
        since_param(0)


@pytest.mark.usefixtures("no_tzdata")
def test_an_offset_aware_time_needs_no_tzdata() -> None:
    parsed = models.parse_iso8601("2026-08-25T03:23:11+02:00")
    assert parsed == datetime(2026, 8, 25, 1, 23, 11, tzinfo=UTC)


def test_a_naive_time_is_still_read_as_warsaw_time() -> None:
    parsed = models.parse_iso8601("2026-01-15T12:00:00")
    assert parsed == datetime(2026, 1, 15, 11, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize("args", [["--help"], ["db", "--help"], ["status", "--help"]])
def test_help_works_without_tzdata(args: list[str]) -> None:
    src = str(Path(meshprovision.__file__).parent.parent)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([src, os.environ.get("PYTHONPATH", "")])}

    result = subprocess.run(
        [sys.executable, "-c", _NO_TZDATA, *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Usage:" in result.stdout
