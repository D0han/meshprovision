"""Which answers of a probe go to the node's row in the database, and which do not, and why.

A person ran the probe to learn what the node says of itself, so its answers count for more than
what mesh learns by itself: they also change names, role and position, and replace a value typed by
hand. They still follow the rules of :mod:`meshprovision.learn.decide`, with the time an answer
came as its date: that is later than anything written before the probe, and earlier than what
another command wrote meanwhile, which stays. A cell changed in any way since the probe read the
row stays too.

Most answers are only proven by the channel's key (:class:`~meshprovision.probe.collect.Trust`),
which every member of the channel has. So when any sign speaks against the node's identity, nothing
at all is taken over, and a public key never replaces one. A first key is taken only when the
gateway had the same one before the probe.

A node may round its position for privacy. A rounded one never replaces a more exact one on
record that lies within the rounding: it says nothing new. When the recorded one lies outside, the
node has moved, and the rounded one is taken if it is the later one.

Pure: no I/O and no clock.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Final, Protocol, TypeAlias

from meshprovision.coordinates import stated_bits, tolerance_degrees
from meshprovision.crypto.weakkeys import audit_public_key
from meshprovision.learn.decide import (
    CLOCK_GRACE,
    RECORDABLE,
    Change,
    Fact,
    Known,
    Observation,
    Skip,
    Trust,
    decide,
    is_future,
)
from meshprovision.learn.decide import Row as LearnRow
from meshprovision.name_pattern import LONG_NAME_MAX_BYTES, SHORT_NAME_MAX_BYTES
from meshprovision.probe.collect import Outcome, ProbeReply, ProbeResult
from meshprovision.probe.compare import SCATTER_DEGREES, differences
from meshprovision.probe.compare import Row as ComparedRow
from meshprovision.probe.messages import PositionFacts, UserFacts
from meshprovision.remote.probe_plan import ProbeKind

__all__ = [
    "SOURCE",
    "WRITABLE",
    "KeyDoubt",
    "LeftOut",
    "NotTaken",
    "ProbeDecision",
    "Reason",
    "decide_probe",
    "first_key",
    "identity_doubt",
    "named_key",
]

SOURCE: Final[str] = "probe"
"""What the journal calls the answers to a probe."""

WRITABLE: Final[frozenset[str]] = RECORDABLE | {
    "short_name",
    "long_name",
    "role",
    "gps_lat",
    "gps_lon",
    "gps_alt",
}
"""The columns a probe may change. Never the node's id, region, PIN, channel, admin keys, nor what
a person decided (management, fleet, watch, notes, firmware type, archived)."""

_PLACE: Final[tuple[str, str]] = ("gps_lat", "gps_lon")
_POSITION: Final[frozenset[str]] = frozenset({*_PLACE, "gps_alt"})
_NAME_BYTES: Final[Mapping[str, int]] = {
    "short_name": SHORT_NAME_MAX_BYTES,
    "long_name": LONG_NAME_MAX_BYTES,
}
_UNFIT_CATEGORIES: Final[frozenset[str]] = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
"""Control, invisible formatting, surrogate, line and paragraph separator."""

_BLANKS: Final[frozenset[str]] = frozenset("\u115f\u1160\u2800\u3164\uffa0")
"""Letters and symbols that show nothing."""

_JOINER: Final[str] = "\u200d"
"""The one invisible character a name may have, and only between two emoji, which it joins."""

_BEFORE_JOINER: Final[frozenset[str]] = frozenset({"So", "Sk", "Mn", "Cn"})
"""An emoji, its skin tone or its variation selector. ``Cn``: an emoji newer than this Python."""

_AFTER_JOINER: Final[frozenset[str]] = frozenset({"So", "Cn"})
_NON_CHARACTER: Final[int] = 0xFFFE
"""The last two code points of each plane; the sheet cannot hold them."""

_MIN_BITS: Final[int] = 10
"""A position with fewer real bits, more than 20 km off, says nothing worth a cell."""

_NOWHERE_DEGREES: Final[float] = 0.01
"""So near to 0, 0 no node stands; it is what a receiver without a fix may say."""


class LeftOut(StrEnum):
    """Why one value was not taken over, as ``--json`` names it, besides :class:`Skip`."""

    NOT_VALID = "not_valid"
    COARSER = "coarser_than_recorded"
    TOO_COARSE = "too_coarse"
    KEY_NOT_CONFIRMED = "key_not_confirmed"
    KEY_IN_USE = "key_in_use"
    KEY_IS_WEAK = "key_is_weak"
    KEY_OF_ADMIN = "key_of_admin"


Reason: TypeAlias = LeftOut | Skip


class KeyDoubt(StrEnum):
    """What speaks against taking the answers for the node's own."""

    OTHER_KEY = "other_key"
    CHANGED_MEANWHILE = "changed_meanwhile"
    KEY_OF_ANOTHER_NODE = "key_of_another_node"
    GATEWAY_DISAGREES = "gateway_disagrees"

    @property
    def is_conflict(self) -> bool:
        """Whether two devices may be using the node's id, and not only somebody edited a row."""
        return self is not KeyDoubt.CHANGED_MEANWHILE


