"""Tests for :mod:`meshprovision.provisioning.renumbered`: a renumbered node at connect time."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

from meshprovision.db import pending_keys
from meshprovision.db.keys import KeyRecord, KeyRepository
from meshprovision.db.nodes import NodeRecord, NodeRepository
from meshprovision.db.pending_keys import PendingKeypair
from meshprovision.db.renumber import check_renumber
from meshprovision.db.schema import KeyOrigin, KeyType, ManagementMode
from meshprovision.errors import NodeRenumberedError
from meshprovision.nodeid import NodeId, key_derived_id
from meshprovision.provisioning import detect
from meshprovision.provisioning.plan import ChangePlan, NameMatch, PlanInputs, build_plan
from meshprovision.provisioning.renumbered import (
    PENDING_KEY_EVIDENCE,
    SAME_KEY_EVIDENCE,
    UNSET_REGION,
    key_held_elsewhere_error,
    left_behind_pending,
    refuse_key_held_elsewhere,
    refuse_renumbered,
    region_first_refusal,
    renumber_command,
    renumbered_by_hardware,
    renumbered_error,
    renumbered_pending,
    renumbered_row,
    same_name_rows,
)
from tests.unit.apply_fakes import minimal_template
from tests.unit.conftest import make_security

if TYPE_CHECKING:
    from collections.abc import Callable

    from meshprovision.crypto.keys import KeyPair
    from meshprovision.provisioning.detect_types import LiveConfig

pytestmark = pytest.mark.unit

_OLD: Final = NodeId.from_hex("deadbe01")
_EARLIER: Final = datetime(2026, 1, 1, tzinfo=UTC)
_NO_DB: Final = Path("/nonexistent/nodes_db.ods")


def _live(
    make_live: Callable[..., LiveConfig], keypair: KeyPair | None, node: NodeId
) -> LiveConfig:
    security = make_security(keypair=keypair) if keypair is not None else make_security(empty=True)
    return make_live(minimal_template(), node_id=node.hex, security=security)


def _row(nodes: NodeRepository, node: str, **fields: object) -> None:
    nodes.upsert(NodeRecord(node_id=node, management=ManagementMode.TEMPLATE, **fields))


def _key(keys: KeyRepository, owner: str, public: bytes) -> None:
    keys.upsert(
        KeyRecord.from_material(owner, KeyType.ADMIN_PUBLIC, public, origin=KeyOrigin.GENERATED)
    )


def _pending(node: NodeId, keypair: KeyPair) -> PendingKeypair:
    return PendingKeypair(
        node_id=node,
        public=keypair.public,
        private=keypair.private,
        created_ts=_EARLIER,
        path=Path(f"/nonexistent/nodes_db.pending-{node.hex}.json"),
    )


def test_renumber_command_names_both_bare_ids() -> None:
    assert renumber_command(_OLD, NodeId(0x3A7C19E2)) == "mesh db renumber deadbe01 3a7c19e2"


def test_renumbered_error_says_who_it_is_and_hints_the_command() -> None:
    error = renumbered_error(_OLD, NodeId(0x3A7C19E2), evidence=SAME_KEY_EVIDENCE)

    assert error.message == (
        "This is !deadbe01 (same public key) now reporting !3a7c19e2: firmware >= 2.8 derives "
        "the node id from the key."
    )
    assert error.hint is not None
    assert error.hint.endswith("`mesh db renumber deadbe01`")
    assert (error.old, error.new) == ("!deadbe01", "!3a7c19e2")
    assert error.exit_code == 5


def test_a_pending_keypair_refusal_names_both_ids() -> None:
    """rs88 D88-4: the recorded key may not derive the new id; the pending keypair's does."""
    error = renumbered_error(_OLD, NodeId(0x3A7C19E2), evidence=PENDING_KEY_EVIDENCE)

    assert error.hint is not None
    assert error.hint.endswith("`mesh db renumber deadbe01 3a7c19e2`")


def test_a_key_match_with_the_same_device_id_also_hints_the_plain_command() -> None:
    """r88-check 1: the corroborated case is the common one and says OLD alone."""
    error = renumbered_error(
        _OLD, NodeId(0x3A7C19E2), evidence=f"{SAME_KEY_EVIDENCE} and device_id"
    )

    assert error.hint is not None
    assert error.hint.endswith("`mesh db renumber deadbe01`")


