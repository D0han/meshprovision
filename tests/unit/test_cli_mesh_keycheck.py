"""The CLI side of the pre-flight mesh key check: the device's verdict and what provision does."""

from __future__ import annotations

import base64
import time
from types import MappingProxyType

import pytest

from meshprovision.cli.mesh_keycheck import (
    MeshPreflight,
    decide_mesh_key,
    mesh_key_check,
)
from meshprovision.config.template import load_template_text
from meshprovision.crypto.keys import KeyPair
from meshprovision.crypto.redact import fingerprint
from meshprovision.crypto.weakkeys import DUPLICATE_KEY_REASON, MESH_CLONE_KEY_REASON
from meshprovision.network.freshness import RegionAge
from meshprovision.network.keycheck import MeshKeyCheck, MeshVerdict
from meshprovision.network.keydata import KeyData
from meshprovision.network.keys import KeySeen, Severity
from meshprovision.nodeid import key_derived_id
from tests.unit.conftest import live_config_from_template, make_security
from tests.unit.network_fixtures import FRIEND_IDS, friend_sightings

pytestmark = pytest.mark.unit

_NOW = time.time()


def _preflight(seen: tuple[KeySeen, ...], *, fleet: frozenset[str] = frozenset()) -> MeshPreflight:
    data = KeyData(
        seen=MappingProxyType({"PL": seen}),
        ages=(RegionAge("PL", _NOW - 3600, stale=False),),
        notes=("a note",),
    )
    return MeshPreflight(key_data=data, fleet=fleet)


