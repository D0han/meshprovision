"""``mesh status`` and ``mesh health`` name a node the stored key data hears on its 2.8 id.

The hint comes from what ``mesh network`` stored: nothing is fetched for
it, the exit code does not change, and ``--json`` adds a ``renumber`` list.
"""

from __future__ import annotations

import json
import shlex
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest
from respx import mock as respx_mock

from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.renumber import renumber_note
from meshprovision.db.schema import KeyOrigin, ManagementMode
from meshprovision.nodeid import NodeId, key_derived_id
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.key_fixtures import seed_move, seed_region

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import respx
    from click.testing import CliRunner

    from meshprovision.crypto.keys import KeyPair

pytestmark = pytest.mark.e2e

_OLD: Final = NodeId.from_hex("cfa44f18")
_OTHER: Final = NodeId.from_hex("cafe0003")


def _seed(seed_db: Callable[..., Path], keypair: KeyPair, *extra: NodeRecord) -> Path:
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    return seed_db(
        nodes=[
            NodeRecord(node_id=_OLD.hex, short_name="D0h4", management=ManagementMode.TEMPLATE),
            NodeRecord(node_id=_OTHER.hex, short_name="CF03", management=ManagementMode.TEMPLATE),
            *extra,
        ],
        keys=[pub, priv],
    )


def _archived_at_new(seed_db: Callable[..., Path], keypair: KeyPair) -> NodeId:
    """Our node heard on its key-derived id, which an archived row holds."""
    new = key_derived_id(keypair.public)
    archived = NodeRecord(node_id=new.hex, archived_at=datetime(2026, 1, 1, tzinfo=UTC))
    _seed(seed_db, keypair, archived)
    return new


def _heard() -> dict[str, dict[str, object]]:
    recent = int(time.time()) - 60
    return {
        node.hex: {"shortName": name, "seenBy": {"gw1": recent}}
        for node, name in ((_OLD, "D0h4"), (_OTHER, "CF03"))
    }


def test_the_table_names_the_node_its_new_id_and_the_command(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    db_path = _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)
    before = db_fingerprint(db_path)

    with mock_sources(nodes=_heard()):
        result = invoke(runner, ["status"], env)

    assert result.exit_code == 0, result.stderr
    text = " ".join(result.stdout.split())
    assert (
        f"!{_OLD.hex} D0h4: now {new.display} on firmware 2.8; run `mesh db renumber {_OLD.hex}`"
    ) in text
    assert "CF03: now" not in text
    assert db_fingerprint(db_path) == before


