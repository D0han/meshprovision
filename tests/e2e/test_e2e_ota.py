"""``mesh ota inspect``: which recorded admin key signed a LoRaOTA seed package."""

from __future__ import annotations

import base64
import json
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.crypto.redact import fingerprint
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyOrigin, KeyType
from meshprovision.errors import ExitCode
from tests.e2e.conftest import db_fingerprint, invoke
from tests.unit.ota_package_fixtures import build_seed, curve_public

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_ADMIN = b"\x11" * 32
_STRANGER = b"\x22" * 32
_UNREGISTERED = b"\x33" * 32
_UNUSED = b"\x44" * 32
_NODE = b"\x55" * 32
_RETIRED = b"\x66" * 32
_FORGOTTEN = b"\x67" * 32


def _public_row(owner: str, seed: bytes) -> KeyRecord:
    return KeyRecord.from_material(
        owner, KeyType.ADMIN_PUBLIC, curve_public(seed), origin=KeyOrigin.IMPORTED
    )


@pytest.fixture
def database(seed_db: Callable[..., Path]) -> Path:
    return seed_db(
        nodes=[
            NodeRecord(node_id="deadbe01", short_name="EX1", authorized_admin_keys=("base_pub",)),
            NodeRecord(node_id="deadbe02", short_name="EX2", authorized_admin_keys=("alias_pub",)),
            NodeRecord(
                node_id="deadbe03",
                short_name="EX3",
                unregistered_admin_keys=(
                    base64.b64encode(curve_public(_UNREGISTERED)).decode(),
                    base64.b64encode(curve_public(_ADMIN)).decode(),
                ),
            ),
            NodeRecord(node_id="deadbe04", short_name="EX4"),
            NodeRecord(
                node_id="deadbe05",
                short_name="EX5",
                authorized_admin_keys=("base_pub", "old_pub"),
                unregistered_admin_keys=(base64.b64encode(curve_public(_FORGOTTEN)).decode(),),
                archived_at=datetime(2026, 11, 2, tzinfo=UTC),
            ),
        ],
        keys=[
            _public_row("base", _ADMIN),
            _public_row("alias", _ADMIN),
            _public_row("spare", _UNUSED),
            _public_row("deadbe01", _NODE),
            _public_row("old", _RETIRED),
            # A stranger's *public* key filed as a private one must not count as known.
            KeyRecord.from_material(
                "wrong",
                KeyType.ADMIN_PRIVATE,
                curve_public(_STRANGER),
                origin=KeyOrigin.IMPORTED,
            ),
        ],
    )


@pytest.fixture
def inspect(
    runner: CliRunner, env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Result]:
    def _no_socket(*_: object, **__: object) -> None:
        pytest.fail("a socket was opened")

    monkeypatch.setattr(socket, "socket", _no_socket)

    def _run(content: bytes, *argv: str) -> Result:
        path = tmp_path / "example-ota-seed.zip"
        path.write_bytes(content)
        return invoke(runner, ["ota", "inspect", str(path), *argv], env)

    return _run