def _recent_friends(digest: str) -> tuple[KeySeen, ...]:
    """The friend pattern, shifted to end an hour ago (so it is inside retention)."""
    seen = friend_sightings(digest)
    shift = _NOW - 3600 - max(entry.last for entry in seen)
    hour = 3600
    return tuple(
        KeySeen(
            entry.node,
            entry.digest,
            entry.first + shift,
            entry.last + shift,
            tuple(int((h + shift) // hour * hour) for h in entry.hours),
        )
        for entry in seen
    )


def test_the_device_key_is_checked_by_its_digest(keypair: KeyPair) -> None:
    live = live_config_from_template(
        load_template_text("version: 1\n"), security=make_security(keypair=keypair)
    )
    digest = fingerprint(keypair.public, chars=16)

    check = mesh_key_check(_preflight(_recent_friends(digest)), live, now=_NOW)

    assert check is not None
    assert check.verdict is MeshVerdict.CLONE
    assert check.digest == digest
    assert check.others == FRIEND_IDS


def test_a_key_derived_device_is_recognised(keypair: KeyPair) -> None:
    derived_id = key_derived_id(keypair.public).hex
    live = live_config_from_template(
        load_template_text("version: 1\n"),
        node_id=derived_id,
        security=make_security(keypair=keypair),
    )
    digest = fingerprint(keypair.public, chars=16)
    old = KeySeen("b0000001", digest, _NOW - 2 * 86400, _NOW - 3600, (int(_NOW // 3600 * 3600),))

    check = mesh_key_check(_preflight((old,)), live, now=_NOW)

    assert check is not None
    assert check.verdict is MeshVerdict.AMBIGUOUS


def test_our_database_ids_are_left_to_the_database_checks(keypair: KeyPair) -> None:
    live = live_config_from_template(
        load_template_text("version: 1\n"), security=make_security(keypair=keypair)
    )
    digest = fingerprint(keypair.public, chars=16)

    check = mesh_key_check(
        _preflight(_recent_friends(digest), fleet=frozenset(FRIEND_IDS)), live, now=_NOW
    )

    assert check is not None
    assert check.verdict is MeshVerdict.NOT_SEEN
    assert check.fleet_others == FRIEND_IDS


def test_no_key_on_the_device_or_no_preflight_is_no_check(keypair: KeyPair) -> None:
    template = load_template_text("version: 1\n")
    empty = live_config_from_template(template, security=make_security(empty=True))
    live = live_config_from_template(template, security=make_security(keypair=keypair))

    assert mesh_key_check(_preflight(()), empty, now=_NOW) is None
    assert mesh_key_check(None, live, now=_NOW) is None


def _check(verdict: MeshVerdict, severity: Severity | None) -> MeshKeyCheck:
    others = ("b0000001",) if severity is not None else ()
    return MeshKeyCheck(
        verdict=verdict,
        severity=severity,
        digest="sha256:" + "a" * 16,
        others=others,
        fleet_others=(),
        first=_NOW - 7200 if others else None,
        last=_NOW - 3600 if others else None,
        regions=("PL",) if others else (),
        ages=(RegionAge("PL", _NOW - 3600, stale=False),),
    )


def test_a_clone_on_an_ordinary_node_marks_the_key_compromised() -> None:
    decision = decide_mesh_key(
        _check(MeshVerdict.CLONE, Severity.CRITICAL),
        ("a note",),
        compromised=False,
        reason="",
        admin_refs=(),
        now=_NOW,
    )

    assert (decision.compromised, decision.reason) == (True, MESH_CLONE_KEY_REASON)
    assert len(decision.plan_notes) == 1
    assert decision.plan_notes[0].startswith("Mesh key check: sha256:aaaaaaaa is advertised")
    assert decision.info is None
    assert decision.json is not None
    assert decision.json["verdict"] == "clone"
    assert decision.json["notes"] == ["a note"]


def test_a_clone_on_an_admin_bearing_node_is_a_warning_only() -> None:
    decision = decide_mesh_key(
        _check(MeshVerdict.CLONE, Severity.CRITICAL),
        (),
        compromised=False,
        reason="",
        admin_refs=("ADMIN1_pub",),
        now=_NOW,
    )

    assert (decision.compromised, decision.reason) == (False, "")
    [note] = decision.plan_notes
    assert "not regenerated" in note
    assert "ADMIN1_pub" in note
    assert "replay" in note


def test_the_database_duplicate_keeps_precedence() -> None:
    decision = decide_mesh_key(
        _check(MeshVerdict.CLONE, Severity.CRITICAL),
        (),
        compromised=True,
        reason=DUPLICATE_KEY_REASON,
        admin_refs=("ADMIN1_pub",),
        now=_NOW,
    )

    assert (decision.compromised, decision.reason) == (True, DUPLICATE_KEY_REASON)


@pytest.mark.parametrize(
    ("verdict", "severity"),
    [
        (MeshVerdict.HANDOVER, Severity.WARNING),
        (MeshVerdict.AMBIGUOUS, Severity.WARNING),
        (MeshVerdict.MIGRATION, Severity.INFO),
    ],
)
def test_a_finding_short_of_a_clone_is_a_plan_note_and_no_regeneration(
    verdict: MeshVerdict, severity: Severity
) -> None:
    decision = decide_mesh_key(
        _check(verdict, severity), (), compromised=False, reason="", admin_refs=(), now=_NOW
    )

    assert (decision.compromised, decision.reason) == (False, "")
    assert len(decision.plan_notes) == 1
    assert decision.info is None


@pytest.mark.parametrize("verdict", [MeshVerdict.NO_DATA, MeshVerdict.NOT_SEEN])
def test_no_finding_is_an_info_line_and_no_plan_note(verdict: MeshVerdict) -> None:
    decision = decide_mesh_key(
        _check(verdict, None), (), compromised=False, reason="", admin_refs=(), now=_NOW
    )

    assert decision.plan_notes == ()
    assert decision.info is not None
    assert decision.info.startswith("Mesh key check: ")
    assert decision.compromised is False


def test_without_a_check_nothing_changes() -> None:
    decision = decide_mesh_key(
        None, ("n",), compromised=True, reason="all_zero", admin_refs=(), now=_NOW
    )

    assert (decision.compromised, decision.reason, decision.plan_notes) == (True, "all_zero", ())
    assert decision.info is None
    assert decision.json is None


def test_no_decision_text_carries_the_key(keypair: KeyPair) -> None:
    live = live_config_from_template(
        load_template_text("version: 1\n"), security=make_security(keypair=keypair)
    )
    check = mesh_key_check(
        _preflight(_recent_friends(fingerprint(keypair.public, chars=16))), live, now=_NOW
    )

    decision = decide_mesh_key(
        check, (), compromised=False, reason="", admin_refs=("A_pub",), now=_NOW
    )

    text = " ".join(decision.plan_notes) + repr(decision.json)
    assert base64.b64encode(keypair.public).decode("ascii") not in text
    assert keypair.public.hex() not in text