def test_a_key_match_with_another_device_id_keeps_both_ids_in_the_hint() -> None:
    """A possible clone: the operator reads both ids before moving anything."""
    error = renumbered_error(
        _OLD,
        NodeId(0x3A7C19E2),
        evidence=f"{SAME_KEY_EVIDENCE}, but device_id X, not the recorded Y",
    )

    assert error.hint is not None
    assert error.hint.endswith("`mesh db renumber deadbe01 3a7c19e2`")


def test_the_row_holding_the_devices_key_under_its_old_id_is_found(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
) -> None:
    _row(nodes, _OLD.hex, short_name="AB01")
    _key(keys, _OLD.hex, keypair.public)
    live = _live(make_live, keypair, key_derived_id(keypair.public))

    record = renumbered_row(live, nodes=nodes, keys=keys)

    assert record is not None
    assert record.short_name == "AB01"
    with pytest.raises(NodeRenumberedError) as caught:
        refuse_renumbered(live, nodes=nodes, keys=keys, db_path=_NO_DB)
    assert caught.value.old == _OLD.display
    assert caught.value.new == key_derived_id(keypair.public).display
    assert SAME_KEY_EVIDENCE in caught.value.message


def test_a_device_whose_id_is_not_derived_from_its_key_is_no_renumber(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
) -> None:
    """Our key on another, non-derived id is a clone or a restore: other audits own it."""
    _row(nodes, _OLD.hex)
    _key(keys, _OLD.hex, keypair.public)
    live = _live(make_live, keypair, NodeId.from_hex("cafe0002"))

    assert renumbered_row(live, nodes=nodes, keys=keys) is None
    refuse_renumbered(live, nodes=nodes, keys=keys, db_path=_NO_DB)


def test_a_device_without_a_key_is_no_renumber(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository, keys: KeyRepository
) -> None:
    _row(nodes, _OLD.hex)

    assert renumbered_row(live=_live(make_live, None, _OLD), nodes=nodes, keys=keys) is None


def test_a_key_two_node_rows_hold_names_no_row(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
) -> None:
    for node in (_OLD.hex, "cafe0003"):
        _row(nodes, node)
        _key(keys, node, keypair.public)
    live = _live(make_live, keypair, key_derived_id(keypair.public))

    assert renumbered_row(live, nodes=nodes, keys=keys) is None


def test_an_admin_alias_holding_the_key_does_not_count_as_a_node_row(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
) -> None:
    _row(nodes, _OLD.hex)
    _key(keys, _OLD.hex, keypair.public)
    _key(keys, "ADMIN1", keypair.public)
    live = _live(make_live, keypair, key_derived_id(keypair.public))

    record = renumbered_row(live, nodes=nodes, keys=keys)

    assert record is not None
    assert record.node_id == _OLD.hex


def test_an_orphan_key_row_under_the_new_id_does_not_hide_the_old_row(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
) -> None:
    new = key_derived_id(keypair.public)
    _row(nodes, _OLD.hex)
    _key(keys, _OLD.hex, keypair.public)
    _key(keys, new.hex, keypair.public)

    record = renumbered_row(_live(make_live, keypair, new), nodes=nodes, keys=keys)

    assert record is not None
    assert record.node_id == _OLD.hex


@pytest.mark.parametrize("archived", [True, False], ids=["archived", "no-row"])
def test_a_key_whose_row_is_archived_or_missing_names_no_row(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
    archived: bool,
) -> None:
    if archived:
        _row(nodes, _OLD.hex, archived_at=_EARLIER)
    _key(keys, _OLD.hex, keypair.public)
    live = _live(make_live, keypair, key_derived_id(keypair.public))

    assert renumbered_row(live, nodes=nodes, keys=keys) is None


@pytest.mark.parametrize("derived", [True, False], ids=["derived-id", "other-id"])
def test_an_archived_rows_key_is_refused_naming_the_row_and_the_way_back(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
    derived: bool,
) -> None:
    _row(nodes, _OLD.hex, archived_at=_EARLIER)
    _key(keys, _OLD.hex, keypair.public)
    new = key_derived_id(keypair.public) if derived else NodeId.from_hex("cafe0002")
    live = _live(make_live, keypair, new)

    error = key_held_elsewhere_error(live, nodes=nodes, keys=keys)

    assert error is not None
    assert "whose row was archived via `mesh db forget`" in error.message
    assert (error.old, error.new) == (_OLD.display, new.display)
    assert error.hint is not None
    assert "archived_at" in error.hint
    command = f"{_OLD.hex} {new.hex}" + ("" if derived else " --force")
    assert f"`mesh db renumber {command}`" in error.hint
    with pytest.raises(NodeRenumberedError):
        refuse_key_held_elsewhere(live, nodes=nodes, keys=keys)