def _document(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def test_a_known_signer_is_named_with_the_nodes_that_list_its_key(
    inspect: Callable[..., Result], database: Path
) -> None:
    before = db_fingerprint(database)

    result = inspect(build_seed(_ADMIN), "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    document = _document(result)
    assert sorted(document) == [
        "checksums_ok",
        "file",
        "image_size",
        "manifest_sha256",
        "members",
        "nodes",
        "sha256",
        "signed_by_known_key",
        "signer_fingerprint",
        "signer_refs",
    ]
    assert document["file"] == "example-ota-seed.zip"
    assert document["signed_by_known_key"] is True
    assert sorted(document["signer_refs"]) == ["alias_pub", "base_pub"]
    assert sorted(node["node_id"] for node in document["nodes"]) == [
        "deadbe01",
        "deadbe02",
        "deadbe03",
    ]
    assert db_fingerprint(database) == before


def test_a_key_recorded_with_its_unused_top_bit_set_is_the_same_key(
    inspect: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    public = curve_public(_ADMIN)
    marked = public[:-1] + bytes([public[-1] | 0x80])
    row = KeyRecord.from_material("base", KeyType.ADMIN_PUBLIC, marked, origin=KeyOrigin.IMPORTED)
    seed_db(nodes=[NodeRecord(node_id="deadbe01", authorized_admin_keys=("base_pub",))], keys=[row])

    document = _document(inspect(build_seed(_ADMIN), "--json"))

    assert document["signer_refs"] == ["base_pub"]
    assert [node["node_id"] for node in document["nodes"]] == ["deadbe01"]


def test_the_text_report_goes_to_stderr(inspect: Callable[..., Result], database: Path) -> None:
    result = inspect(build_seed(_ADMIN))

    assert result.exit_code == ExitCode.OK
    assert result.stdout == ""
    assert "File: example-ota-seed.zip" in result.stderr
    assert "192 bytes, not interpreted" in result.stderr
    assert "deadbe01 EX1" in result.stderr
    assert "Active nodes that list this key: 3 of 4\n" in result.stderr
    assert "warning" not in result.stderr


def test_an_unknown_signer_exits_6(inspect: Callable[..., Result], database: Path) -> None:
    text = inspect(build_seed(_STRANGER))
    document = _document(inspect(build_seed(_STRANGER), "--json"))

    assert text.exit_code == ExitCode.CRYPTO
    assert "none of your admin keys" in text.stderr
    assert document["signed_by_known_key"] is False
    assert (document["signer_refs"], document["signer_fingerprint"]) == ([], None)
    assert document["nodes"] == []


def test_an_unregistered_key_of_an_archived_node_is_an_unknown_signer(
    inspect: Callable[..., Result], database: Path
) -> None:
    result = inspect(build_seed(_FORGOTTEN))

    assert result.exit_code == ExitCode.CRYPTO
    assert "Signed by: none of your admin keys" in result.stderr


def test_a_signer_only_a_node_lists_is_not_a_known_key(
    inspect: Callable[..., Result], database: Path
) -> None:
    result = inspect(build_seed(_UNREGISTERED))
    document = _document(inspect(build_seed(_UNREGISTERED), "--json"))

    assert result.exit_code == ExitCode.CRYPTO
    assert "not in the Keys sheet" in result.stderr
    assert "warning: The nodes above would accept this package" in result.stderr
    assert document["signer_refs"] == []
    assert document["signer_fingerprint"].startswith("sha256:")
    assert [node["node_id"] for node in document["nodes"]] == ["deadbe03"]


@pytest.mark.parametrize(
    ("seed", "ref", "said"),
    [
        (_UNUSED, "spare_pub", "may be a node's own key"),
        (_NODE, "deadbe01_pub", "may be a node's own key"),
        (_RETIRED, "old_pub", "Only archived nodes list it: deadbe05."),
    ],
    ids=["spare", "own-key-of-a-node", "archived-only"],
)
def test_a_recorded_key_no_active_node_lists_exits_6(
    inspect: Callable[..., Result], database: Path, seed: bytes, ref: str, said: str
) -> None:
    result = inspect(build_seed(seed))
    document_result = inspect(build_seed(seed), "--json")
    document = _document(document_result)

    assert (result.exit_code, document_result.exit_code) == (ExitCode.CRYPTO, ExitCode.CRYPTO)
    assert ref in result.stderr
    assert "none of them would accept this package" in result.stderr
    assert said in result.stderr
    assert (document["signed_by_known_key"], document["signer_refs"]) == (True, [ref])
    assert document["nodes"] == []


def test_a_name_cannot_forge_a_line_of_the_report(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], tmp_path: Path
) -> None:
    seed_db(
        nodes=[
            NodeRecord(node_id="deadbe01", short_name="A\nB", authorized_admin_keys=("base_pub",))
        ],
        keys=[_public_row("base", _ADMIN)],
    )
    path = tmp_path / "p.zip\nSigned by: forged"
    path.write_bytes(build_seed(_ADMIN))

    result = invoke(runner, ["ota", "inspect", str(path)], env)

    lines = result.stderr.splitlines()
    assert result.exit_code == ExitCode.OK
    assert [line for line in lines if line.startswith("Signed by:")] == [
        f"Signed by: base_pub ({fingerprint(curve_public(_ADMIN))})"
    ]
    assert "B" not in lines
    assert any(line.startswith("  deadbe01 A") for line in lines)


@pytest.mark.parametrize("argv", [(), ("--json",)])
def test_a_file_that_is_no_package_exits_2_with_nothing_on_stdout(
    inspect: Callable[..., Result], database: Path, argv: tuple[str, ...]
) -> None:
    result = inspect(b"something else", *argv)

    assert result.exit_code == ExitCode.CONFIG
    assert result.stdout == ""
    assert "not a LoRaOTA seed package" in result.stderr


def test_no_key_material_is_printed(inspect: Callable[..., Result], database: Path) -> None:
    for argv in ((), ("--json",)):
        result = inspect(build_seed(_ADMIN), *argv)
        for seed in (_ADMIN, _UNREGISTERED, _UNUSED, _NODE, _RETIRED):
            for raw in (seed, curve_public(seed)):
                assert raw.hex() not in result.output
                assert base64.b64encode(raw).decode() not in result.output


def test_a_closed_stderr_fails_the_text_report(
    runner: CliRunner,
    env: dict[str, str],
    database: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from meshprovision.cli.common import CliContext

    path = tmp_path / "seed.zip"
    path.write_bytes(build_seed(_ADMIN))
    monkeypatch.setattr(CliContext, "stderr_closed", property(lambda _: True))

    result = invoke(runner, ["ota", "inspect", str(path)], env)

    assert result.exit_code == ExitCode.ERROR
