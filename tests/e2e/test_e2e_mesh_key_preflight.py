"""The pre-flight mesh key check of ``mesh provision`` and ``mesh admin bootstrap``.

The device's key is looked up in a seeded ``mesh network`` key store; stale
data is fetched (raw packets only) through a respx-mocked lorastats.pl.
"""

from __future__ import annotations

import base64
import importlib
import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
import respx

from meshprovision.crypto.keys import generate_keypair
from meshprovision.crypto.redact import fingerprint
from meshprovision.crypto.weakkeys import MESH_CLONE_KEY_REASON
from meshprovision.datasources.lorastats import LORASTATS_BASE_URL, LORASTATS_NODES_PATH
from meshprovision.datasources.lorastats_packets import lorastats_naive_tz
from meshprovision.datasources.lorastats_region import LORASTATS_PACKETS_RAW_PATH
from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME, RegionMemo
from meshprovision.db import locking, ods, ods_write
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.observed_keys import observed_owner
from meshprovision.db.schema import KeyOrigin, KeyType
from meshprovision.network.keys import KeySeen
from meshprovision.network.keystore import KeyStore
from meshprovision.network.store import NETWORK_DIRNAME, RegionStore
from meshprovision.nodeid import NodeId
from tests.e2e.conftest import FakeMeshInterface, invoke
from tests.unit.network_fixtures import FRIEND_IDS

if TYPE_CHECKING:
    from click.testing import CliRunner, Result

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_NODE = "deadbe01"
_PORT = ("--port", "/dev/ttyFAKE0")
_DAY = 86400.0
_FW_28 = "2.8.0.47db0e3"


class _Lorastats:
    """respx routes for PL's PacketsRaw and Nodes, recording every request."""

    def __init__(self, *, status: int = 200) -> None:
        self.status = status
        self.raw: list[httpx.Request] = []
        self.listed: list[httpx.Request] = []
        self.router = respx.MockRouter(assert_all_called=False)
        base = LORASTATS_BASE_URL
        self.router.get(url__startswith=base + LORASTATS_PACKETS_RAW_PATH.format(region="PL")).mock(
            side_effect=self._raw
        )
        self.router.get(url__startswith=base + LORASTATS_NODES_PATH.format(region="PL")).mock(
            side_effect=self._nodes
        )

    def _raw(self, request: httpx.Request) -> httpx.Response:
        self.raw.append(request)
        return httpx.Response(self.status, json=[])

    def _nodes(self, request: httpx.Request) -> httpx.Response:
        self.listed.append(request)
        return httpx.Response(200, json=[])


@contextmanager
def _lorastats(**kwargs: int) -> Iterator[_Lorastats]:
    source = _Lorastats(**kwargs)
    with source.router:
        yield source


def _directory(env: dict[str, str]) -> Path:
    return Path(env["MESHPROVISION_CACHE_DIR"]) / NETWORK_DIRNAME