def test_a_row_at_its_keys_derived_id_refuses_a_device_reporting_another_id(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
) -> None:
    held = key_derived_id(keypair.public)
    _row(nodes, held.hex)
    _key(keys, held.hex, keypair.public)

    error = key_held_elsewhere_error(_live(make_live, keypair, _OLD), nodes=nodes, keys=keys)

    assert error is not None
    assert f"it is {held.display} on firmware < 2.8, or a clone" in error.message
    assert error.hint is not None
    assert error.hint.endswith(f"`mesh db renumber {held.hex} {_OLD.hex} --force`.")
    assert error.exit_code == 5


@pytest.mark.parametrize(
    "case", ["live-row-not-at-derived-id", "two-rows", "no-key", "no-row", "device-at-derived-id"]
)
def test_other_key_matches_are_left_to_the_clone_audits(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
    case: str,
) -> None:
    """Only the archived and the moved-then-downgraded rows get this refusal."""
    derived = key_derived_id(keypair.public)
    holder, device = _OLD, NodeId.from_hex("cafe0002")
    if case == "device-at-derived-id":
        holder, device = derived, derived
    if case != "no-row":
        _row(nodes, holder.hex)
    _key(keys, holder.hex, keypair.public)
    if case == "two-rows":
        _row(nodes, derived.hex)
        _key(keys, derived.hex, keypair.public)
    live = _live(make_live, None if case == "no-key" else keypair, device)

    assert key_held_elsewhere_error(live, nodes=nodes, keys=keys) is None
    refuse_key_held_elsewhere(live, nodes=nodes, keys=keys)


def test_no_pending_keypair_recovers_nothing(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository, keypair: KeyPair
) -> None:
    live = _live(make_live, keypair, key_derived_id(keypair.public))
    assert renumbered_pending(live, None, nodes=nodes) is None


def test_a_pending_keypair_of_an_id_without_a_row_is_recovered(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository, keypair: KeyPair
) -> None:
    pending = _pending(_OLD, keypair)
    live = _live(make_live, keypair, key_derived_id(keypair.public))

    assert renumbered_pending(live, pending, nodes=nodes) is pending


def test_a_pending_keypair_the_device_id_does_not_derive_from_is_not_used(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository, keypair: KeyPair
) -> None:
    live = _live(make_live, keypair, NodeId.from_hex("cafe0002"))
    assert renumbered_pending(live, _pending(_OLD, keypair), nodes=nodes) is None


def test_a_pending_keypair_of_a_live_row_refuses_until_the_row_is_moved(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository, keypair: KeyPair
) -> None:
    _row(nodes, _OLD.hex)
    new = key_derived_id(keypair.public)

    with pytest.raises(NodeRenumberedError) as caught:
        renumbered_pending(_live(make_live, keypair, new), _pending(_OLD, keypair), nodes=nodes)

    assert PENDING_KEY_EVIDENCE in caught.value.message
    assert caught.value.hint is not None
    assert caught.value.hint.endswith(f"`{renumber_command(_OLD, new)}`")


def test_a_pending_keypair_of_an_archived_row_is_not_used(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository, keypair: KeyPair
) -> None:
    _row(nodes, _OLD.hex, archived_at=_EARLIER)
    live = _live(make_live, keypair, key_derived_id(keypair.public))

    assert renumbered_pending(live, _pending(_OLD, keypair), nodes=nodes) is None


def test_a_left_behind_pending_keypair_is_taken_when_its_id_has_no_row(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository, keypair: KeyPair
) -> None:
    new = key_derived_id(keypair.public)
    _row(nodes, new.hex)
    pending = _pending(_OLD, keypair)

    assert left_behind_pending(_live(make_live, keypair, new), pending, nodes=nodes) is pending
    assert left_behind_pending(_live(make_live, keypair, new), None, nodes=nodes) is None


