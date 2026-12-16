"""The layered CVE-2025-52464 ("Repeated Public/Private Keypairs") audit.

No public blocklist of CVE-2025-52464 keys exists -- the advisory itself
publishes none, and current Meshtastic firmware detects duplicates only
on-mesh, via an advertisement check. Detection here is therefore built
from checks that can actually be run against a key or a fleet, layered
from cheapest/most-structural to most-contextual:

1. **Blocklist** (:func:`audit_public_key`, :func:`audit_private_key`) --
   membership in :func:`~meshprovision.crypto.known_bad_keys.load_known_bad_keys`,
   which always includes :data:`~meshprovision.crypto.known_bad_keys.SMALL_ORDER_POINTS`
   (libsodium's 7 canonical X25519 small-order points) plus anything in
   the operator-extensible ``data/known_bad_keys.txt``.
2. **Structural** -- all-zero, a single repeated byte, a monotonic byte
   run, or abnormally low Hamming weight / byte diversity. These are the
   unseeded-RNG failure signature described in the advisory.
3. **Consistency** (:func:`audit_keypair`) -- the public key derived from
   the private key must match the one reported by the device; a mismatch
   means corruption or a partial restore (firmware issue #7449).
4. **Firmware window** (:func:`audit_node`) -- firmware in
   ``[FIRMWARE_VULNERABLE_MIN, FIRMWARE_FIXED_MIN)`` is treated as
   presumptively compromised regardless of the key's own contents.
5. **Cross-fleet duplicate** (:func:`audit_node`,
   :func:`find_duplicate_public_keys`) -- two of *our own* nodes sharing
   a public key is exactly the vendor key-cloning failure mode the CVE
   describes.

**Invariant:** every element of
:data:`~meshprovision.crypto.known_bad_keys.SMALL_ORDER_POINTS` is
exactly 32 bytes, and (per a unit test in the test layer, not this
module) ``set(SMALL_ORDER_POINTS)`` is always a subset of
``load_known_bad_keys()`` -- whether or not
``data/known_bad_keys.txt`` is present on disk.

**Overridability:** an operator override flag (``--allow-weak-admin-key``,
``admin import --allow-weak``) can authorize most CRITICAL findings, on
the theory that the operator has verified out-of-band that the flagged
key is nonetheless the one they intend to use. :data:`NON_OVERRIDABLE_CHECKS`
is the exception -- an all-zero or small-order key has no usable private
counterpart at all, so no flag ever authorizes it. See
:attr:`AuditResult.overridable`.
"""

from __future__ import annotations

import hmac
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from meshprovision.crypto import keys
from meshprovision.crypto.known_bad_keys import SMALL_ORDER_POINTS, load_known_bad_keys
from meshprovision.crypto.redact import SecretBytes, fingerprint, reveal
from meshprovision.errors import KeyMaterialError, WeakKeyError, WeakKeySeverity
from meshprovision.firmware import parse_firmware_version

__all__ = [
    "DUPLICATE_KEY_REASON",
    "FIRMWARE_FIXED_MIN",
    "FIRMWARE_VULNERABLE_MIN",
    "LOW_HAMMING_MAX",
    "LOW_HAMMING_MIN",
    "MESH_CLONE_KEY_REASON",
    "MIN_DISTINCT_BYTES",
    "NON_OVERRIDABLE_CHECKS",
    "AuditResult",
    "WeakKeyCheck",
    "WeakKeyFinding",
    "audit_keypair",
    "audit_node",
    "audit_private_key",
    "audit_public_key",
    "canonical_public_u",
    "find_duplicate_public_keys",
    "hamming_weight",
    "is_all_zero",
    "is_low_entropy",
    "is_monotonic_run",
    "is_repeated_byte",
    "is_small_order",
    "is_vulnerable_firmware",
    "parse_firmware_version",
]

FIRMWARE_VULNERABLE_MIN: Final[tuple[int, int, int]] = (2, 5, 0)
"""First firmware version inside the CVE-2025-52464 window (inclusive)."""

FIRMWARE_FIXED_MIN: Final[tuple[int, int, int]] = (2, 6, 11)
"""First firmware version outside the CVE-2025-52464 window (exclusive bound)."""

LOW_HAMMING_MIN: Final[int] = 32
"""Below this Hamming weight, a 32-byte value is critically suspect.

Random 32 bytes have a Hamming weight of ~128 +/- 8 (binomial, n=256,
p=0.5); 32 is more than 12 standard deviations below the mean.
"""

LOW_HAMMING_MAX: Final[int] = 224
"""Above this Hamming weight, a 32-byte value is suspiciously high (symmetric bound)."""

MIN_DISTINCT_BYTES: Final[int] = 5
"""Below this many distinct byte values, a 32-byte value is suspect.

Random 32 bytes have ~30 distinct values out of 256 possible.
"""

_SEVERITY_RANK: Final[dict[WeakKeySeverity, int]] = {
    WeakKeySeverity.CRITICAL: 0,
    WeakKeySeverity.WARNING: 1,
}


