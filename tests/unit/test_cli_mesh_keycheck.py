"""The CLI side of the pre-flight mesh key check: the device's verdict and what provision does."""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast

import pytest

from meshprovision.cli import mesh_keycheck as mesh_keycheck_module
from meshprovision.cli import provision as provision_module
from meshprovision.cli.mesh_keycheck import (
    MeshPreflight,
    adopt_mesh_lines,
    decide_mesh_key,
    mesh_key_check,
    preflight_key_data,
    provision_mesh_decision,
)
from meshprovision.config.template import load_template_text
from meshprovision.crypto.keys import KeyPair
from meshprovision.crypto.redact import fingerprint
from meshprovision.crypto.weakkeys import DUPLICATE_KEY_REASON, MESH_CLONE_KEY_REASON
from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME, RegionMemo
from meshprovision.db import ods_write
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ref_for
from meshprovision.errors import MeshprovisionError, SettingsError
from meshprovision.network.freshness import RegionAge
from meshprovision.network.keycheck import MeshKeyCheck, MeshVerdict
from meshprovision.network.keydata import KeyData
from meshprovision.network.keys import KeySeen, Severity
from meshprovision.network.keystore import KeyStore
from meshprovision.network.store import NETWORK_DIRNAME, RegionStore
from meshprovision.nodeid import NodeId, key_derived_id
from tests.unit.conftest import live_config_from_template, make_security
from tests.unit.network_fixtures import FRIEND_IDS, friend_sightings

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext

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


# Round 84 pins (T1-T10): each kills a surviving mutant of cli/mesh_keycheck.py.

_FLEET_NODE = "d00000bc"


@dataclass
class _Settings:
    db_path: Path


@dataclass
class _Ctx:
    """The parts of ``CliContext`` the mesh key check uses, recording what it says."""

    settings: _Settings
    cache_dir: Path
    known_bad: frozenset[bytes] = frozenset()
    cache_error: MeshprovisionError | None = None
    warned: list[str] = field(default_factory=list)
    told: list[str] = field(default_factory=list)

    def trusted_cache_dir(self) -> Path:
        if self.cache_error is not None:
            raise self.cache_error
        return self.cache_dir

    def known_bad_keys(self) -> frozenset[bytes]:
        return self.known_bad

    def http_client(self) -> Any:
        raise AssertionError("no fetch is due: the store is fresh")

    def warn(self, message: str) -> None:
        self.warned.append(message)

    def info(self, message: str, **_: object) -> None:
        self.told.append(message)

    def cli(self) -> CliContext:
        return cast("CliContext", self)


def _ctx(tmp_path: Path, db_path: Path, **kwargs: Any) -> _Ctx:
    cache = tmp_path / "cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    return _Ctx(_Settings(db_path), cache, **kwargs)


def _store_pl(ctx: _Ctx, *seen: KeySeen, node: str = _FLEET_NODE) -> None:
    """PL fetched an hour ago with ``seen``, ``node`` remembered in PL."""
    directory = ctx.cache_dir / NETWORK_DIRNAME
    RegionStore(directory).update("PL", [], fetched_at=_NOW - 3600)
    KeyStore(directory).update("PL", list(seen))
    RegionMemo(ctx.cache_dir / REGION_MEMO_FILENAME).remember(NodeId.from_hex(node), "PL")


