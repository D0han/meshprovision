"""The pre-flight mesh key check of ``mesh provision``, ``mesh admin bootstrap`` and ``mesh adopt``.

Before the database's write lock is taken and before the device is
connected (so a download never holds the lock or leaves a BLE session
idle), :func:`preflight_key_data` loads the stored network key data and
fetches our regions whose data is more than a week old (never with
``--no-fetch``; see :mod:`meshprovision.network.keydata`). Once the device
reported its key, :func:`mesh_key_check` judges it
(:func:`~meshprovision.network.keycheck.check_device_key`) and
:func:`decide_mesh_key` says what provisioning does with the verdict:

- a clone on a node that backs no admin key regenerates the key
  (:data:`~meshprovision.crypto.weakkeys.MESH_CLONE_KEY_REASON`), unless
  the database's own checks already did (their reason wins);
- a clone on a node that backs admin keys is a critical plan warning only:
  anyone can replay a public key, so mesh evidence never triggers the
  admin-key rotation refusal;
- a migration, hand-over or ambiguous case is a plan warning;
- no finding, or no data, is an information line.

Nothing here refuses, raises or changes an exit code; only key digests
leave it, never a key.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from meshprovision.crypto.redact import fingerprint
from meshprovision.crypto.weakkeys import MESH_CLONE_KEY_REASON
from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME, RegionMemo
from meshprovision.errors import DbError, MeshprovisionError
from meshprovision.network.freshness import RegionAge, age_text
from meshprovision.network.keycheck import MeshKeyCheck, MeshVerdict, check_device_key
from meshprovision.network.keydata import KeyData, load_key_data
from meshprovision.network.keys import KEY_DIGEST_CHARS
from meshprovision.network.render_keycheck import preflight_json, verdict_text
from meshprovision.network.report import load_fleet
from meshprovision.network.store import NETWORK_DIRNAME
from meshprovision.nodeid import NodeId, key_derived_id
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.provisioning.detect import LiveConfig

__all__ = [
    "NO_FETCH_HELP",
    "MeshKeyDecision",
    "MeshPreflight",
    "adopt_mesh_lines",
    "decide_mesh_key",
    "mesh_key_check",
    "preflight_key_data",
    "provision_mesh_decision",
]

_logger = logging.getLogger(__name__)

NO_FETCH_HELP = "Ask lorastats nothing: check the device's key against stored mesh data only."
"""The ``--no-fetch`` help of ``mesh provision``, ``mesh admin bootstrap`` and ``mesh adopt``."""


@dataclass(frozen=True, slots=True)
class MeshPreflight:
    """The key data loaded before the device was connected, and our database's active ids.

    Attributes:
        key_data: The stored key data, after any refresh.
        fleet: Our database's active hex node ids (left to the database
            checks).
    """

    key_data: KeyData
    fleet: frozenset[str]


@dataclass(frozen=True, slots=True)
class MeshKeyDecision:
    """What provisioning does with the mesh verdict.

    Attributes:
        compromised: Whether the device's key is to be regenerated.
        reason: The regenerate reason (the database's own one when it
            already flagged the key).
        plan_notes: The finding, one ``mesh_key_elsewhere`` plan warning each.
        info: The no-finding (or not-checked) line, for STDERR.
        json: ``mesh_key_check`` for ``--json``; ``None`` when the check
            did not run.
    """

    compromised: bool
    reason: str
    plan_notes: tuple[str, ...] = ()
    info: str | None = None
    json: Mapping[str, object] | None = None


def preflight_key_data(ctx: CliContext, *, no_fetch: bool) -> MeshPreflight | None:
    """Load the key data before the database lock and the device connection.

    Args:
        ctx: The shared CLI context.
        no_fetch: ``--no-fetch``: use what is stored, ask lorastats nothing.

    Returns:
        The key data and our active ids; ``None`` (after a warning) when
        the cache directory cannot be trusted or the blocklist cannot be
        read (the run itself reports that properly later).
    """
    try:
        cache_dir = ctx.trusted_cache_dir()
        known_bad = ctx.known_bad_keys()
    except MeshprovisionError as exc:
        ctx.warn(f"Mesh key check skipped: {exc.message}")
        return None
    try:
        fleet = tuple(member.node for member in load_fleet(ctx.settings.db_path))
    except DbError as exc:  # a first run has none; the locked open reports a real problem
        _logger.debug("mesh key check: no fleet from the database: %s", exc, exc_info=True)
        fleet = ()

    def announce(stale: tuple[RegionAge, ...]) -> None:
        regions = ", ".join(
            f"{terminal_safe(age.region)} ({age_text(age.fetched_at, now=time.time())})"
            for age in stale
        )
        ctx.info(f"Refreshing key data for {regions}...")

    key_data = load_key_data(
        cache_dir / NETWORK_DIRNAME,
        fleet=(NodeId.from_hex(node) for node in fleet),
        memo=RegionMemo(cache_dir / REGION_MEMO_FILENAME),
        fetch=not no_fetch,
        client=ctx.http_client,
        known_bad=known_bad,
        announce=announce,
    )
    return MeshPreflight(key_data=key_data, fleet=frozenset(fleet))


def mesh_key_check(
    preflight: MeshPreflight | None, live: LiveConfig, *, now: float
) -> MeshKeyCheck | None:
    """Judge the device's reported key against the stored mesh data.

    Args:
        preflight: What :func:`preflight_key_data` loaded, ``None`` when skipped.
        live: The device's live configuration.
        now: The current time, epoch seconds.

    Returns:
        The verdict, or ``None`` when the check was skipped or the device
        reports no key. The key itself is never kept: only its digest.
    """
    public_key = live.security.real_public_key
    if preflight is None or public_key is None:
        return None
    data = preflight.key_data
    return check_device_key(
        data.seen,
        node=live.node_id.hex,
        digest=fingerprint(public_key, chars=KEY_DIGEST_CHARS),
        derived=key_derived_id(public_key).num == live.node_id.num,
        fleet=preflight.fleet,
        ages=data.ages,
        now=now,
    )


def decide_mesh_key(
    check: MeshKeyCheck | None,
    notes: Sequence[str],
    *,
    compromised: bool,
    reason: str,
    admin_refs: Sequence[str],
    now: float,
) -> MeshKeyDecision:
    """Say what provisioning does with the verdict (see the module docs).

    Args:
        check: The verdict, ``None`` when the check did not run.
        notes: The key data's notes (stale data, failures), for ``--json``.
        compromised: Whether the database's and weak-key checks already
            flagged the key.
        reason: Their reason.
        admin_refs: The admin refs this node's key backs.
        now: The current time, epoch seconds.

    Returns:
        The decision.
    """
    if check is None:
        return MeshKeyDecision(compromised=compromised, reason=reason)
    text = verdict_text(check, now=now)
    json = preflight_json(check, notes)
    if check.verdict in (MeshVerdict.NO_DATA, MeshVerdict.NOT_SEEN):
        return MeshKeyDecision(compromised, reason, info=text, json=json)
    if check.compromised and admin_refs and not compromised:
        text += (
            f" The key is not regenerated: this node backs admin key(s) "
            f"{', '.join(admin_refs)}, and anyone can replay a public key, so mesh evidence "
            "alone never rotates an admin node's key. If the clone is real, rotate it as "
            'docs/security.md "Rotating an admin node\'s key" says.'
        )
    elif check.compromised and not compromised:
        return MeshKeyDecision(True, MESH_CLONE_KEY_REASON, (text,), json=json)
    return MeshKeyDecision(compromised, reason, (text,), json=json)


def provision_mesh_decision(
    ctx: CliContext,
    preflight: MeshPreflight | None,
    live: LiveConfig,
    *,
    compromised: bool,
    reason: str,
    admin_refs: Sequence[str],
) -> MeshKeyDecision:
    """Check the device's key, print the notes and the no-finding line, and decide.

    Args:
        ctx: The shared CLI context.
        preflight: What :func:`preflight_key_data` loaded, ``None`` when skipped.
        live: The device's live configuration.
        compromised: Whether the database's and weak-key checks already
            flagged the key.
        reason: Their reason.
        admin_refs: The admin refs this node's key backs.

    Returns:
        The decision (see :func:`decide_mesh_key`).
    """
    now = time.time()
    check = mesh_key_check(preflight, live, now=now)
    # The key data's notes matter only when a key was checked: a device
    # without a key (a factory one) gets no line about stale data.
    notes = () if preflight is None or check is None else preflight.key_data.notes
    for note in notes:
        ctx.warn(note)
    decision = decide_mesh_key(
        check,
        notes,
        compromised=compromised,
        reason=reason,
        admin_refs=admin_refs,
        now=now,
    )
    if decision.info is not None:
        ctx.info(decision.info)
    return decision


def adopt_mesh_lines(
    ctx: CliContext, preflight: MeshPreflight | None, live: LiveConfig
) -> tuple[tuple[str, ...], Mapping[str, object] | None]:
    """Check the device's key for ``mesh adopt``: warnings only, never a refusal.

    A no-finding line is printed as information; the key data's notes, a
    not-checked line and every finding (a clone included) become report
    warnings. Without a key (or without key data) nothing is said. ``mesh
    adopt`` records what it observed; the next ``mesh provision --enroll``
    regenerates a cloned key.

    Args:
        ctx: The shared CLI context.
        preflight: What :func:`preflight_key_data` loaded, ``None`` when skipped.
        live: The device's (or backup's) live configuration.

    Returns:
        The warning lines, and ``mesh_key_check`` for ``--json`` (``None``
        when the check did not run).
    """
    now = time.time()
    check = mesh_key_check(preflight, live, now=now)
    if preflight is None or check is None:
        return (), None
    notes = preflight.key_data.notes
    text = verdict_text(check, now=now)
    if check.verdict is MeshVerdict.NOT_SEEN:
        ctx.info(text)
        return notes, preflight_json(check, notes)
    return (*notes, text), preflight_json(check, notes)