class WeakKeyCheck(StrEnum):
    """Which weak-key check produced a :class:`WeakKeyFinding`."""

    BLOCKLIST = "blocklist"
    ALL_ZERO = "all_zero"
    SMALL_ORDER = "small_order"
    REPEATED_BYTE = "repeated_byte"
    MONOTONIC = "monotonic"
    LOW_ENTROPY = "low_entropy"
    CONSISTENCY = "consistency"
    FIRMWARE_WINDOW = "firmware_window"
    DUPLICATE = "duplicate"


DUPLICATE_KEY_REASON: Final[str] = (
    "public key is shared with another node in this fleet -- the CVE-2025-52464 vendor "
    "key-cloning failure mode"
)
"""The exact :attr:`WeakKeyFinding.reason` text :func:`audit_node`'s cross-fleet
duplicate check produces.

Exported so a caller can tell this finding apart from every other CRITICAL
reason by exact match -- notably
:func:`~meshprovision.cli.provision_keys.finalize_admin_key_rotation_error`, which
must not fall through to its generic ``"CVE-2025-52464" in exc.reason`` branch
for this one, even though this reason also happens to contain that substring.
"""

MESH_CLONE_KEY_REASON: Final[str] = (
    "public key is advertised on the mesh by another node id at the same time or still "
    "on the air -- the CVE-2025-52464 key-cloning failure mode (seen in lorastats raw "
    "packets)"
)
"""The regenerate reason of the pre-flight mesh key check's clone verdict.

Set by ``mesh provision`` (see :mod:`meshprovision.network.keycheck`) only for a
node that backs no admin key, because mesh evidence is replayable (a public key is
public), so it never triggers the admin-key rotation refusal. Matched by exact
text, like :data:`DUPLICATE_KEY_REASON`, which it must never be confused with;
it also contains the ``CVE-2025-52464`` substring.
"""

NON_OVERRIDABLE_CHECKS: Final[frozenset[WeakKeyCheck]] = frozenset(
    {WeakKeyCheck.ALL_ZERO, WeakKeyCheck.SMALL_ORDER}
)
"""Checks whose CRITICAL finding no flag can ever authorize past.

A structurally degenerate key (all-zero, or one of the 7 canonical
small-order curve points) has no usable private counterpart at all --
authorizing it is not a risk trade-off, it is nonsense. **Not**
:attr:`WeakKeyCheck.BLOCKLIST`: a blocklist-file entry that is not also
structurally degenerate (a known-*leaked* key, say) stays overridable
via ``--allow-weak-admin-key``/``admin import --allow-weak``, per this
project's D4 decision -- an operator who has verified out-of-band that a
flagged key is nonetheless the one they intend to use may still force it.
Every :data:`~meshprovision.crypto.known_bad_keys.SMALL_ORDER_POINTS`
entry also produces a :attr:`~WeakKeyCheck.BLOCKLIST` finding (see
:func:`~meshprovision.crypto.known_bad_keys.load_known_bad_keys`), so it
stays non-overridable through :attr:`~WeakKeyCheck.SMALL_ORDER`
regardless.
"""


@dataclass(frozen=True, slots=True)
class WeakKeyFinding:
    """One weak-key audit finding.

    Named ``reason`` rather than ``message`` (the field name
    :class:`~meshprovision.provisioning.plan_warnings.PlanWarning`/
    :class:`~meshprovision.db.verify.DbProblem`/``WriteResult`` use for
    the same descriptive-text role) deliberately: :meth:`as_error` maps
    this field 1:1 onto :class:`~meshprovision.errors.WeakKeyError`'s
    own ``reason`` attribute, its natural conversion target, so the two
    stay named the same rather than matching the other "outcome"
    dataclasses' unrelated convention.

    Attributes:
        check: Which check produced this finding.
        severity: ``"warning"`` or ``"critical"``.
        reason: Human-readable description of the finding.
        detail: Additional detail, when useful. Never key material --
            only derived facts such as Hamming weight or other
            fingerprints.
        fingerprint: Redacted digest of the affected key, when known.
        node_id: Affected node id, in display form, when known.
        key_ref: Affected key reference in the ``Keys`` sheet, when known.
    """

    check: WeakKeyCheck
    severity: WeakKeySeverity
    reason: str
    detail: str | None = None
    fingerprint: str | None = None
    node_id: str | None = None
    key_ref: str | None = None

    def as_error(self, *, hint: str | None = None) -> WeakKeyError:
        """Convert this finding into a raisable :class:`WeakKeyError`.

        Args:
            hint: Optional actionable suggestion, attached to the raised
                error. When ``None``, the error carries no hint.

        Returns:
            A :class:`WeakKeyError` carrying this finding's fields.
        """
        return WeakKeyError(
            self.reason,
            reason=self.reason,
            node_id=self.node_id,
            key_ref=self.key_ref,
            severity=self.severity,
            fingerprint=self.fingerprint,
            hint=hint,
        )


