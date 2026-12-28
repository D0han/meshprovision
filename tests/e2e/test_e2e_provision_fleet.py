"""``mesh provision`` by fleet: whose settings and names a node gets, and who is left alone."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.db import ods
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyOrigin, KeyType, ManagementMode
from meshprovision.errors import AtomicWriteError, ExitCode
from meshprovision.nodeid import NodeId
from tests.e2e.conftest import FakeMeshInterface, db_fingerprint, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_FLEETS = """\
version: 1
fleets:
  hilltops:
    names: manual
    set: {device: {role: ROUTER_LATE}, sync_peers: false}
  pocket:
    set:
      short_name_pattern: "EX{n}{n}"
      long_name_pattern: "Example Mobile {n}{n}"
  town:
  friends: {manage: false}
"""
_NODE = "deadbe01"
_PROVISION = ["provision", "--port", "/dev/ttyFAKE0", "--yes"]
_NAMED = ["--short-name", "PEAK", "--long-name", "Example Peak"]
_ROUTER_LATE = 11


@pytest.fixture
def fleets_file(env: dict[str, str]) -> Path:
    path = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")
    path.write_text(_FLEETS, encoding="utf-8")
    return path


def _row(env: dict[str, str], node: str = _NODE) -> NodeRecord:
    loaded = ods.load_database(Path(env["MESHPROVISION_DB_PATH"]))
    [record] = [r for r in map(NodeRecord.from_row, loaded.nodes) if r.node_id == node]
    return record


def _managed(node: str = _NODE, **cells: Any) -> NodeRecord:
    return NodeRecord(node_id=node, management=ManagementMode.TEMPLATE, **cells)


def _plan(result: Result) -> dict[str, Any]:
    assert result.exit_code == 0, result.stderr
    plan = json.loads(result.stdout)["plan"]
    assert isinstance(plan, dict)
    return plan


def _untouched(device: FakeMeshInterface) -> bool:
    return not device.localNode.written_sections and not device.peer_calls


# --- no fleet ---------------------------------------------------------------------


@pytest.mark.parametrize("command", [["provision"], ["admin", "bootstrap"]])
@pytest.mark.parametrize("extra", [[], ["--enroll"], ["--dry-run"]], ids=["", "enroll", "dry-run"])
@pytest.mark.parametrize("management", list(ManagementMode))
@pytest.mark.parametrize("has_file", [True, False], ids=["not-defined", "no-file"])
def test_a_row_whose_fleet_is_defined_nowhere_is_refused(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    command: list[str],
    extra: list[str],
    management: ManagementMode,
    has_file: bool,
) -> None:
    fleets_file = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")
    if has_file:
        fleets_file.write_text(_FLEETS, encoding="utf-8")
    path = seed_db(nodes=[NodeRecord(node_id=_NODE, fleet="freinds", management=management)])
    device = bus.use(FakeMeshInterface(_NODE))
    before = db_fingerprint(path)

    result = invoke(runner, [*command, *_PROVISION[1:], *extra], env)

    assert result.exit_code == ExitCode.CONFIG
    text = "".join(result.stderr.split())
    assert "!deadbe01isinfleet'freinds'" in text
    assert str(fleets_file) in text
    assert "`meshfleetsetdeadbe01--no-fleet`" in text
    # Without a file --fleet is refused as well, so it is no way out there.
    assert ("--fleetNAME" in text) is has_file
    assert _untouched(device)
    assert db_fingerprint(path) == before


def test_a_file_changes_nothing_for_a_node_in_no_fleet(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[_managed(short_name="AB", long_name="Alpha", ble_pin="123456")])
    device = bus.use(FakeMeshInterface(_NODE))
    argv = [*_PROVISION, "--dry-run"]
    before = [invoke(runner, [*argv, *extra], env) for extra in ([], ["--json"])]
    Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml").write_text(
        _FLEETS, encoding="utf-8"
    )

    after = [invoke(runner, [*argv, *extra], env) for extra in ([], ["--json"])]

    assert [(r.stdout, r.stderr) for r in after] == [(r.stdout, r.stderr) for r in before]
    assert "fleet" not in _plan(after[1])
    applied = invoke(runner, _PROVISION, env)
    assert applied.exit_code == 0
    assert device.localNode.localConfig.device.role != _ROUTER_LATE
    assert _row(env).fleet == ""


# --- the fleet's settings ---------------------------------------------------------


@pytest.mark.usefixtures("fleets_file")
def test_provision_as_a_fleet_writes_its_settings_and_records_it(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    device = bus.use(FakeMeshInterface(_NODE))

    result = invoke(runner, [*_PROVISION, "--fleet", "Hilltops", *_NAMED], env)

    assert result.exit_code == 0, result.stderr
    assert "Fleet: hilltops (in the database: none; changed when this run succeeds)" in (
        " ".join(result.stderr.split())
    )
    assert device.localNode.localConfig.device.role == _ROUTER_LATE
    assert (device.user["shortName"], device.user["longName"]) == ("PEAK", "Example Peak")
    row = _row(env)
    assert (row.fleet, row.role) == ("hilltops", "ROUTER_LATE")
    assert (row.short_name, row.long_name) == ("PEAK", "Example Peak")

    again = invoke(runner, [*_PROVISION, "--dry-run"], env)
    assert "No changes needed." in again.stderr
    assert "Fleet: hilltops\n" in again.stderr


@pytest.mark.usefixtures("fleets_file")
def test_the_rows_fleet_applies_without_the_option(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[_managed(short_name="AB", long_name="Alpha", fleet="hilltops")])
    device = bus.use(FakeMeshInterface(_NODE))

    result = invoke(runner, _PROVISION, env)

    assert result.exit_code == 0, result.stderr
    assert device.localNode.localConfig.device.role == _ROUTER_LATE
    assert _row(env).fleet == "hilltops"


@pytest.mark.usefixtures("fleets_file")
def test_the_option_wins_over_the_row_and_moves_the_node_even_with_nothing_to_write(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[_managed(short_name="AB", long_name="Alpha", fleet="friends")])
    bus.use(FakeMeshInterface(_NODE))
    assert invoke(runner, [*_PROVISION, "--fleet", "town"], env).exit_code == 0
    assert _row(env).fleet == "town"

    result = invoke(runner, [*_PROVISION, "--fleet", "pocket"], env)

    assert result.exit_code == 0
    assert "No changes needed." in result.stderr
    row = _row(env)
    assert (row.fleet, row.short_name) == ("pocket", "AB")


@pytest.mark.usefixtures("fleets_file")
def test_a_dry_run_stores_nothing(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    path = seed_db(nodes=[_managed(short_name="AB", long_name="Alpha")])
    device = bus.use(FakeMeshInterface(_NODE))
    before = db_fingerprint(path)

    result = invoke(
        runner, [*_PROVISION, "--dry-run", "--json", "--fleet", "hilltops", *_NAMED], env
    )

    plan = _plan(result)
    assert plan["fleet"] == "hilltops"
    assert plan["name_change"]["desired_short_name"] == "PEAK"
    assert _untouched(device)
    assert db_fingerprint(path) == before


@pytest.mark.usefixtures("fleets_file")
def test_a_failed_run_does_not_record_the_fleet_and_says_what_to_pass_again(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    path = seed_db(nodes=[_managed(short_name="AB", long_name="Alpha", fleet="town")])
    bus.use(FakeMeshInterface(_NODE, fail_sections=frozenset({"device"})))
    before = db_fingerprint(path)

    result = invoke(runner, [*_PROVISION, "--fleet", "hilltops", *_NAMED], env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert db_fingerprint(path) == before
    assert "--fleet hilltops --short-name PEAK --long-name 'Example Peak'" in " ".join(
        result.stderr.split()
    )


@pytest.mark.usefixtures("fleets_file")
def test_a_failed_save_says_what_to_pass_again(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: ods.OdsDatabase, *args: object, **kwargs: object) -> None:
        raise AtomicWriteError("disk full", path="nodes_db.ods")

    monkeypatch.setattr(ods.OdsDatabase, "save", refuse)
    bus.use(FakeMeshInterface(_NODE))

    result = invoke(runner, [*_PROVISION, "--fleet", "pocket"], env)

    assert result.exit_code == ExitCode.DB
    assert "the same options: --fleet pocket" in " ".join(result.stderr.split())


@pytest.mark.usefixtures("fleets_file")
def test_the_fleet_follows_a_node_that_firmware_2_8_renumbers(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    device = FakeMeshInterface(_NODE, firmware_version="2.8.0", derive_id_from_key=True)
    device.localNode.localConfig.lora.region = 3  # EU_868, as the example template wants
    bus.use(device)

    result = invoke(runner, [*_PROVISION, "--fleet", "pocket"], env)

    assert result.exit_code == 0, result.stderr
    loaded = ods.load_database(Path(env["MESHPROVISION_DB_PATH"]))
    [row] = [NodeRecord.from_row(r) for r in loaded.nodes]
    assert row.node_id != _NODE
    assert (row.fleet, row.short_name) == ("pocket", "EX00")
    assert "give the next run" not in result.stderr


@pytest.mark.usefixtures("fleets_file")
def test_the_fleets_own_sync_peers_decides(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface(_NODE))

    hilltops = invoke(runner, [*_PROVISION, "--fleet", "hilltops", *_NAMED], env)
    town = invoke(runner, [*_PROVISION, "--fleet", "town"], env)

    assert "Syncing peer contacts" not in hilltops.stderr
    assert "Syncing peer contacts" in town.stderr


def test_a_fleets_warnings_are_printed_for_its_nodes_only(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, fleets_file: Path
) -> None:
    fleets_file.write_text(
        'version: 1\nfleets:\n  long: {set: {long_name_pattern: "Example Long Pattern {n}{n}"}}\n',
        encoding="utf-8",
    )
    bus.use(FakeMeshInterface(_NODE))

    with_fleet = invoke(runner, [*_PROVISION, "--dry-run", "--fleet", "long"], env)
    without = invoke(runner, [*_PROVISION, "--dry-run"], env)

    assert "fleet long: " in with_fleet.stderr
    assert "fleet long: " not in without.stderr


def test_the_templates_own_warnings_are_not_repeated_for_a_fleet(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    path = write_template(long_name_pattern="Example Long Pattern {n}{n}")
    env["MESHPROVISION_TEMPLATE_PATH"] = str(path)
    path.with_name("fleets.yaml").write_text(_FLEETS, encoding="utf-8")
    bus.use(FakeMeshInterface(_NODE))

    result = invoke(runner, [*_PROVISION, "--dry-run", "--fleet", "town"], env)

    assert result.exit_code == 0
    assert "long_name" in result.stderr
    assert "fleet town: " not in result.stderr


# --- admin keys -------------------------------------------------------------------


@pytest.mark.usefixtures("fleets_file")
def test_a_fleet_changes_no_admin_key(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    write_template: Callable[..., Path],
) -> None:
    admin_key = hashlib.sha256(b"admin").digest()
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1"]))
    fleets = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")
    fleets.write_text(_FLEETS, encoding="utf-8")
    seed_db(
        nodes=[_managed(short_name="AB", long_name="Alpha")],
        keys=[
            KeyRecord.from_material(
                "ADMIN1", KeyType.ADMIN_PUBLIC, admin_key, origin=KeyOrigin.IMPORTED
            )
        ],
    )
    device = bus.use(FakeMeshInterface(_NODE))
    argv = [*_PROVISION, "--dry-run", "--json"]

    plain = _plan(invoke(runner, argv, env))
    hilltops = _plan(invoke(runner, [*argv, "--fleet", "hilltops"], env))

    assert hilltops["key_plan"] == plain["key_plan"]
    assert hilltops["lockdown"] == plain["lockdown"]
    assert hilltops["key_plan"]["desired_admin_key_refs"] == ["ADMIN1_pub"]
    assert invoke(runner, [*_PROVISION, "--fleet", "hilltops"], env).exit_code == 0
    assert device.admin_keys == (admin_key,)


@pytest.mark.parametrize("extra", [[], ["--fleet", "pocket"]], ids=["plain", "fleet"])
@pytest.mark.usefixtures("fleets_file")
def test_an_admin_nodes_key_is_not_rotated_in_any_fleet(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    write_template: Callable[..., Path],
    extra: list[str],
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=[_NODE]))
    Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml").write_text(
        _FLEETS, encoding="utf-8"
    )
    path = seed_db(
        nodes=[_managed(short_name="AB", long_name="Alpha")],
        keys=[
            KeyRecord.from_material(
                _NODE,
                KeyType.ADMIN_PUBLIC,
                hashlib.sha256(b"node").digest(),
                origin=KeyOrigin.GENERATED,
            )
        ],
    )
    device = bus.use(FakeMeshInterface(_NODE))
    before = db_fingerprint(path)

    result = invoke(runner, [*_PROVISION, "--force-regenerate-key", *extra], env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "admin" in result.stderr
    assert _untouched(device)
    assert db_fingerprint(path) == before


# --- names ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "missing"),
    [
        ([], "--short-name and --long-name"),
        (["--short-name", "PEAK"], "--long-name"),
        (["--rename"], "--short-name and --long-name"),
    ],
)
@pytest.mark.usefixtures("fleets_file")
def test_a_manual_fleet_needs_a_name(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, given: list[str], missing: str
) -> None:
    device = bus.use(FakeMeshInterface(_NODE, short_name="LIVE", long_name="Live name"))

    result = invoke(runner, [*_PROVISION, "--fleet", "hilltops", *given], env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert f"run `mesh provision` with {missing}." in " ".join(result.stderr.split())
    assert _untouched(device)


@pytest.mark.usefixtures("fleets_file")
def test_rename_never_reallocates_in_a_manual_fleet(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[_managed(short_name="AB", long_name="Alpha", fleet="hilltops")])
    bus.use(FakeMeshInterface(_NODE))

    change = _plan(invoke(runner, [*_PROVISION, "--dry-run", "--json", "--rename"], env))[
        "name_change"
    ]

    assert (change["desired_short_name"], change["desired_long_name"]) == ("AB", "Alpha")


@pytest.mark.usefixtures("fleets_file")
def test_a_new_node_is_named_from_its_fleets_patterns(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface(_NODE))

    assert invoke(runner, [*_PROVISION, "--fleet", "pocket"], env).exit_code == 0

    row = _row(env)
    assert (row.short_name, row.long_name) == ("EX00", "Example Mobile 00")


def test_names_can_be_given_without_any_fleet(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    seed_db(
        nodes=[
            _managed(short_name="AB", long_name="Alpha"),
            NodeRecord(node_id="deadbe02", short_name="peak"),
        ]
    )
    bus.use(FakeMeshInterface(_NODE))

    result = invoke(runner, [*_PROVISION, "--short-name", " PEAK "], env)

    assert result.exit_code == 0
    assert "Short name 'PEAK' is already the name of !deadbe02." in result.stderr
    row = _row(env)
    assert (row.short_name, row.long_name) == ("PEAK", "Alpha")


@pytest.mark.usefixtures("fleets_file")
def test_rename_takes_a_node_into_its_new_fleets_patterns(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[_managed(short_name="AB", long_name="Alpha", fleet="town")])
    bus.use(FakeMeshInterface(_NODE))

    assert invoke(runner, [*_PROVISION, "--fleet", "pocket", "--rename"], env).exit_code == 0

    row = _row(env)
    assert (row.fleet, row.short_name, row.long_name) == ("pocket", "EX00", "Example Mobile 00")


def test_a_given_long_name_leaves_the_short_one_to_the_pattern(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface(_NODE))

    assert invoke(runner, [*_PROVISION, "--long-name", "Example Peak"], env).exit_code == 0

    row = _row(env)
    assert (row.short_name, row.long_name) == ("MT00", "Example Peak")


@pytest.mark.parametrize(
    "argv",
    [
        ["--short-name", "PEAKS"],
        ["--short-name", "ŻŻŻ"],
        ["--long-name", "x" * 25],
        ["--short-name", "  "],
        ["--long-name", "a\nb"],
        ["--long-name", "\u200b\u2028\u200b"],
        ["--short-name", "\u3164"],
        ["--fleet", "Hill Tops"],
        ["--fleet", ""],
    ],
)
def test_a_wrong_option_value_is_a_usage_error(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, argv: list[str]
) -> None:
    bus.use(FakeMeshInterface(_NODE))

    result = invoke(runner, [*_PROVISION, *argv], env)

    assert result.exit_code == ExitCode.CONFIG
    assert "Usage:" in result.stderr
    assert bus.targets == ()


# --- refusals ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "argv", "code", "message"),
    [
        (_FLEETS, ["--fleet", "nowhere"], ExitCode.CONFIG, "'nowhere' is not in"),
        (None, ["--fleet", "hilltops"], ExitCode.CONFIG, "so fleet 'hilltops' has no settings"),
        (_FLEETS, ["--fleet", "friends"], ExitCode.PROVISIONING, "manage: false"),
        ("fleets: [", [], ExitCode.CONFIG, "fleets.yaml"),
        ("fleets: {a: {set: {lora: {region: X}}}}", [], ExitCode.CONFIG, "fleet a"),
    ],
    ids=["unknown", "no-file", "unmanaged", "broken-file", "broken-fleet"],
)
def test_refused_before_connecting(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    text: str | None,
    argv: list[str],
    code: ExitCode,
    message: str,
) -> None:
    if text is not None:
        Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml").write_text(
            text, encoding="utf-8"
        )
    bus.use(FakeMeshInterface(_NODE))

    result = invoke(runner, [*_PROVISION, *argv], env)

    assert result.exit_code == code
    assert message in " ".join(result.stderr.split())
    assert bus.targets == ()


@pytest.mark.parametrize("command", [["provision"], ["admin", "bootstrap"]])
@pytest.mark.parametrize("enroll", [[], ["--enroll"]], ids=["plain", "enroll"])
@pytest.mark.parametrize("management", list(ManagementMode))
@pytest.mark.usefixtures("fleets_file")
def test_nothing_is_written_to_a_node_of_an_unmanaged_fleet(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    command: list[str],
    enroll: list[str],
    management: ManagementMode,
) -> None:
    path = seed_db(nodes=[NodeRecord(node_id=_NODE, fleet="friends", management=management)])
    device = bus.use(FakeMeshInterface(_NODE))
    before = db_fingerprint(path)

    result = invoke(runner, [*command, *_PROVISION[1:], *enroll], env)

    assert result.exit_code == ExitCode.PROVISIONING
    text = " ".join(result.stderr.split())
    assert "Fleet 'friends' has manage: false in" in text
    assert "`mesh fleet set`" in text
    assert _untouched(device)
    assert db_fingerprint(path) == before


@pytest.mark.usefixtures("fleets_file")
def test_the_option_overrides_a_row_in_an_undefined_fleet(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[_managed(short_name="AB", long_name="Alpha", fleet="freinds")])
    bus.use(FakeMeshInterface(_NODE))

    assert invoke(runner, [*_PROVISION, "--fleet", "town"], env).exit_code == 0
    assert _row(env).fleet == "town"


@pytest.mark.parametrize("fleet", ["town", ""])
@pytest.mark.usefixtures("fleets_file")
def test_an_observed_row_still_needs_enroll_in_a_fleet(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    fleet: str,
) -> None:
    seed_db(nodes=[NodeRecord(node_id=_NODE, fleet=fleet)])
    device = bus.use(FakeMeshInterface(_NODE))
    argv = [*_PROVISION, "--fleet", "town"]

    refused = invoke(runner, argv, env)

    assert refused.exit_code == ExitCode.PROVISIONING
    assert "--enroll" in refused.stderr
    assert _untouched(device)
    assert invoke(runner, [*argv, "--enroll"], env).exit_code == 0
    assert _row(env).management is ManagementMode.TEMPLATE


@pytest.mark.usefixtures("fleets_file")
def test_bootstrap_provisions_a_node_as_its_rows_fleet(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[_managed(short_name="AB", long_name="Alpha", fleet="hilltops")])
    device = bus.use(FakeMeshInterface(_NODE))

    result = invoke(runner, ["admin", "bootstrap", *_PROVISION[1:]], env)

    assert result.exit_code == 0, result.stderr
    assert device.localNode.localConfig.device.role == _ROUTER_LATE
    assert _row(env).fleet == "hilltops"


# --- peers ------------------------------------------------------------------------


@pytest.fixture
def friend_and_own(seed_db: Callable[..., Path]) -> tuple[int, int]:
    """Seed this node, one of a friend's and one more of ours, both with a key."""
    friend, own = "deadbe0f", "deadbe02"
    seed_db(
        nodes=[
            _managed(short_name="AB", long_name="Alpha"),
            NodeRecord(node_id=friend, short_name="FR", fleet="friends"),
            _managed(own, short_name="CD", fleet="town"),
        ],
        keys=[
            KeyRecord.from_material(
                node,
                KeyType.ADMIN_PUBLIC,
                hashlib.sha256(node.encode()).digest(),
                origin=KeyOrigin.CAPTURED,
            )
            for node in (friend, own)
        ],
    )
    return int(NodeId.parse(friend)), int(NodeId.parse(own))