def test_a_left_behind_pending_keypair_the_device_id_does_not_derive_from_is_not_taken(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository, keypair: KeyPair
) -> None:
    other = NodeId.from_hex("cafe0002")
    _row(nodes, other.hex)
    live = _live(make_live, keypair, other)

    assert left_behind_pending(live, _pending(_OLD, keypair), nodes=nodes) is None


@pytest.mark.parametrize("archived", [False, True], ids=["live", "archived"])
def test_a_left_behind_pending_keypair_of_an_id_with_a_row_is_not_taken_or_refused(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keypair: KeyPair,
    archived: bool,
) -> None:
    new = key_derived_id(keypair.public)
    _row(nodes, new.hex)
    _row(nodes, _OLD.hex, archived_at=_EARLIER if archived else None)
    live = _live(make_live, keypair, new)

    assert left_behind_pending(live, _pending(_OLD, keypair), nodes=nodes) is None


def _region_plan(
    make_live: Callable[..., LiveConfig], *, region: str, firmware: str, **live_fields: object
) -> tuple[ChangePlan, LiveConfig]:
    template = minimal_template()
    live = make_live(
        template,
        **{"security": make_security(empty=True), **live_fields},
        firmware_version=firmware,
        section_overrides={"lora": {"region": region}},
    )
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    return build_plan(inputs), live


def test_setting_the_first_region_on_firmware_2_8_is_refused_with_the_manual_step(
    make_live: Callable[..., LiveConfig],
) -> None:
    plan, live = _region_plan(make_live, region=UNSET_REGION, firmware="2.8.0.47db0e3")

    refusal = region_first_refusal(plan, live)

    assert refusal is not None
    assert refusal.field == "lora.region"
    assert refusal.message.startswith("!deadbe01 has no LoRa region yet, and firmware >= 2.8")
    assert refusal.hint == (
        "Set the LoRa region first (Meshtastic app, or `meshtastic --set lora.region EU_868`), "
        "reconnect, then run `mesh provision` again."
    )
    assert refusal.exit_code == 5


@pytest.mark.parametrize(
    ("region", "firmware"),
    [
        pytest.param(UNSET_REGION, "2.7.26", id="2.7"),
        pytest.param(UNSET_REGION, "", id="no-version"),
        pytest.param(UNSET_REGION, "custom-build", id="unparseable"),
        pytest.param("US", "2.8.0", id="region-already-set"),
        pytest.param("EU_868", "2.8.0", id="no-region-write"),
    ],
)
def test_other_plans_are_not_refused_for_the_region(
    make_live: Callable[..., LiveConfig], region: str, firmware: str
) -> None:
    plan, live = _region_plan(make_live, region=region, firmware=firmware)

    assert region_first_refusal(plan, live) is None


def test_a_plan_that_leaves_an_unset_region_alone_is_not_refused(
    make_live: Callable[..., LiveConfig],
) -> None:
    """The template always names a region, so only a plan cut down by hand writes none."""
    plan, live = _region_plan(make_live, region=UNSET_REGION, firmware="2.8.0")
    plan = dataclasses.replace(
        plan, sections=tuple(s for s in plan.sections if s.section != "lora")
    )

    assert region_first_refusal(plan, live) is None


def _keyed_region_plan(
    make_live: Callable[..., LiveConfig],
    keypair: KeyPair,
    *,
    node: NodeId | None = None,
    regenerate: bool = False,
    **live_fields: object,
) -> tuple[ChangePlan, LiveConfig]:
    """A first-region plan for a 2.8 device holding ``keypair``, by default on its derived id."""
    plan, live = _region_plan(
        make_live,
        region=UNSET_REGION,
        firmware="2.8.1",
        security=make_security(keypair=keypair),
        node_id=(node or key_derived_id(keypair.public)).hex,
        **live_fields,
    )
    key_plan = dataclasses.replace(plan.key_plan, regenerate=regenerate)
    return dataclasses.replace(plan, key_plan=key_plan), live


def test_a_device_already_on_its_keys_derived_id_is_not_refused(
    make_live: Callable[..., LiveConfig], keypair: KeyPair
) -> None:
    """Firmware 2.8 then re-derives the same public key and keeps the id."""
    plan, live = _keyed_region_plan(make_live, keypair)

    assert region_first_refusal(plan, live) is None