class Row(LearnRow, ComparedRow, Protocol):
    """What of a ``NodeRecord`` counts here."""


@dataclass(frozen=True, slots=True)
class NotTaken:
    """A value that differs and is not taken over.

    Attributes:
        change: What it would change.
        reason: Why it does not.
    """

    change: Change
    reason: Reason


@dataclass(frozen=True, slots=True)
class ProbeDecision:
    """What to do with the answers of a probe, except for the one to ``!ver``.

    Attributes:
        facts: What may be written, by column.
        changes: The cells to write.
        left_out: What differs and is not written.
    """

    facts: Mapping[str, Fact] = field(default_factory=dict)
    changes: tuple[Change, ...] = ()
    left_out: tuple[NotTaken, ...] = ()


def named_key(result: ProbeResult) -> bytes:
    """Return the public key the node info names, empty without one.

    Args:
        result: What the probe found out.
    """
    reply = result.reply(ProbeKind.NODE_INFO)
    facts = None if reply is None else reply.facts
    return facts.public_key if isinstance(facts, UserFacts) else b""


def identity_doubt(
    result: ProbeResult,
    *,
    asked_key: bytes,
    recorded_key: bytes,
    gateway_key: bytes,
    keys_of_others: Collection[bytes],
) -> KeyDoubt | None:
    """Say what shows that the answers may be another device's; then nothing is taken over.

    Args:
        result: What the probe found out.
        asked_key: The recorded key when the node was asked, by which the answers were judged.
        recorded_key: The recorded key now.
        gateway_key: The key the gateway held for the node before the probe.
        keys_of_others: The recorded keys of all other nodes.
    """
    if result.other_key:
        return KeyDoubt.OTHER_KEY
    if asked_key != recorded_key:
        return KeyDoubt.CHANGED_MEANWHILE
    named = named_key(result)
    if recorded_key or not named:
        return None
    if named in keys_of_others:
        return KeyDoubt.KEY_OF_ANOTHER_NODE
    if gateway_key and named != gateway_key:
        return KeyDoubt.GATEWAY_DISAGREES
    return None


def first_key(
    result: ProbeResult, *, recorded_key: bytes, gateway_key: bytes
) -> tuple[bytes, LeftOut | None]:
    """Return the key a node info names for a node without a recorded one, and what is against it.

    Args:
        result: What the probe found out.
        recorded_key: The recorded key now.
        gateway_key: The key the gateway held for the node before the probe.

    Returns:
        The key, empty when there is nothing to record, and why it must not be recorded.
    """
    named = named_key(result)
    if recorded_key or not named:
        return b"", None
    if named != gateway_key:
        return named, LeftOut.KEY_NOT_CONFIRMED
    return named, LeftOut.KEY_IS_WEAK if audit_public_key(named).findings else None


def decide_probe(
    row: Row,
    result: ProbeResult,
    asked_cells: Mapping[str, str],
    *,
    now: float,
    known: Mapping[str, Sequence[Known]],
) -> ProbeDecision:
    """Say what the answers change in the row. The caller has settled whose answers they are.

    Args:
        row: The node's row as it is now.
        result: What the probe found out.
        asked_cells: The row's cells when the node was asked.
        now: The time, in Unix seconds.
        known: What was recorded of each column by itself before, by the journal.
    """
    cells = row.to_row()
    moved = any(cells[column] != asked_cells[column] for column in _POSITION)
    facts: dict[str, Fact] = {}
    left_out: list[NotTaken] = []
    for change, reply in _stated(row, result):
        column = change.column
        reason: Reason | None = None
        if cells[column] != asked_cells[column] or (moved and column in _POSITION):
            reason = Skip.CHANGED_SINCE
        elif column in _NAME_BYTES and not _is_fit(column, change.after):
            reason = LeftOut.NOT_VALID
        elif isinstance(reply.facts, PositionFacts):
            reason = _why_not_there(row, column, reply.facts, known, now)
        if reason is None:
            at = datetime.fromtimestamp(now if reply.at is None else reply.at, tz=UTC)
            proof = "" if reply.trust is None else reply.trust.value
            facts[column] = Fact(change.after, SOURCE, at, proof=proof)
        else:
            left_out.append(NotTaken(change, reason))
    found = decide(row, Observation(Trust.DIRECT, facts), now=now, known=known, columns=WRITABLE)
    left_out += [NotTaken(held.change, held.skip) for held in found.held]
    return ProbeDecision(facts, found.changes, tuple(left_out))