@dataclass(frozen=True, slots=True)
class AuditResult:
    """The outcome of running one or more weak-key checks against a key.

    Attributes:
        findings: Every finding raised, sorted critical-first then by
            check name for deterministic output.
        fingerprint: Redacted digest of the primary audited key, when
            known.
        node_id: Affected node id, in display form, when known.
        key_ref: Affected key reference in the ``Keys`` sheet, when known.
    """

    findings: tuple[WeakKeyFinding, ...]
    fingerprint: str | None = None
    node_id: str | None = None
    key_ref: str | None = None

    @property
    def ok(self) -> bool:
        """Whether the audit produced no findings at all.

        Returns:
            ``True`` if :attr:`findings` is empty.
        """
        return not self.findings

    @property
    def compromised(self) -> bool:
        """Whether any finding is critical.

        Returns:
            ``True`` if any finding has ``severity == "critical"``.
        """
        return any(f.severity is WeakKeySeverity.CRITICAL for f in self.findings)

    @property
    def severity(self) -> WeakKeySeverity | None:
        """The highest severity present among the findings.

        Returns:
            ``"critical"`` if any finding is critical, else ``"warning"``
            if any finding is a warning, else ``None``.
        """
        if any(f.severity is WeakKeySeverity.CRITICAL for f in self.findings):
            return WeakKeySeverity.CRITICAL
        if any(f.severity is WeakKeySeverity.WARNING for f in self.findings):
            return WeakKeySeverity.WARNING
        return None

    @property
    def overridable(self) -> bool:
        """Whether an operator override flag could ever authorize this key.

        ``False`` when any CRITICAL finding's check is in
        :data:`NON_OVERRIDABLE_CHECKS` (:attr:`WeakKeyCheck.ALL_ZERO` or
        :attr:`WeakKeyCheck.SMALL_ORDER`) -- no flag ever authorizes a
        structurally degenerate key. A :attr:`WeakKeyCheck.BLOCKLIST`-only
        CRITICAL finding, or any WARNING-only result, stays overridable.

        Returns:
            ``True`` unless a non-overridable CRITICAL finding is present.
        """
        return not any(
            f.severity is WeakKeySeverity.CRITICAL and f.check in NON_OVERRIDABLE_CHECKS
            for f in self.findings
        )

    def summary(self) -> str:
        """Render one already-redacted line per finding.

        Returns:
            A newline-joined summary, safe to log directly.
        """
        lines = []
        for f in self.findings:
            line = f"[{f.severity}] {f.check.value}: {f.reason}"
            if f.detail:
                line += f" ({f.detail})"
            lines.append(line)
        return "\n".join(lines)

    def raise_if_compromised(self, *, hint: str | None = None) -> None:
        """Raise the first critical finding as a :class:`WeakKeyError`.

        Args:
            hint: Optional actionable suggestion, attached to the raised
                error.

        Raises:
            WeakKeyError: If :attr:`compromised` is ``True``.
        """
        for f in self.findings:
            if f.severity is WeakKeySeverity.CRITICAL:
                raise f.as_error(hint=hint)


def _sort_findings(findings: list[WeakKeyFinding]) -> tuple[WeakKeyFinding, ...]:
    """Sort findings critical-first, then by check name, for deterministic output.

    Args:
        findings: The findings to sort.

    Returns:
        An immutable, sorted tuple.
    """
    return tuple(sorted(findings, key=lambda f: (_SEVERITY_RANK[f.severity], f.check.value)))


def is_vulnerable_firmware(version: str | tuple[int, int, int] | None) -> bool:
    """Check whether a firmware version falls inside the CVE-2025-52464 window.

    Args:
        version: A version string (parsed via :func:`parse_firmware_version`),
            an already-parsed ``(major, minor, patch)`` tuple, or ``None``.

    Returns:
        ``True`` if ``FIRMWARE_VULNERABLE_MIN <= version < FIRMWARE_FIXED_MIN``.
        ``False`` if ``version`` is ``None`` or an unparseable string.
    """
    if version is None:
        return False
    if isinstance(version, str):
        parsed = parse_firmware_version(version)
        if parsed is None:
            return False
        version = parsed
    return FIRMWARE_VULNERABLE_MIN <= version < FIRMWARE_FIXED_MIN


_X25519_HIGH_BIT_MASK: Final = 0x7F
"""Mask that clears bit 255 of an X25519 public key's last byte."""


def canonical_public_u(public: bytes) -> bytes:
    """Clear bit 255 of an X25519 public key, as the key exchange itself does.

    RFC 7748 section 5: an implementation ignores the most significant bit
    of the final byte of a received u-coordinate. So a public key with that
    bit set is the same curve point as the one without it, and libsodium's
    small-order check compares ``s[31] & 0x7f`` for the same reason. The
    all-zero, small-order and public-key blocklist checks compare this
    form, so none of the 7 small-order points gets through with the top
    bit set.

    Args:
        public: The raw public key bytes.

    Returns:
        ``public`` with bit 255 cleared, or ``public`` unchanged when it is
        not exactly :data:`meshprovision.crypto.keys.X25519_KEY_SIZE` bytes.
    """
    if len(public) != keys.X25519_KEY_SIZE:
        return bytes(public)
    return bytes(public[:-1]) + bytes([public[-1] & _X25519_HIGH_BIT_MASK])


