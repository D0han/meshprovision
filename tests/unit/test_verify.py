"""Tests for meshprovision.db.verify's compute half.

Exercises verify_database (and, for the one branch that can't be
reached through a real ODS round-trip, the private _check_weak_keys
helper directly) independent of the CLI -- mirroring
tests/unit/test_admin_custody.py's pattern for the sibling
provisioning/admin_custody.py extraction.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from pydantic import SecretStr

from meshprovision.crypto.keys import encode_key
from meshprovision.crypto.known_bad_keys import SMALL_ORDER_POINTS
from meshprovision.db.keys import KeyRecord, KeyRepository
from meshprovision.db.nodes import NodeRecord, NodeRepository
from meshprovision.db.observed_keys import observed_key_ref
from meshprovision.db.ods import OdsDatabase
from meshprovision.db.schema import KeyOrigin, KeyType
from meshprovision.db.verify import (
    DbProblemKind,
    ProblemSeverity,
    VerifyReport,
    _check_admin_key_mismatch,
    _check_duplicate_keys,
    _check_duplicate_observed_refs,
    _check_non_canonical_node_owners,
    _check_permissions,
    _check_template_refs,
    _check_unregistered_duplicate_keys,
    _check_unresolved_admin_refs,
    _check_weak_keys,
    verify_database,
)
from meshprovision.errors import ExitCode

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from meshprovision.crypto.keys import KeyPair

pytestmark = pytest.mark.unit


class _KeysAllOnly:
    """A minimal KeyRepository double exposing only .all().

    For testing _check_weak_keys in isolation from real Keys-sheet row
    validation.
    """

    def __init__(self, records: Sequence[KeyRecord]) -> None:
        self._records = tuple(records)

    def all(self) -> tuple[KeyRecord, ...]:
        return self._records


_SMALL_ORDER = next(point for point in SMALL_ORDER_POINTS if any(point))


def test_check_weak_keys_audits_a_public_row_as_a_public_key() -> None:
    """A small-order point is a *public*-key weakness: the dispatch must pick that audit."""
    row = KeyRecord.from_material(
        "ADMIN1", KeyType.ADMIN_PUBLIC, _SMALL_ORDER, origin=KeyOrigin.IMPORTED
    )

    problems = _check_weak_keys(_KeysAllOnly([row]), known_bad=frozenset())

    small_order = [p for p in problems if p.message.startswith("small_order:")]
    assert [(p.kind, p.severity, p.ref) for p in small_order] == [
        (DbProblemKind.WEAK_KEY, ProblemSeverity.CRITICAL, "ADMIN1_pub")
    ]


def test_check_weak_keys_audits_a_private_row_as_a_private_key() -> None:
    """The same 32 bytes as a private scalar get only the private-key checks."""
    row = KeyRecord.from_material(
        "ADMIN1", KeyType.ADMIN_PRIVATE, _SMALL_ORDER, origin=KeyOrigin.IMPORTED
    )

    problems = _check_weak_keys(_KeysAllOnly([row]), known_bad=frozenset())

    assert problems
    assert all(
        p.message.endswith("private key has abnormally low Hamming weight") for p in problems
    )


def test_strict_verify_of_a_clean_database_exits_ok(tmp_path: Path) -> None:
    report = VerifyReport(path=tmp_path / "nodes_db.ods", node_count=0, key_count=0, problems=())

    assert report.exit_code(strict=True) == int(ExitCode.OK)
    assert report.exit_code(strict=False) == int(ExitCode.OK)


def test_check_weak_keys_malformed_material_reports_critical_problem() -> None:
    """Report malformed key material rather than crash or skip it silently.

    A KeyRecord whose key_value is corrupted enough that .material()
    itself raises (never reachable through a real ODS load, since
    KeyRecord's own field validator already rejects malformed base64 at
    construction time -- this is the module's own documented "should not
    happen... re-checked defensively" case) must still be reported.
    """
    malformed = KeyRecord.model_construct(
        key_ref="ADMIN1_pub",
        owner_node_id="ADMIN1",
        key_type=KeyType.ADMIN_PUBLIC,
        key_value=SecretStr("not-valid-base64!!!"),
        created_ts=None,
    )

    problems = _check_weak_keys(_KeysAllOnly([malformed]), known_bad=frozenset())

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.WEAK_KEY
    assert problems[0].severity == ProblemSeverity.CRITICAL
    assert problems[0].message.startswith("malformed key material: ")
    assert problems[0].ref == "ADMIN1_pub"


def test_verify_database_template_error_adds_unavailable_problem(
    nodes: NodeRepository, keys: KeyRepository, db: OdsDatabase
) -> None:
    report = verify_database(
        path=db.path,
        warnings=(),
        nodes=nodes,
        keys=keys,
        template=None,
        known_bad=frozenset(),
        template_error="boom: could not parse template.yaml",
    )

    kinds = [p.kind for p in report.problems]
    assert DbProblemKind.TEMPLATE_UNAVAILABLE in kinds


def test_verify_database_no_template_configured_adds_no_unavailable_problem(
    nodes: NodeRepository, keys: KeyRepository, db: OdsDatabase
) -> None:
    """No template configured at all must not report as a failed load.

    template=None with template_error=None means "no template configured
    at all", not "failed to load".
    """
    report = verify_database(
        path=db.path,
        warnings=(),
        nodes=nodes,
        keys=keys,
        template=None,
        known_bad=frozenset(),
        template_error=None,
    )

    kinds = [p.kind for p in report.problems]
    assert DbProblemKind.TEMPLATE_UNAVAILABLE not in kinds


@pytest.mark.skipif(os.name != "posix", reason="permission bits are not meaningful on this OS")
def test_check_permissions_flags_a_group_or_world_readable_file(tmp_path: Path) -> None:
    path = tmp_path / "nodes_db.ods"
    path.write_bytes(b"x")
    path.chmod(0o644)

    problems = _check_permissions(path)

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.INSECURE_PERMISSIONS
    assert problems[0].severity == ProblemSeverity.WARNING


@pytest.mark.skipif(os.name != "posix", reason="permission bits are not meaningful on this OS")
@pytest.mark.parametrize("mode", [0o640, 0o620, 0o604, 0o602], ids=oct)
def test_check_permissions_flags_any_group_or_other_bit(tmp_path: Path, mode: int) -> None:
    path = tmp_path / "nodes_db.ods"
    path.write_bytes(b"x")
    path.chmod(mode)

    problems = _check_permissions(path)

    assert [p.kind for p in problems] == [DbProblemKind.INSECURE_PERMISSIONS]
    assert f"{mode:04o}" in problems[0].message


@pytest.mark.skipif(os.name != "posix", reason="permission bits are not meaningful on this OS")
def test_check_permissions_accepts_an_owner_only_file(tmp_path: Path) -> None:
    path = tmp_path / "nodes_db.ods"
    path.write_bytes(b"x")
    path.chmod(0o600)

    assert _check_permissions(path) == []


def test_check_template_refs_resolved_entry_produces_no_problem(
    keys: KeyRepository, template, db: OdsDatabase, keypair: KeyPair
) -> None:
    template2 = template.model_copy(update={"admin_nodes": ("ADMIN1",)})
    pub, priv = KeyRecord.for_keypair("ADMIN1", keypair, origin=KeyOrigin.IMPORTED)
    keys.upsert(pub)
    keys.upsert(priv)

    assert _check_template_refs(keys, template2) == []


def test_check_template_refs_unresolved_entry_produces_a_problem(
    keys: KeyRepository, template
) -> None:
    template2 = template.model_copy(update={"admin_nodes": ("ADMIN1",)})

    problems = _check_template_refs(keys, template2)

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.UNRESOLVED_TEMPLATE_REF
    assert problems[0].severity == ProblemSeverity.ERROR
    assert problems[0].ref == "ADMIN1"


def test_check_duplicate_keys_two_distinct_nodes_sharing_a_key_is_critical(
    keys: KeyRepository, keypair: KeyPair
) -> None:
    """Two real devices holding the same public key is the CVE-2025-52464 signature."""
    keys.upsert(
        KeyRecord.from_material(
            "deadbe01", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.CAPTURED
        )
    )
    keys.upsert(
        KeyRecord.from_material(
            "deadbe02", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.CAPTURED
        )
    )

    problems = _check_duplicate_keys(keys)

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.DUPLICATE_PUBLIC_KEY
    assert problems[0].severity == ProblemSeverity.CRITICAL
    assert problems[0].ref == "deadbe01_pub,deadbe02_pub"
    assert "deadbe01, deadbe02" in problems[0].message


def test_check_duplicate_keys_node_plus_its_own_alias_is_only_a_warning(
    keys: KeyRepository, keypair: KeyPair
) -> None:
    """`mesh admin bootstrap --ref LABEL` deliberately files one key under two refs.

    One physical node's key filed under both ``<node_id>_pub`` and
    ``<LABEL>_pub`` is the expected, documented shape -- an
    informational alias warning, never the critical clone finding.
    """
    keys.upsert(
        KeyRecord.from_material(
            "deadbe01", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.CAPTURED
        )
    )
    keys.upsert(
        KeyRecord.from_material(
            "ADMIN1", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.IMPORTED
        )
    )

    problems = _check_duplicate_keys(keys)

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.ALIAS_PUBLIC_KEY
    assert problems[0].severity == ProblemSeverity.WARNING


def test_check_duplicate_keys_two_hex_shaped_labels_are_only_a_warning(
    keys: KeyRepository, keypair: KeyPair
) -> None:
    """A short hex-looking template label is not a node id.

    ``NodeId.try_parse`` accepts a 1-7 character all-hex string, so
    labels like ``"cafe"``/``"face"`` parse -- but neither round-trips to
    its own canonical ``NodeId.hex`` form (``"0000cafe"``), so neither
    counts as a real device and the group stays a warning.
    """
    keys.upsert(
        KeyRecord.from_material(
            "cafe", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.IMPORTED
        )
    )
    keys.upsert(
        KeyRecord.from_material(
            "face", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.IMPORTED
        )
    )

    problems = _check_duplicate_keys(keys)

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.ALIAS_PUBLIC_KEY
    assert problems[0].severity == ProblemSeverity.WARNING


def test_check_duplicate_keys_distinct_keys_produce_no_problem(
    keys: KeyRepository, keypair_factory: Callable[[], KeyPair]
) -> None:
    keys.upsert(
        KeyRecord.from_material(
            "deadbe01", KeyType.ADMIN_PUBLIC, keypair_factory().public, origin=KeyOrigin.CAPTURED
        )
    )
    keys.upsert(
        KeyRecord.from_material(
            "deadbe02", KeyType.ADMIN_PUBLIC, keypair_factory().public, origin=KeyOrigin.CAPTURED
        )
    )

    assert _check_duplicate_keys(keys) == []


def test_check_duplicate_keys_mixed_observed_and_real_alias_names_the_stale_ref(
    keys: KeyRepository, keypair: KeyPair
) -> None:
    """A hand-edited leftover observed-* row alongside a real one is called out by name."""
    observed_ref = observed_key_ref(keypair.public)
    keys.upsert(
        KeyRecord.from_material(
            observed_ref.removesuffix("_pub"),
            KeyType.ADMIN_PUBLIC,
            keypair.public,
            origin=KeyOrigin.IMPORTED,
        )
    )
    keys.upsert(
        KeyRecord.from_material(
            "deadbe01", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.CAPTURED
        )
    )

    problems = _check_duplicate_keys(keys)

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.ALIAS_PUBLIC_KEY
    assert observed_ref in problems[0].message
    assert "stale" in problems[0].message


def test_check_duplicate_observed_refs_shared_across_two_nodes_is_a_warning(
    nodes: NodeRepository, keypair: KeyPair
) -> None:
    """The same observed-* ref authorized on two nodes is the normal shared-admin-key shape.

    It is not the CVE-2025-52464 device-cloning signature -- one admin
    key authorized on many nodes is the intended fleet setup -- so this
    is a WARNING nudging the operator to `mesh admin import` it, not a
    CRITICAL alarm.
    """
    ref = observed_key_ref(keypair.public)
    nodes.upsert(NodeRecord(node_id="deadbe01", authorized_admin_keys=(ref,)))
    nodes.upsert(NodeRecord(node_id="deadbe02", authorized_admin_keys=(ref,)))

    problems = _check_duplicate_observed_refs(nodes)

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.UNIMPORTED_ADMIN_KEY
    assert problems[0].severity == ProblemSeverity.WARNING
    assert "deadbe01, deadbe02" in problems[0].message
    assert "CVE" not in problems[0].message
    assert "mesh admin import" in problems[0].message


def test_check_duplicate_observed_refs_single_node_is_clean(
    nodes: NodeRepository, keypair: KeyPair
) -> None:
    ref = observed_key_ref(keypair.public)
    nodes.upsert(NodeRecord(node_id="deadbe01", authorized_admin_keys=(ref,)))

    assert _check_duplicate_observed_refs(nodes) == []


def test_check_duplicate_observed_refs_ignores_real_refs(nodes: NodeRepository) -> None:
    nodes.upsert(NodeRecord(node_id="deadbe01", authorized_admin_keys=("ADMIN1_pub",)))
    nodes.upsert(NodeRecord(node_id="deadbe02", authorized_admin_keys=("ADMIN1_pub",)))

    assert _check_duplicate_observed_refs(nodes) == []


def test_check_admin_key_mismatch_flags_a_private_key_that_does_not_derive_its_public(
    keys: KeyRepository, keypair_factory: Callable[[], KeyPair]
) -> None:
    """A `_priv` row holding unrelated bytes means corruption or a partial restore."""
    keys.upsert(
        KeyRecord.from_material(
            "ADMIN1", KeyType.ADMIN_PUBLIC, keypair_factory().public, origin=KeyOrigin.IMPORTED
        )
    )
    keys.upsert(
        KeyRecord.from_material(
            "ADMIN1", KeyType.ADMIN_PRIVATE, keypair_factory().private, origin=KeyOrigin.IMPORTED
        )
    )

    problems = _check_admin_key_mismatch(keys)

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.ADMIN_KEY_MISMATCH
    assert problems[0].severity == ProblemSeverity.CRITICAL
    assert problems[0].ref == "ADMIN1_priv"


def test_check_admin_key_mismatch_accepts_a_consistent_pair(
    keys: KeyRepository, keypair: KeyPair
) -> None:
    pub, priv = KeyRecord.for_keypair("ADMIN1", keypair, origin=KeyOrigin.IMPORTED)
    keys.upsert(pub)
    keys.upsert(priv)

    assert _check_admin_key_mismatch(keys) == []


def test_check_admin_key_mismatch_skips_a_private_key_with_no_public_row(
    keys: KeyRepository, keypair: KeyPair
) -> None:
    """With no public row there is nothing to derive against, so nothing to report."""
    keys.upsert(
        KeyRecord.from_material(
            "ADMIN1", KeyType.ADMIN_PRIVATE, keypair.private, origin=KeyOrigin.IMPORTED
        )
    )

    assert _check_admin_key_mismatch(keys) == []


def test_check_unresolved_admin_refs_flags_a_ref_absent_from_the_keys_sheet(
    nodes: NodeRepository, keys: KeyRepository
) -> None:
    nodes.upsert(NodeRecord(node_id="deadbe01", authorized_admin_keys=("ADMIN1_pub",)))

    problems = _check_unresolved_admin_refs(nodes, keys)

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.UNRESOLVED_ADMIN_REF
    assert problems[0].severity == ProblemSeverity.ERROR
    assert problems[0].ref == "deadbe01"
    assert "ADMIN1_pub" in problems[0].message


def test_check_unresolved_admin_refs_accepts_a_resolvable_ref(
    nodes: NodeRepository, keys: KeyRepository, keypair: KeyPair
) -> None:
    keys.upsert(
        KeyRecord.from_material(
            "ADMIN1", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.IMPORTED
        )
    )
    nodes.upsert(NodeRecord(node_id="deadbe01", authorized_admin_keys=("ADMIN1_pub",)))

    assert _check_unresolved_admin_refs(nodes, keys) == []


@pytest.mark.parametrize("owner", ["DEADBE01", "DeadBe01"])
def test_check_non_canonical_node_owners_flags_an_existing_node_in_another_case(
    nodes: NodeRepository, keys: KeyRepository, keypair: KeyPair, owner: str
) -> None:
    """Lookups are by ``deadbe01_pub``: this pair would be invisible to ``mesh provision``."""
    nodes.upsert(NodeRecord(node_id="deadbe01"))
    for record in KeyRecord.for_keypair(owner, keypair, origin=KeyOrigin.CAPTURED):
        keys.upsert(record)

    problems = _check_non_canonical_node_owners(nodes, keys)

    assert {problem.ref for problem in problems} == {f"{owner}_pub", f"{owner}_priv"}
    assert {problem.kind for problem in problems} == {DbProblemKind.NON_CANONICAL_NODE_OWNER}
    assert {problem.severity for problem in problems} == {ProblemSeverity.ERROR}
    assert all("'deadbe01'" in problem.message for problem in problems)


def test_check_non_canonical_node_owners_ignores_a_hex_label_with_no_node(
    nodes: NodeRepository, keys: KeyRepository, keypair: KeyPair
) -> None:
    """An upper-case 8-hex owner naming no node may be a deliberate admin label."""
    keys.upsert(
        KeyRecord.from_material(
            "DEADBE01", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.IMPORTED
        )
    )

    assert _check_non_canonical_node_owners(nodes, keys) == []


def test_check_non_canonical_node_owners_ignores_canonical_owners(
    nodes: NodeRepository, keys: KeyRepository, keypair: KeyPair
) -> None:
    nodes.upsert(NodeRecord(node_id="deadbe01"))
    for record in KeyRecord.for_keypair("deadbe01", keypair, origin=KeyOrigin.CAPTURED):
        keys.upsert(record)

    assert _check_non_canonical_node_owners(nodes, keys) == []


def test_verify_database_reports_a_non_canonical_node_owner_as_an_error(
    nodes: NodeRepository, keys: KeyRepository, template, db: OdsDatabase, keypair: KeyPair
) -> None:
    """Wired into verify_database, exits 4, and names its kind in ``--json``."""
    nodes.upsert(NodeRecord(node_id="deadbe01"))
    keys.upsert(
        KeyRecord.from_material(
            "DEADBE01", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.CAPTURED
        )
    )

    report = verify_database(
        path=db.path,
        warnings=(),
        nodes=nodes,
        keys=keys,
        template=template,
        known_bad=frozenset(),
    )

    assert report.exit_code(strict=False) == 4
    kinds = [problem["kind"] for problem in report.to_json_dict()["problems"]]
    assert "non_canonical_node_owner" in kinds


def test_check_unregistered_duplicate_keys_flags_two_never_imported_shares(
    nodes: NodeRepository, keys: KeyRepository, keypair: KeyPair
) -> None:
    """Two nodes sharing an admin key neither of which was ever imported.

    The shape the Keys-sheet pass (:func:`_check_duplicate_keys`) cannot
    see: with no `mesh admin import` for either node there is no Keys
    sheet row to compare, so only the Nodes-sheet unregistered material
    match catches it -- and, since the same admin key on many nodes is
    the normal fleet pattern, this is a WARNING nudging the operator to
    import it, never a CRITICAL clone alarm.
    """
    material = encode_key(keypair.public)
    nodes.upsert(NodeRecord(node_id="deadbe01", unregistered_admin_keys=(material,)))
    nodes.upsert(NodeRecord(node_id="deadbe02", unregistered_admin_keys=(material,)))

    problems = _check_unregistered_duplicate_keys(nodes, keys)

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.UNIMPORTED_ADMIN_KEY
    assert problems[0].severity == ProblemSeverity.WARNING
    assert problems[0].sheet == "Nodes"
    assert problems[0].ref == "deadbe01,deadbe02"
    assert "CVE" not in problems[0].message
    assert "mesh admin import" in problems[0].message


def test_check_unregistered_duplicate_keys_flags_a_share_with_another_nodes_registered_key(
    nodes: NodeRepository, keys: KeyRepository, keypair: KeyPair
) -> None:
    """One node's never-imported key matching another node's registered key."""
    keys.upsert(
        KeyRecord.from_material(
            "ADMIN1", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.IMPORTED
        )
    )
    nodes.upsert(NodeRecord(node_id="deadbe01", authorized_admin_keys=("ADMIN1_pub",)))
    nodes.upsert(
        NodeRecord(node_id="deadbe02", unregistered_admin_keys=(encode_key(keypair.public),))
    )

    problems = _check_unregistered_duplicate_keys(nodes, keys)

    assert len(problems) == 1
    assert problems[0].kind == DbProblemKind.UNIMPORTED_ADMIN_KEY
    assert problems[0].severity == ProblemSeverity.WARNING
    assert problems[0].ref == "deadbe01,deadbe02"


def test_check_unregistered_duplicate_keys_ignores_a_nodes_own_registered_key(
    nodes: NodeRepository, keys: KeyRepository, keypair: KeyPair
) -> None:
    """One node holding the same key both registered and unregistered is not a share."""
    keys.upsert(
        KeyRecord.from_material(
            "ADMIN1", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.IMPORTED
        )
    )
    nodes.upsert(
        NodeRecord(
            node_id="deadbe01",
            authorized_admin_keys=("ADMIN1_pub",),
            unregistered_admin_keys=(encode_key(keypair.public),),
        )
    )
    nodes.upsert(NodeRecord(node_id="deadbe02"))

    assert _check_unregistered_duplicate_keys(nodes, keys) == []


def test_check_unregistered_duplicate_keys_accepts_distinct_unregistered_keys(
    nodes: NodeRepository, keys: KeyRepository, keypair_factory: Callable[[], KeyPair]
) -> None:
    nodes.upsert(
        NodeRecord(
            node_id="deadbe01", unregistered_admin_keys=(encode_key(keypair_factory().public),)
        )
    )
    nodes.upsert(
        NodeRecord(
            node_id="deadbe02", unregistered_admin_keys=(encode_key(keypair_factory().public),)
        )
    )

    assert _check_unregistered_duplicate_keys(nodes, keys) == []


def test_check_unregistered_duplicate_keys_collapses_a_three_node_cluster_into_one_problem(
    nodes: NodeRepository, keys: KeyRepository, keypair: KeyPair
) -> None:
    """Three nodes sharing one never-imported key report one problem naming all three.

    Regression guard for the material -> node-set grouping: a mutant that
    reverted to per-pair reporting would produce three problems
    (deadbe01/02, deadbe01/03, deadbe02/03) instead of the single
    fleet-wide fact.
    """
    material = encode_key(keypair.public)
    for node_id in ("deadbe01", "deadbe02", "deadbe03"):
        nodes.upsert(NodeRecord(node_id=node_id, unregistered_admin_keys=(material,)))

    problems = _check_unregistered_duplicate_keys(nodes, keys)

    assert len(problems) == 1
    assert problems[0].ref == "deadbe01,deadbe02,deadbe03"


def test_check_unregistered_duplicate_keys_checks_every_material_on_a_multi_key_node(
    nodes: NodeRepository, keys: KeyRepository, keypair_factory: Callable[[], KeyPair]
) -> None:
    """A node with two distinct unregistered keys, each shared with a different other node.

    Regression guard for the per-material grouping: node A holds
    material X and Y; node B shares X (unregistered) and node C shares Y
    (registered). Both groups must be discovered independently.
    """
    keypair_y = keypair_factory()
    material_x = encode_key(keypair_factory().public)
    material_y = encode_key(keypair_y.public)
    keys.upsert(
        KeyRecord.from_material(
            "ADMINC", KeyType.ADMIN_PUBLIC, keypair_y.public, origin=KeyOrigin.IMPORTED
        )
    )
    nodes.upsert(NodeRecord(node_id="deadbe0a", unregistered_admin_keys=(material_x, material_y)))
    nodes.upsert(NodeRecord(node_id="deadbe0b", unregistered_admin_keys=(material_x,)))
    nodes.upsert(NodeRecord(node_id="deadbe0c", authorized_admin_keys=("ADMINC_pub",)))

    problems = _check_unregistered_duplicate_keys(nodes, keys)

    assert {problem.ref for problem in problems} == {"deadbe0a,deadbe0b", "deadbe0a,deadbe0c"}


def test_check_unregistered_duplicate_keys_collapses_registered_and_unregistered_tiers(
    nodes: NodeRepository, keys: KeyRepository, keypair: KeyPair
) -> None:
    """A key that is both registered on one node and unregistered on it is one group.

    ``deadbe01`` here authorizes the shared key as a registered admin key
    *and* separately lists it (e.g. from a stale prior adopt) as
    unregistered material; ``deadbe02`` holds it only unregistered. Under
    the material -> node-set grouping this is one problem naming both
    nodes, not two separate findings from the old per-tier/per-pair
    design.
    """
    material = encode_key(keypair.public)
    keys.upsert(
        KeyRecord.from_material(
            "ADMIN1", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.IMPORTED
        )
    )
    nodes.upsert(
        NodeRecord(
            node_id="deadbe01",
            authorized_admin_keys=("ADMIN1_pub",),
            unregistered_admin_keys=(material,),
        )
    )
    nodes.upsert(NodeRecord(node_id="deadbe02", unregistered_admin_keys=(material,)))

    problems = _check_unregistered_duplicate_keys(nodes, keys)

    assert len(problems) == 1
    assert problems[0].ref == "deadbe01,deadbe02"


def test_verify_database_reports_an_unregistered_share_pair_as_a_warning(
    nodes: NodeRepository, keys: KeyRepository, template, db: OdsDatabase, keypair: KeyPair
) -> None:
    """The unregistered cross-check is actually wired into verify_database."""
    material = encode_key(keypair.public)
    nodes.upsert(NodeRecord(node_id="deadbe01", unregistered_admin_keys=(material,)))
    nodes.upsert(NodeRecord(node_id="deadbe02", unregistered_admin_keys=(material,)))

    report = verify_database(
        path=db.path,
        warnings=(),
        nodes=nodes,
        keys=keys,
        template=template,
        known_bad=frozenset(),
    )

    assert not report.has_critical
    unimported = [p for p in report.problems if p.kind == DbProblemKind.UNIMPORTED_ADMIN_KEY]
    assert len(unimported) == 1
    assert unimported[0].sheet == "Nodes"
    assert unimported[0].severity == ProblemSeverity.WARNING


def test_verify_database_reports_node_count_and_key_count(
    nodes: NodeRepository, keys: KeyRepository, template, db: OdsDatabase, keypair: KeyPair
) -> None:
    nodes.upsert(NodeRecord(node_id="deadbe01"))
    pub, priv = KeyRecord.for_keypair("deadbe01", keypair, origin=KeyOrigin.CAPTURED)
    keys.upsert(pub)
    keys.upsert(priv)

    report = verify_database(
        path=db.path,
        warnings=(),
        nodes=nodes,
        keys=keys,
        template=template,
        known_bad=frozenset(),
    )

    assert report.node_count == 1
    assert report.key_count == 2


# ---------------------------------------------------------------------------
# Round 75 T1/T2: every check reports every finding, past a skipped row.
# ---------------------------------------------------------------------------


def test_check_weak_keys_keeps_auditing_after_a_malformed_row() -> None:
    malformed = KeyRecord.model_construct(
        key_ref="ADMIN1_pub",
        owner_node_id="ADMIN1",
        key_type=KeyType.ADMIN_PUBLIC,
        key_value=SecretStr("not-valid-base64!!!"),
        created_ts=None,
    )
    weak = KeyRecord.from_material(
        "ADMIN2", KeyType.ADMIN_PUBLIC, _SMALL_ORDER, origin=KeyOrigin.IMPORTED
    )

    problems = _check_weak_keys(_KeysAllOnly([malformed, weak]), known_bad=frozenset())

    assert {p.ref for p in problems} == {"ADMIN1_pub", "ADMIN2_pub"}


def test_check_admin_key_mismatch_reports_every_pair_past_a_lone_private_row(
    keys: KeyRepository, keypair_factory: Callable[[], KeyPair]
) -> None:
    keys.upsert(
        KeyRecord.from_material(
            "ADMIN0", KeyType.ADMIN_PRIVATE, keypair_factory().private, origin=KeyOrigin.IMPORTED
        )
    )
    for ref in ("ADMIN1", "ADMIN2"):
        for key_type, material in (
            (KeyType.ADMIN_PUBLIC, keypair_factory().public),
            (KeyType.ADMIN_PRIVATE, keypair_factory().private),
        ):
            keys.upsert(KeyRecord.from_material(ref, key_type, material, origin=KeyOrigin.IMPORTED))

    problems = _check_admin_key_mismatch(keys)

    assert sorted(p.ref for p in problems) == ["ADMIN1_priv", "ADMIN2_priv"]


def test_check_non_canonical_node_owners_reports_every_row_past_a_canonical_one(
    nodes: NodeRepository, keys: KeyRepository, keypair_factory: Callable[[], KeyPair]
) -> None:
    nodes.upsert(NodeRecord(node_id="deadbe01"))
    nodes.upsert(NodeRecord(node_id="deadbe02"))
    for owner in ("00000001", "DEADBE01", "DEADBE02"):
        keys.upsert(
            KeyRecord.from_material(
                owner, KeyType.ADMIN_PUBLIC, keypair_factory().public, origin=KeyOrigin.CAPTURED
            )
        )

    problems = _check_non_canonical_node_owners(nodes, keys)

    assert sorted(p.ref for p in problems) == ["DEADBE01_pub", "DEADBE02_pub"]


def test_check_duplicate_keys_reports_every_group(
    keys: KeyRepository, keypair_factory: Callable[[], KeyPair]
) -> None:
    first, second = keypair_factory(), keypair_factory()
    for owner, pair in (
        ("deadbe01", first),
        ("deadbe02", first),
        ("deadbe03", second),
        ("deadbe04", second),
    ):
        keys.upsert(
            KeyRecord.from_material(
                owner, KeyType.ADMIN_PUBLIC, pair.public, origin=KeyOrigin.CAPTURED
            )
        )

    problems = _check_duplicate_keys(keys)

    assert sorted(p.ref for p in problems) == [
        "deadbe01_pub,deadbe02_pub",
        "deadbe03_pub,deadbe04_pub",
    ]


def test_check_duplicate_observed_refs_reports_every_ref_past_a_single_node_one(
    nodes: NodeRepository, keypair_factory: Callable[[], KeyPair]
) -> None:
    lone, shared_a, shared_b = (observed_key_ref(keypair_factory().public) for _ in range(3))
    nodes.upsert(NodeRecord(node_id="deadbe01", authorized_admin_keys=(lone,)))
    nodes.upsert(NodeRecord(node_id="deadbe02", authorized_admin_keys=(shared_a,)))
    nodes.upsert(NodeRecord(node_id="deadbe03", authorized_admin_keys=(shared_a, shared_b)))
    nodes.upsert(NodeRecord(node_id="deadbe04", authorized_admin_keys=(shared_b,)))

    problems = _check_duplicate_observed_refs(nodes)

    assert sorted(p.ref for p in problems) == ["deadbe02,deadbe03", "deadbe03,deadbe04"]


def test_check_unregistered_duplicate_keys_reports_every_share_past_a_lone_key(
    nodes: NodeRepository, keys: KeyRepository, keypair_factory: Callable[[], KeyPair]
) -> None:
    lone, shared_a, shared_b = (encode_key(keypair_factory().public) for _ in range(3))
    nodes.upsert(NodeRecord(node_id="deadbe01", unregistered_admin_keys=(lone,)))
    nodes.upsert(NodeRecord(node_id="deadbe02", unregistered_admin_keys=(shared_a,)))
    nodes.upsert(NodeRecord(node_id="deadbe03", unregistered_admin_keys=(shared_a, shared_b)))
    nodes.upsert(NodeRecord(node_id="deadbe04", unregistered_admin_keys=(shared_b,)))

    problems = _check_unregistered_duplicate_keys(nodes, keys)

    assert sorted(p.ref for p in problems) == ["deadbe02,deadbe03", "deadbe03,deadbe04"]


def test_check_template_refs_reports_a_missing_entry_after_a_registered_one(
    keys: KeyRepository, template, keypair: KeyPair
) -> None:
    for record in KeyRecord.for_keypair("ADMIN1", keypair, origin=KeyOrigin.IMPORTED):
        keys.upsert(record)

    problems = _check_template_refs(
        keys, template.model_copy(update={"admin_nodes": ("ADMIN1", "ADMIN2")})
    )

    assert [p.ref for p in problems] == ["ADMIN2"]


def test_one_hardware_id_on_two_active_rows_is_a_warning(
    nodes: NodeRepository, keys: KeyRepository, db: OdsDatabase
) -> None:
    from datetime import UTC, datetime

    from meshprovision.db.verify import DbProblemKind, ProblemSeverity

    shared = "0c" * 16
    nodes.upsert(NodeRecord(node_id="deadbe01", device_id=shared))
    nodes.upsert(NodeRecord(node_id="deadbe02", device_id=shared))
    archived = datetime(2026, 1, 1, tzinfo=UTC)
    nodes.upsert(NodeRecord(node_id="deadbe03", device_id=shared, archived_at=archived))
    nodes.upsert(NodeRecord(node_id="deadbe04", device_id="0d" * 16))

    report = verify_database(
        path=db.path, warnings=(), nodes=nodes, keys=keys, template=None, known_bad=frozenset()
    )

    found = [p for p in report.problems if p.kind is DbProblemKind.DUPLICATE_DEVICE_ID]
    assert len(found) == 1
    assert found[0].severity is ProblemSeverity.WARNING
    assert found[0].ref == "deadbe01,deadbe02"
    assert "(`mesh db renumber OLD`)" in found[0].message


def test_native_rows_sharing_a_hardware_id_are_not_flagged(
    nodes: NodeRepository, keys: KeyRepository, db: OdsDatabase
) -> None:
    """check2 #3: two containers on one host can report the same MAC."""
    from meshprovision.db.verify import DbProblemKind

    shared = "0c" * 16
    nodes.upsert(NodeRecord(node_id="deadbe01", device_id=shared, hw_model="PORTDUINO"))
    nodes.upsert(NodeRecord(node_id="deadbe02", device_id=shared, hw_model="PORTDUINO"))

    report = verify_database(
        path=db.path, warnings=(), nodes=nodes, keys=keys, template=None, known_bad=frozenset()
    )

    assert DbProblemKind.DUPLICATE_DEVICE_ID not in [p.kind for p in report.problems]
