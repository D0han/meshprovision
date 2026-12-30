"""``mesh probe`` and ``!ver``: a node on the nightly fork, as in ``test_e2e_probe.py``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from meshtastic.protobuf import mesh_pb2, portnums_pb2

from meshprovision.db.schema import ManagementMode
from meshprovision.errors import ExitCode
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.fake_daemon import FakeDaemon, text_packet
from tests.e2e.test_e2e_dm_transmit import _TARGET_KEY, _VER, _packets, _settings, _stored
from tests.e2e.test_e2e_probe import (
    _METRICS,
    _answer,
    _daemon,
    _document,
    _outcomes,
    _ports,
    _seed,
    _short_waits,  # noqa: F401  # applies here too
    _silent,
)
from tests.hint_lines import next_commands, require_runnable

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_Port = portnums_pb2.PortNum

_FORK: dict[str, Any] = {
    "management": ManagementMode.TEMPLATE,
    "authorized_admin_keys": ("deadbe0a_pub",),
    "firmware_version": "2.8.3.2611010000",
    "build_env": "rak4631-tiny-router",
}


@pytest.fixture
def fork(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Result]:
    path = _seed(seed_db, **_FORK)

    def _run(daemon: FakeDaemon, *options: str) -> Result:
        daemon.install(monkeypatch)
        before = db_fingerprint(path)
        argv = ["probe", "deadbe01", "--gateway", "deadbe0a", "--host", "192.0.2.1", "--transmit"]
        result = invoke(runner, [*argv, *options], env)
        assert db_fingerprint(path) == before
        return result

    return _run


def test_a_node_with_lora_ota_is_asked_ver_last_and_the_answer_is_stored(
    fork: Callable[..., Result], env: dict[str, str]
) -> None:
    daemon = _daemon()

    result = fork(daemon, "--no-record")

    assert result.exit_code == ExitCode.OK, result.stderr
    last = _packets(daemon)[-1]
    assert last.decoded.payload == b"!ver"
    assert (last.pki_encrypted, last.public_key) == (True, _TARGET_KEY)
    assert not last.decoded.want_response
    [stored] = _stored(env)
    assert (stored["command"], stored["parts"]) == ("ver", _VER)
    assert "differs from database: firmware 2.8.3.2611010000 ->" in result.stderr
    commands = next_commands(result.stderr)
    assert any("dm record deadbe01" in command for command in commands)
    assert any("dm ask deadbe01 ota" in command for command in commands)
    for command in commands:
        require_runnable(command)


def test_a_gateway_that_does_not_know_the_node_asks_without_its_key(
    fork: Callable[..., Result],
) -> None:
    daemon = _daemon(
        settings=_settings(target_key=None), telemetry=lambda r: [_answer(r, _METRICS)]
    )
    result = fork(daemon, "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert not any(packet.pki_encrypted for packet in _packets(daemon))
    assert _Port.TEXT_MESSAGE_APP not in _ports(daemon)
    assert "version_left_out" in [note["code"] for note in _document(result)["notes"]]

    daemon = _daemon(settings=_settings(target_key=None))
    refused = fork(daemon, "--json", "--ver")
    assert refused.exit_code == ExitCode.PROVISIONING
    assert _packets(daemon) == []


def test_a_text_from_before_the_first_request_is_no_answer(fork: Callable[..., Result]) -> None:
    """``!ver`` is the first request here, and a text does not say what it answers."""
    old = mesh_pb2.FromRadio(packet=text_packet(_VER[0], key=_TARGET_KEY))
    known = _settings()
    daemon = _daemon(own_name="", settings=lambda: [*known(), old], version=_silent)

    result = fork(daemon, "--json", "--no-position", "--no-telemetry")

    assert _outcomes(result) == {"node_info": "not_sent", "version": "no_answer"}


def test_an_interrupt_while_the_answer_to_ver_is_stored_stores_it(
    fork: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from meshprovision.dm.store import ReplyStore

    add, calls = ReplyStore.add, []

    def _add(self: ReplyStore, *args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise KeyboardInterrupt
        return add(self, *args, **kwargs)

    monkeypatch.setattr(ReplyStore, "add", _add)

    assert fork(_daemon()).exit_code == ExitCode.INTERRUPTED
    [stored] = _stored(env)
    assert stored["parts"] == _VER


def test_an_interrupted_probe_keeps_the_answer_to_ver(
    fork: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from meshprovision.dm.ask import Answer

    add = Answer.add

    def _add(self: Answer, *args: Any, **kwargs: Any) -> None:
        add(self, *args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(Answer, "add", _add)

    assert fork(_daemon()).exit_code == ExitCode.INTERRUPTED
    [stored] = _stored(env)
    assert stored["parts"] == _VER[:1]


def test_an_answer_to_ver_that_cannot_be_stored_is_printed_first(
    fork: Callable[..., Result], env: dict[str, str]
) -> None:
    replies = Path(env["MESHPROVISION_CACHE_DIR"]) / "dm" / "replies"
    replies.parent.mkdir(parents=True, mode=0o700)
    replies.parent.parent.chmod(0o700)
    replies.write_text("in the way")

    result = fork(_daemon(), "--json")

    assert result.exit_code == ExitCode.DATASOURCE
    assert _outcomes(result)["version"] == "answered"
    assert _document(result)["reply_id"] is None


def test_a_version_left_out_is_told_with_the_answers(fork: Callable[..., Result]) -> None:
    daemon = _daemon(
        settings=_settings(target_key=None), telemetry=lambda r: [_answer(r, _METRICS)]
    )
    stderr = fork(daemon).stderr
    assert "Note: !ver is left out: " in stderr
    assert "path_unknown" not in stderr
    assert "Note: the path" not in stderr