def is_all_zero(raw: bytes) -> bool:
    """Check whether every byte of ``raw`` is zero.

    Args:
        raw: The bytes to check.

    Returns:
        ``True`` if ``raw`` is all-zero (including the empty case).
    """
    return raw == bytes(len(raw))


def is_small_order(public: bytes) -> bool:
    """Check whether ``public`` is one of :data:`SMALL_ORDER_POINTS`.

    Every candidate is compared in constant time, and every comparison
    always runs (no early exit), so the result does not leak *which*
    point matched via timing. Bit 255 is ignored (see
    :func:`canonical_public_u`), so each point also matches with that bit
    set.

    Args:
        public: The candidate public key.

    Returns:
        ``True`` if ``public`` matches any entry in
        :data:`~meshprovision.crypto.known_bad_keys.SMALL_ORDER_POINTS`.
        Always ``False`` for a length other than
        :data:`meshprovision.crypto.keys.X25519_KEY_SIZE`.
    """
    if len(public) != keys.X25519_KEY_SIZE:
        return False
    candidate = canonical_public_u(public)
    hit = False
    for point in SMALL_ORDER_POINTS:
        hit |= hmac.compare_digest(candidate, point)
    return hit


def is_repeated_byte(raw: bytes) -> bool:
    """Check whether ``raw`` consists of a single repeated byte value.

    Args:
        raw: The bytes to check.

    Returns:
        ``True`` if ``len(raw) >= 2`` and every byte has the same value.
    """
    if len(raw) < 2:
        return False
    return len(set(raw)) == 1


def is_monotonic_run(raw: bytes) -> bool:
    """Check whether ``raw`` is a monotonic run (each byte +1 or -1 from the last).

    A delta of 0 (a repeated byte) is reported separately by
    :func:`is_repeated_byte`, not here.

    Args:
        raw: The bytes to check.

    Returns:
        ``True`` if ``len(raw) >= 2`` and every consecutive byte-to-byte
        delta (mod 256) is the same and equal to 1 or 255.
    """
    if len(raw) < 2:
        return False
    deltas = {(raw[i + 1] - raw[i]) % 256 for i in range(len(raw) - 1)}
    return len(deltas) == 1 and deltas.pop() in (1, 255)


def hamming_weight(raw: bytes) -> int:
    """Count the total number of set bits across all bytes of ``raw``.

    Args:
        raw: The bytes to measure.

    Returns:
        The total Hamming weight.
    """
    return sum(byte.bit_count() for byte in raw)


def is_low_entropy(raw: bytes) -> bool:
    """Check whether ``raw`` has abnormally low or high bit/byte diversity.

    Args:
        raw: The bytes to check.

    Returns:
        ``True`` if the Hamming weight is below :data:`LOW_HAMMING_MIN`,
        above :data:`LOW_HAMMING_MAX`, or the number of distinct byte
        values is below :data:`MIN_DISTINCT_BYTES`.
    """
    weight = hamming_weight(raw)
    return (
        weight < LOW_HAMMING_MIN or weight > LOW_HAMMING_MAX or len(set(raw)) < MIN_DISTINCT_BYTES
    )


def find_duplicate_public_keys(keys: Mapping[str, bytes]) -> dict[str, tuple[str, ...]]:
    """Find every key reference whose public key is shared with another.

    Pure: performs no I/O.

    Args:
        keys: A mapping of key reference to raw public key bytes.

    Returns:
        A mapping from each key reference involved in a duplicate to the
        sorted tuple of *other* references sharing its public key. A
        reference with no duplicate is absent from the result.
    """
    groups: dict[bytes, list[str]] = {}
    for ref, public in keys.items():
        groups.setdefault(bytes(public), []).append(ref)

    result: dict[str, tuple[str, ...]] = {}
    for refs in groups.values():
        if len(refs) > 1:
            for ref in refs:
                result[ref] = tuple(sorted(r for r in refs if r != ref))
    return result


def _in_blocklist(raw: bytes, bad_set: Collection[bytes], *, public: bool = False) -> bool:
    """Check ``raw`` against a blocklist in constant time.

    Args:
        raw: The candidate key bytes.
        bad_set: The blocklist to check against.
        public: Compare with bit 255 cleared on both sides (see
            :func:`canonical_public_u`), for a public key.

    Returns:
        ``True`` if ``raw`` matches any entry, comparing every entry
        (no early exit).
    """
    candidate = canonical_public_u(raw) if public else raw
    hit = False
    for entry in bad_set:
        bad = canonical_public_u(bytes(entry)) if public else bytes(entry)
        hit |= hmac.compare_digest(candidate, bad)
    return hit


