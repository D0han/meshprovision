"""``mesh dm ask --dry-run`` end to end: offline, read-only, and sending nothing."""

from __future__ import annotations

import base64
import dataclasses
import json
import socket
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import serial

from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ManagementMode, ref_for
from meshprovision.dm.airtime import JOURNAL_FILENAME
from meshprovision.health.history import TelemetryPoint
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.nodeid import NodeId
from tests.e2e.conftest import db_fingerprint, invoke

if TYPE_CHECKING:
    from click.testing import CliRunner, Result

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_KEY = base64.b64encode(bytes(range(32))).decode("ascii")
_TARGET_KEY = base64.b64encode(bytes(range(1, 33))).decode("ascii")


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch, bus: DeviceBus) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("mesh dm ask opened a connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(serial.Serial, "open", refuse)
    monkeypatch.setattr(serial, "serial_for_url", refuse)
    yield
    assert bus.targets == ()


@pytest.fixture
def ask(runner: CliRunner, env: dict[str, str]) -> Callable[..., Result]:
    def _run(*argv: str) -> Result:
        return invoke(runner, ["dm", "ask", *argv], env)

    return _run


@pytest.fixture
def database(seed_db: Callable[..., Path]) -> Path:
    return seed_db(
        nodes=[
            NodeRecord(
                node_id="deadbe01",
                management=ManagementMode.TEMPLATE,
                firmware_version="2.8.4.2612262108",
                build_env="rak4631-tiny-router",
                authorized_admin_keys=("deadbe0a_pub",),
            ),
            NodeRecord(
                node_id="deadbe02",
                management=ManagementMode.TEMPLATE,
                firmware_version="2.8.4.2612262108",
                build_env="rak4631",
                authorized_admin_keys=("deadbe0a_pub",),
            ),
            NodeRecord(
                node_id="deadbe0a",
                management=ManagementMode.TEMPLATE,
                firmware_version="2.8.4",
            ),
        ],
        keys=[
            KeyRecord(
                key_ref=ref_for(node_id, KeyType.ADMIN_PUBLIC),
                owner_node_id=node_id,
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=key,
            )
            for node_id, key in (("deadbe0a", _KEY), ("deadbe01", _TARGET_KEY))
        ],
    )


def _document(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def _codes(findings: list[dict[str, str]]) -> list[str]:
    return [finding["code"] for finding in findings]


def _journal(env: dict[str, str], text: str) -> Path:
    path = Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME
    path.parent.mkdir(parents=True, mode=0o700)
    path.parent.parent.chmod(0o700)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("flags", "text"),
    [
        ((), "needs --dry-run or --transmit"),
        (("--transmit", "--dry-run"), "not both"),
        (("--transmit", "--dry-run", "--host", "192.0.2.1"), "not both"),
    ],
)
def test_without_exactly_one_mode_it_stops_before_reading_anything(
    ask: Callable[..., Result],
    env: dict[str, str],
    tmp_path: Path,
    flags: tuple[str, ...],
    text: str,
) -> None:
    env["MESHPROVISION_DB_PATH"] = str(tmp_path / "missing.ods")
    env["MESHPROVISION_TEMPLATE_PATH"] = str(tmp_path / "missing.yaml")

    result = ask("deadbe01", "ver", "--gateway", "deadbe0a", *flags)

    assert result.exit_code == 2
    assert text in " ".join(result.stderr.split())
    assert "not found" not in result.stderr
    assert result.stdout == ""


def test_the_gateway_is_required(ask: Callable[..., Result]) -> None:
    result = ask("deadbe01", "ver", "--dry-run")

    assert result.exit_code == 2
    assert "--gateway" in result.stderr


def test_an_unknown_command_is_a_usage_error(ask: Callable[..., Result]) -> None:
    assert ask("deadbe01", "seed", "--gateway", "deadbe0a", "--dry-run").exit_code == 2


def test_an_allowed_dry_run_writes_nothing(
    ask: Callable[..., Result], env: dict[str, str], database: Path
) -> None:
    before = db_fingerprint(database)

    result = ask("deadbe01", "!ver", "--gateway", "deadbe0a", "--dry-run", "--json")

    assert result.exit_code == 0, result.output
    document = _document(result)
    assert document["dry_run"] is True
    assert document["sent"] is False
    assert document["node"] == "!deadbe01"
    assert document["command"] == "ver"
    assert document["verdict"] == "allowed"
    assert document["firmware"]["build_env"] == "rak4631-tiny-router"
    assert document["gateway"]["node"] == "!deadbe0a"
    assert document["gateway"]["authorization"] == "authorized"
    assert document["requests"][0]["text"] == "!ver"
    assert document["estimate"]["spent_seconds"] == 0
    assert _KEY not in result.output
    assert _TARGET_KEY not in result.output
    assert db_fingerprint(database) == before
    assert not Path(env["MESHPROVISION_CACHE_DIR"]).exists()


def test_the_text_report_says_nothing_was_sent(ask: Callable[..., Result], database: Path) -> None:
    result = ask("deadbe01", "directs", "--gateway", "deadbe0a", "--dry-run")

    flat = " ".join(result.stdout.split())
    assert result.exit_code == 0, result.output
    assert "nothing was sent" in flat
    assert "Verdict: allowed offline" in flat
    assert "page_count_unknown" in flat


def test_a_refusal_still_prints_the_report(ask: Callable[..., Result], database: Path) -> None:
    result = ask("deadbe02", "ota", "--gateway", "deadbe0a", "--dry-run", "--json")

    assert result.exit_code == 5
    assert _codes(_document(result)["refusals"]) == [
        "no_lora_ota",
        "target_key_unknown",
    ]


def test_the_journal_is_read_and_left_alone(
    ask: Callable[..., Result], env: dict[str, str], database: Path
) -> None:
    charge = {"time": time.time() - 5, "node_id": "deadbe01", "relay_seconds": 36.0}
    path = _journal(env, json.dumps({"version": 1, "charges": [charge]}))
    before = db_fingerprint(path)

    result = ask("deadbe01", "ver", "--gateway", "deadbe0a", "--dry-run", "--json")

    assert result.exit_code == 5
    assert _codes(_document(result)["refusals"]) == ["budget_spent", "too_soon"]
    assert _document(result)["estimate"]["spent_seconds"] == 36.0
    assert db_fingerprint(path) == before
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_a_damaged_journal_refuses(
    ask: Callable[..., Result], env: dict[str, str], database: Path
) -> None:
    _journal(env, "{")

    result = ask("deadbe01", "ver", "--gateway", "deadbe0a", "--dry-run", "--json")

    assert result.exit_code == 5
    assert _codes(_document(result)["refusals"]) == ["budget_spent"]
    assert _document(result)["estimate"]["spent_seconds"] is None


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"override_duty_cycle": True}, "override_duty_cycle"),
        ({"use_preset": False}, "preset_not_modelled"),
        ({"region": "US"}, "region_not_modelled"),
    ],
)
def test_the_templates_lora_settings_reach_the_rules(
    ask: Callable[..., Result],
    env: dict[str, str],
    database: Path,
    write_template: Callable[..., Path],
    overrides: dict[str, Any],
    code: str,
) -> None:
    lora = {
        "region": "EU_868",
        "use_preset": True,
        "modem_preset": "MEDIUM_FAST",
        "hop_limit": 5,
        "tx_enabled": True,
    }
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(lora=lora))
    allowed = ask("deadbe01", "ver", "--gateway", "deadbe0a", "--dry-run", "--json")
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(lora={**lora, **overrides}))
    refused = ask("deadbe01", "ver", "--gateway", "deadbe0a", "--dry-run", "--json")

    assert allowed.exit_code == 0, allowed.output
    assert len(_document(allowed)["estimate"]["timings"]) == 6
    assert refused.exit_code == 5
    assert code in _codes(_document(refused)["refusals"])


