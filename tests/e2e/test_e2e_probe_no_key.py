"""``mesh probe`` of a node whose key the database does not have."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from meshprovision.errors import ExitCode
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.test_e2e_dm_transmit import _packets
from tests.e2e.test_e2e_probe import (
    _METRICS,
    _answer,
    _daemon,
    _document,
    _seed,
    _short_waits,  # noqa: F401  # applies here too
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner

pytestmark = pytest.mark.e2e


def test_a_node_without_a_recorded_key_is_asked_and_nothing_is_proven(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(seed_db, has_key=False)
    daemon = _daemon(telemetry=lambda r: [_answer(r, _METRICS)]).install(monkeypatch)
    argv = ["probe", "deadbe01", "--gateway", "deadbe0a", "--host", "192.0.2.1", "--transmit"]

    result = invoke(runner, [*argv, "--json"], env)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert {answer["trust"] for answer in _document(result)["answers"]} == {"channel"}
    assert not any(packet.pki_encrypted for packet in _packets(daemon))


def test_a_key_the_database_lacks_is_told_and_with_no_record_not_written(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _seed(seed_db, has_key=False)
    before = db_fingerprint(path)
    _daemon(telemetry=lambda r: [_answer(r, _METRICS)]).install(monkeypatch)
    argv = ["probe", "deadbe01", "--gateway", "deadbe0a", "--host", "192.0.2.1", "--transmit"]

    result = invoke(runner, [*argv, "--no-record"], env)

    assert "It names key sha256:" in result.stderr
    assert "the database has none (not written)" in result.stderr
    assert "Note: the database records no public key for !deadbe01" in result.stderr
    assert "Nothing it answered differs" not in result.stderr
    assert db_fingerprint(path) == before