def _structural_findings(
    raw: bytes,
    *,
    include_small_order: bool,
    fp: str,
    node_id: str | None,
    key_ref: str | None,
    material: str,
) -> list[WeakKeyFinding]:
    """Run the structural weak-key battery shared by public and private audits.

    Args:
        raw: The 32-byte key material to inspect.
        include_small_order: Whether to also run the small-order-point
            check (only meaningful for public keys). Also makes the
            all-zero check ignore bit 255, as X25519 does for a public key.
        fp: Pre-computed redacted fingerprint of ``raw``.
        node_id: Affected node id, in display form, when known.
        key_ref: Affected key reference in the ``Keys`` sheet, when known.
        material: ``"public"`` or ``"private"``, used to phrase findings.

    Returns:
        The findings raised, unsorted.
    """
    findings: list[WeakKeyFinding] = []

    # A public key's bit 255 is ignored by X25519 (see canonical_public_u),
    # so 00..0080 is the all-zero point too.
    if is_all_zero(canonical_public_u(raw) if include_small_order else raw):
        findings.append(
            WeakKeyFinding(
                check=WeakKeyCheck.ALL_ZERO,
                severity=WeakKeySeverity.CRITICAL,
                reason=f"{material} key is all-zero",
                fingerprint=fp,
                node_id=node_id,
                key_ref=key_ref,
            )
        )
    if include_small_order and is_small_order(raw):
        findings.append(
            WeakKeyFinding(
                check=WeakKeyCheck.SMALL_ORDER,
                severity=WeakKeySeverity.CRITICAL,
                reason=f"{material} key is a degenerate small-order curve point",
                fingerprint=fp,
                node_id=node_id,
                key_ref=key_ref,
            )
        )
    if is_repeated_byte(raw):
        findings.append(
            WeakKeyFinding(
                check=WeakKeyCheck.REPEATED_BYTE,
                severity=WeakKeySeverity.CRITICAL,
                reason=f"{material} key consists of a single repeated byte value",
                fingerprint=fp,
                node_id=node_id,
                key_ref=key_ref,
            )
        )
    if is_monotonic_run(raw):
        findings.append(
            WeakKeyFinding(
                check=WeakKeyCheck.MONOTONIC,
                severity=WeakKeySeverity.CRITICAL,
                reason=f"{material} key bytes form a monotonic run",
                fingerprint=fp,
                node_id=node_id,
                key_ref=key_ref,
            )
        )
    if is_low_entropy(raw):
        weight = hamming_weight(raw)
        # LOW_HAMMING_MIN/MAX are a symmetric bound (see their docstrings) --
        # a weight abnormally high is exactly as suspect as one abnormally
        # low, so both sides are critical. A merely low distinct-byte count
        # with an otherwise-normal weight stays warning: distinct.
        low_or_high_weight = weight < LOW_HAMMING_MIN or weight > LOW_HAMMING_MAX
        severity = WeakKeySeverity.CRITICAL if low_or_high_weight else WeakKeySeverity.WARNING
        # The reason string names the actual trigger: a near-all-ones key
        # (abnormally *high* weight) was previously reported as having
        # "low" entropy, an inaccuracy that reached the operator verbatim
        # (audit_node_key's node_key_reason, mesh provision --json,
        # db/verify.py's DbProblem.message). See Round 35's weakkey-drift
        # review, Finding 4.
        if weight < LOW_HAMMING_MIN:
            weight_description = "abnormally low Hamming weight"
        elif weight > LOW_HAMMING_MAX:
            weight_description = "abnormally high Hamming weight"
        else:
            weight_description = "abnormally few distinct byte values"
        findings.append(
            WeakKeyFinding(
                check=WeakKeyCheck.LOW_ENTROPY,
                severity=severity,
                reason=f"{material} key has {weight_description}",
                detail=f"hamming_weight={weight}, distinct_bytes={len(set(raw))}",
                fingerprint=fp,
                node_id=node_id,
                key_ref=key_ref,
            )
        )
    return findings


