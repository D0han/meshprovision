"""Whether what was observed of a node may update its row, and what it changes there.

The one set of rules for every source: a node's stored reply, the device itself, another node
that heard it, or a website that passes on what it heard (loranet, lorastats). A row holds what
was last seen, so a fact counts only when it is newer than the row and than what was recorded
since. Whoever only heard a node is trusted less than the node: it never replaces what the node
said later, nor a hardware model, nor a cell that was changed since that source and the database
agreed. What it does not date only fills an empty cell.

Pure: no I/O and no clock.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import IntEnum, StrEnum
from types import MappingProxyType
from typing import Final, Protocol

from meshprovision.dm.versions import VersionOrder, compare_versions

__all__ = [
    "CLOCK_GRACE",
    "FUTURE_SLACK",
    "KEY_COLUMN",
    "PROOFS",
    "RECORDABLE",
    "Change",
    "Decision",
    "Fact",
    "Held",
    "Known",
    "Observation",
    "Row",
    "Skip",
    "Trust",
    "decide",
    "is_future",
    "says_the_same",
]

RECORDABLE: Final[frozenset[str]] = frozenset(
    {"firmware_version", "build_env", "bootloader_version", "hw_model"}
)
"""The columns an observation may change. ``main_chipset`` and ``lora_ota`` follow from them.

Never here: the node's id, names, role, region, keys, PIN and position, nor what a person
decided (management, fleet, watch, notes, firmware type, archived). ``mesh probe``, which a
person runs to ask one node, passes a longer list of its own."""

PROOFS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "key": "its key (encrypted)",
        "signed": "its signature",
        "channel": "channel key only",
    }
)
"""What shows that an answer to ``mesh probe`` is the node's own, as noted and as shown."""

KEY_COLUMN: Final[str] = "key"
"""That a node was heard with another public key than the recorded one. No column of the sheet:
what is noted names the reference of the recorded key and never holds a key."""

FUTURE_SLACK: Final[timedelta] = timedelta(minutes=5)
"""How far ahead of the clock a time may be before it must be wrong."""

CLOCK_GRACE: Final[timedelta] = timedelta(minutes=5)
"""How much newer a fact at second hand must be: its clock is not this computer's."""


class Row(Protocol):
    """What of a ``NodeRecord`` counts here; this module does not know the database."""

    @property
    def is_archived(self) -> bool:
        """Whether it is archived."""

    @property
    def last_updated_ts(self) -> datetime | None:
        """When it was last updated from the device, ``None`` when that is not known."""

    def to_row(self) -> Mapping[str, str]:
        """Return its cells by column."""


class Trust(IntEnum):
    """How near to the node a source is; the greater one wins.

    ``AGGREGATOR`` is a website, ``HEARD`` the node list of a device we are connected to, and
    ``DIRECT`` the node itself. The journal has its own numbers for them.
    """

    AGGREGATOR = 1
    HEARD = 2
    DIRECT = 3


class Skip(StrEnum):
    """Why something was not recorded, as ``--json`` names it.

    The first group is decided from the facts, the second by whoever writes the database.
    """

    NOT_READ = "not_read"
    NOT_IN_DATABASE = "not_in_database"
    ARCHIVED = "archived"
    NO_KEY = "no_key"
    WRONG_KEY = "wrong_key"
    PARTLY_READ = "partly_read"
    FUTURE_DATED = "future_dated"
    NOT_NEWEST = "not_newest"
    IMAGE_LEFT_OVER = "image_left_over"
    IMAGE_IN_DOUBT = "image_in_doubt"
    HUB_IMAGE = "hub_image"
    ROW_IS_NEWER = "row_is_newer"
    DIRECT_IS_NEWER = "direct_is_newer"
    NOT_DATED = "not_dated"
    MODEL_IS_RECORDED = "model_is_recorded"
    CHANGED_SINCE = "changed_since"

    TURNED_OFF = "turned_off"
    NO_DATABASE = "no_database"
    DATABASE_BUSY = "database_busy"
    DATABASE_OPEN = "database_open"
    DATABASE_ERROR = "database_error"


@dataclass(frozen=True, slots=True)
class Fact:
    """One value a source states.

    Attributes:
        value: The value, valid for its column and not empty.
        source: Who states it, for example ``"loranet"``.
        at: When it was so, in UTC.
        is_dated: Whether ``at`` is the time of the value itself, not only of the last sign of
            the node.
        proof: For an answer to ``mesh probe``, a key of :data:`PROOFS`; else ``""``.
    """

    value: str
    source: str
    at: datetime
    is_dated: bool = True
    proof: str = ""


@dataclass(frozen=True, slots=True)
class Observation:
    """What was observed of one node.

    Attributes:
        trust: How near to the node its source is.
        facts: What it states, by column.
        doubt: What the source itself has against recording it, such as a wrong key.
    """

    trust: Trust
    facts: Mapping[str, Fact]
    doubt: Skip | None = None


@dataclass(frozen=True, slots=True)
class Known:
    """What was said of one cell before: recorded from there, or stored and not recorded yet.

    Attributes:
        at: When it was so, in UTC.
        trust: Who said it.
    """

    at: datetime
    trust: Trust


@dataclass(frozen=True, slots=True)
class Change:
    """One cell that an observation changes.

    Attributes:
        column: The column.
        before: What is recorded now, ``""`` for nothing.
        after: What was observed.
    """

    column: str
    before: str
    after: str

    @property
    def is_older(self) -> bool:
        """Whether the node now runs an older firmware than the recorded one."""
        return (
            self.column == "firmware_version"
            and compare_versions(self.after, self.before) is VersionOrder.OLDER
        )


