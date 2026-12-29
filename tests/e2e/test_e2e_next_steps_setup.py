"""The ``Next:`` block of the commands around setup, provisioning, fleets and reports."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import ManagementMode
from meshprovision.dm.seeds import write_seeds
from meshprovision.remote.plan_types import SeedNote
from tests.e2e.conftest import FakeMeshInterface, invoke
from tests.e2e.test_e2e_dm_transmit import _VER
from tests.e2e.test_e2e_ota import _ADMIN, _public_row, inspect  # noqa: F401  (fixture)
from tests.e2e.test_e2e_watch import fleets_file, mesh  # noqa: F401  (fixtures)
from tests.hint_lines import next_block, next_commands
from tests.unit.ota_package_fixtures import build_seed

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_PORT = ["--port", "/dev/ttyFAKE0"]
_OLD = "2.8.4.2612262108"
_NEW = "2.8.4.2612281054"
_BUILD = "rak4631-tiny-router"


def _node(node: str = "deadbe01", **cells: Any) -> NodeRecord:
    return NodeRecord(**{"node_id": node, "management": ManagementMode.TEMPLATE, **cells})


def _write_fleets(env: dict[str, str], text: str) -> None:
    path = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")
    path.write_text(text, encoding="utf-8")


def test_a_dry_run_then_the_run_itself(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    _write_fleets(env, "fleets: {hills: , friends: {manage: false}}\n")
    bus.use(FakeMeshInterface("deadbe01"))

    planned = invoke(runner, ["provision", *_PORT, "--dry-run"], env)
    again = next_commands(planned.stderr)
    done = invoke(runner, ["provision", *_PORT, "--yes"], env)
    unchanged = invoke(runner, ["provision", *_PORT, "--dry-run"], env)

    assert again == ["mesh provision --port /dev/ttyFAKE0"]
    assert "Apply this plan" in next_block(planned.stderr)
    assert done.exit_code == 0, done.stderr
    # The peers were sent by the run itself; mesh manages the nodes of hills only.
    assert next_commands(done.stderr) == [
        "mesh db verify",
        "mesh fleet set deadbe01 --fleet hills",
    ]
    assert next_commands(unchanged.stderr) == again
    assert "Apply this plan" not in next_block(unchanged.stderr)


@pytest.mark.parametrize(
    ("label", "after"),
    [
        ("ADMIN1", ["mesh db verify", "mesh provision --dry-run"]),
        ("ADMIN2", ["mesh template validate"]),
    ],
)
def test_an_admin_dry_run_leads_to_the_run_and_that_to_the_check(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
    label: str,
    after: list[str],
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1"]))
    bus.use(FakeMeshInterface("deadbe0a"))
    argv = ["admin", "bootstrap", "--ref", label, *_PORT]
    if label != "ADMIN1":
        invoke(runner, ["admin", "bootstrap", "--ref", "ADMIN1", *_PORT, "--yes"], env)
        bus.use(FakeMeshInterface("deadbe0b"))

    planned = invoke(runner, [*argv, "--dry-run"], env)
    done = invoke(runner, [*argv, "--yes"], env)
    document = invoke(runner, [*argv, "--yes", "--json"], env)

    assert next_commands(planned.stderr) == [
        f"mesh admin bootstrap --ref {label} {_PORT[0]} {_PORT[1]}"
    ]
    assert done.exit_code == 0, done.stderr
    assert next_commands(done.stderr) == after
    assert next_block(document.stderr) == ""


def test_provisioning_a_node_of_a_fleet_does_not_suggest_one(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db: Callable[..., Path]
) -> None:
    _write_fleets(env, "fleets: {hills: }\n")
    seed_db(nodes=[_node(fleet="hills")])
    bus.use(FakeMeshInterface("deadbe01"))

    done = invoke(runner, ["provision", *_PORT, "--yes"], env)

    assert done.exit_code == 0, done.stderr
    assert next_commands(done.stderr) == ["mesh db verify"]


@pytest.mark.parametrize("fleet", ["", "hills"])
def test_an_adopted_node_leads_to_a_fleet_unless_it_is_in_one(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    fleet: str,
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe01", fleet=fleet)])
    bus.use(FakeMeshInterface("deadbe01"))

    planned = invoke(runner, ["adopt", *_PORT, "--dry-run"], env)
    done = invoke(runner, ["adopt", *_PORT, "--yes"], env)

    assert next_commands(planned.stderr) == ["mesh adopt --port /dev/ttyFAKE0"]
    assert done.exit_code == 0, done.stderr
    status = "mesh status --node deadbe01"
    put = "mesh fleet set deadbe01 --fleet <FLEET>"
    assert next_commands(done.stderr) == ([status] if fleet else [put, status])


def test_the_template_check_leads_to_the_database_or_to_creating_it(
    runner: CliRunner, env: dict[str, str]
) -> None:
    found = invoke(runner, ["template", "validate"], env)
    Path(env["MESHPROVISION_DB_PATH"]).unlink()
    missing = invoke(runner, ["template", "validate"], env)

    assert next_commands(found.stderr)[0] == "mesh db verify"
    assert next_commands(missing.stderr) == ["mesh init"]


def test_a_database_with_other_errors_has_no_hint(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    template = Path(env["MESHPROVISION_TEMPLATE_PATH"])
    lines = [
        "admin_nodes: [BASE9]" if line.startswith("admin_nodes:") else line
        for line in template.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("- ")
    ]
    template.write_text("\n".join(lines) + "\n", encoding="utf-8")
    seed_db(nodes=[_node()])
    only_the_key = invoke(runner, ["db", "verify"], env)
    seed_db(nodes=[_node(authorized_admin_keys=("gone_pub",))])
    more = invoke(runner, ["db", "verify"], env)

    assert only_the_key.exit_code, only_the_key.stderr
    assert next_commands(only_the_key.stderr) == ["mesh admin bootstrap --ref BASE9 --dry-run"]
    assert more.exit_code, more.stderr
    assert next_block(more.stderr) == ""


def test_changing_a_fleet_leads_on_only_when_something_changed(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _write_fleets(env, "fleets: {hills: }\n")
    seed_db(nodes=[_node()])
    argv = ["fleet", "set", "deadbe01", "--fleet", "hills", "--yes"]

    changed = invoke(runner, argv, env)
    same = invoke(runner, argv, env)

    assert next_commands(changed.stderr) == [
        "mesh status --fleet hills",
        "mesh fleet firmware --fleet hills",
    ]
    assert next_block(same.stderr) == ""


def test_old_firmware_leads_to_a_transfer_or_to_the_one_running(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(
        nodes=[
            _node(firmware_version=_OLD, build_env=_BUILD),
            _node("deadbe03", firmware_version=_NEW, build_env=_BUILD),
        ]
    )
    free = invoke(runner, ["fleet", "firmware"], env)
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(mode=0o700, exist_ok=True)
    assert write_seeds(cache, (SeedNote("!deadbe03", "!deadbe01", 4e9, _NEW),))
    busy = invoke(runner, ["fleet", "firmware"], env)
    status = invoke(runner, ["dm", "seed-status"], env)

    plan = "--gateway <GATEWAY> --dry-run"
    assert next_commands(free.stderr) == [f"mesh dm seed deadbe03 deadbe01 {plan}"]
    assert next_commands(busy.stderr) == ["mesh dm seed-status"]
    assert next_commands(status.stderr) == [
        "mesh dm progress deadbe03",
        f"mesh dm ask deadbe03 ota {plan}",
        f"mesh dm seed-stop deadbe03 {plan}",
    ]


def test_a_signed_package_leads_to_flashing_it_once(
    inspect: Callable[..., Result],  # noqa: F811
    seed_db: Callable[..., Path],
) -> None:
    rows = [
        _node(authorized_admin_keys=("base_pub",), build_env=_BUILD),
        _node("deadbe02", authorized_admin_keys=("base_pub",)),
    ]
    seed_db(nodes=rows, keys=[_public_row("base", _ADMIN)])

    good = inspect(build_seed(_ADMIN))
    bad = inspect(build_seed(b"\x77" * 32))

    assert good.exit_code == 0, good.stderr
    assert "A user reports" in next_block(good.stderr)
    assert "on record: deadbe01." in next_block(good.stderr)
    assert bad.exit_code == 6
    assert next_block(bad.stderr) == ""


def test_only_an_unheard_critical_node_has_a_hint(
    mesh: Callable[..., Result],  # noqa: F811
    seed_db: Callable[..., Path],
) -> None:
    seed_db(
        nodes=[
            _node("deadbe01", watch="critical", build_env=_BUILD),
            _node("deadbe02", watch="critical"),
            _node("deadbe03", watch="critical"),
            _node("deadbe04", watch="normal"),
        ]
    )
    states = {"deadbe01": "stale", "deadbe02": "offline", "deadbe03": "online"}

    status = mesh(["status", "--no-history-refresh"], **states, deadbe04="offline")
    health = mesh(["health"], **states, deadbe04="offline")

    ask = "mesh dm ask deadbe01 ver --gateway <GATEWAY> --dry-run"
    assert status.exit_code == health.exit_code == 7
    assert next_commands(status.stderr) == [ask, "mesh health deadbe02"]
    assert next_commands(health.stderr) == [ask, "mesh fleet set deadbe02 --watch quiet"]


def test_init_leaves_its_list_out_with_json_and_when_told_to(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    def _init(name: str, *before: str, after: tuple[str, ...] = ()) -> Result:
        home = tmp_path / name
        home.mkdir()
        argv = [
            *before,
            "--env-file",
            str(home / ".env"),
            "--db-path",
            str(home / "nodes.ods"),
            "--template-path",
            str(home / "template.yaml"),
            "init",
            "--yes",
            "--contact",
            "ops@mesh.pl",
            *after,
        ]
        result = invoke(runner, argv, env)
        assert result.exit_code == 0, result.stderr
        return result

    assert "Next steps:" in _init("shown").stderr
    assert "Next steps:" not in _init("json", after=("--json",)).stderr
    assert "Next steps:" not in _init("quiet", "--no-hints").stderr


def test_an_imported_ver_answer_leads_to_record_once(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], tmp_path: Path
) -> None:
    seed_db(nodes=[_node()])
    pasted = tmp_path / "answer.txt"
    pasted.write_text("\n\n".join(_VER), encoding="utf-8")
    argv = ["dm", "import", "deadbe01", "ver", str(pasted)]

    first = invoke(runner, argv, env)
    piped = invoke(runner, [*argv[:-1], "-"], env, input="\n\n".join(_VER))
    recorded = invoke(runner, [*argv, "--record", "--yes"], env)

    assert next_commands(first.stderr) == [f"mesh dm import deadbe01 ver {pasted} --record"]
    assert next_block(piped.stderr) == ""
    assert next_block(recorded.stderr) == ""


def test_a_node_that_needs_no_attention_has_no_hint(
    mesh: Callable[..., Result],  # noqa: F811
    seed_db: Callable[..., Path],
) -> None:
    seed_db(nodes=[_node("deadbe01", watch="critical"), _node("deadbe02", watch="normal")])

    status = mesh(["status", "--no-history-refresh"], deadbe01="online", deadbe02="offline")

    assert status.exit_code == 7
    assert next_block(status.stderr) == ""


def test_a_strict_check_that_fails_on_a_warning_has_no_hint(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _write_fleets(env, "fleets: {hills: }\n")
    seed_db(nodes=[_node(fleet="ghost")])

    lenient = invoke(runner, ["db", "verify"], env)
    strict = invoke(runner, ["db", "verify", "--strict"], env)

    assert (lenient.exit_code, next_block(lenient.stderr) != "") == (0, True), lenient.stderr
    assert strict.exit_code
    assert next_block(strict.stderr) == ""


def test_a_finished_transfer_leads_to_the_receiver(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[_node()])
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(mode=0o700, exist_ok=True)
    note = SeedNote("!deadbe03", "!deadbe01", 1e9, _NEW, finished_at=1.1e9)
    assert write_seeds(cache, (note,))

    result = invoke(runner, ["dm", "seed-status"], env)

    assert next_commands(result.stderr) == [
        "mesh dm ask deadbe01 ota --gateway <GATEWAY> --dry-run"
    ]


@pytest.mark.parametrize("name", ["template.yaml", "fleets.yaml"])
@pytest.mark.parametrize("text", ["lora: [", None])
def test_a_file_that_does_not_load_comes_before_any_hint(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    name: str,
    text: str | None,
) -> None:
    seed_db(nodes=[_node()])
    path = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name(name)
    if name == "template.yaml":
        path = Path(env["MESHPROVISION_TEMPLATE_PATH"])
    if text is not None:
        path.write_text(text, encoding="utf-8")
    elif path.exists():
        path.unlink()

    result = invoke(runner, ["db", "verify"], env)

    # A fleets file is optional.
    assert (next_block(result.stderr) != "") is (name == "fleets.yaml" and text is None)


def test_a_status_run_that_succeeds_adds_nothing_to_the_mail(
    mesh: Callable[..., Result],  # noqa: F811
    seed_db: Callable[..., Path],
) -> None:
    seed_db(nodes=[_node(watch="critical")])

    argv = ["status", "--no-history-refresh", "--no-fail-on-offline"]
    result = mesh(argv, deadbe01="stale")

    assert (result.exit_code, result.stderr) == (0, "")