def _stated(row: Row, result: ProbeResult) -> list[tuple[Change, ProbeReply]]:
    """Return what the answers state otherwise than the row, but for the one to ``!ver``."""
    cells = row.to_row()
    found: list[tuple[Change, ProbeReply]] = []
    for reply in result.replies:
        if reply.outcome is not Outcome.ANSWERED:
            continue
        if isinstance(reply.facts, UserFacts):
            stated = dict(reply.facts.columns)
        elif isinstance(reply.facts, PositionFacts):
            stated = _place_cells(reply.facts)
        else:
            continue
        differing = {d.column for d in differences(result, row) if d.kind is reply.kind}
        if isinstance(reply.facts, PositionFacts) and _is_coarser(row, reply.facts):
            differing |= set(_PLACE)  # it agrees, but whoever reads the answer sees another place
        found += [
            (Change(column, cells[column], value), reply)
            for column, value in stated.items()
            if column in differing and cells[column] != value
        ]
    return found


def _place_cells(facts: PositionFacts) -> dict[str, str]:
    """Return a position as the sheet writes it."""
    place = {"gps_lat": _degrees(facts.latitude), "gps_lon": _degrees(facts.longitude)}
    return place if facts.altitude is None else {**place, "gps_alt": str(facts.altitude)}


def _degrees(value: float) -> str:
    return f"{value:.7f}".rstrip("0").rstrip(".")


def _is_fit(column: str, name: str) -> bool:
    """Whether a name is one that firmware 2.8 takes and that shows as what it is."""
    try:
        size = len(name.encode("utf-8"))
    except UnicodeEncodeError:
        return False
    return size <= _NAME_BYTES[column] and all(
        _joins_emoji(name, index) if char == _JOINER else _is_shown(char)
        for index, char in enumerate(name)
    )


def _is_shown(char: str) -> bool:
    return (
        unicodedata.category(char) not in _UNFIT_CATEGORIES
        and char not in _BLANKS
        and ord(char) & _NON_CHARACTER != _NON_CHARACTER
    )


def _joins_emoji(name: str, index: int) -> bool:
    before, after = name[:index][-1:], name[index + 1 :][:1]
    return (
        bool(before and after)
        and unicodedata.category(before) in _BEFORE_JOINER
        and unicodedata.category(after) in _AFTER_JOINER
    )


def _is_coarser(row: Row, facts: PositionFacts) -> bool:
    """Whether the recorded position is more exact than the answered one."""
    if row.gps_lat is None or row.gps_lon is None:
        return False
    return _bits_of(facts) < stated_bits(row.gps_lat, row.gps_lon)


def _bits_of(facts: PositionFacts) -> int:
    """Return how exact a position is: as it says, else as its values show."""
    if facts.precision_bits is not None:
        return facts.precision_bits
    return stated_bits(facts.latitude, facts.longitude)


def _why_not_there(
    row: Row,
    column: str,
    facts: PositionFacts,
    known: Mapping[str, Sequence[Known]],
    now: float,
) -> Reason | None:
    """Return why a value of a position must not be written, ``None`` when nothing is against it."""
    if max(abs(facts.latitude), abs(facts.longitude)) < _NOWHERE_DEGREES:
        return LeftOut.NOT_VALID
    if _bits_of(facts) < _MIN_BITS:
        return LeftOut.TOO_COARSE
    if not row.to_row()[column]:
        return None
    if not _is_coarser(row, facts):
        return Skip.ROW_IS_NEWER if _is_before(row, facts, known) else None
    if _is_within(row, facts) or not _is_later(row, facts, known, now):
        return LeftOut.COARSER  # the place is kept whole, its altitude included
    return None


def _is_within(row: Row, facts: PositionFacts) -> bool:
    """Whether the recorded place lies in the area that the rounded one stands for."""
    pairs = ((row.gps_lat, facts.latitude), (row.gps_lon, facts.longitude))
    reach = tolerance_degrees(_bits_of(facts)) + SCATTER_DEGREES
    return all(recorded is not None and abs(recorded - value) <= reach for recorded, value in pairs)


def _is_later(
    row: Row, facts: PositionFacts, known: Mapping[str, Sequence[Known]], now: float
) -> bool:
    """Whether the node was there after the recorded place was written, by what it says itself."""
    at = datetime.fromtimestamp(now, tz=UTC) if facts.time is None else _time_of(facts)
    if at is None or is_future(at, now):
        return False
    return all(at > date + CLOCK_GRACE for date in _dates(row, known))


def _is_before(row: Row, facts: PositionFacts, known: Mapping[str, Sequence[Known]]) -> bool:
    """Whether the node says it was there before the recorded place was written."""
    at = _time_of(facts)
    return at is not None and any(at < date for date in _dates(row, known))


def _time_of(facts: PositionFacts) -> datetime | None:
    """Return when the node was there, ``None`` when it does not say or no such time exists."""
    if facts.time is None:
        return None
    try:
        return datetime.fromtimestamp(facts.time, tz=UTC)
    except (OverflowError, ValueError, OSError):
        return None


def _dates(row: Row, known: Mapping[str, Sequence[Known]]) -> list[datetime]:
    """Return when the recorded place was last written, or read."""
    dates = [said.at for column in _PLACE for said in known.get(column, ())]
    return dates if row.last_updated_ts is None else [*dates, row.last_updated_ts]