def _sighting(node: str, digest: str) -> KeySeen:
    return KeySeen(node, digest, _NOW - 7200, _NOW - 1800, (int((_NOW - 1800) // 3600 * 3600),))


def _keyed(keypair: KeyPair, **kwargs: Any) -> Any:
    return live_config_from_template(
        load_template_text("version: 1\n"), security=make_security(keypair=keypair), **kwargs
    )


def _keyless() -> Any:
    return live_config_from_template(
        load_template_text("version: 1\n"), security=make_security(empty=True)
    )


def test_a_keyless_device_prints_no_key_data_note(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, tmp_path / "db.ods")

    decision = provision_mesh_decision(
        ctx.cli(),
        _preflight(()),
        _keyless(),
        compromised=False,
        reason="",
        admin_refs=(),
    )

    assert ctx.warned == []
    assert (decision.compromised, decision.plan_notes, decision.json) == (False, (), None)


def test_a_clone_already_flagged_by_the_database_gets_no_admin_sentence() -> None:
    decision = decide_mesh_key(
        _check(MeshVerdict.CLONE, Severity.CRITICAL),
        (),
        compromised=True,
        reason="weak",
        admin_refs=("ADMIN1_pub",),
        now=_NOW,
    )

    assert (decision.compromised, decision.reason) == (True, "weak")
    [note] = decision.plan_notes
    assert "is not regenerated" not in note


@pytest.mark.parametrize(
    ("verdict", "severity"),
    [
        (MeshVerdict.HANDOVER, Severity.WARNING),
        (MeshVerdict.AMBIGUOUS, Severity.WARNING),
        (MeshVerdict.MIGRATION, Severity.INFO),
    ],
)
def test_a_finding_short_of_a_clone_on_an_admin_node_says_nothing_of_regeneration(
    verdict: MeshVerdict, severity: Severity
) -> None:
    decision = decide_mesh_key(
        _check(verdict, severity),
        (),
        compromised=False,
        reason="",
        admin_refs=("ADMIN1_pub",),
        now=_NOW,
    )

    [note] = decision.plan_notes
    assert "is not regenerated" not in note
    assert (decision.compromised, decision.reason) == (False, "")


def test_a_device_whose_id_is_not_key_derived_is_judged_so(keypair: KeyPair) -> None:
    live = _keyed(keypair)
    assert key_derived_id(keypair.public).num != live.node_id.num
    digest = fingerprint(keypair.public, chars=16)
    old = KeySeen("b0000001", digest, _NOW - 2 * 86400, _NOW - 3600, (int(_NOW // 3600 * 3600),))

    check = mesh_key_check(_preflight((old,)), live, now=_NOW)

    assert check is not None
    assert check.verdict is MeshVerdict.CLONE


def test_the_key_heard_under_the_device_own_id_only_is_not_seen(keypair: KeyPair) -> None:
    live = _keyed(keypair)
    own = _sighting(live.node_id.hex, fingerprint(keypair.public, chars=16))

    check = mesh_key_check(_preflight((own,)), live, now=_NOW)

    assert check is not None
    assert check.verdict is MeshVerdict.NOT_SEEN
    assert check.others == ()


def test_an_unreadable_database_leaves_no_fleet_and_still_loads_the_key_data(
    tmp_path: Path,
) -> None:
    database = tmp_path / "db.ods"
    database.write_bytes(b"not a spreadsheet")
    ctx = _ctx(tmp_path, database)
    _store_pl(ctx, _sighting("b0000001", "sha256:" + "1" * 16))

    preflight = preflight_key_data(ctx.cli(), no_fetch=True)

    assert preflight is not None
    assert preflight.fleet == frozenset()
    assert set(preflight.key_data.seen) == {"PL"}
    assert len(preflight.key_data.seen["PL"]) == 1


def test_our_database_node_advertising_the_key_is_named_end_to_end(
    tmp_path: Path, empty_ods: Path, keypair: KeyPair
) -> None:
    ods_write.write_database(
        empty_ods,
        nodes=[NodeRecord(node_id=_FLEET_NODE, short_name="MT01", long_name="Ours").to_row()],
        keys=[
            KeyRecord(
                key_ref=ref_for(_FLEET_NODE, KeyType.ADMIN_PUBLIC),
                owner_node_id=_FLEET_NODE,
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=base64.b64encode(keypair.public).decode("ascii"),
            ).to_row()
        ],
        backup=False,
    )
    ctx = _ctx(tmp_path, empty_ods)
    _store_pl(ctx, _sighting(_FLEET_NODE, fingerprint(keypair.public, chars=16)))

    preflight = preflight_key_data(ctx.cli(), no_fetch=True)
    check = mesh_key_check(preflight, _keyed(keypair), now=_NOW)

    assert preflight is not None
    assert preflight.fleet == frozenset({_FLEET_NODE})
    assert check is not None
    assert (check.verdict, check.fleet_others) == (MeshVerdict.NOT_SEEN, (_FLEET_NODE,))
    decision = decide_mesh_key(check, (), compromised=False, reason="", admin_refs=(), now=_NOW)
    assert decision.info is not None
    assert f"Our node(s) {_FLEET_NODE} also advertise it" in decision.info


def test_an_untrusted_cache_skips_the_check_with_a_warning(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, tmp_path / "db.ods", cache_error=SettingsError("the cache is not ours"))

    assert preflight_key_data(ctx.cli(), no_fetch=True) is None
    assert ctx.warned == ["Mesh key check skipped: the cache is not ours"]


def test_the_blocklist_reaches_the_key_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocklist = frozenset({b"\x01" * 32})
    ctx = _ctx(tmp_path, tmp_path / "db.ods", known_bad=blocklist)
    _store_pl(ctx)
    real = mesh_keycheck_module.load_key_data
    passed: list[object] = []

    def spy(*args: Any, **kwargs: Any) -> KeyData:
        passed.append(kwargs["known_bad"])
        return real(*args, **kwargs)

    monkeypatch.setattr(mesh_keycheck_module, "load_key_data", spy)

    preflight_key_data(ctx.cli(), no_fetch=True)

    assert passed == [blocklist]


def test_adopt_says_nothing_for_a_keyless_device(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, tmp_path / "db.ods")

    assert adopt_mesh_lines(ctx.cli(), _preflight(()), _keyless()) == ((), None)
    assert ctx.told == []


def test_adopt_reports_no_data_as_a_warning_not_information(
    tmp_path: Path, keypair: KeyPair
) -> None:
    ctx = _ctx(tmp_path, tmp_path / "db.ods")
    data = KeyData(ages=(RegionAge("PL", None, stale=True),), notes=("a note",))

    lines, json = adopt_mesh_lines(
        ctx.cli(), MeshPreflight(key_data=data, fleet=frozenset()), _keyed(keypair)
    )

    assert ctx.told == []
    assert lines[0] == "a note"
    assert len(lines) == 2
    assert "NOT checked" in lines[1]
    assert json is not None
    assert json["verdict"] == "no-data"


@dataclass
class _Keys:
    """The ``find`` of a ``KeyRepository`` holding one ``ADMIN1_pub`` row."""

    material: bytes

    def find(self, ref: str) -> KeyRecord | None:
        if ref != "ADMIN1_pub":
            return None
        return KeyRecord(
            key_ref=ref,
            owner_node_id="ADMIN1",
            key_type=KeyType.ADMIN_PUBLIC,
            key_value=base64.b64encode(self.material).decode("ascii"),
        )


@pytest.mark.parametrize(("same", "expected"), [(True, ("ADMIN1_pub",)), (False, ())])
def test_the_bootstrap_alias_counts_for_the_mesh_check_only_when_it_holds_the_key(
    keypair: KeyPair, same: bool, expected: tuple[str, ...]
) -> None:
    """r84 C1: an alias naming another key is the alias guard's business, not an admin ref."""
    material = keypair.public if same else bytes(32 * [7])
    keys = cast("Any", _Keys(material))

    refs = provision_module._mesh_admin_refs((), _keyed(keypair), keys, admin_ref="ADMIN1")

    assert refs == expected


def test_the_mesh_check_admin_refs_with_the_alias_are_sorted(keypair: KeyPair) -> None:
    """The refs are listed in the plan warning's "backs admin key(s)" text: stable order."""
    keys = cast("Any", _Keys(keypair.public))
    gate = ("ZULU_pub", "BETA_pub", "YANKEE_pub", "CHARLIE_pub", "XRAY_pub", "DELTA_pub")

    refs = provision_module._mesh_admin_refs(gate, _keyed(keypair), keys, admin_ref="ADMIN1")

    assert refs == tuple(sorted((*gate, "ADMIN1_pub")))