def audit_public_key(
    public: bytes,
    *,
    node_id: str | None = None,
    key_ref: str | None = None,
    known_bad: Collection[bytes] | None = None,
) -> AuditResult:
    """Run the structural + blocklist weak-key battery against a public key.

    Args:
        public: The raw 32-byte public key to audit.
        node_id: Affected node id, in display form, when known.
        key_ref: Affected key reference in the ``Keys`` sheet, when known.
        known_bad: The blocklist to check against. When ``None``, loaded
            via :func:`~meshprovision.crypto.known_bad_keys.load_known_bad_keys`.

    Returns:
        The audit result, with findings sorted critical-first.

    Raises:
        KeyMaterialError: If ``public`` is not exactly
            :data:`meshprovision.crypto.keys.X25519_KEY_SIZE` bytes.
    """
    if not isinstance(public, bytes | bytearray) or len(public) != keys.X25519_KEY_SIZE:
        raise KeyMaterialError(
            f"public key must be exactly {keys.X25519_KEY_SIZE} bytes",
            reason="invalid public key length",
            expected_length=keys.X25519_KEY_SIZE,
            actual_length=len(public) if isinstance(public, bytes | bytearray) else None,
        )
    raw = bytes(public)
    bad_set = known_bad if known_bad is not None else load_known_bad_keys()
    fp = fingerprint(raw)

    findings: list[WeakKeyFinding] = []
    if _in_blocklist(raw, bad_set, public=True):
        findings.append(
            WeakKeyFinding(
                check=WeakKeyCheck.BLOCKLIST,
                severity=WeakKeySeverity.CRITICAL,
                reason="public key matches an entry in the known-bad key blocklist",
                fingerprint=fp,
                node_id=node_id,
                key_ref=key_ref,
            )
        )
    findings.extend(
        _structural_findings(
            raw,
            include_small_order=True,
            fp=fp,
            node_id=node_id,
            key_ref=key_ref,
            material="public",
        )
    )

    return AuditResult(
        findings=_sort_findings(findings), fingerprint=fp, node_id=node_id, key_ref=key_ref
    )


def audit_private_key(
    private: bytes | SecretBytes,
    *,
    node_id: str | None = None,
    key_ref: str | None = None,
    known_bad: Collection[bytes] | None = None,
) -> AuditResult:
    """Run the structural + blocklist weak-key battery against a private key.

    Does not run the small-order-point check (meaningless for a private
    scalar), but does check the blocklist -- a private key equal to a
    published bad *public* key is itself a red flag worth reporting.

    Args:
        private: Raw private key bytes, or a :class:`SecretBytes`
            wrapping them.
        node_id: Affected node id, in display form, when known.
        key_ref: Affected key reference in the ``Keys`` sheet, when known.
        known_bad: The blocklist to check against. When ``None``, loaded
            via :func:`~meshprovision.crypto.known_bad_keys.load_known_bad_keys`.

    Returns:
        The audit result, with findings sorted critical-first.

    Raises:
        KeyMaterialError: If ``private`` is not exactly
            :data:`meshprovision.crypto.keys.X25519_KEY_SIZE` bytes.
    """
    unwrapped = reveal(private) if isinstance(private, SecretBytes) else private
    if not isinstance(unwrapped, bytes | bytearray) or len(unwrapped) != keys.X25519_KEY_SIZE:
        raise KeyMaterialError(
            f"private key must be exactly {keys.X25519_KEY_SIZE} bytes",
            reason="invalid private key length",
            expected_length=keys.X25519_KEY_SIZE,
            actual_length=len(unwrapped) if isinstance(unwrapped, bytes | bytearray) else None,
        )
    raw = bytes(unwrapped)
    bad_set = known_bad if known_bad is not None else load_known_bad_keys()
    fp = fingerprint(raw)

    findings: list[WeakKeyFinding] = []
    if _in_blocklist(raw, bad_set):
        findings.append(
            WeakKeyFinding(
                check=WeakKeyCheck.BLOCKLIST,
                severity=WeakKeySeverity.CRITICAL,
                reason="private key matches an entry in the known-bad key blocklist",
                fingerprint=fp,
                node_id=node_id,
                key_ref=key_ref,
            )
        )
    findings.extend(
        _structural_findings(
            raw,
            include_small_order=False,
            fp=fp,
            node_id=node_id,
            key_ref=key_ref,
            material="private",
        )
    )
    return AuditResult(
        findings=_sort_findings(findings), fingerprint=fp, node_id=node_id, key_ref=key_ref
    )


def audit_keypair(
    private: bytes | SecretBytes,
    public: bytes,
    *,
    node_id: str | None = None,
    key_ref: str | None = None,
    known_bad: Collection[bytes] | None = None,
) -> AuditResult:
    """Audit a private/public key pair, including cross-key consistency.

    Runs :func:`audit_private_key` and :func:`audit_public_key`, then
    additionally verifies that the public key derived from the private
    key matches the reported ``public`` (per firmware issue #7449, a
    mismatch means corruption or a partial restore).

    Args:
        private: Raw private key bytes, or a :class:`SecretBytes`
            wrapping them.
        public: The raw 32-byte public key reported alongside ``private``.
        node_id: Affected node id, in display form, when known.
        key_ref: Affected key reference in the ``Keys`` sheet, when known.
        known_bad: The blocklist to check against. When ``None``, loaded
            once via
            :func:`~meshprovision.crypto.known_bad_keys.load_known_bad_keys`
            and shared between the private and public sub-audits.

    Returns:
        A single merged audit result, with findings sorted critical-first.

    Raises:
        KeyMaterialError: If either key is not exactly
            :data:`meshprovision.crypto.keys.X25519_KEY_SIZE` bytes.
    """
    bad_set = known_bad if known_bad is not None else load_known_bad_keys()
    private_result = audit_private_key(
        private,
        node_id=node_id,
        key_ref=key_ref,
        known_bad=bad_set,
    )
    public_result = audit_public_key(public, node_id=node_id, key_ref=key_ref, known_bad=bad_set)

    findings = [*private_result.findings, *public_result.findings]

    derived = keys.public_from_private(private)
    if not hmac.compare_digest(derived, bytes(public)):
        findings.append(
            WeakKeyFinding(
                check=WeakKeyCheck.CONSISTENCY,
                severity=WeakKeySeverity.CRITICAL,
                reason=(
                    "public key does not match the public key derived from the private "
                    "key (corruption or partial restore; see firmware issue #7449)"
                ),
                detail=f"derived={fingerprint(derived)}, reported={fingerprint(public)}",
                fingerprint=private_result.fingerprint,
                node_id=node_id,
                key_ref=key_ref,
            )
        )

    return AuditResult(
        findings=_sort_findings(findings),
        fingerprint=private_result.fingerprint,
        node_id=node_id,
        key_ref=key_ref,
    )