def test_an_unknown_node_and_gateway(ask: Callable[..., Result], database: Path) -> None:
    result = ask("deadbe99", "ver", "--gateway", "deadbe98", "--dry-run", "--json")

    assert result.exit_code == 5
    assert _codes(_document(result)["refusals"]) == ["not_in_database", "gateway_not_in_database"]


def test_the_asked_nodes_own_load_is_read_from_the_health_history(
    ask: Callable[..., Result], env: dict[str, str], database: Path
) -> None:
    store = HistoryStore(Path(env["MESHPROVISION_CACHE_DIR"]) / HISTORY_DIRNAME)
    point = TelemetryPoint(time.time() - 600, air_util_tx=6.0)
    node = NodeId.from_hex("deadbe01")
    store.update(node, lambda history: dataclasses.replace(history, telemetry=(point,)))
    before = db_fingerprint(store.path_for(node))

    result = ask("deadbe01", "ver", "--gateway", "deadbe0a", "--dry-run", "--json")

    assert result.exit_code == 5
    assert _codes(_document(result)["refusals"]) == ["destination_busy"]
    assert _document(result)["destination_air_util_tx"]["percent"] == 6.0
    assert db_fingerprint(store.path_for(node)) == before


def test_a_dry_run_ignores_how_to_reach_the_gateway(
    ask: Callable[..., Result], database: Path
) -> None:
    plain = ask("deadbe01", "ver", "--gateway", "deadbe0a", "--dry-run")
    given = ask("deadbe01", "ver", "--gateway", "deadbe0a", "--dry-run", "--host", "192.0.2.1")

    assert given.exit_code == 0
    assert given.stdout == plain.stdout