@dataclass(frozen=True, slots=True)
class Held:
    """A difference that is not recorded.

    Attributes:
        change: What it would change.
        skip: Why it does not.
    """

    change: Change
    skip: Skip


@dataclass(frozen=True, slots=True)
class Decision:
    """What to do with an observation.

    Attributes:
        changes: The cells to write.
        held: The cells that differ and must not be written.
        skip: Why no fact of it counts, ``None`` when one does.
    """

    changes: tuple[Change, ...] = ()
    held: tuple[Held, ...] = ()
    skip: Skip | None = None


_NOTHING_KNOWN: Final[Mapping[str, Sequence[Known]]] = MappingProxyType({})
_NOTHING_AGREED: Final[Mapping[str, str]] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class _Judge:
    """The rules for one fact, with what they go by."""

    row: Row
    trust: Trust
    now: float
    known: Mapping[str, Sequence[Known]]
    agreed: Mapping[str, str]

    def __call__(self, column: str, fact: Fact, recorded: str) -> Skip | None:
        """Return why a fact must not be written, ``None`` when it may be."""
        if is_future(fact.at, self.now):
            return Skip.FUTURE_DATED
        is_second_hand = self.trust < Trust.DIRECT
        grace = CLOCK_GRACE if is_second_hand else timedelta()
        updated = self.row.last_updated_ts
        if updated is not None and fact.at <= updated + grace:
            return Skip.ROW_IS_NEWER
        said = self.known.get(column, ())
        if is_second_hand and any(
            k.trust is Trust.DIRECT and fact.at <= k.at + grace for k in said
        ):
            return Skip.DIRECT_IS_NEWER
        if is_second_hand and recorded and column == "hw_model":
            return Skip.MODEL_IS_RECORDED  # a board does not change: a finding, not news
        if is_second_hand and self._was_changed_since(column, fact.value, recorded):
            return Skip.CHANGED_SINCE
        if any(self._is_older(fact.at, k) for k in said):
            return Skip.ROW_IS_NEWER
        if recorded and not fact.is_dated:
            return Skip.NOT_DATED
        return None

    def _is_older(self, at: datetime, known: Known) -> bool:
        """Whether what was recorded before is from a later time than a fact."""
        if self.trust < Trust.DIRECT:
            return at <= known.at  # the same report again is no news either
        # The node's own answer is not held back by the clock of a website. The same reply may
        # be recorded again on request.
        return at + (CLOCK_GRACE if known.trust < self.trust else timedelta()) < known.at

    def _was_changed_since(self, column: str, value: str, recorded: str) -> bool:
        """Whether a source still says what the cell once had too and has no longer."""
        agreed = self.agreed.get(column, "")
        # One of the two may be cut short, as in says_the_same.
        is_the_same = f"{value}.".startswith(f"{agreed}.") or f"{agreed}.".startswith(f"{value}.")
        return is_the_same and not says_the_same(recorded, value, self.trust)


def is_future(at: datetime, now: float) -> bool:
    """Whether a time lies so far ahead that a clock must be wrong.

    Args:
        at: The time.
        now: The time now, in Unix seconds.
    """
    return at > datetime.fromtimestamp(now, tz=UTC) + FUTURE_SLACK


def decide(
    row: Row | None,
    observation: Observation,
    *,
    now: float,
    known: Mapping[str, Sequence[Known]] = _NOTHING_KNOWN,
    agreed: Mapping[str, str] = _NOTHING_AGREED,
    columns: frozenset[str] = RECORDABLE,
) -> Decision:
    """Say what an observation changes in its node's row, and whether it may.

    Args:
        row: The node's row, ``None`` when it has none.
        observation: What was observed.
        now: The time, in Unix seconds.
        known: What was said of each cell before, by column.
        agreed: The value at which such a source and the cell last agreed, by column.
        columns: The columns the source may change.

    Returns:
        The decision.
    """
    facts = {name: fact for name, fact in observation.facts.items() if name in columns}
    if not facts:
        return Decision(skip=observation.doubt or Skip.NOT_READ)
    if row is None:
        return Decision(skip=Skip.NOT_IN_DATABASE)
    whole = Skip.ARCHIVED if row.is_archived else observation.doubt
    judge = _Judge(row, observation.trust, now, known, agreed)
    cells = row.to_row()
    changes: list[Change] = []
    held: list[Held] = []
    reasons: list[Skip | None] = []
    for column, fact in facts.items():
        reason = whole or judge(column, fact, cells[column])
        reasons.append(reason)
        if says_the_same(cells[column], fact.value, observation.trust):
            continue
        change = Change(column, cells[column], fact.value)
        if reason is None:
            changes.append(change)
        else:
            held.append(Held(change, reason))
    skip = None if None in reasons else reasons[0]
    return Decision(tuple(changes), tuple(held), skip)


def says_the_same(recorded: str, stated: str, trust: Trust) -> bool:
    """Whether a value adds nothing: it is the recorded one, or a website cut that short.

    Args:
        recorded: The cell.
        stated: The value.
        trust: How near to the node its source is.
    """
    if recorded == stated or not stated:
        return True
    return trust is Trust.AGGREGATOR and recorded.startswith(f"{stated}.")