def _firmware_window_finding(
    firmware_version: str,
    *,
    fingerprint: str | None,
    node_id: str | None,
    key_ref: str | None,
) -> WeakKeyFinding | None:
    """Check a reported firmware version against the CVE-2025-52464 window.

    Args:
        firmware_version: The node's reported firmware version string.
        fingerprint: Redacted digest of the audited key, for the finding.
        node_id: The node id, in display form, when known.
        key_ref: The key reference in the ``Keys`` sheet, when known.

    Returns:
        A ``WARNING`` finding if the version cannot be parsed, a
        ``CRITICAL`` one if it is inside the window, else ``None``.
    """
    # A blank/whitespace-only string takes the same "could not be
    # evaluated" path as an unparseable one below -- parse_firmware_
    # version("") already returns None, so this used to be the only
    # thing standing between the two; short-circuiting it here meant
    # a device reporting an empty firmware string produced zero
    # findings at all, indistinguishable from firmware_version=None
    # (genuinely not reported), when it is equally a "CVE status
    # unknown, not confirmed safe" case. See Round 35's weakkey-drift
    # review, Finding 3.
    parsed = parse_firmware_version(firmware_version)
    if parsed is None:
        return WeakKeyFinding(
            check=WeakKeyCheck.FIRMWARE_WINDOW,
            severity=WeakKeySeverity.WARNING,
            reason=(
                "firmware version could not be parsed; the CVE-2025-52464 window "
                "could not be evaluated"
            ),
            detail=f"firmware_version={firmware_version!r}",
            fingerprint=fingerprint,
            node_id=node_id,
            key_ref=key_ref,
        )
    if is_vulnerable_firmware(parsed):
        return WeakKeyFinding(
            check=WeakKeyCheck.FIRMWARE_WINDOW,
            severity=WeakKeySeverity.CRITICAL,
            reason=(
                f"firmware {firmware_version} is inside the CVE-2025-52464 window "
                "[2.5.0, 2.6.11); the key is presumptively compromised regardless "
                "of its contents"
            ),
            fingerprint=fingerprint,
            node_id=node_id,
            key_ref=key_ref,
        )
    return None


def _duplicate_key_finding(
    public: bytes,
    known_public_keys: Mapping[str, bytes],
    *,
    fingerprint: str | None,
    node_id: str | None,
    key_ref: str | None,
) -> WeakKeyFinding | None:
    """Check ``public`` against every other public key in the fleet.

    Args:
        public: The node's raw 32-byte public key.
        known_public_keys: Every other public key in the fleet, keyed by
            key reference; the entry whose ref equals ``key_ref`` is
            skipped. See :func:`audit_node` for the alias caveat.
        fingerprint: Redacted digest of the audited key, for the finding.
        node_id: The node id, in display form, when known.
        key_ref: The node's own key reference. Required.

    Returns:
        A ``CRITICAL`` duplicate finding naming every matching ref, or
        ``None`` if no other ref holds the same key.

    Raises:
        KeyMaterialError: If ``key_ref`` is ``None``.
    """
    if key_ref is None:
        raise KeyMaterialError(
            "audit_node requires key_ref when known_public_keys is supplied and public "
            "is known, so the node's own entry (if present in known_public_keys) can be "
            "excluded from the cross-fleet duplicate check -- without it, a node whose own "
            "key happens to be present in known_public_keys would be flagged as a duplicate "
            "of itself",
            reason="key_ref missing with known_public_keys",
        )
    raw_public = bytes(public)
    matches = sorted(
        ref
        for ref, candidate in known_public_keys.items()
        if ref != key_ref and hmac.compare_digest(raw_public, bytes(candidate))
    )
    if not matches:
        return None
    return WeakKeyFinding(
        check=WeakKeyCheck.DUPLICATE,
        severity=WeakKeySeverity.CRITICAL,
        reason=DUPLICATE_KEY_REASON,
        detail=f"matching_refs={', '.join(matches)}",
        fingerprint=fingerprint,
        node_id=node_id,
        key_ref=key_ref,
    )