@pytest.mark.parametrize(
    "case", ["licensed", "new-key-written", "id-not-derived", "public-not-the-privates"]
)
def test_a_keyed_device_is_still_refused_unless_it_surely_keeps_its_id(
    make_live: Callable[..., LiveConfig],
    keypair: KeyPair,
    keypair_factory: Callable[[], KeyPair],
    case: str,
) -> None:
    if case == "licensed":
        plan, live = _keyed_region_plan(make_live, keypair, is_licensed=True)
    elif case == "new-key-written":
        plan, live = _keyed_region_plan(make_live, keypair, regenerate=True)
    elif case == "id-not-derived":
        plan, live = _keyed_region_plan(make_live, keypair, node=_OLD)
    else:
        mixed = dataclasses.replace(keypair, private=keypair_factory().private)
        plan, live = _keyed_region_plan(make_live, mixed)

    assert region_first_refusal(plan, live) is not None


_NEW: Final = NodeId.from_hex("3a7c19e2")


def _named_live(
    make_live: Callable[..., LiveConfig], *, short: str, long: str, firmware: str = "2.8.3"
) -> LiveConfig:
    return make_live(
        minimal_template(),
        node_id=_NEW.hex,
        short_name=short,
        long_name=long,
        firmware_version=firmware,
    )


def test_same_name_rows_names_each_active_row_and_which_names_match(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository
) -> None:
    _row(nodes, _OLD.hex, short_name="MT01", long_name="Roof MT01")
    _row(nodes, "cafe0002", short_name="MT02", long_name="roof mt01")
    _row(nodes, "cafe0003", short_name="MT03", long_name="Mast MT03")
    live = _named_live(make_live, short="mt01", long="Roof MT01")

    assert same_name_rows(live, nodes=nodes) == (
        NameMatch(node=NodeId.from_hex("cafe0002"), fields=("long_name",)),
        NameMatch(node=_OLD, fields=("short_name", "long_name")),
    )


def test_same_name_rows_skips_archived_rows_its_own_row_and_factory_names(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository
) -> None:
    """A retired row's names are free; every unnamed device has a factory name."""
    _row(nodes, _OLD.hex, short_name="MT01", long_name="Roof MT01", archived_at=_EARLIER)
    _row(nodes, _NEW.hex, short_name="MT01", long_name="Roof MT01")
    _row(nodes, "cafe0003", short_name="19e2", long_name="Meshtastic 19e2")

    assert same_name_rows(_named_live(make_live, short="MT01", long="Roof MT01"), nodes=nodes) == ()
    assert (
        same_name_rows(_named_live(make_live, short="19e2", long="Meshtastic 19e2"), nodes=nodes)
        == ()
    )


@pytest.mark.parametrize(("firmware", "renumbers"), [("2.8.3", True), ("2.7.11", False)])
def test_a_foreign_plan_warns_about_each_same_name_row(
    make_live: Callable[..., LiveConfig], firmware: str, renumbers: bool
) -> None:
    live = _named_live(make_live, short="MT01", long="Roof MT01", firmware=firmware)
    inputs = PlanInputs(
        live=live,
        template=minimal_template(),
        state=detect.NodeState.FOREIGN,
        same_name_rows=(NameMatch(node=_OLD, fields=("short_name", "long_name")),),
    )

    warnings = [w for w in build_plan(inputs).warnings if w.code == "name_matches_active_row"]

    assert len(warnings) == 1
    assert warnings[0].message.startswith(
        "!3a7c19e2 has the short_name 'MT01' and long_name 'Roof MT01' of active database "
        "node !deadbe01; applying this plan enrolls it as another node."
    )
    command = "`mesh db renumber deadbe01 3a7c19e2 --force`"
    assert (command in warnings[0].message) is renumbers


def test_only_a_foreign_plan_warns_about_same_name_rows(
    make_live: Callable[..., LiveConfig],
) -> None:
    live = _named_live(make_live, short="MT01", long="Roof MT01")
    inputs = PlanInputs(
        live=live,
        template=minimal_template(),
        state=detect.NodeState.FACTORY,
        same_name_rows=(NameMatch(node=_OLD, fields=("short_name",)),),
    )

    assert all(w.code != "name_matches_active_row" for w in build_plan(inputs).warnings)