def test_without_a_move_the_table_has_no_hint(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    _seed(seed_db, keypair)

    with mock_sources(nodes=_heard()):
        result = invoke(runner, ["status"], env)

    assert result.exit_code == 0, result.stderr
    assert "mesh db renumber" not in result.stdout


def test_the_json_adds_the_hints_and_keeps_every_other_key(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    _seed(seed_db, keypair)
    with mock_sources(nodes=_heard()):
        plain = json.loads(invoke(runner, ["status", "--json"], env).stdout)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)

    with mock_sources(nodes=_heard()):
        result = invoke(runner, ["status", "--json"], env)

    assert result.exit_code == 0, result.stderr
    document = json.loads(result.stdout)
    assert plain["renumber"] == []
    assert list(document) == list(plain)
    (hint,) = document["renumber"]
    assert (hint["old"], hint["new"], hint["short_name"]) == (_OLD.hex, new.hex, "D0h4")
    assert hint["command"] == f"mesh db renumber {_OLD.hex}"
    assert hint["confirmed"] is True


def test_a_hint_never_changes_the_exit_code(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """The old id is offline (exit 7) with or without the hint."""
    _seed(seed_db, keypair)
    with mock_sources(nodes={}):
        without = invoke(runner, ["status"], env)
    seed_move(env, old=_OLD, new=key_derived_id(keypair.public), public_key=keypair.public)

    with mock_sources(nodes={}):
        result = invoke(runner, ["status"], env)

    assert without.exit_code == result.exit_code == 7
    assert "mesh db renumber" in result.stdout


def test_a_node_left_out_by_node_gets_no_hint(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    _seed(seed_db, keypair)
    seed_move(env, old=_OLD, new=key_derived_id(keypair.public), public_key=keypair.public)

    with mock_sources(nodes=_heard()):
        result = invoke(runner, ["status", "--json", "--node", _OTHER.hex], env)

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["renumber"] == []


def test_mesh_health_names_the_move_below_its_keys_line(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)

    with respx_mock(assert_all_mocked=True) as router:
        result = invoke(runner, ["health", "--no-fetch"], env)
        document = json.loads(invoke(runner, ["health", "--no-fetch", "--json"], env).stdout)

    assert result.exit_code == 0, result.stderr
    assert router.calls.call_count == 0
    lines = result.stdout.splitlines()
    keys_at = next(i for i, line in enumerate(lines) if "Keys:" in line)
    assert any(
        f"!{_OLD.hex} D0h4: now {new.display} on firmware 2.8" in line
        for line in lines[keys_at + 1 :]
    )
    (hint,) = document["keys"]["renumber"]
    assert (hint["old"], hint["new"], hint["short_name"]) == (_OLD.hex, new.hex, "D0h4")


def test_mesh_health_without_a_move_has_an_empty_hint_list(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    seed_region(env)

    result = invoke(runner, ["health", "--no-fetch"], env)
    document = json.loads(invoke(runner, ["health", "--no-fetch", "--json"], env).stdout)

    assert "mesh db renumber" not in result.stdout
    assert document["keys"]["renumber"] == []


_REFUSED: Final = "but a renumber is refused: Node {new} already has a row in the database"


def test_a_move_the_guards_refuse_says_why_in_status_instead_of_the_command(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """rs87 D2: the hint never names a command `mesh db renumber OLD` refuses."""
    new = _archived_at_new(seed_db, keypair)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)

    with mock_sources(nodes=_heard()):
        result = invoke(runner, ["status"], env)
        document = json.loads(invoke(runner, ["status", "--json"], env).stdout)
    renumber = invoke(runner, ["db", "renumber", _OLD.hex, "--yes"], env)

    assert result.exit_code == 0, result.stderr
    text = " ".join(result.stdout.split())
    assert f"!{_OLD.hex} D0h4: heard as {new.display} on firmware 2.8, " in text
    assert _REFUSED.format(new=new.display) in text
    assert "run `mesh db renumber" not in text
    (hint,) = document["renumber"]
    assert hint["refused"].startswith(f"Node {new.display} already has a row in the database")
    assert renumber.exit_code == 4
    refusal = " ".join(renumber.stderr.split())
    assert "archived via `mesh db forget`" in refusal
    assert "delete it (and any of its key rows on the Keys sheet) by hand" in refusal


def test_a_move_the_guards_refuse_says_why_in_health(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    new = _archived_at_new(seed_db, keypair)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)

    result = invoke(runner, ["health", "--no-fetch"], env)
    document = json.loads(invoke(runner, ["health", "--no-fetch", "--json"], env).stdout)

    assert result.exit_code == 0, result.stderr
    text = " ".join(result.stdout.split())
    assert _REFUSED.format(new=new.display) in text
    assert "run `mesh db renumber" not in text
    (hint,) = document["keys"]["renumber"]
    assert hint["refused"].startswith(f"Node {new.display} already has a row")


def test_a_move_that_runs_has_no_refusal_in_the_json(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    seed_move(env, old=_OLD, new=key_derived_id(keypair.public), public_key=keypair.public)

    document = json.loads(invoke(runner, ["health", "--no-fetch", "--json"], env).stdout)

    (hint,) = document["keys"]["renumber"]
    assert hint["refused"] is None


def test_the_hint_and_its_json_command_carry_the_db_path_given(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """rs88 D88-1: a copied command acts on the database the report was about."""
    db_path = _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)
    del env["MESHPROVISION_DB_PATH"]
    command = f"mesh --db-path {shlex.quote(str(db_path))} db renumber {_OLD.hex}"

    with mock_sources(nodes=_heard()):
        text = invoke(runner, ["--db-path", str(db_path), "status"], env)
        document = json.loads(
            invoke(runner, ["--db-path", str(db_path), "status", "--json"], env).stdout
        )

    assert text.exit_code == 0, text.stderr
    assert f"run `{command}`" in " ".join(text.stdout.split())
    assert [hint["command"] for hint in document["renumber"]] == [command]


def test_the_health_hint_and_its_json_command_carry_the_db_path_given(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    db_path = _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)
    del env["MESHPROVISION_DB_PATH"]
    command = f"mesh --db-path {shlex.quote(str(db_path))} db renumber {_OLD.hex}"

    with respx_mock(assert_all_mocked=True):
        text = invoke(runner, ["--db-path", str(db_path), "health", "--no-fetch"], env)
        document = json.loads(
            invoke(
                runner, ["--db-path", str(db_path), "health", "--no-fetch", "--json"], env
            ).stdout
        )

    assert text.exit_code == 0, text.stderr
    assert f"run `{command}`" in " ".join(text.stdout.split())
    assert [hint["command"] for hint in document["keys"]["renumber"]] == [command]


def test_without_global_options_the_json_command_is_plain(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    _seed(seed_db, keypair)
    new = key_derived_id(keypair.public)
    seed_move(env, old=_OLD, new=new, public_key=keypair.public)

    with respx_mock(assert_all_mocked=True):
        document = json.loads(invoke(runner, ["health", "--no-fetch", "--json"], env).stdout)

    assert [hint["command"] for hint in document["keys"]["renumber"]] == [
        f"mesh db renumber {_OLD.hex}"
    ]


def test_after_a_forced_renumber_nothing_names_the_way_back(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """rs89 L2: OLD's sightings with the recorded key are from before the move."""
    old, new = key_derived_id(keypair.public), _OLD
    seed_db(
        nodes=[NodeRecord(node_id=old.hex, short_name="D0h4", management=ManagementMode.TEMPLATE)],
        keys=list(KeyRecord.for_keypair(old.hex, keypair, origin=KeyOrigin.GENERATED)),
    )
    seed_move(env, old=new, new=old, public_key=keypair.public, old_heard=False)

    moved = invoke(runner, ["db", "renumber", old.hex, new.hex, "--force", "--yes"], env)
    listed = invoke(runner, ["db", "renumber", "--json"], env)
    with mock_sources(nodes=_heard()):
        status = json.loads(invoke(runner, ["status", "--json"], env).stdout)
    health = json.loads(invoke(runner, ["health", "--no-fetch", "--json"], env).stdout)

    assert moved.exit_code == 0, moved.stderr
    assert json.loads(listed.stdout)["candidates"] == []
    assert status["renumber"] == []
    assert health["keys"]["renumber"] == []


@pytest.mark.parametrize("since", [False, True], ids=["only-before", "heard-since"])
def test_network_keys_names_the_way_back_only_when_the_old_id_is_heard_again(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    since: bool,
) -> None:
    """r89-check C2: critical either way, but no command to undo a --force renumber."""
    old, new = key_derived_id(keypair.public), _OLD
    until = datetime.now(tz=UTC) - timedelta(days=3 if since else 0)
    seed_db(
        nodes=[
            NodeRecord(
                node_id=new.hex,
                short_name="D0h4",
                management=ManagementMode.TEMPLATE,
                notes=renumber_note(old, until=until, derived=False),
            )
        ],
        keys=list(KeyRecord.for_keypair(new.hex, keypair, origin=KeyOrigin.GENERATED)),
    )
    seed_move(env, old=new, new=old, public_key=keypair.public, old_heard=False)

    result = invoke(runner, ["network", "keys", "--no-fetch", "--region", "PL"], env)

    assert result.exit_code == 6, result.stderr
    text = " ".join(result.stdout.split())
    assert "CRITICAL our key on another id (ours)" in text
    assert (f"run `mesh db renumber {new.hex}`" in text) is since
    assert (f"the id its row had until {until:%Y-%m-%d}, and not after that day" in text) is (
        not since
    )
