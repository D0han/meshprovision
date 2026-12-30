"""``mesh probe --ver`` of several nodes, only some of which can answer it, and silent nodes.

Node 01 runs the fork, is template-managed and has the gateway as an admin. Node 02 is only
observed. As in ``test_e2e_probe_many.py``, what went out is read off the fake gateway's end.
"""

from __future__ import annotations

import base64
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest
from meshtastic.protobuf import mesh_pb2, portnums_pb2

from meshprovision.cli import probe_transmit
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ManagementMode, ref_for
from meshprovision.errors import ExitCode
from meshprovision.learn.asked import Asked, note_asked
from meshprovision.remote.probe_plan import ProbeKind
from tests.e2e.conftest import invoke
from tests.e2e.fake_daemon import FakeDaemon, text_packet
from tests.e2e.test_e2e_dm_transmit import (
    _GATEWAY,
    _GATEWAY_KEY,
    _VER,
    _come_back_as,
    _journal,
    _packets,
)
from tests.e2e.test_e2e_probe import (
    _METRICS,
    _answer,
    _document,
    _short_waits,  # noqa: F401  # applies here too
)
from tests.e2e.test_e2e_probe_many import (
    _ALL_PORTS,
    _KEYS,
    _REACH,
    _asked,
    _every_port,
    _everything,
    _hills,
    _interrupt,
    _nothing,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_Port = portnums_pb2.PortNum
_BOTH: Final[tuple[str, ...]] = ("deadbe01", "deadbe02")
_VER_TO_01: Final[tuple[str, int]] = ("deadbe01", _Port.TEXT_MESSAGE_APP)
_REASON: Final[str] = "!ver is left out: !deadbe02 is not template-managed"


def _fork(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
    if request.decoded.portnum != _Port.TEXT_MESSAGE_APP:
        return _everything(request)
    key = _KEYS["deadbe01"]
    return [mesh_pb2.FromRadio(packet=text_packet(part, key=key)) for part in _VER]


def _hills_with_fork(**changes: Any) -> FakeDaemon:
    return _hills(**{"n01": _fork, **changes})


@pytest.fixture
def probe(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Result]:
    keys = {**{node: _KEYS[node] for node in _BOTH}, "deadbe0a": _GATEWAY_KEY}
    seed_db(
        nodes=[
            NodeRecord(
                node_id="deadbe01",
                long_name="Old 01",
                fleet="hills",
                management=ManagementMode.TEMPLATE,
                authorized_admin_keys=("deadbe0a_pub",),
                firmware_version="2.8.3.2611010000",
                build_env="rak4631",  # no LoRaOTA, so only --ver asks for the version
            ),
            NodeRecord(node_id="deadbe02", long_name="Old 02", fleet="hills"),
            NodeRecord(node_id="deadbe0a", management=ManagementMode.TEMPLATE, fleet="hills"),
        ],
        keys=[
            KeyRecord(
                key_ref=ref_for(node, KeyType.ADMIN_PUBLIC),
                owner_node_id=node,
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=base64.b64encode(key).decode("ascii"),
            )
            for node, key in keys.items()
        ],
    )
    monkeypatch.setattr(probe_transmit, "PAUSE_SECONDS", 0.3)

    def _run(daemon: FakeDaemon | None, *words: str) -> Result:
        if daemon is not None:
            daemon.install(monkeypatch)
        transmit = () if daemon is None else ("--transmit",)
        return invoke(runner, ["probe", *words, *_REACH, *transmit], env)

    return _run


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _answered_node_info(env: dict[str, str], *nodes: str) -> None:
    """Note that the nodes answered an hour ago, so that node info is left out."""
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    at = datetime.now(tz=UTC) - timedelta(hours=1)
    for node in nodes:
        note_asked(cache, Asked("deadbe0a", node, at, is_received=True, is_answered=True))


# --- --ver of several nodes --------------------------------------------------------------


@pytest.mark.parametrize("which", [_BOTH, ("--fleet", "hills")])
def test_only_the_node_that_can_answer_is_asked_ver_and_the_other_for_the_rest(
    probe: Callable[..., Result], which: tuple[str, ...]
) -> None:
    daemon = _hills_with_fork()

    result = probe(daemon, *which, "--ver")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert sorted(_asked(daemon)) == sorted([*_every_port(*_BOTH), _VER_TO_01])
    said = _one_line(result.stderr)
    assert f"Note: {_REASON}" in said
    assert said.count("(!ver left out)") == 1


def test_the_document_says_which_node_was_not_asked_ver_and_why(
    probe: Callable[..., Result],
) -> None:
    document = _document(probe(_hills_with_fork(), *_BOTH, "--ver", "--json"))

    one, two = document["results"]
    assert [answer["kind"] for answer in one["answers"]][-1] == "version"
    assert "version_left_out" not in [note["code"] for note in one["notes"]]
    [note] = [note for note in two["notes"] if note["code"] == "version_left_out"]
    assert note["message"].startswith(_REASON)
    assert [answer["kind"] for answer in two["answers"]] == ["node_info", "position", "telemetry"]
    assert (two["refusals"], two["not_asked"], two["exit_code"]) == ([], None, 0)


def test_what_is_left_out_is_neither_estimated_nor_charged(
    probe: Callable[..., Result], env: dict[str, str]
) -> None:
    def _costs(*options: str) -> tuple[list[float], float]:
        document = _document(probe(None, *_BOTH, "--json", *options))
        each = [one["estimate"]["ledger"]["relay_seconds"] for one in document["results"]]
        return each, document["airtime"]["relay_seconds"]

    (with_ver, other), total = _costs("--ver")
    (without, other_without), _ = _costs("--no-ver")
    assert with_ver > without
    assert other == other_without
    assert total == pytest.approx(with_ver + other, abs=0.01)

    probe(_hills_with_fork(), *_BOTH, "--ver")
    first, second = [charge["relay_seconds"] for charge in _journal(env)]
    assert first > second


def test_a_dry_run_names_the_node_and_the_reason(probe: Callable[..., Result]) -> None:
    result = probe(None, *_BOTH, "--ver")
    assert result.exit_code == ExitCode.OK, result.output
    assert f"note: {_REASON}" in _one_line(result.stdout)


def test_one_node_with_ver_is_still_refused(
    probe: Callable[..., Result], env: dict[str, str]
) -> None:
    daemon = _hills_with_fork()
    result = probe(daemon, "deadbe02", "--ver", "--json")
    assert result.exit_code == ExitCode.PROVISIONING
    assert "not_template_managed" in [one["code"] for one in _document(result)["refusals"]]
    assert (_packets(daemon), _journal(env)) == ([], [])


def test_one_node_with_ver_is_still_refused_once_connected(
    probe: Callable[..., Result], env: dict[str, str]
) -> None:
    daemon = _hills_with_fork(listed={"deadbe01": b""})
    result = probe(daemon, "deadbe01", "--ver", "--json")
    assert result.exit_code == ExitCode.PROVISIONING
    assert [one["code"] for one in _document(result)["refusals"]] == ["target_key_mismatch"]
    assert (_packets(daemon), _journal(env)) == ([], [])


def test_a_fleet_of_one_node_is_not_refused_for_ver(probe: Callable[..., Result]) -> None:
    """A fleet names no node, so nobody asked this one for its version by name."""
    document = _document(probe(None, "--fleet", "hills", "--ver", "--json"))
    assert document["verdict"] == "allowed"


def test_a_gateway_without_a_nodes_key_leaves_out_ver_for_that_node_only(
    probe: Callable[..., Result],
) -> None:
    def _by_channel(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        return _everything(request) if request.decoded.portnum != _Port.TELEMETRY_APP else []

    daemon = _hills_with_fork(n01=_by_channel, listed={"deadbe01": b""})

    result = probe(daemon, *_BOTH, "--ver", "--json")

    assert _asked(daemon) == _every_port(*_BOTH)
    first = _document(result)["results"][0]
    assert "version_left_out" in [note["code"] for note in first["notes"]]
    assert first["refusals"] == []


def test_a_run_with_nothing_left_to_ask_is_refused_and_says_why(
    probe: Callable[..., Result], env: dict[str, str]
) -> None:
    _answered_node_info(env, "deadbe02")
    words = ("--fleet", "hills", "--ver", "--no-position", "--no-telemetry", "--json")
    left = {one["node"]: one for one in _document(probe(None, *words))["left_out_nodes"]}
    assert left["!deadbe02"]["code"] == "nothing_to_ask"
    assert "node info is left out: " in left["!deadbe02"]["reason"]
    assert _REASON in left["!deadbe02"]["reason"]

    _answered_node_info(env, *_BOTH)
    daemon = _hills(listed={"deadbe01": b""})
    result = probe(daemon, *words)
    assert result.exit_code == ExitCode.PROVISIONING
    assert _packets(daemon) == []
    [first] = _document(result)["results"]
    assert "!ver is left out: " in first["not_asked"]


# --- a node from which nothing comes back ------------------------------------------------


def _heard(daemon: FakeDaemon, node: str, ago: float) -> FakeDaemon:
    """Have the gateway's node list say when it last heard a node."""
    build = daemon.settings

    def _build() -> list[mesh_pb2.FromRadio]:
        frames = [*build()]
        for frame in frames:
            if frame.node_info.num == int(node, 16):
                frame.node_info.last_heard = int(time.time() - ago)
        return frames

    daemon.settings = _build
    return daemon


def test_a_silent_node_gets_its_reasons_once_and_the_others_none(
    probe: Callable[..., Result],
) -> None:
    said = _one_line(probe(_hills_with_fork(n02=_nothing), *_BOTH).stderr)
    assert said.count("no answer and no acknowledgement") == len(_ALL_PORTS)
    assert said.count("Nothing came back from") == 1
    assert "Nothing came back from Old 02 for any request. Likely: " in said
    assert "`mesh db scan --host 192.0.2.1` (sends nothing)" in said


def test_a_silent_node_the_gateway_heard_lately_is_said_to_be_in_range(
    probe: Callable[..., Result],
) -> None:
    daemon = _heard(_hills_with_fork(n02=_nothing), "deadbe02", 1200)
    said = _one_line(probe(daemon, "deadbe02").stderr)
    assert "The gateway had heard it 20 min before, so it is probably in range" in said
    assert _asked(daemon) == _every_port("deadbe02")


@pytest.mark.parametrize("nodes", [("deadbe01",), _BOTH])
@pytest.mark.parametrize("last", [ProbeKind.NODE_INFO, ProbeKind.TELEMETRY])
def test_a_link_lost_during_the_wait_is_not_blamed_on_the_node(
    probe: Callable[..., Result],
    monkeypatch: pytest.MonkeyPatch,
    nodes: tuple[str, ...],
    last: ProbeKind,
) -> None:
    daemon = _hills_with_fork(n01=_nothing)
    drop = _come_back_as(daemon, _GATEWAY)
    original = probe_transmit._wait

    def _wait(packets: Any, collector: Any, kind: Any) -> None:
        original(packets, collector, kind)
        if kind is last:
            drop()

    monkeypatch.setattr(probe_transmit, "_wait", _wait)

    said = _one_line(probe(daemon, *nodes).stderr)

    assert said.count("The connection to the gateway was lost while Old 01 was being asked") == 1
    assert "Nothing came back" not in said


def test_an_answer_that_is_ignored_is_not_called_silence(probe: Callable[..., Result]) -> None:
    def _in_the_clear(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        is_telemetry = request.decoded.portnum == _Port.TELEMETRY_APP
        return [_answer(request, _METRICS, sender=request.to)] if is_telemetry else []

    said = _one_line(probe(_hills_with_fork(n02=_in_the_clear), *_BOTH).stderr)

    assert "Ignored packet(s): 1 not encrypted" in said
    assert "Nothing came back" not in said


def test_an_interrupted_wait_is_not_explained(probe: Callable[..., Result]) -> None:
    result = probe(_hills_with_fork(n02=_interrupt), *_BOTH)
    assert result.exit_code == ExitCode.INTERRUPTED
    assert "Nothing came back" not in result.stderr
