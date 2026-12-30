"""``mesh probe`` and what it need not be told again: the gateway, and node info of today.

Firmware answers node info to the same asker once in 12 hours; the plan goes by when mesh asked.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from meshtastic.protobuf import mesh_pb2, portnums_pb2

from meshprovision.dm.airtime import JOURNAL_FILENAME
from meshprovision.errors import ExitCode
from meshprovision.learn.asked import ASKED_FILENAME, Asked, note_asked, read_asked
from meshprovision.learn.journal import JOURNAL_FILENAME as JOURNAL_OF_CHANGES
from meshprovision.learn.journal import database_name
from tests.e2e.conftest import invoke
from tests.e2e.test_e2e_dm_transmit import _GATEWAY, _TARGET, _packets
from tests.e2e.test_e2e_probe import (
    _daemon,
    _document,
    _error,
    _ports,
    _seed,
    _short_waits,  # noqa: F401  # applies here too
    _silent,
)
from tests.e2e.test_e2e_probe_version import _FORK
from tests.hint_lines import next_commands, require_runnable

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

    from tests.e2e.fake_daemon import FakeDaemon

pytestmark = pytest.mark.e2e

_Port = portnums_pb2.PortNum
_BY_ENV = {"MESHPROVISION_GATEWAY": "!DEADBE0A", "MESHPROVISION_GATEWAY_HOST": "192.0.2.1"}
_ONLY_INFO = ("--no-position", "--no-telemetry")


def _received(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
    return [_error(request, mesh_pb2.Routing.Error.NONE, sender=_TARGET)]


@pytest.fixture
def cache(env: dict[str, str]) -> Path:
    return Path(env["MESHPROVISION_CACHE_DIR"])


@pytest.fixture
def probe(
    runner: CliRunner,
    env: dict[str, str],
    cache: Path,
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Result]:
    """Run ``mesh probe deadbe01`` with a gateway from the environment only."""
    _seed(seed_db, long_name="Old hill")

    def _run(daemon: FakeDaemon | None, *options: str, **more: str | None) -> Result:
        (cache / JOURNAL_FILENAME).unlink(missing_ok=True)
        if daemon is not None:
            daemon.install(monkeypatch)
        send = () if daemon is None else ("--transmit",)
        given = {**env, **_BY_ENV, **more}
        settings = {name: value for name, value in given.items() if value is not None}
        return invoke(runner, ["probe", "deadbe01", *options, *send], settings)

    return _run


def _age(cache: Path, by: timedelta) -> None:
    """Let time go by since the last request, as a fake clock would."""
    [entry] = read_asked(cache)
    path = cache / ASKED_FILENAME
    path.unlink()
    assert note_asked(cache, replace(entry, at=entry.at - by))


# --- node info once in 12 hours ----------------------------------------------------------


def test_an_answer_of_today_is_not_asked_for_again(
    probe: Callable[..., Result], cache: Path
) -> None:
    assert probe(_daemon()).exit_code == ExitCode.OK
    daemon = _daemon()

    result = probe(daemon)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _ports(daemon) == [_Port.POSITION_APP, _Port.TELEMETRY_APP]
    assert "node info is left out: answered at" in result.stderr
    assert "(recorded)" in result.stderr
    [entry] = read_asked(cache)
    assert (entry.gateway, entry.node, entry.is_answered) == ("deadbe0a", "deadbe01", True)


def test_after_12_hours_it_is_asked_again(probe: Callable[..., Result], cache: Path) -> None:
    probe(_daemon())
    _age(cache, timedelta(hours=11, minutes=58))
    assert "node_info" not in [r["kind"] for r in _document(probe(None, "--json"))["requests"]]
    _age(cache, timedelta(minutes=3))
    assert "node_info" in [r["kind"] for r in _document(probe(None, "--json"))["requests"]]


def test_force_asks_all_the_same_and_a_vain_request_moves_nothing(
    probe: Callable[..., Result], cache: Path
) -> None:
    probe(_daemon())
    _age(cache, timedelta(hours=2))
    before = read_asked(cache)
    daemon = _daemon(node_info=_received)

    result = probe(daemon, "--force-node-info")

    assert _ports(daemon)[0] == _Port.NODEINFO_APP
    assert "node info is left out" not in result.stderr
    assert read_asked(cache) == before


def test_a_request_the_node_got_and_left_unanswered_counts_too(
    probe: Callable[..., Result], cache: Path
) -> None:
    probe(_daemon(node_info=_received))
    _age(cache, timedelta(hours=3))

    result = probe(None)

    assert "asked 3 h ago, unanswered; the node may stay silent until" in result.stdout


@pytest.mark.parametrize(
    "script",
    [
        _silent,
        lambda r: [_error(r, mesh_pb2.Routing.Error.MAX_RETRANSMIT, sender=_GATEWAY)],
        lambda r: [_error(r, mesh_pb2.Routing.Error.NO_CHANNEL, sender=_TARGET)],
    ],
)
def test_a_request_the_node_did_not_read_does_not_count(
    probe: Callable[..., Result], script: Any
) -> None:
    probe(_daemon(node_info=script))
    assert "node_info" in [r["kind"] for r in _document(probe(None, "--json"))["requests"]]


def test_an_answer_that_was_not_recorded_is_said_to_be_so(probe: Callable[..., Result]) -> None:
    probe(_daemon(), "--no-record")
    assert "(not recorded in this database)" in probe(None).stdout


def test_with_only_node_info_wanted_there_is_nothing_to_ask(
    probe: Callable[..., Result], monkeypatch: pytest.MonkeyPatch
) -> None:
    probe(_daemon())
    daemon = _daemon()

    result = probe(daemon, *_ONLY_INFO, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert [r["code"] for r in _document(result)["refusals"]] == ["nothing_to_ask"]
    assert daemon.received == []


def test_no_hint_repeats_a_request_that_would_be_left_out(probe: Callable[..., Result]) -> None:
    result = probe(_daemon(node_info=_received), *_ONLY_INFO)
    assert result.exit_code == ExitCode.PROVISIONING
    assert not [line for line in next_commands(result.stderr) if line.startswith("mesh probe")]


@pytest.mark.parametrize("at", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"])
def test_odd_dates_in_the_files_mesh_keeps_lose_no_answer(
    probe: Callable[..., Result], cache: Path, db_path: Path, at: str
) -> None:
    """The requests are out by the time these files are written."""
    name = database_name(db_path)
    entry = {"node_id": "deadbe01", "is_received": True, "is_answered": True}
    asked = {**entry, "gateway": "deadbe0b", "at": at}
    line = {
        "v": 1,
        "kind": "recorded",
        "at": at,
        "observed_at": at,
        "database": name,
        "node_id": "deadbe01",
        "column": "long_name",
    }
    (cache / "learn").mkdir(mode=0o700, parents=True, exist_ok=True)
    (cache / ASKED_FILENAME).write_text(json.dumps({"v": 1, "node_info": [asked]}))
    (cache / JOURNAL_OF_CHANGES).write_text(json.dumps(line) + "\n")

    result = probe(_daemon(), "--json")

    assert result.exit_code == ExitCode.OK, result.output
    assert "long_name" in [change["column"] for change in _document(result)["recorded"]]
    assert [kept.gateway for kept in read_asked(cache)] == ["deadbe0a"]


def test_another_gateway_asks_for_itself(probe: Callable[..., Result], cache: Path) -> None:
    asked = Asked("deadbe0b", "deadbe01", datetime.now(tz=UTC), True, True)
    assert note_asked(cache, asked)
    assert "node_info" in [r["kind"] for r in _document(probe(None, "--json"))["requests"]]


def test_no_key_and_nothing_the_node_said_is_kept(
    probe: Callable[..., Result], cache: Path
) -> None:
    probe(_daemon())
    [entry] = json.loads((cache / ASKED_FILENAME).read_text(encoding="utf-8"))["node_info"]
    assert set(entry) == {
        "gateway",
        "node_id",
        "at",
        "is_received",
        "is_answered",
        "recorded_in",
    }


# --- the gateway from the settings -------------------------------------------------------


def test_the_settings_name_the_gateway_and_how_to_reach_it(probe: Callable[..., Result]) -> None:
    daemon = _daemon()
    result = probe(daemon)
    assert result.exit_code == ExitCode.OK, result.stderr
    assert len(_packets(daemon)) == 3


@pytest.mark.parametrize(
    ("options", "more", "says"),
    [
        ((), {"MESHPROVISION_GATEWAY": None}, "Say whose radio asks: --gateway NODE."),
        ((), {"MESHPROVISION_GATEWAY": "base"}, "MESHPROVISION_GATEWAY"),
        ((), {"MESHPROVISION_GATEWAY_PORT": "/dev/ttyACM0"}, "are both set"),
    ],
)
def test_a_gateway_that_is_not_clear_is_a_usage_error(
    probe: Callable[..., Result], options: tuple[str, ...], more: dict[str, Any], says: str
) -> None:
    result = probe(None, *options, **more)
    assert result.exit_code == ExitCode.CONFIG
    assert says in result.stderr


@pytest.mark.parametrize(
    ("options", "target"),
    [
        ((), ("192.0.2.1", None)),
        (("--host", "192.0.2.7"), ("192.0.2.7", None)),
        (("--port", "/dev/ttyACM7"), (None, "/dev/ttyACM7")),
        (("--gateway", "deadbe0a"), ("192.0.2.1", None)),
        (("--gateway", "deadbe0b"), (None, None)),  # that address is another node's
    ],
)
def test_what_is_typed_comes_before_the_settings(
    env: dict[str, str], options: tuple[str, ...], target: tuple[str | None, str | None]
) -> None:
    from types import SimpleNamespace

    from meshprovision.cli.probe import probe as command
    from meshprovision.cli.probe_options import _typed, resolve_reach

    words = [*options, "deadbe01"]
    context = command.make_context("probe", words)
    settings = SimpleNamespace(
        gateway="deadbe0a", gateway_host="192.0.2.1", gateway_port=None, gateway_ble_address=None
    )
    with context:
        reach = resolve_reach(SimpleNamespace(settings=settings), _typed(context.params))  # type: ignore[arg-type]
    assert (reach.transport.host, reach.transport.port) == target


def test_the_hint_of_a_dry_run_goes_by_the_settings(probe: Callable[..., Result]) -> None:
    result = probe(None)
    [command] = next_commands(result.stderr)
    assert command == "mesh probe deadbe01 --transmit"
    assert "add --host" not in result.stderr
    require_runnable(command)


def test_a_hint_to_another_command_spells_the_settings_out(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    """``mesh dm ask`` does not read them."""
    database = _seed(seed_db, **_FORK)
    commands = next_commands(probe(_daemon()).stderr)
    assert commands[-1] == "mesh dm ask deadbe01 ota --gateway BASE --host 192.0.2.1 --transmit"
    require_runnable(commands[-1], database)