@pytest.mark.parametrize("argv", [_PROVISION, ["peers", "--port", "/dev/ttyFAKE0", "--apply"]])
@pytest.mark.parametrize("favorite", [True, False])
@pytest.mark.usefixtures("fleets_file")
def test_a_friends_node_is_not_sent_and_its_favorite_is_left_alone(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    friend_and_own: tuple[int, int],
    argv: list[str],
    favorite: bool,
) -> None:
    friend, own = friend_and_own
    device = bus.use(FakeMeshInterface(_NODE))
    held: dict[str, Any] = {"num": friend, "isFavorite": favorite}
    device.known_nodes[friend] = dict(held)

    result = invoke(runner, argv, env)

    assert result.exit_code == 0, result.stderr
    assert device.known_nodes[friend] == held
    assert device.known_nodes[own]["isFavorite"] is True
    assert ("unfav", friend) not in device.peer_calls
    assert "Not sent, of a fleet with manage: false: !deadbe0f" in " ".join(result.stderr.split())


@pytest.mark.usefixtures("fleets_file")
def test_the_line_on_nodes_left_out_names_no_archived_node_nor_the_device_itself(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    seed_db(
        nodes=[
            NodeRecord(node_id=_NODE, fleet="friends"),
            NodeRecord(
                node_id="deadbe0f", fleet="friends", archived_at=datetime(2026, 1, 1, tzinfo=UTC)
            ),
        ]
    )
    bus.use(FakeMeshInterface(_NODE))

    result = invoke(runner, ["peers", "--port", "/dev/ttyFAKE0"], env)

    assert result.exit_code == 0
    assert "Not sent" not in result.stderr


@pytest.mark.parametrize(
    ("text", "skipped", "sent"),
    [
        (None, ("deadbe02", "deadbe0f"), ("deadbe03",)),
        ("fleets: {town: }", ("deadbe0f",), ("deadbe02", "deadbe03")),
    ],
    ids=["no-file", "not-defined"],
)
def test_peers_warns_of_and_skips_nodes_whose_fleet_is_defined_nowhere(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    text: str | None,
    skipped: tuple[str, ...],
    sent: tuple[str, ...],
) -> None:
    fleets_file = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")
    if text is not None:
        fleets_file.write_text(text, encoding="utf-8")
    others = {"deadbe02": "town", "deadbe03": "", "deadbe0f": "friends"}
    seed_db(
        nodes=[_managed(short_name="AB")]
        + [NodeRecord(node_id=node, fleet=fleet) for node, fleet in others.items()],
        keys=[
            KeyRecord.from_material(
                node,
                KeyType.ADMIN_PUBLIC,
                hashlib.sha256(node.encode()).digest(),
                origin=KeyOrigin.CAPTURED,
            )
            for node in others
        ],
    )
    device = bus.use(FakeMeshInterface(_NODE))

    result = invoke(runner, ["peers", "--port", "/dev/ttyFAKE0", "--apply"], env)

    assert result.exit_code == 0
    assert set(device.known_nodes) == {int(NodeId.parse(node)) for node in sent}
    warning = "".join(result.stderr.split())
    assert f"{fleets_file}:{','.join('!' + node for node in skipped)}" in warning


@pytest.mark.parametrize("extra", [[], ["--prune-archived"]])
@pytest.mark.usefixtures("fleets_file")
def test_peers_writes_nothing_to_a_device_of_an_unmanaged_fleet(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    friend_and_own: tuple[int, int],
    extra: list[str],
) -> None:
    friend, _own = friend_and_own
    device = bus.use(FakeMeshInterface(NodeId.from_int(friend).hex))
    argv = ["peers", "--port", "/dev/ttyFAKE0", *extra]

    report = invoke(runner, argv, env)
    refused = invoke(runner, [*argv, "--apply"], env)

    assert report.exit_code == 0
    assert refused.exit_code == ExitCode.PROVISIONING
    assert "Fleet 'friends' has manage: false in" in " ".join(refused.stderr.split())
    assert _untouched(device)


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (None, "but there is no {} to say what that is"),
        ("fleets: {town: }", "which {} does not define"),
    ],
    ids=["no-file", "not-defined"],
)
def test_peers_writes_nothing_to_a_device_whose_fleet_is_defined_nowhere(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    friend_and_own: tuple[int, int],
    text: str | None,
    why: str,
) -> None:
    friend, _own = friend_and_own
    fleets_file = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")
    if text is not None:
        fleets_file.write_text(text, encoding="utf-8")
    device = bus.use(FakeMeshInterface(NodeId.from_int(friend).hex))
    argv = ["peers", "--port", "/dev/ttyFAKE0"]

    report = invoke(runner, argv, env)
    refused = invoke(runner, [*argv, "--apply"], env)

    assert report.exit_code == 0
    assert refused.exit_code == ExitCode.PROVISIONING
    message = "".join(refused.stderr.split())
    expected = f"!deadbe0f, is in fleet 'friends', {why.format(fleets_file)}, so nothing is"
    assert "".join(expected.split()) in message
    assert "`meshfleetsetdeadbe0f--no-fleet`" in message
    assert _untouched(device)


def test_peers_refuses_a_broken_fleets_file_before_connecting(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, fleets_file: Path
) -> None:
    fleets_file.write_text("fleets: [", encoding="utf-8")
    bus.use(FakeMeshInterface(_NODE))

    result = invoke(runner, ["peers", "--port", "/dev/ttyFAKE0", "--apply"], env)

    assert result.exit_code == ExitCode.CONFIG
    assert bus.targets == ()