def _seed(
    env: dict[str, str], node: str, digest: str | None, *, fetched_ago: float = 3600.0
) -> None:
    """Store PL as fetched ``fetched_ago`` seconds ago, the key on 13 ids, ``node`` in PL."""
    now = time.time()
    directory = _directory(env)
    RegionStore(directory).update("PL", [], fetched_at=now - fetched_ago)
    if digest is not None:
        hour = int(now // 3600 * 3600) - 3600
        seen = [
            KeySeen(other, digest, now - 20 * _DAY + n, now - 3000 + n, (hour - 20 * 86400, hour))
            for n, other in enumerate(FRIEND_IDS)
        ]
        KeyStore(directory).update("PL", seen)
    RegionMemo(Path(env["MESHPROVISION_CACHE_DIR"]) / REGION_MEMO_FILENAME).remember(
        NodeId.from_hex(node), "PL"
    )


def _provisioned(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, **kwargs: object
) -> FakeMeshInterface:
    """Provision a factory device once, offline, so it holds a key on file."""
    iface = bus.use(FakeMeshInterface(_NODE, **kwargs))  # type: ignore[arg-type]
    first = invoke(runner, ["provision", *_PORT, "--yes", "--no-fetch"], env)
    assert first.exit_code == 0, first.output
    iface.localNode.written_sections.clear()
    return iface


def _no_key_leaks(result: Result, key: bytes) -> None:
    for stream in (result.stdout, result.stderr):
        assert base64.b64encode(key).decode("ascii") not in stream
        assert key.hex() not in stream


def test_a_key_heard_on_thirteen_other_ids_is_regenerated_with_the_mesh_reason(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    iface = _provisioned(runner, env, bus)
    key = bytes(iface.security.public_key)
    _seed(env, _NODE, fingerprint(key, chars=16))

    with _lorastats() as lorastats:
        result = invoke(runner, ["provision", *_PORT, "--yes", "--json"], env)

    assert result.exit_code == 0, result.output
    assert lorastats.raw == [] and lorastats.listed == []
    document = json.loads(result.stdout)
    assert document["plan"]["key_plan"]["regenerate"] is True
    assert document["plan"]["key_plan"]["regenerate_reason"] == MESH_CLONE_KEY_REASON
    check = document["mesh_key_check"]
    assert (check["verdict"], check["severity"]) == ("clone", "critical")
    assert check["others"] == list(FRIEND_IDS)
    assert check["key"] == fingerprint(key, chars=16)
    codes = [w["code"] for w in document["plan"]["warnings"]]
    assert "mesh_key_elsewhere" in codes
    assert bytes(iface.security.public_key) != key
    _no_key_leaks(result, key)


def test_the_text_plan_names_the_clone_by_its_short_digest(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    iface = _provisioned(runner, env, bus)
    key = bytes(iface.security.public_key)
    _seed(env, _NODE, fingerprint(key, chars=16))

    result = invoke(runner, ["provision", *_PORT, "--dry-run", "--no-fetch"], env)

    assert result.exit_code == 0, result.output
    assert f"Mesh key check: {fingerprint(key)} is advertised by 13 other id(s)" in result.stderr
    assert f"{FRIEND_IDS[0]}, {FRIEND_IDS[1]}, {FRIEND_IDS[2]} and 10 more" in result.stderr
    _no_key_leaks(result, key)


def test_no_other_id_is_an_info_line_with_the_coverage_caveat(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    iface = _provisioned(runner, env, bus)
    _seed(env, _NODE, None)

    result = invoke(runner, ["provision", *_PORT, "--yes", "--json"], env)

    assert result.exit_code == 0, result.output
    key = bytes(iface.security.public_key)
    assert f"Mesh key check: {fingerprint(key)} is advertised by no other id in PL" in (
        result.stderr
    )
    assert "no finding is not proof of clean" in result.stderr
    document = json.loads(result.stdout)
    assert document["mesh_key_check"]["verdict"] == "not-seen"
    assert document["plan"]["key_plan"]["regenerate"] is False


def test_nothing_stored_says_the_key_was_not_checked(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    _provisioned(runner, env, bus)

    result = invoke(runner, ["provision", *_PORT, "--yes", "--no-fetch", "--json"], env)

    assert result.exit_code == 0, result.output
    assert "the key was NOT checked against the mesh" in result.stderr
    assert json.loads(result.stdout)["mesh_key_check"]["verdict"] == "no-data"


def test_a_stale_store_is_fetched_once_for_the_last_day_without_a_node_list(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    _provisioned(runner, env, bus)
    _seed(env, _NODE, None, fetched_ago=9 * _DAY)

    with _lorastats() as lorastats:
        result = invoke(runner, ["provision", *_PORT, "--yes"], env)

    assert result.exit_code == 0, result.output
    assert len(lorastats.raw) == 1
    assert lorastats.listed == []
    since = datetime.fromisoformat(lorastats.raw[0].url.params["since"])
    asked = since.replace(tzinfo=lorastats_naive_tz()).timestamp()
    assert time.time() - 27 * 3600 <= asked <= time.time() - 24 * 3600
    assert "Refreshing key data for PL (9 days old)..." in result.stderr
    assert "key data is" not in result.stderr


def test_a_lorastats_outage_is_a_note_and_provisioning_completes(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    _provisioned(runner, env, bus)
    _seed(env, _NODE, None, fetched_ago=9 * _DAY)

    with _lorastats(status=503) as lorastats:
        result = invoke(runner, ["provision", *_PORT, "--yes"], env)

    assert result.exit_code == 0, result.output
    assert lorastats.raw
    assert "warning: PL: key data not refreshed:" in result.stderr
    assert (
        "warning: PL key data is 9 days old (fetch failed); a clone heard since then is not seen"
    ) in result.stderr


def test_no_fetch_asks_nothing_and_says_the_data_is_stale(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    _provisioned(runner, env, bus)
    _seed(env, _NODE, None, fetched_ago=9 * _DAY)

    with _lorastats() as lorastats:
        result = invoke(runner, ["provision", *_PORT, "--yes", "--no-fetch"], env)

    assert result.exit_code == 0, result.output
    assert lorastats.raw == [] and lorastats.listed == []
    assert "PL key data is 9 days old (--no-fetch)" in result.stderr


def test_without_a_contact_nothing_is_asked_and_provisioning_completes(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    _provisioned(runner, env, bus)
    _seed(env, _NODE, None, fetched_ago=9 * _DAY)
    offline = {k: v for k, v in env.items() if k != "MESHPROVISION_CONTACT"}

    with _lorastats() as lorastats:
        result = invoke(runner, ["provision", *_PORT, "--yes"], offline)

    assert result.exit_code == 0, result.output
    assert lorastats.raw == [] and lorastats.listed == []
    assert "MESHPROVISION_CONTACT is not set: key data not refreshed" in result.stderr
    assert "PL key data is 9 days old (no contact)" in result.stderr


def test_a_mesh_clone_of_an_admin_bearing_node_warns_and_never_refuses(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    iface = bus.use(FakeMeshInterface(_NODE))
    bootstrap = invoke(
        runner, ["admin", "bootstrap", *_PORT, "--ref", "ADMIN1", "--yes", "--no-fetch"], env
    )
    assert bootstrap.exit_code == 0, bootstrap.output
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1"]))
    key = bytes(iface.security.public_key)
    _seed(env, _NODE, fingerprint(key, chars=16))
    iface.localNode.written_sections.clear()

    result = invoke(runner, ["provision", *_PORT, "--yes", "--no-fetch", "--json"], env)

    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["plan"]["key_plan"]["regenerate"] is False
    assert document["mesh_key_check"]["verdict"] == "clone"
    [warning] = [w for w in document["plan"]["warnings"] if w["code"] == "mesh_key_elsewhere"]
    assert "The key is not regenerated: this node backs admin key(s)" in warning["message"]
    assert "ADMIN1_pub" in warning["message"]
    assert bytes(iface.security.public_key) == key
    _no_key_leaks(result, key)


def _clone_warning_only(result: Result, iface: FakeMeshInterface, key: bytes) -> None:
    """The mesh clone is a plan warning naming ADMIN1_pub: no refusal, no new key."""
    assert result.exit_code == 0, result.output
    document, _ = json.JSONDecoder().raw_decode(result.stdout)
    assert document["plan"]["key_plan"]["regenerate"] is False
    assert document["mesh_key_check"]["verdict"] == "clone"
    [warning] = [w for w in document["plan"]["warnings"] if w["code"] == "mesh_key_elsewhere"]
    assert "The key is not regenerated: this node backs admin key(s)" in warning["message"]
    assert "ADMIN1_pub" in warning["message"]
    assert bytes(iface.security.public_key) == key
    _no_key_leaks(result, key)


@pytest.mark.parametrize("admin_nodes", [["ADMIN1"], []])
def test_bootstrap_under_an_imported_admin_ref_only_warns_about_a_mesh_clone(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
    admin_nodes: list[str],
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=admin_nodes))
    keypair = generate_keypair()
    imported = invoke(runner, ["admin", "import", f"ADMIN1={keypair.public_b64}"], env)
    assert imported.exit_code == 0, imported.output
    iface = FakeMeshInterface(_NODE, short_name="XR7", long_name="Radio")
    security = iface.localNode.localConfig.security
    security.public_key = keypair.public
    security.private_key = keypair.private.reveal()
    bus.use(iface)
    _seed(env, _NODE, fingerprint(keypair.public, chars=16))

    result = invoke(
        runner,
        ["admin", "bootstrap", *_PORT, "--ref", "ADMIN1", "--yes", "--no-fetch", "--json"],
        env,
    )

    _clone_warning_only(result, iface, keypair.public)
    database = ods.load_database(Path(env["MESHPROVISION_DB_PATH"]))
    rows = {row["key_ref"]: row for row in database.keys}
    assert KeyRecord.from_row(rows["ADMIN1_pub"]).material() == keypair.public


def test_a_bootstrap_rerun_only_warns_about_a_mesh_clone_of_its_own_key(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=[]))
    iface = bus.use(FakeMeshInterface(_NODE))
    command = ["admin", "bootstrap", *_PORT, "--ref", "ADMIN1", "--yes", "--no-fetch"]
    first = invoke(runner, command, env)
    assert first.exit_code == 0, first.output
    key = bytes(iface.security.public_key)
    _seed(env, _NODE, fingerprint(key, chars=16))

    result = invoke(runner, [*command, "--json"], env)

    _clone_warning_only(result, iface, key)


def _add_key(env: dict[str, str], record: KeyRecord) -> None:
    path = Path(env["MESHPROVISION_DB_PATH"])
    database = ods.load_database(path)
    ods_write.write_database(
        path, nodes=list(database.nodes), keys=[*database.keys, record.to_row()], backup=False
    )


def _regenerated_for_the_clone(result: Result) -> None:
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["plan"]["key_plan"]["regenerate"] is True
    assert document["plan"]["key_plan"]["regenerate_reason"] == MESH_CLONE_KEY_REASON
    [warning] = [w for w in document["plan"]["warnings"] if w["code"] == "mesh_key_elsewhere"]
    assert "backs admin key(s)" not in warning["message"]


def test_a_spare_admin_ref_holding_the_key_does_not_stop_the_regeneration(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    """r84 C1: a ref in no admin_nodes is not a functioning admin key."""
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=[]))
    iface = _provisioned(runner, env, bus)
    key = bytes(iface.security.public_key)
    _add_key(
        env,
        KeyRecord.from_material("SPARE", KeyType.ADMIN_PUBLIC, key, origin=KeyOrigin.IMPORTED),
    )
    _seed(env, _NODE, fingerprint(key, chars=16))

    result = invoke(runner, ["provision", *_PORT, "--yes", "--no-fetch", "--json"], env)

    _regenerated_for_the_clone(result)
    assert bytes(iface.security.public_key) != key


def test_an_observed_ref_of_the_key_does_not_stop_the_regeneration(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    """r84 C1: untrusted observed-* evidence never blocks remediation."""
    iface = _provisioned(runner, env, bus)
    key = bytes(iface.security.public_key)
    _add_key(
        env,
        KeyRecord.from_material(
            observed_owner(key), KeyType.ADMIN_PUBLIC, key, origin=KeyOrigin.CAPTURED
        ),
    )
    _seed(env, _NODE, fingerprint(key, chars=16))

    result = invoke(runner, ["provision", *_PORT, "--yes", "--no-fetch", "--json"], env)

    _regenerated_for_the_clone(result)
    assert bytes(iface.security.public_key) != key


def test_bootstrap_runs_the_check_and_takes_no_fetch(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    _provisioned(runner, env, bus)
    _seed(env, _NODE, None, fetched_ago=9 * _DAY)

    with _lorastats() as lorastats:
        result = invoke(
            runner,
            ["admin", "bootstrap", *_PORT, "--ref", "ADMIN1", "--yes", "--no-fetch", "--json"],
            env,
        )

    assert result.exit_code == 0, result.output
    assert lorastats.raw == []
    assert "PL key data is 9 days old (--no-fetch)" in result.stderr
    document, _ = json.JSONDecoder().raw_decode(result.stdout)
    assert document["mesh_key_check"]["verdict"] == "not-seen"


def test_a_mesh_clone_regeneration_on_firmware_2_8_changes_the_node_id(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    iface = FakeMeshInterface(_NODE, firmware_version=_FW_28, derive_id_from_key=True)
    iface.localNode.localConfig.lora.region = 3  # EU_868, as the example template wants
    bus.use(iface)
    first = invoke(runner, ["provision", *_PORT, "--yes", "--no-fetch"], env)
    assert first.exit_code == 0, first.output
    key = bytes(iface.security.public_key)
    _seed(env, iface.nid.hex, fingerprint(key, chars=16))

    result = invoke(runner, ["provision", *_PORT, "--yes", "--no-fetch", "--json"], env)

    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["plan"]["key_plan"]["regenerate_reason"] == MESH_CLONE_KEY_REASON
    assert "node_id_changes" in [w["code"] for w in document["plan"]["warnings"]]


_FLEET = "d00000bc"


def _fleet_in_pl(env: dict[str, str], seed_db: Callable[..., Path]) -> None:
    """Put another node of ours in the database, remembered in PL, so PL is our region."""
    seed_db(nodes=[NodeRecord(node_id=_FLEET, short_name="MT01", long_name="Our other")])
    RegionMemo(Path(env["MESHPROVISION_CACHE_DIR"]) / REGION_MEMO_FILENAME).remember(
        NodeId.from_hex(_FLEET), "PL"
    )


def _keyed_device(bus: DeviceBus) -> tuple[FakeMeshInterface, bytes]:
    """A configured (non-factory) device holding a fresh keypair."""
    keypair = generate_keypair()
    iface = FakeMeshInterface(_NODE, short_name="Adpt", long_name="Adopted node")
    security = iface.localNode.localConfig.security
    security.public_key = keypair.public
    security.private_key = keypair.private.reveal()
    bus.use(iface)
    return iface, keypair.public


def test_adopt_warns_about_a_mesh_clone_and_still_records_the_node(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    _, key = _keyed_device(bus)
    _seed(env, _NODE, fingerprint(key, chars=16))

    with _lorastats() as lorastats:
        result = invoke(runner, ["adopt", *_PORT, "--yes", "--json"], env)

    assert result.exit_code == 0, result.output
    assert lorastats.raw == []
    document = json.loads(result.stdout)
    assert document["mesh_key_check"]["verdict"] == "clone"
    assert document["mesh_key_check"]["severity"] == "critical"
    assert any(
        w.startswith(f"Mesh key check: {fingerprint(key)} is advertised by 13 other id(s)")
        for w in document["warnings"]
    )
    rows = ods.load_database(Path(env["MESHPROVISION_DB_PATH"])).nodes
    assert [row["node_id"] for row in rows] == [_NODE]
    _no_key_leaks(result, key)


def test_adopt_with_no_fetch_asks_nothing(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    _fleet_in_pl(env, seed_db)
    _keyed_device(bus)
    _seed(env, _NODE, None, fetched_ago=9 * _DAY)

    with _lorastats() as lorastats:
        result = invoke(runner, ["adopt", *_PORT, "--yes", "--no-fetch", "--json"], env)

    assert result.exit_code == 0, result.output
    assert lorastats.raw == [] and lorastats.listed == []
    document = json.loads(result.stdout)
    assert document["mesh_key_check"]["verdict"] == "not-seen"
    assert (
        "PL key data is 9 days old (--no-fetch); a clone heard since then is not seen"
        in document["warnings"]
    )
    assert document["mesh_key_check"]["notes"] == [
        "PL key data is 9 days old (--no-fetch); a clone heard since then is not seen"
    ]


def test_adopt_keeps_the_stale_note_beside_a_clone_finding(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    """r89-check C4: a finding does not hide how old its data is, in the JSON either."""
    _fleet_in_pl(env, seed_db)
    _, key = _keyed_device(bus)
    _seed(env, _NODE, fingerprint(key, chars=16), fetched_ago=9 * _DAY)

    result = invoke(runner, ["adopt", *_PORT, "--yes", "--no-fetch", "--json"], env)

    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    note = "PL key data is 9 days old (--no-fetch); a clone heard since then is not seen"
    assert document["mesh_key_check"]["verdict"] == "clone"
    assert document["mesh_key_check"]["notes"] == [note]
    assert note in document["warnings"]
    _no_key_leaks(result, key)


def test_adopt_fetches_a_stale_region_once(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    _fleet_in_pl(env, seed_db)
    _keyed_device(bus)
    _seed(env, _NODE, None, fetched_ago=9 * _DAY)

    with _lorastats() as lorastats:
        result = invoke(runner, ["adopt", *_PORT, "--yes"], env)

    assert result.exit_code == 0, result.output
    assert len(lorastats.raw) == 1
    assert lorastats.listed == []
    assert "is advertised by no other id in PL" in result.stderr


def test_health_reports_our_key_on_other_ids_without_changing_the_exit_code(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    iface = _provisioned(runner, env, bus)
    key = bytes(iface.security.public_key)
    _seed(env, _NODE, fingerprint(key, chars=16), fetched_ago=9 * _DAY)

    with _lorastats() as lorastats:
        result = invoke(runner, ["health", "--no-fetch", "--json"], env)

    assert result.exit_code == 0, result.output
    assert lorastats.raw == [] and lorastats.listed == []
    document = json.loads(result.stdout)
    keys = document["keys"]
    assert (keys["checked"], keys["our_key_elsewhere"], keys["critical"]) == (True, 13, 13)
    assert keys["stale_regions"] == ["PL"]
    assert document["key_notes"] == [
        "PL key data is 9 days old (--no-fetch); a clone heard since then is not seen"
    ]
    _no_key_leaks(result, key)


def test_health_text_carries_the_keys_line(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    iface = _provisioned(runner, env, bus)
    _seed(env, _NODE, fingerprint(bytes(iface.security.public_key), chars=16))

    result = invoke(runner, ["health", "--no-fetch"], env)

    assert result.exit_code == 0, result.output
    assert "Keys: 13 of our keys advertised by another id" in result.stdout
    assert "See `mesh network keys`." in result.stdout


def test_bootstrap_under_its_own_hex_id_still_regenerates_a_mesh_clone(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    """r84 C1: ``--ref <own hex>`` names the node's own row, not an admin alias."""
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=[]))
    iface = _provisioned(runner, env, bus)
    key = bytes(iface.security.public_key)
    _seed(env, _NODE, fingerprint(key, chars=16))

    result = invoke(
        runner,
        ["admin", "bootstrap", *_PORT, "--ref", _NODE, "--yes", "--no-fetch", "--json"],
        env,
    )

    assert result.exit_code == 0, result.output
    document, _ = json.JSONDecoder().raw_decode(result.stdout)
    assert document["plan"]["key_plan"]["regenerate"] is True
    assert document["plan"]["key_plan"]["regenerate_reason"] == MESH_CLONE_KEY_REASON
    assert bytes(iface.security.public_key) != key


@pytest.mark.parametrize(
    ("module", "args"),
    [
        ("provision", ["provision", *_PORT, "--yes", "--no-fetch"]),
        ("admin", ["admin", "bootstrap", *_PORT, "--ref", "ADMIN1", "--yes", "--no-fetch"]),
        ("adopt", ["adopt", *_PORT, "--yes", "--no-fetch"]),
    ],
)
def test_the_key_data_is_loaded_before_the_database_lock_is_taken(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    monkeypatch: pytest.MonkeyPatch,
    module: str,
    args: list[str],
) -> None:
    """A week-old region's fetch may take a while: no other ``mesh`` may wait on the DB for it."""
    if module == "adopt":
        _keyed_device(bus)
    else:
        bus.use(FakeMeshInterface(_NODE))
    target = importlib.import_module(f"meshprovision.cli.{module}")
    real = target.preflight_key_data
    lock = locking.lock_path_for(Path(env["MESHPROVISION_DB_PATH"]))
    busy: list[bool] = []

    def spy(*args: object, **kwargs: object) -> object:
        with locking.try_lock(lock) as held_elsewhere:
            busy.append(held_elsewhere)
        return real(*args, **kwargs)

    monkeypatch.setattr(target, "preflight_key_data", spy)

    result = invoke(runner, args, env)

    assert result.exit_code == 0, result.output
    assert busy == [False]