_HW: Final = "0123456789abcdef" * 2  # pragma: allowlist secret
_OTHER_HW: Final = "fedcba9876543210" * 2  # pragma: allowlist secret


def test_a_device_with_a_rows_hardware_id_under_a_new_id_is_refused(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
) -> None:
    """Its key changed (lost, or rewritten elsewhere): only the hardware id ties it."""
    _row(nodes, _OLD.hex, device_id=_HW)
    new = key_derived_id(keypair.public)
    live = dataclasses.replace(_live(make_live, keypair, new), device_id=_HW)

    with pytest.raises(NodeRenumberedError) as caught:
        refuse_renumbered(live, nodes=nodes, keys=keys, db_path=_NO_DB)

    assert (caught.value.old, caught.value.new) == (_OLD.display, new.display)
    assert f"same device_id {_HW}" in caught.value.message
    assert caught.value.hint is not None
    assert f"`{renumber_command(_OLD, new)} --force`" in caught.value.hint
    assert "clear the device_id cell" in caught.value.hint
    assert "firmware >= 2.8" in caught.value.message
    assert "once it runs firmware >= 2.8" in caught.value.message


def test_a_native_node_s_hardware_id_never_refuses(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
) -> None:
    """check2 #3: a Portduino id is configured or a host MAC containers can share."""
    _row(nodes, _OLD.hex, device_id=_HW)
    new = key_derived_id(keypair.public)
    live = dataclasses.replace(_live(make_live, keypair, new), device_id=_HW, hw_model="PORTDUINO")

    refuse_renumbered(live, nodes=nodes, keys=keys, db_path=_NO_DB)


@pytest.mark.parametrize(
    ("rows", "reported"),
    [
        pytest.param({"deadbe01": _HW}, "", id="device-reports-none"),
        pytest.param({"deadbe01": _OTHER_HW}, _HW, id="no-row-has-it"),
        pytest.param({"deadbe01": _HW, "deadbe02": _HW}, _HW, id="two-rows-have-it"),
    ],
)
def test_no_hardware_renumber_without_exactly_one_matching_row(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
    rows: dict[str, str],
    reported: str,
) -> None:
    for node, device_id in rows.items():
        _row(nodes, node, device_id=device_id)
    live = dataclasses.replace(
        _live(make_live, keypair, key_derived_id(keypair.public)), device_id=reported
    )

    refuse_renumbered(live, nodes=nodes, keys=keys, db_path=_NO_DB)


def test_an_archived_rows_hardware_id_is_no_renumber(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
) -> None:
    _row(nodes, _OLD.hex, device_id=_HW, archived_at=_EARLIER)
    live = dataclasses.replace(
        _live(make_live, keypair, key_derived_id(keypair.public)), device_id=_HW
    )

    refuse_renumbered(live, nodes=nodes, keys=keys, db_path=_NO_DB)


@pytest.mark.parametrize(
    ("recorded", "expected"),
    [
        pytest.param(_HW, f"{SAME_KEY_EVIDENCE} and device_id", id="corroborated"),
        pytest.param(_OTHER_HW, "it is a clone of the key", id="other-hardware"),
    ],
)
def test_a_key_match_says_what_the_hardware_id_adds(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
    recorded: str,
    expected: str,
) -> None:
    _row(nodes, _OLD.hex, device_id=recorded)
    _key(keys, _OLD.hex, keypair.public)
    live = dataclasses.replace(
        _live(make_live, keypair, key_derived_id(keypair.public)), device_id=_HW
    )

    with pytest.raises(NodeRenumberedError) as caught:
        refuse_renumbered(live, nodes=nodes, keys=keys, db_path=_NO_DB)

    assert expected in caught.value.message


def test_a_held_pending_keypair_outranks_a_matching_hardware_id(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
    tmp_path: Path,
) -> None:
    """R81 L1: an interrupted key write leaves device_id matching too; the key is proven."""
    db_path = tmp_path / "nodes_db.ods"
    _row(nodes, _OLD.hex, device_id=_HW)
    pending_keys.write_pending(db_path, _OLD, keypair, now=_EARLIER)
    new = key_derived_id(keypair.public)
    live = dataclasses.replace(_live(make_live, keypair, new), device_id=_HW)

    with pytest.raises(NodeRenumberedError) as caught:
        refuse_renumbered(live, nodes=nodes, keys=keys, db_path=db_path)

    assert PENDING_KEY_EVIDENCE in caught.value.message
    assert caught.value.hint is not None
    assert caught.value.hint.endswith(f"`{renumber_command(_OLD, new)}`")


