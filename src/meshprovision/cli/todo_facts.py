"""Reads what ``mesh next`` goes by, and turns it into the items of :mod:`meshprovision.todo`.

Everything comes from files that are there: the settings, the template and the fleets beside
it, the database, and in the cache directory the stored replies, the notes of transfers and
installs, the airtime journal and the health histories. Nothing is created or changed, not even
the safety copy that other commands refresh when they load the database, and no node and no
website is asked. Whether a radio command would be allowed is told by the plan that command
itself makes (:func:`~meshprovision.cli.dm_inputs.command_inputs`), over every gateway there is.
Names no transport and no send API (``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from meshprovision import todo
from meshprovision.cli.common import template_hints
from meshprovision.cli.dm_inputs import Asking, command_inputs
from meshprovision.cli.remote_facts import gateway_facts
from meshprovision.cli.setup import inspect_setup
from meshprovision.cli.todo_probe import ProbeDesk
from meshprovision.config.fleets import read_fleets
from meshprovision.config.settings import contact_problem
from meshprovision.config.template import load_template
from meshprovision.db.fleet_select import select_fleets
from meshprovision.db.schema import ManagementMode
from meshprovision.db.verify import DbProblemKind, ProblemSeverity, verify_database
from meshprovision.dm.airtime import JOURNAL_FILENAME, read_journal
from meshprovision.dm.autorecord import Skip, decide_stored, is_unproven
from meshprovision.dm.installs import (
    INSTALLS_FILENAME,
    install_facts,
    is_installed,
    read_installs,
)
from meshprovision.dm.known_versions import held_version, running_version
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.progress import node_progress, transfer_of
from meshprovision.dm.seed_lines import ENDED_STATES, ActAnswer, SeedState
from meshprovision.dm.seeds import read_seeds, with_finishes
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore, until
from meshprovision.dm.versions import VersionOrder, compare_versions
from meshprovision.errors import MeshprovisionError, SettingsError
from meshprovision.firmware import fork_build_number
from meshprovision.fleet import Watch
from meshprovision.fleet_firmware import report_firmware
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.learn.agreed import read_agreed
from meshprovision.learn.journal import (
    cell_date,
    database_name,
    known_by_column,
    open_differences,
    read_entries,
)
from meshprovision.learn.looked import last_look
from meshprovision.lora_ota import LoraOta, lora_ota_support
from meshprovision.nodeid import NodeId
from meshprovision.remote.dm_install import INSTALL_GAP_SECONDS, install_findings
from meshprovision.remote.dm_plan import plan_dm
from meshprovision.remote.plan_types import DmNoteCode, DmRefusalCode, RefusalCode
from meshprovision.status.cadence import CadenceHint, learned_interval, resolve_cadence
from meshprovision.status.fleets import FleetScope
from meshprovision.status.merge import Availability, Thresholds, classify_age, node_thresholds

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from meshprovision.cli.common import CliContext
    from meshprovision.config.fleets import Fleets
    from meshprovision.config.template import TemplateConfig
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.db.verify import VerifyReport
    from meshprovision.dm.store import StoredReply
    from meshprovision.health.history import NodeHistory
    from meshprovision.learn.agreed import Agreed
    from meshprovision.learn.journal import Entry
    from meshprovision.remote.plan_types import KnownVersion, SeedNote
    from meshprovision.todo import Access, Todo

__all__ = ["OLD_SECONDS", "Findings", "Stored", "find_todos"]

OLD_SECONDS = 24 * 3600
"""From what age on mesh does not go by a stored fact without saying so."""

_LEFT_OUT_SECONDS = 7 * 24 * 3600
"""For how long a value that a website gave and mesh left out is worth a word."""

_COMPARE_SECONDS = 14 * 24 * 3600
"""After how long without news of any source the database is to be compared again."""

_NOT_NOW = frozenset({DmRefusalCode.SEED_ACTIVE, DmRefusalCode.SAME_VERSION})
"""While a transfer runs mesh starts none, and it goes by the versions on record."""

_OTA_BUILDS = (LoraOta.NODE, LoraOta.HUB)
_NOT_OFFERED_AGAIN = frozenset({SeedState.STOPPED, SeedState.BUSY})
"""The states of a transfer somebody ended, or that never was one."""

_INSTALL_SAID = {
    ActAnswer.OK: todo.InstallSaid.INSTALLS,
    ActAnswer.ALREADY_INSTALLED: todo.InstallSaid.RUNS_IT,
    ActAnswer.NOT_READY: todo.InstallSaid.NOT_READY,
}


def _is_at_least(runs: str, version: str) -> bool:
    """Whether a node that runs one version has nothing to gain from another."""
    return compare_versions(runs, version) in (VersionOrder.EQUAL, VersionOrder.NEWER)


def _on_record(record: NodeRecord, learned: Sequence[Entry]) -> tuple[str, datetime | None]:
    """Return the firmware version in a row, and from when it is."""
    at = cell_date(learned, record.node_id, "firmware_version", record.last_updated_ts)
    return record.firmware_version, at


@dataclass(frozen=True, slots=True)
class Stored:
    """How new what is stored is, in Unix seconds; ``None`` for what is not there.

    Attributes:
        answer_at: When the newest answer of a node was stored.
        answer_node: The hex digits of that node, or ``""``.
        health_at: When ``mesh health`` last asked the web about a node.
        database_at: When the database file was last changed.
        has_nodes: Whether there is a node to ask about.
        compared_at: When any source last told something the database could be compared with.
    """

    answer_at: float | None = None
    answer_node: str = ""
    health_at: float | None = None
    database_at: float | None = None
    has_nodes: bool = False
    compared_at: float | None = None


@dataclass(frozen=True, slots=True)
class Findings:
    """What there is to do.

    Attributes:
        items: The items, the most urgent first.
        stored: How new the facts are.
        broken: The exit code of the first file of the setup that does not load, else 0.
        is_partial: Whether a missing or broken file kept the rest from being looked at.
        records: The database's rows, archived ones too, for the names of the nodes.
    """

    items: tuple[Todo, ...]
    stored: Stored
    broken: int = 0
    is_partial: bool = False
    records: tuple[NodeRecord, ...] = ()


def find_todos(ctx: CliContext, *, only: tuple[str, ...], now: float) -> Findings:
    """Look at everything that is stored.

    Args:
        ctx: The shared CLI context.
        only: The fleets from ``--fleet``; empty for every node.
        now: The time, in Unix seconds.

    Raises:
        SettingsError: If a fleet is not known, or the cache directory is not to be trusted.
    """
    status = inspect_setup(ctx.settings, env_file=ctx.env_file)
    items: list[Todo] = []
    codes: list[int] = []
    if status.missing:
        items.append(todo.files_missing([_shown(item.path) for item in status.missing]))
    if status.env.present and (note := status.env.note):
        items.append(todo.contact_unusable(note))

    template: TemplateConfig | None = None
    if status.template.present:
        try:
            template = load_template(ctx.settings.template_path)
        except MeshprovisionError as exc:
            items.append(todo.not_loaded("The template", exc.user_message, "template", "validate"))
            codes.append(int(exc.exit_code))
    fleets: Fleets | None = None
    has_broken_fleets = False
    try:
        fleets = read_fleets(ctx.settings.template_path)
    except MeshprovisionError as exc:
        has_broken_fleets = True
        items.append(todo.not_loaded("fleets.yaml", exc.user_message, "template", "validate"))
        codes.append(int(exc.exit_code))
    book: _Book | None = None
    if status.database.present:
        try:
            book = _read_book(ctx, template)
        except MeshprovisionError as exc:
            items.append(todo.not_loaded("The database", exc.user_message, "db", "verify"))
            codes.append(int(exc.exit_code))

    broken = codes[0] if codes else 0
    if template is None or book is None:
        return Findings(todo.in_order(items), Stored(), broken, is_partial=True)
    has_contact = ctx.settings.contact is not None and not contact_problem(ctx.settings.contact)
    cache_dir = ctx.trusted_cache_dir(create=False)
    items += _database_items(book)
    try:
        database = database_name(ctx.settings.db_path)
        learned, agreed = read_entries(cache_dir, database), read_agreed(cache_dir, database)
        desk = _Desk(cache_dir, now, template, fleets, book, only, has_contact, learned, agreed)
    except SettingsError:
        if not has_broken_fleets:
            raise
        # The fleet asked for may be in the file that does not load, which is listed.
        return Findings(todo.in_order(items), Stored(), broken, is_partial=True)
    items += desk.items()
    stored = desk.stored(ctx.settings.db_path)
    if not (only or ctx.settings.no_auto_record):  # the scan could not note that it was run
        items += _not_compared(stored, now)
    lora, keys, gateway = template.lora, book.public_keys, ctx.settings.gateway
    probes = ProbeDesk(cache_dir, database, lora, book.active, keys, learned, agreed, gateway, now)
    items += probes.items(desk.chosen, others=items)
    return Findings(todo.in_order(items), stored, broken, records=book.records)


def _not_compared(stored: Stored, now: float) -> tuple[Todo, ...]:
    age = 0.0 if stored.compared_at is None else now - stored.compared_at
    is_long = stored.has_nodes and age > _COMPARE_SECONDS
    return (todo.database_not_compared(age),) if is_long else ()


def _shown(path: Path) -> str:
    """Return a path from the working directory where it is below that."""
    cwd = Path.cwd()
    return str(path.relative_to(cwd) if path.is_relative_to(cwd) else path)


@dataclass(frozen=True, slots=True)
class _Book:
    """The database, read once."""

    records: tuple[NodeRecord, ...]
    public_keys: Mapping[str, bytes]
    report: VerifyReport

    @property
    def active(self) -> tuple[NodeRecord, ...]:
        return tuple(record for record in self.records if not record.is_archived)


def _read_book(ctx: CliContext, template: TemplateConfig | None) -> _Book:
    with ctx.open_database(refresh_copy=False) as db:
        report = verify_database(
            path=db.path,
            warnings=db.db.warnings,
            nodes=db.nodes,
            keys=db.keys,
            template=template,
            known_bad=ctx.known_bad_keys(),
        )
        return _Book(db.nodes.all(), db.keys.public_key_map(), report)


def _database_items(book: _Book) -> Iterator[Todo]:
    """What the checks of ``mesh db verify`` found, missing admin keys apart."""
    errors = [p for p in book.report.problems if p.severity is not ProblemSeverity.WARNING]
    missing = [p.ref or "" for p in errors if p.kind is DbProblemKind.UNRESOLVED_TEMPLATE_REF]
    others = [p for p in errors if p.kind is not DbProblemKind.UNRESOLVED_TEMPLATE_REF]
    if others:
        yield todo.db_problems(len(others), others[0].message)
    if missing:
        yield todo.admin_keys_missing(missing)
    elif not book.active:
        yield todo.first_node()


class _Desk:
    """What is stored of the nodes, and the items that follow from it."""

    def __init__(
        self,
        cache_dir: Path,
        now: float,
        template: TemplateConfig,
        fleets: Fleets | None,
        book: _Book,
        only: tuple[str, ...],
        has_contact: bool,
        learned: Sequence[Entry],
        agreed: Mapping[tuple[str, str], Agreed],
    ) -> None:
        self._cache_dir = cache_dir
        self._now = now
        self._template = template
        self._fleets = fleets
        self._book = book
        self._has_contact = has_contact
        self._learned = learned
        self._agreed = agreed
        self._rows = {record.node_id: record for record in book.records}
        self._runs: dict[str, KnownVersion] = {}
        self._holds: dict[str, KnownVersion] = {}
        rules = {} if fleets is None else fleets.rules
        self._scope = FleetScope(
            defined=frozenset(rules), watch={name: rule.watch for name, rule in rules.items()}
        )
        chosen = (
            select_fleets(book.records, only, defined=self._scope.defined) if only else book.records
        )
        self.chosen = self._chosen = [record for record in chosen if not record.is_archived]
        self._ids = {record.node_id for record in self._chosen}
        self._is_filtered = bool(only)
        self._replies = ReplyStore(cache_dir / REPLIES_DIRNAME)
        self._histories = HistoryStore(cache_dir / HISTORY_DIRNAME, clock=lambda: now)

    def items(self) -> list[Todo]:
        """Return every item about a node, in no order between kinds."""
        transfers = list(self._transfers())
        installs = [item for record in self._chosen for item in self._install(record)]
        served = {item.target for item in transfers} | {item.node for item in installs}
        return [
            *self._unreadable(),
            *transfers,
            *installs,
            *self._critical(),
            *self._behind(served),
            *(item for record in self._chosen for item in self._unrecorded(record)),
            *(
                item
                for record in self._chosen
                if record.node_id not in served
                for item in self._unclear(record)
            ),
            *self._left_out(),
            *self._gaps(),
        ]

    def stored(self, database: Path) -> Stored:
        """Say how new the facts are."""
        newest = max(
            (replies[-1] for record in self._book.active if (replies := self._of(record.node))),
            key=lambda reply: reply.stored_at,
            default=None,
        )
        fetched = (self._histories.load(record.node).fetched_at for record in self._book.active)
        try:
            changed: float | None = database.stat().st_mtime
        except OSError:
            changed = None
        answer_at = None if newest is None else newest.stored_at.timestamp()
        health_at = max((at for at in fetched if at is not None), default=None)
        return Stored(
            answer_at=answer_at,
            answer_node="" if newest is None else newest.node.hex,
            health_at=health_at,
            database_at=changed,
            has_nodes=bool(self._book.active),
            compared_at=self._compared_at(database, answer_at, health_at, changed),
        )

    def _compared_at(
        self,
        database: Path,
        answer_at: float | None,
        health_at: float | None,
        changed: float | None,
    ) -> float | None:
        """Return when a website, a node or a device last told something about our nodes.

        Without any of that it is when the file was changed: then the rows were typed in.
        """
        looked = last_look(self._cache_dir, database_name(database))
        read = [record.last_updated_ts for record in self._book.active]
        noted = [entry.at for entry in self._learned]
        dates = [at.timestamp() for at in (looked, *read, *noted) if at is not None]
        dates += [at for at in (answer_at, health_at) if at is not None]
        return max(dates, default=changed)

    def _of(self, node: NodeId) -> tuple[StoredReply, ...]:
        """Return a node's replies, the oldest first, without those dated in the future."""
        return until(self._replies.of_node(node).replies, self._now)

    def _in_scope(self, *nodes: str) -> bool:
        return not self._is_filtered or any(node in self._ids for node in nodes)

    def _access(self, command: DmCommand, node: str, target: str = "") -> Access:
        """Plan a command through every gateway, as the command itself would."""
        asking = Asking(
            command,
            NodeId.from_hex(node),
            self._rows.get(node),
            NodeId.from_hex(target) if target else None,
            self._rows.get(target),
        )
        keys = self._book.public_keys
        gateways = [record for record in self._book.active if record.node_id != node]
        if not gateways:
            return todo.Access(blocked_by=(RefusalCode.GATEWAY_NOT_IN_DATABASE.value,))
        inputs = command_inputs(
            self._cache_dir,
            self._template.lora,
            asking,
            gateway=gateways[0].node,
            gateway_record=gateways[0],
            public_keys=keys,
            learned=self._learned,
            now=self._now,
        )
        plans = [
            plan_dm(dataclasses.replace(inputs, gateway=gateway_facts(record.node, record, keys)))
            for record in gateways
        ]
        allowed = [plan for plan in plans if not plan.refusals]
        if allowed:
            codes = {note.code for plan in allowed for note in plan.notes}
            names = tuple(plan.gateway.removeprefix("!") for plan in allowed)
            return todo.Access(names, is_doubtful=DmNoteCode.TARGET_NOT_LISTED in codes)
        nearest = min(plans, key=lambda plan: len(plan.refusals))
        return todo.Access(blocked_by=tuple(finding.code.value for finding in nearest.refusals))

    def _unreadable(self) -> Iterator[Todo]:
        if read_journal(self._cache_dir) is None:
            yield todo.journal_unreadable(str(self._cache_dir / JOURNAL_FILENAME))
        if read_installs(self._cache_dir) is None:
            yield todo.install_notes_unreadable(str(self._cache_dir / INSTALLS_FILENAME))

    def _version_of(self, node: str) -> str:
        """Return what a node runs, by the newer of its row and its own answers; ``""`` if unknown.

        Every advice to send or install an image goes by this, never by what a note says of the
        time when it was written.
        """
        return self._known_to_run(node).version

    def _known_to_run(self, node: str) -> KnownVersion:
        if node not in self._runs:
            row = self._rows.get(node)
            recorded, updated = ("", None) if row is None else _on_record(row, self._learned)
            replies = self._of(NodeId.from_hex(node))
            self._runs[node] = running_version(
                replies, recorded, updated, is_hub=row is not None and row.lora_ota is LoraOta.HUB
            )
        return self._runs[node]

    def _unclear_image(self, node: str) -> KnownVersion | None:
        """Return the image a node may run instead of the older version it is known to run."""
        runs = self._known_to_run(node)
        image = runs.disputed_by
        if image is None or compare_versions(image.version, runs.version) is VersionOrder.OLDER:
            return None
        return None if self._is_confirmed_after(node, runs.version, image) else image

    def _is_confirmed_after(self, node: str, version: str, image: KnownVersion) -> bool:
        """Whether a website said later than the node named the image that it runs a version."""
        said = self._agreed.get((node, "firmware_version"))
        return (
            said is not None
            and said.value == version
            and said.at is not None
            and said.at.timestamp() > (image.at or 0.0)
        )

    def _unclear(self, record: NodeRecord) -> Iterator[Todo]:
        image = self._unclear_image(record.node_id)
        if image is not None:
            runs, ago = self._version_of(record.node_id), self._ago(image.at or 0.0)
            access = self._access(DmCommand.VER, record.node_id)
            yield todo.image_in_doubt(record.node_id, runs, image.version, ago, access)

    def _has_nothing_newer(self, source: NodeRecord, target: str) -> bool:
        """Whether the image a node would send is known to be no newer than what another runs."""
        return _is_at_least(self._version_of(target), self._held_by(source.node_id).version)

    def _held_by(self, node: str) -> KnownVersion:
        """Return the image a node of the database would send."""
        if node not in self._holds:
            replies = self._of(NodeId.from_hex(node))
            self._holds[node] = held_version(replies, *_on_record(self._rows[node], self._learned))
        return self._holds[node]

    def _transfers(self) -> Iterator[Todo]:
        notes = read_seeds(self._cache_dir)
        if notes is None:
            yield todo.notes_unreadable()
            return
        ended = with_finishes(self._cache_dir, notes)
        for note in ended:
            node, target = note.node.removeprefix("!"), note.target.removeprefix("!")
            if not self._in_scope(node, target):
                continue
            if note.finished_at is None:
                yield self._running(note, node, target)
            elif (item := self._over(note, node, target)) is not None:
                yield item

    def _running(self, note: SeedNote, node: str, target: str) -> Todo:
        is_busy = note.state == SeedState.BUSY
        both = transfer_of(self._cache_dir, note, now=self._now)
        sender = None if is_busy else both.sender
        facts = todo.Running(node, target, self._ago(note.asked_at), is_busy)
        if (holds := both.receiver) is not None and holds.total and not both.is_other_image:
            received = todo.Received(
                self._ago(holds.at), holds.state, holds.done, holds.total, holds.estimate
            )
            facts = dataclasses.replace(facts, received=received)
        if sender is not None:
            facts = dataclasses.replace(
                facts,
                answer_age=self._ago(sender.at),
                state=sender.state,
                done=sender.done,
                total=sender.total,
                estimate=sender.estimate,
            )
        return todo.transfer_running(facts, self._access(DmCommand.OTA, node))

    def _over(self, note: SeedNote, node: str, target: str) -> Todo | None:
        """What follows a transfer that ended, unless the receiver was seen to since."""
        receiver, ended = NodeId.from_hex(target), note.finished_at or 0.0
        if is_installed(self._cache_dir, receiver, note.version, since=ended):
            return None
        if any(reply.stored_at.timestamp() > ended for reply in self._answers(receiver)):
            return None  # what it said itself is looked at, not what its sender said of it
        runs = self._version_of(target)
        if _is_at_least(runs, note.version) or (
            not note.received and note.state in _NOT_OFFERED_AGAIN
        ):
            return None
        if note.received or note.state == SeedState.SENT:
            row = self._rows.get(target)
            if row is not None and row.management is not ManagementMode.TEMPLATE:
                return None  # it is for its owner to install
            state = SeedState.VERIFIED if note.received else SeedState.SENT
            return todo.transfer_over(node, target, state, self._access(DmCommand.OTA, target))
        return self._retry(note, node, target)

    def _retry(self, note: SeedNote, node: str, target: str) -> Todo | None:
        """Offer a failed transfer again, if the sender runs something newer now."""
        sends, runs = self._version_of(node), self._version_of(target)
        if note.state not in ENDED_STATES or None in map(fork_build_number, (sends, runs)):
            return todo.transfer_unclear(node, target, note.state)
        if self._unclear_image(target) is not None:
            return None  # it is asked what it runs first
        sender = self._rows.get(node)
        if _is_at_least(runs, sends) or (sender and self._has_nothing_newer(sender, target)):
            return None
        access = self._access(DmCommand.SEED, node, target)
        # Another transfer that runs has an item; and with one version recorded for both, what
        # a node runs has to be recorded first.
        if _NOT_NOW & set(access.blocked_by):
            return None
        return todo.transfer_over(node, target, SeedState(note.state), access)

    def _answers(self, node: NodeId) -> list[StoredReply]:
        """Return the replies in which a node says what it runs or holds."""
        return [
            reply
            for reply in self._of(node)
            if {"ota_state", "firmware_version"}
            & parse_reply(reply.command, reply.parts).fields.keys()
        ]

    def _ago(self, at: float) -> float:
        return max(0.0, self._now - at)

    def _install(self, record: NodeRecord) -> Iterator[Todo]:
        """What an image that waits, or an install nobody saw the end of, asks for."""
        if record.management is not ManagementMode.TEMPLATE:
            return  # it is for its owner to install
        node, label = record.node_id, record.node.display
        facts = install_facts(self._cache_dir, record.node)
        noted = max((n.asked_at for n in facts.notes or () if n.node == label), default=None)
        updated = record.last_updated_ts
        if noted is not None:
            told = [reply.stored_at.timestamp() for reply in self._answers(record.node)]
            told += [] if updated is None else [updated.timestamp()]
            if all(at <= noted for at in told):
                ago = self._ago(noted)
                said = self._said_to_install(record.node, noted)
                is_not_ready = said is todo.InstallSaid.NOT_READY
                access = self._access(DmCommand.OTA if is_not_ready else DmCommand.VER, node)
                recent = ago < INSTALL_GAP_SECONDS
                yield todo.install_noted(node, ago, access, is_recent=recent, said=said)
                return
        reply = facts.reply
        if reply is None or reply.stored_at > self._now:
            return
        if _is_at_least(self._version_of(node), reply.version):
            return
        # Judged as of then: whether the answer said that an image waits, not whether it is new.
        then = install_findings(label, label, facts, reply.stored_at)
        codes = {finding.code for finding in then} - {DmRefusalCode.INSTALL_RECENT}
        if any(isinstance(code, DmRefusalCode) for code in codes):
            return
        access = self._access(DmCommand.INSTALL, node)
        if DmRefusalCode.NO_FRESH_OTA_REPLY in access.blocked_by:
            age = self._ago(reply.stored_at)
            may_ask = self._access(DmCommand.OTA, node)
            yield todo.image_may_wait(node, reply.version, age, may_ask)
        else:
            yield todo.image_waits(node, reply.version, access)

    def _said_to_install(self, node: NodeId, since: float) -> todo.InstallSaid:
        """Return what a node last answered to an install, by the replies stored since then."""
        for reply in reversed(self._of(node)):
            parsed = parse_reply(reply.command, reply.parts)
            if reply.stored_at.timestamp() < since:
                break
            if (parsed.parser or "").startswith(f"{DmCommand.INSTALL}/"):
                answer = ActAnswer(str(parsed.fields["answer"]))
                return _INSTALL_SAID.get(answer, todo.InstallSaid.NOTHING)
        return todo.InstallSaid.NOTHING

    def _critical(self) -> Iterator[Todo]:
        """The critical nodes that are late, and those of which only old data is stored."""
        unlooked: list[tuple[str, float | None]] = []
        for record in self._chosen:
            if self._scope.watch_of(record) is not Watch.CRITICAL:
                continue
            node, history = record.node_id, self._histories.load(record.node)
            thresholds = self._thresholds(record, history)
            heard = [at for at in (history.last_heard,) if at is not None and at <= self._now]
            heard += [reply.stored_at.timestamp() for reply in self._of(record.node)]
            age = self._ago(max(heard)) if heard else None
            state = classify_age(None if age is None else timedelta(seconds=age), thresholds)
            if state is not Availability.ONLINE:
                asked = history.fetched_at
                limit = thresholds.stale_after.total_seconds()
                if asked is None or self._ago(asked) > limit:
                    unlooked.append((node, age))
                else:
                    yield todo.critical_unheard(node, age, self._may_ask(record))
            holds = node_progress(self._cache_dir, record.node, now=self._now).holds
            if holds is not None and holds.state == "failed":
                yield todo.critical_image_failed(node, self._ago(holds.at))
        if unlooked:
            ages = [age for _, age in unlooked if age is not None]
            oldest = max(ages) if len(ages) == len(unlooked) else None
            nodes = [node for node, _ in unlooked]
            yield todo.critical_unlooked(nodes, oldest, has_contact=self._has_contact)

    def _may_ask(self, record: NodeRecord) -> Access | None:
        """Plan ``ver`` for a node of ours with LoRaOTA; another answers no command of mesh."""
        is_ours = record.management is ManagementMode.TEMPLATE
        if not is_ours or lora_ota_support(record.build_env) not in _OTA_BUILDS:
            return None
        return self._access(DmCommand.VER, record.node_id)

    def _thresholds(self, record: NodeRecord, history: NodeHistory) -> Thresholds:
        """Return after what time ``mesh status`` would call the node stale and offline."""
        hours = ((bucket.hour, bucket.receptions) for bucket in history.hours)
        hint = CadenceHint(
            learned=learned_interval(hours, now=self._now),
            configured=self._scope.hints_for(record, self._hints(record))[0],
        )
        return node_thresholds(Thresholds(), resolve_cadence(hint, record.role))

    def _hints(self, record: NodeRecord) -> tuple[timedelta | None, str | None]:
        template = self._template
        if self._fleets is not None and record.fleet in self._fleets.rules:
            # One that does not load leaves the template's own settings, as in mesh status.
            with contextlib.suppress(MeshprovisionError):
                template = self._fleets.template_for(record.fleet, template)
        return template_hints(template)

    def _behind(self, served: set[str]) -> Iterator[Todo]:
        """The one transfer to start next; a node that has or gets an image is left out."""
        records = [
            record.model_copy(update={"firmware_version": self._version_of(record.node_id)})
            for record in self._book.active
        ]
        nodes = report_firmware(records, records).nodes
        targets = [
            node.record
            for node in nodes
            if node.behind
            and node.record.node_id in self._ids - served
            and lora_ota_support(node.record.build_env) is LoraOta.NODE
            and self._unclear_image(node.record.node_id) is None
        ]
        sources = [
            node.record
            for node in nodes
            if node.behind is False and lora_ota_support(node.record.build_env) in _OTA_BUILDS
        ]
        best = self._best_pair(sources, targets)
        if best is None:
            yield from self._no_update(sources, targets)
            return
        if _NOT_NOW & set(best[2].blocked_by):
            return  # while a transfer runs mesh starts none, and it goes by the versions on record
        source, target, access = best
        others = [record.node_id for record in targets if record is not target]
        versions = source.firmware_version, target.firmware_version
        holds = self._held_by(source.node_id).version
        yield todo.node_behind(
            source.node_id, target.node_id, versions, access, others=others, holds=holds
        )

    def _no_update(self, sources: list[NodeRecord], targets: list[NodeRecord]) -> Iterator[Todo]:
        """Say that a node is behind when every possible sender said that its image is no newer."""
        for source in sources:
            build = source.build_env.strip()
            target = next((t for t in targets if t.build_env.strip() == build), None)
            if target is None:
                continue
            node = source.node_id
            if _NOT_NOW & set(self._access(DmCommand.SEED, node, target.node_id).blocked_by):
                return
            holds, updated = self._held_by(node), self._rows[node].last_updated_ts
            at = holds.at or 0.0
            is_outdated = self._ago(at) > OLD_SECONDS or (
                updated is not None and at < updated.timestamp()
            )
            access = self._access(DmCommand.OTA, node) if is_outdated else None
            versions = source.firmware_version, target.firmware_version
            yield todo.image_no_update(
                node, target.node_id, versions, holds.version, self._ago(at), access
            )
            return

    def _best_pair(
        self, sources: list[NodeRecord], targets: list[NodeRecord]
    ) -> tuple[NodeRecord, NodeRecord, Access] | None:
        """Return the first transfer mesh allows and nothing speaks against, else the nearest."""
        found: list[tuple[NodeRecord, NodeRecord, Access]] = []
        for source in sources:
            build = source.build_env.strip()
            fitting = [
                target
                for target in targets
                if target.build_env.strip() == build
                and not self._has_nothing_newer(source, target.node_id)
            ]
            # A node that may not even be asked sends to nobody: one plan says why.
            if fitting and not self._access(DmCommand.OTA, source.node_id).gateways:
                fitting = fitting[:1]
            for target in fitting:
                access = self._access(DmCommand.SEED, source.node_id, target.node_id)
                if access.gateways and not access.is_doubtful:
                    return source, target, access
                found.append((source, target, access))
        return min(
            found, key=lambda pair: (not pair[2].gateways, len(pair[2].blocked_by)), default=None
        )

    def _unrecorded(self, record: NodeRecord) -> Iterator[Todo]:
        known = known_by_column(self._learned, record.node_id)
        found = decide_stored(record, self._of(record.node), now=self._now, known=known)
        if found.changes:
            key = self._book.public_keys.get(record.public_key_ref, b"")
            yield todo.answer_not_recorded(
                record.node_id,
                self._now - found.replies[-1].stored_at.timestamp(),
                [(change.column, change.after) for change in found.changes],
                newer=next((change.before for change in found.changes if change.is_older), ""),
                is_unproven=any(is_unproven(reply, key) for reply in found.replies),
                is_partly_read=any(
                    parse_reply(reply.command, reply.parts).unparsed for reply in found.replies
                ),
            )

    def _left_out(self) -> Iterator[Todo]:
        """What a website said lately and a later answer of the node kept out of its row."""
        for entry in open_differences(self._learned).values():
            is_lately = self._now - entry.at.timestamp() <= _LEFT_OUT_SECONDS
            if entry.reason is not Skip.DIRECT_IS_NEWER or entry.node not in self._ids:
                continue
            if is_lately and self._rows[entry.node].to_row()[entry.column] == entry.before:
                ago = max(0.0, self._now - entry.observed_at.timestamp())
                yield todo.value_left_out(
                    entry.node, entry.column, entry.before, entry.after, entry.source, ago
                )

    def _gaps(self) -> Iterator[Todo]:
        """Nodes nobody sorted yet, unless they are grouped by nothing at all."""
        loose = [r for r in self._chosen if not r.fleet and not r.watch]
        ours = [r.node_id for r in loose if r.management is ManagementMode.TEMPLATE]
        observed = [r.node_id for r in loose if r.management is not ManagementMode.TEMPLATE]
        rules = {} if self._fleets is None else self._fleets.rules
        managed = [name for name, rule in rules.items() if rule.manage]
        if ours and managed:
            yield todo.fleet_gap(ours, managed)
        if observed and rules:
            yield todo.fleet_gap(observed, list(rules))
        elif observed:
            yield todo.watch_gap(observed)