def audit_node(
    *,
    public: bytes | None = None,
    private: bytes | SecretBytes | None = None,
    node_id: str | None = None,
    key_ref: str | None = None,
    firmware_version: str | None = None,
    known_public_keys: Mapping[str, bytes] | None = None,
    known_bad: Collection[bytes] | None = None,
) -> AuditResult:
    """The layered, top-level weak-key audit entry point for one node.

    Resolves the blocklist once and passes it down, so the on-disk file
    is read at most once per call. Runs the appropriate key-level audit,
    then layers on the firmware-version-window check and the cross-fleet
    duplicate check.

    Args:
        public: The node's raw 32-byte public key, when known.
        private: The node's private key (raw bytes or
            :class:`SecretBytes`), when known/held in custody.
        node_id: The node id, in display form, when known.
        key_ref: The key reference in the ``Keys`` sheet, when known.
        firmware_version: The node's reported firmware version string,
            when known.
        known_public_keys: Every other public key in the fleet, keyed by
            key reference, for cross-node duplicate detection. Entries
            whose ref equals ``key_ref`` are skipped (a node is not a
            duplicate of itself). Requires ``key_ref`` when supplied
            together with ``public`` -- without it, there would be no
            way to tell a genuine cross-fleet duplicate apart from the
            node's own entry if it happens to already be present in
            this mapping.

            **This self-exclusion is by exact ``key_ref`` only, not by
            alias.** If the audited key is legitimately filed under a
            *second* ref too (``mesh admin bootstrap --ref LABEL``
            deliberately does this; so does a deliberate ``mesh admin
            import --force`` alias), that second entry is NOT excluded
            and produces a false CRITICAL "vendor key-cloning failure
            mode" finding. No shipped caller passes both ``public`` and
            a ``known_public_keys`` that could contain such an alias
            today (``pipeline.resolve_admin_keys`` deliberately calls
            :func:`audit_public_key` instead, and
            :func:`~meshprovision.provisioning.pipeline.audit_node_key`
            never passes this parameter) -- but a future caller that
            does must either pre-filter aliases of ``key_ref`` out of
            ``known_public_keys`` first, or use
            :func:`find_duplicate_public_keys` plus
            :mod:`meshprovision.db.verify`'s owner-based
            alias-vs-clone classification (the canonical-hex round-trip
            check on the owner ref, via
            :func:`~meshprovision.db.schema.is_canonical_node_owner`)
            instead of this parameter. This is exactly what
            :func:`~meshprovision.provisioning.pipeline.duplicate_candidate_keys`
            pre-filters before :func:`~meshprovision.provisioning.pipeline.
            audit_node_key` passes it in: it already excludes every alias,
            ``observed-*`` ref, and the node's own ref, so the mapping
            ``audit_node_key`` supplies here is always alias-safe.
        known_bad: An explicit blocklist. When ``None``, loaded once via
            :func:`~meshprovision.crypto.known_bad_keys.load_known_bad_keys`.

    Returns:
        A single merged :class:`AuditResult`.

    Raises:
        KeyMaterialError: If neither ``public`` nor ``private`` is
            supplied, if a supplied key is the wrong length, or if
            ``known_public_keys`` is supplied together with ``public``
            but ``key_ref`` is not.
    """
    if public is None and private is None:
        raise KeyMaterialError(
            "audit_node requires at least a public or a private key",
            reason="no key material supplied",
        )

    bad_set = known_bad if known_bad is not None else load_known_bad_keys()

    if public is not None and private is not None:
        result = audit_keypair(
            private,
            public,
            node_id=node_id,
            key_ref=key_ref,
            known_bad=bad_set,
        )
    elif public is not None:
        result = audit_public_key(public, node_id=node_id, key_ref=key_ref, known_bad=bad_set)
    elif private is not None:
        result = audit_private_key(
            private,
            node_id=node_id,
            key_ref=key_ref,
            known_bad=bad_set,
        )
    else:  # pragma: no cover - unreachable, guarded above
        raise KeyMaterialError(
            "audit_node requires at least a public or a private key",
            reason="no key material supplied",
        )

    findings = list(result.findings)

    if firmware_version is not None:
        firmware_finding = _firmware_window_finding(
            firmware_version, fingerprint=result.fingerprint, node_id=node_id, key_ref=key_ref
        )
        if firmware_finding is not None:
            findings.append(firmware_finding)

    if known_public_keys and public is not None:
        duplicate_finding = _duplicate_key_finding(
            public,
            known_public_keys,
            fingerprint=result.fingerprint,
            node_id=node_id,
            key_ref=key_ref,
        )
        if duplicate_finding is not None:
            findings.append(duplicate_finding)

    return AuditResult(
        findings=_sort_findings(findings),
        fingerprint=result.fingerprint,
        node_id=node_id,
        key_ref=key_ref,
    )