@pytest.mark.parametrize("same_key", [False, True], ids=["another-key", "the-recorded-key"])
def test_a_key_match_names_both_ids_when_the_pending_keypair_disagrees(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
    keypair_factory: Callable[[], KeyPair],
    tmp_path: Path,
    same_key: bool,
) -> None:
    """rs89 L4: `mesh db renumber OLD` is refused then; the command named must run."""
    db_path = tmp_path / "nodes_db.ods"
    _row(nodes, _OLD.hex)
    _key(keys, _OLD.hex, keypair.public)
    left = keypair if same_key else keypair_factory()
    pending_keys.write_pending(db_path, _OLD, left, now=_EARLIER)
    new = key_derived_id(keypair.public)

    with pytest.raises(NodeRenumberedError) as caught:
        refuse_renumbered(_live(make_live, keypair, new), nodes=nodes, keys=keys, db_path=db_path)

    command = f"mesh db renumber {_OLD.hex}" if same_key else renumber_command(_OLD, new)
    assert caught.value.hint is not None
    assert caught.value.hint.endswith(f"`{command}`")
    check_renumber(nodes, keys, old=_OLD, new=new, pending_public=left.public)


@pytest.mark.parametrize("recorded", [_HW, _OTHER_HW])
def test_a_native_node_s_key_match_never_cites_its_hardware_id(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
    recorded: str,
) -> None:
    """R81 T7: a Portduino id proves nothing, so neither corroboration nor a clone claim."""
    _row(nodes, _OLD.hex, device_id=recorded)
    _key(keys, _OLD.hex, keypair.public)
    live = dataclasses.replace(
        _live(make_live, keypair, key_derived_id(keypair.public)),
        device_id=_HW,
        hw_model="PORTDUINO",
    )

    with pytest.raises(NodeRenumberedError) as caught:
        refuse_renumbered(live, nodes=nodes, keys=keys, db_path=_NO_DB)

    assert f"({SAME_KEY_EVIDENCE}) now reporting" in caught.value.message


def test_a_key_match_on_other_hardware_says_the_row_must_not_move(
    make_live: Callable[..., LiveConfig],
    nodes: NodeRepository,
    keys: KeyRepository,
    keypair: KeyPair,
) -> None:
    """R81 T8: the whole clone warning, CVE and all."""
    _row(nodes, _OLD.hex, device_id=_OTHER_HW)
    _key(keys, _OLD.hex, keypair.public)
    live = dataclasses.replace(
        _live(make_live, keypair, key_derived_id(keypair.public)), device_id=_HW
    )

    with pytest.raises(NodeRenumberedError) as caught:
        refuse_renumbered(live, nodes=nodes, keys=keys, db_path=_NO_DB)

    assert (
        f"({SAME_KEY_EVIDENCE}, but device_id {_HW}, not the recorded {_OTHER_HW}: if it is "
        "not the same board, it is a clone of the key (CVE-2025-52464), and the row must not "
        "move) now reporting"
    ) in caught.value.message


# ---------------------------------------------------------------------------
# R82 T7: a row with no recorded hardware id is never tied by hardware.
# ---------------------------------------------------------------------------


def _hardware_live(make_live: Callable[..., LiveConfig], node: NodeId) -> LiveConfig:
    live = _live(make_live, None, node)
    return dataclasses.replace(live, device_id="5a" * 16, hw_model="RAK4631")


def test_a_row_without_a_device_id_is_not_the_device_by_hardware(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository
) -> None:
    _row(nodes, _OLD.hex, device_id="")

    assert (
        renumbered_by_hardware(_hardware_live(make_live, NodeId.from_hex("cafe0002")), nodes=nodes)
        is None
    )


def test_the_one_row_with_the_device_s_hardware_id_is_found(
    make_live: Callable[..., LiveConfig], nodes: NodeRepository
) -> None:
    _row(nodes, _OLD.hex, device_id="5a" * 16)
    _row(nodes, "deadbe02", device_id="")

    found = renumbered_by_hardware(
        _hardware_live(make_live, NodeId.from_hex("cafe0002")), nodes=nodes
    )

    assert found is not None
    assert found.node_id == _OLD.hex
