"""What to do now, over the whole setup: the items of ``mesh next`` and their order.

One function per situation. Each takes plain facts that :mod:`meshprovision.cli.todo_facts`
read from what is stored, and returns a :class:`Todo`: why, and the exact next command. Whether
a node may be asked over the radio is not judged here: an :class:`Access` says what the plan of
that very command came to. Where it was refused, the item names a command that is not.

Pure: no I/O and no clock.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from meshprovision.dm.estimate import (
    Basis,
    Estimate,
    ask_again_text,
    percent,
    span_text,
    speed_text,
)
from meshprovision.dm.seed_lines import SeedState
from meshprovision.hints import (
    FLEET,
    GATEWAY,
    StaleNode,
    after_db_verify,
    after_stale,
    mesh_line,
    named,
)
from meshprovision.hints_dm import OtaState, Route, after_ota, after_seed_result

__all__ = [
    "MAX_SHOWN",
    "Access",
    "InstallSaid",
    "Kind",
    "Received",
    "Running",
    "Todo",
    "admin_keys_missing",
    "contact_unusable",
    "critical_image_failed",
    "critical_unheard",
    "critical_unlooked",
    "database_not_compared",
    "db_problems",
    "files_missing",
    "first_node",
    "fleet_gap",
    "follow_up",
    "image_may_wait",
    "image_no_update",
    "image_waits",
    "in_order",
    "install_noted",
    "install_notes_unreadable",
    "journal_unreadable",
    "node_behind",
    "not_loaded",
    "notes_unreadable",
    "shown",
    "transfer_over",
    "transfer_running",
    "transfer_unclear",
    "value_left_out",
    "watch_gap",
]

MAX_SHOWN: Final[int] = 7
"""How many items are listed without ``--all``."""

_QUESTION: Final[str] = "mesh dm ask "
_STATE_LENGTH: Final[int] = 40
"""How much of a state mesh does not know is quoted."""


class Kind(StrEnum):
    """What an item is about; the ``kind`` of ``--json``. The most urgent comes first."""

    SETUP = "setup"
    TRANSFER = "transfer"
    INSTALL = "install"
    CRITICAL = "critical"
    FIRMWARE = "firmware"
    FLEET = "fleet"
    ADMIN_KEY = "admin_key"
    DATABASE = "database"


@dataclass(frozen=True, slots=True)
class Todo:
    """One thing to do.

    Attributes:
        kind: What it is about.
        text: Why, in a sentence or two without a line break.
        command: The command line, ready to copy; ``""`` for a step outside mesh.
        node: The hex digits of the node it is about, or ``""``.
        target: Those of the node that receives an image, or ``""``.
        blocked_by: The codes by which mesh refuses, for now, to ask over the radio what
            the item is really after. ``command`` is then one that it does not refuse.
    """

    kind: Kind
    text: str
    command: str = ""
    node: str = ""
    target: str = ""
    blocked_by: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Access:
    """What the plan of one radio command came to, over every gateway in the database.

    Attributes:
        gateways: The nodes through which mesh would allow it, by hex digits.
        blocked_by: Without any, the codes of the refusals that are in the way.
        is_doubtful: Whether it is allowed, but the node's own list of neighbours lacks the target.
    """

    gateways: tuple[str, ...] = ()
    blocked_by: tuple[str, ...] = ()
    is_doubtful: bool = False


def in_order(items: Iterable[Todo]) -> tuple[Todo, ...]:
    """Sort by urgency, and list one question to a node once, by its most urgent item.

    Any other command two items share, such as one that shows what is stored, stays with both:
    they say different things.

    Args:
        items: The items; those of one kind stay in the order given.
    """
    order = list(Kind)
    kept: list[Todo] = []
    commands: set[str] = set()
    for item in sorted(items, key=lambda item: order.index(item.kind)):
        if item.command.startswith(_QUESTION) and item.command in commands:
            continue
        commands.add(item.command)
        kept.append(item)
    return tuple(kept)


def shown(items: Sequence[Todo], *, show_all: bool) -> tuple[tuple[Todo, ...], int]:
    """Cut a list short.

    Args:
        items: The items, in order.
        show_all: Whether to list every one.

    Returns:
        The items to list, and how many are left out.
    """
    listed = tuple(items if show_all else items[:MAX_SHOWN])
    return listed, len(items) - len(listed)


def _asks(item: Todo, access: Access, *words: str, instead: str) -> Todo:
    """Give an item its radio command, or the one to run instead where that is refused.

    Args:
        item: The item; its text ends in a colon.
        access: What the plan of the command came to.
        *words: The ``mesh dm`` subcommand and its arguments.
        instead: A command line mesh does not refuse.
    """
    text = item.text.removesuffix(":")
    if not access.gateways:
        why = ", ".join(code.replace("_", " ") for code in access.blocked_by)
        return Todo(
            item.kind,
            f"{text}. But mesh would refuse that now ({why}). What is stored:",
            instead,
            item.node,
            item.target,
            access.blocked_by,
        )
    only = len(access.gateways) == 1
    route = Route(access.gateways[0] if only else GATEWAY)
    command = route.plans(*words)
    choice = "" if only else f" (gateway: {named(access.gateways)})"
    return Todo(item.kind, f"{text}{choice}:", command, item.node, item.target)


# Setup


def files_missing(names: Sequence[str]) -> Todo:
    """Say which first-run files are not there.

    Args:
        names: The files.
    """
    verb = "is" if len(names) == 1 else "are"
    text = f"The setup is not complete: {', '.join(names)} {verb} missing. Create what is missing:"
    return Todo(Kind.SETUP, text, mesh_line("init"))


def not_loaded(what: str, reason: str, *check: str) -> Todo:
    """Say that a file of the setup does not load.

    Args:
        what: The file, in words.
        reason: Why not, by the error itself.
        *check: The subcommand that checks it.
    """
    # A YAML error points at the spot with a line of its own.
    message, _, hint = reason.partition("\nHint: ")
    lines = [line for line in message.splitlines() if line.strip() != "^"]
    summary = " ".join(" ".join(lines).split()).rstrip(".: ")
    if hint:
        summary += f". Hint: {' '.join(hint.split()).rstrip('.')}"
    text = f"{what} does not load: {summary}. Once that is put right, check it:"
    return Todo(Kind.SETUP, text, mesh_line(*check))


def contact_unusable(note: str) -> Todo:
    """Say that the web sources cannot be asked.

    Args:
        note: What is wrong with the contact address.
    """
    text = f"{note} mesh status, mesh health and mesh network need it."
    return Todo(Kind.SETUP, text)


def db_problems(count: int, first: str) -> Todo:
    """Say that the database loads but has errors.

    Args:
        count: How many.
        first: The first of them.
    """
    text = f"The database has {count} problem(s), the first: {first.rstrip('.')}. See them all:"
    return Todo(Kind.SETUP, text, mesh_line("db", "verify"))


def first_node() -> Todo:
    """Say how the empty database gets its first node."""
    plan = after_db_verify((), has_nodes=False)[0]
    text = (
        "The database has no active node yet. `mesh adopt` records a device as it is; to set one "
        f"up by the template instead: {plan.text[0].lower()}{plan.text[1:]}"
    )
    return Todo(Kind.SETUP, text, plan.command)


def journal_unreadable(file: str) -> Todo:
    """Say why mesh refuses every command over the radio.

    Args:
        file: The airtime journal.
    """
    text = (
        f"The airtime journal ({file}) cannot be read, so mesh refuses every command over the "
        "radio. Delete the file once an hour has passed since the last one."
    )
    return Todo(Kind.SETUP, text)


# Transfers


@dataclass(frozen=True, slots=True)
class Received:
    """What the receiver of a transfer said of the image since the transfer was asked for.

    Attributes:
        age: How old that is, in seconds.
        state: The state it names.
        done: The parts it has.
        total: The parts there are.
        estimate: What its answers say of the speed.
    """

    age: float
    state: str
    done: int
    total: int
    estimate: Estimate | None = None

    @property
    def is_whole(self) -> bool:
        """Whether it has the whole image and checked it."""
        return self.state in ("ready", "installed") and 0 < self.total <= self.done


@dataclass(frozen=True, slots=True)
class Running:
    """A transfer mesh noted that is not known to be over.

    Attributes:
        node: The hex digits of the node that sends.
        target: Those of the node that receives.
        asked_ago: How long ago the transfer was asked for, in seconds.
        is_busy: Whether the node answered that it was busy with another one.
        answer_age: How old the newest answer about this transfer is, ``None`` without one.
        state: The state that names.
        done: The parts it counts.
        total: The parts there are.
        estimate: What its answers say of the speed.
        received: What the receiver said, for when the sender said nothing.
    """

    node: str
    target: str
    asked_ago: float
    is_busy: bool = False
    answer_age: float | None = None
    state: str = ""
    done: int = 0
    total: int = 0
    estimate: Estimate | None = None
    received: Received | None = None

    @property
    def is_due(self) -> bool:
        """Whether it is time to ask again, by the estimate."""
        age, found = self.answer_age, self.estimate
        if age is None and self.received is not None:
            age, found = self.received.age, self.received.estimate
        if age is None or found is None or found.basis is Basis.NOT_RUNNING:
            return True
        return age >= found.ask_again_seconds


def transfer_running(facts: Running, access: Access) -> Todo:
    """Say how far a transfer is, and when to ask again.

    Args:
        facts: What is known of it.
        access: Whether the sending node may be asked for ``ota``.
    """
    node, target = facts.node, facts.target
    progress = mesh_line("dm", "progress", node)
    item = Todo(Kind.TRANSFER, "", progress, node, target)
    asked = f"{span_text(facts.asked_ago)} ago"
    if facts.is_busy:
        text = (
            f"{node} was asked {asked} to send its image to {target} and was busy with another. "
            "mesh starts no transfer until it says that none runs. Ask it:"
        )
    elif facts.answer_age is None and (received := facts.received) is not None:
        text = f"{_received_text(target, received)} No answer of {node} says how the transfer is. "
        if not facts.is_due:
            text += f"{ask_again_text(received.estimate, received.age)}. Until then:"
            return Todo(Kind.TRANSFER, text, progress, node, target)
        text += "Ask it:"
    elif facts.answer_age is None:
        text = (
            f"{node} was asked {asked} to send its image to {target}, and no answer stored since "
            "tells of that transfer. Ask how far it is:"
        )
    else:
        text = (
            f"The transfer from {node} to {target} was {facts.state} {span_text(facts.answer_age)} "
            f"ago, with {facts.done} of {facts.total} parts ({percent(facts.done, facts.total)} %)"
            f"{speed_text(facts.estimate)}. "
        )
        if not facts.is_due:
            text += f"{ask_again_text(facts.estimate, facts.answer_age)}. Until then:"
            return Todo(Kind.TRANSFER, text, progress, node, target)
        text += "Ask again:"
    asking = Todo(Kind.TRANSFER, text, "", node, target)
    return _asks(asking, access, "ask", node, "ota", instead=item.command)


def _received_text(target: str, received: Received) -> str:
    said = f"{target} said {span_text(received.age)} ago that it has"
    if received.is_whole:
        return f"{said} the whole image."
    share = percent(received.done, received.total)
    failed = " Its check failed." if received.state == "failed" else ""
    parts = f"{received.done} of {received.total} parts ({share} %)"
    return f"{said} {parts}{speed_text(received.estimate)}.{failed}"


def transfer_unclear(node: str, target: str, state: str) -> Todo:
    """Say that a transfer ended, where mesh cannot tell what should follow.

    Args:
        node: The hex digits of the node that sent.
        target: Those of the node that was to receive.
        state: The state noted, as it stands in the file.
    """
    ended = " ".join(state.split())[:_STATE_LENGTH]
    text = f"The transfer from {node} to {target} ended: {ended}. See what both ends said last:"
    return Todo(Kind.TRANSFER, text, mesh_line("dm", "progress", node), node, target)


def transfer_over(node: str, target: str, state: SeedState, access: Access) -> Todo:
    """Say what follows a transfer that ended.

    Args:
        node: The hex digits of the node that sent.
        target: Those of the node that was to receive.
        state: The state it ended in.
        access: Whether the command of :func:`follow_up` is allowed.
    """
    hint = after_seed_result(node, target, Route(), state)[0]
    item = Todo(Kind.TRANSFER, hint.text, "", node, target)
    words = follow_up(node, target, state)
    return _asks(item, access, *words, instead=mesh_line("dm", "progress", node))


def follow_up(node: str, target: str, state: SeedState) -> tuple[str, ...]:
    """Return the ``mesh dm`` words that follow a transfer that ended.

    Args:
        node: The hex digits of the node that sent.
        target: Those of the node that was to receive.
        state: The state it ended in.
    """
    if state in (SeedState.VERIFIED, SeedState.SENT):
        return ("ask", target, "ota")
    return ("seed", node, target)


def notes_unreadable() -> Todo:
    """Say that no transfer can be started, as nobody knows whether one runs."""
    text = (
        "The notes of transfers cannot be read, so whether one runs is unknown and mesh starts "
        "none. See which file that is:"
    )
    return Todo(Kind.TRANSFER, text, mesh_line("dm", "seed-status"))


# Images that wait


def image_waits(node: str, version: str, access: Access) -> Todo:
    """Say that a node holds a complete image that mesh would let it install now.

    Args:
        node: Its hex digits.
        version: The version of the image.
        access: Whether the install is allowed; it is.
    """
    state = OtaState({"ota_version": version}, can_install=True)
    hint = after_ota(node, Route(), state, names_progress=False)[0]
    item = Todo(Kind.INSTALL, hint.text, "", node)
    return _asks(item, access, "install", node, instead=mesh_line("dm", "show", node))


def image_may_wait(node: str, version: str, age: float, access: Access) -> Todo:
    """Say that a node held a complete image, by an answer an install cannot rely on now.

    Args:
        node: Its hex digits.
        version: The version of the image.
        age: How old the answer is, in seconds.
        access: Whether it may be asked for ``ota``.
    """
    text = (
        f"{node} held all of {version} {span_text(age)} ago, and no install is noted since. An "
        "install needs a new answer. Ask what it holds now:"
    )
    item = Todo(Kind.INSTALL, text, "", node)
    return _asks(item, access, "ask", node, "ota", instead=mesh_line("dm", "show", node))


class InstallSaid(StrEnum):
    """What a node answered to ``!install``, as far as that matters for what to ask next."""

    NOTHING = "nothing"
    INSTALLS = "installs"
    RUNS_IT = "runs_it"
    NOT_READY = "not_ready"


def install_notes_unreadable(file: str) -> Todo:
    """Say why mesh refuses every install.

    Args:
        file: The notes of installs.
    """
    text = (
        f"The notes of installs ({file}) cannot be read, so mesh refuses every install. Delete "
        "the file if none was sent in the last 10 minutes."
    )
    return Todo(Kind.INSTALL, text)


def install_noted(
    node: str,
    ago: float,
    access: Access,
    *,
    is_recent: bool,
    said: InstallSaid = InstallSaid.NOTHING,
) -> Todo:
    """Say that an install was asked for and nobody knows yet how it went.

    Args:
        node: The hex digits of the node.
        ago: How long ago that was, in seconds.
        access: Whether it may be asked for ``ver``, or for ``ota`` when it said that the image
            is not ready.
        is_recent: Whether mesh would still refuse another install.
        said: What it answered.
    """
    lead = f"{node} was asked to install its image {span_text(ago)} ago"
    show = mesh_line("dm", "show", node)
    if said is InstallSaid.NOT_READY:
        text = f"{lead} and answered that the image is not ready. Ask what it holds:"
        return _asks(Todo(Kind.INSTALL, text, "", node), access, "ask", node, "ota", instead=show)
    if said is InstallSaid.RUNS_IT:
        text = f"{lead} and answered that it runs it already. Ask what it runs:"
    else:
        wait = "Give it a few minutes to install and reboot, then ask" if is_recent else "Ask"
        what = (
            " and answered that it installs it"
            if said is InstallSaid.INSTALLS
            else ", and no answer stored since says what it runs"
        )
        text = f"{lead}{what}. {wait} what it runs:"
    return _asks(Todo(Kind.INSTALL, text, "", node), access, "ask", node, "ver", instead=show)


# Critical nodes


def critical_unlooked(nodes: Sequence[str], oldest: float | None, *, has_contact: bool) -> Todo:
    """Say that what is stored of nodes watched as critical is old.

    Args:
        nodes: Their hex digits, at least one.
        oldest: How long ago the one heard longest ago was, in seconds; ``None`` when nothing
            says so for one of them.
        has_contact: Whether the web sources can be asked.
    """
    one = len(nodes) == 1
    if oldest is None:
        when = "it was" if one else "at least one of them was"
        last = f"nothing stored says when {when} last heard"
    else:
        when = "it was last heard" if one else "the longest silent was last heard"
        last = f"{when} {span_text(oldest)} ago, by what is stored"
    lead = f"{named(nodes)} {'is' if one else 'are'} watched as critical, and {last}."
    if not has_contact:
        command = mesh_line("health", *nodes, "--no-fetch")
        return Todo(Kind.CRITICAL, f"{lead} See the stored history:", command, _only(nodes))
    text = f"{lead} Look it up:"
    return Todo(Kind.CRITICAL, text, mesh_line("health", *nodes), _only(nodes))


def critical_unheard(node: str, age: float | None, access: Access | None) -> Todo:
    """Say that a node watched as critical was looked up lately and is late.

    Args:
        node: Its hex digits.
        age: How long ago it was heard, in seconds, ``None`` when nothing says.
        access: Whether it may be asked for ``ver``; ``None`` for a node that is not ours or
            answers no command.
    """
    last = "never heard" if age is None else f"last heard {span_text(age)} ago"
    text = f"{node} is watched as critical, and mesh health looked lately: {last}."
    if access is None:
        hint = after_stale((StaleNode(node, answers_commands=False),), from_status=False)[0]
        return Todo(Kind.CRITICAL, f"{text} If it is off on purpose:", hint.command, node)
    item = Todo(Kind.CRITICAL, f"{text} Ask it over the radio:", "", node)
    stored = mesh_line("health", node, "--no-fetch")
    return _asks(item, access, "ask", node, "ver", instead=stored)


def critical_image_failed(node: str, age: float) -> Todo:
    """Say that the image a critical node received is no good.

    Args:
        node: Its hex digits.
        age: How old its answer is, in seconds.
    """
    text = (
        f"{node} is watched as critical, and said {span_text(age)} ago that the image it received "
        "did not pass its check. It still runs what it ran. See its answers:"
    )
    return Todo(Kind.CRITICAL, text, mesh_line("dm", "show", node), node)


# Firmware


def node_behind(
    source: str,
    target: str,
    versions: tuple[str, str],
    access: Access,
    *,
    others: Sequence[str],
    holds: str = "",
) -> Todo:
    """Say that a node could get newer firmware from another.

    Args:
        source: The hex digits of the node that runs it.
        target: Those of the node behind.
        versions: What each of them runs.
        access: Whether the transfer is allowed.
        others: The other nodes that are behind; mesh allows one transfer at a time.
        holds: The version of the image the source would send, if that is known.
    """
    image = f" and holds the image {holds}" if holds and holds != versions[0] else ""
    more = f" Also behind: {named(others)}, one at a time." if others else ""
    text = (
        f"{target} runs {versions[1]}, and {source} has the same build and runs {versions[0]}"
        f"{image}.{more} If the two are direct neighbours, see whether it may send its image:"
    )
    item = Todo(Kind.FIRMWARE, text, "", source, target)
    firmware = mesh_line("fleet", "firmware")
    return _asks(item, access, "seed", source, target, instead=firmware)


def image_no_update(
    source: str,
    target: str,
    versions: tuple[str, str],
    holds: str,
    age: float,
    access: Access | None,
) -> Todo:
    """Say that a node is behind, but the one that could send to it holds no newer image.

    Args:
        source: The hex digits of the node that runs something newer.
        target: Those of the node behind.
        versions: What each of them runs.
        holds: The version of the image the source said it holds.
        age: How old that answer is, in seconds.
        access: Whether the source may be asked for ``ota``; ``None`` when its answer is new
            enough to go by.
    """
    text = (
        f"{target} runs {versions[1]}, and {source} has the same build and runs {versions[0]}, "
        f"but said {span_text(age)} ago that it holds {holds}, which is no update for {target}."
    )
    if access is None:
        command = mesh_line("fleet", "firmware")
        return Todo(Kind.FIRMWARE, f"{text} See what runs where:", command, source, target)
    item = Todo(Kind.FIRMWARE, f"{text} Ask what it holds now:", "", source, target)
    return _asks(item, access, "ask", source, "ota", instead=mesh_line("dm", "show", source))


def answer_not_recorded(
    node: str,
    ago: float,
    stated: Sequence[tuple[str, str]],
    *,
    newer: str = "",
    is_unproven: bool = False,
    is_partly_read: bool = False,
) -> Todo:
    """Say that a node answered something else about its firmware than the database has.

    Writing the answer there is advised only when nothing speaks against it; otherwise that is
    said, and the command named only shows what it would change.

    Args:
        node: Its hex digits.
        ago: How long ago it answered, in seconds.
        stated: The columns that differ, each with what it answered.
        newer: The recorded firmware version, when it is newer than the one answered.
        is_unproven: Whether nothing shows that the node sent the answer.
        is_partly_read: Whether mesh cannot read all of the answer.
    """
    said = named([f"{column} {value}" for column, value in stated])
    against = [
        *([f"the database has the newer {newer}"] if newer else []),
        *([f"nothing proves that {node} sent it (no key is recorded)"] if is_unproven else []),
        *(["mesh cannot read all of it"] if is_partly_read else []),
    ]
    text = f"{node} answered {span_text(ago)} ago: {said}. "
    if not against:
        text += (
            "The database has something else. Write the answer there, without the radio; "
            "--dry-run shows it first:"
        )
        return Todo(Kind.FIRMWARE, text, mesh_line("dm", "record", node), node)
    text += (
        f"That is not in the database, but {', and '.join(against)}. Look at what it would "
        "change, and leave out --dry-run only if the answer is right:"
    )
    return Todo(Kind.FIRMWARE, text, mesh_line("dm", "record", node, "--dry-run"), node)


def image_in_doubt(node: str, runs: str, image: str, ago: float, access: Access) -> Todo:
    """Say that a node may run the image it calls installed, or still what is on record.

    Args:
        node: Its hex digits.
        runs: The version it is known to run.
        image: The version of the image.
        ago: How long ago it answered, in seconds.
        access: Whether it may be asked for ``ver``.
    """
    text = (
        f"{node} answered {span_text(ago)} ago that it holds {image} as installed, but by the "
        f"database or its last answer to ver it runs {runs}. Ask what it runs:"
    )
    item = Todo(Kind.FIRMWARE, text, "", node)
    return _asks(item, access, "ask", node, "ver", instead=mesh_line("dm", "show", node))


def value_left_out(
    node: str, column: str, recorded: str, seen: str, source: str, ago: float
) -> Todo:
    """Say that a website gives another value than the database, which the node confirmed later.

    Args:
        node: Its hex digits.
        column: The column.
        recorded: What the database has.
        seen: What the website says.
        source: The website.
        ago: How long ago that was so, in seconds.
    """
    return Todo(
        Kind.FIRMWARE,
        f"{source} has {column} {seen} for {node}, from {span_text(ago)} ago. The node itself "
        f"answered later, so the database keeps {recorded or 'an empty cell'}. There is nothing "
        "to do unless you changed the node since. All such differences:",
        mesh_line("db", "learned", "--differs"),
        node,
    )


# The database


def database_not_compared(age: float) -> Todo:
    """Say that nothing told lately whether the rows are still right.

    Args:
        age: How long ago something last did, in seconds.
    """
    return Todo(
        Kind.DATABASE,
        f"Nothing was compared with the database for {span_text(age)}: no website, no answer of "
        "a node, no connected device. See what a node you connect, such as the gateway, has "
        "heard of the others; that sends nothing:",
        mesh_line("db", "scan"),
    )


# Fleets and admin keys


def fleet_gap(nodes: Sequence[str], fleets: Sequence[str]) -> Todo:
    """Say that nodes are in no fleet, where there are fleets to put them in.

    Args:
        nodes: Their hex digits.
        fleets: The fleets they could be put in, at least one.
    """
    verb = "is" if len(nodes) == 1 else "are"
    text = (
        f"{named(nodes)} {verb} in no fleet and {'has' if len(nodes) == 1 else 'have'} no watch "
        f"level. Put {'it' if len(nodes) == 1 else 'them'} in one ({named(fleets)}):"
    )
    fleet = fleets[0] if len(fleets) == 1 else FLEET
    return Todo(Kind.FLEET, text, mesh_line("fleet", "set", *nodes, "--fleet", fleet), _only(nodes))


def watch_gap(nodes: Sequence[str]) -> Todo:
    """Say that observed nodes, such as a friend's, are watched like one's own.

    Args:
        nodes: Their hex digits.
    """
    one = len(nodes) == 1
    are, have, when = ("is", "has", "it is") if one else ("are", "have", "one of them is")
    text = (
        f"{named(nodes)} {are} only observed and {have} neither a fleet nor a watch level, so "
        f"mesh status exits 7 when {when} offline. If that is not yours to look after:"
    )
    return Todo(
        Kind.FLEET, text, mesh_line("fleet", "set", *nodes, "--watch", "quiet"), _only(nodes)
    )


def _only(nodes: Sequence[str]) -> str:
    return nodes[0] if len(nodes) == 1 else ""


def admin_keys_missing(labels: Sequence[str]) -> Todo:
    """Say that admins of the template have no key in the database.

    Args:
        labels: The labels, at least one.
    """
    hint = after_db_verify(labels, has_nodes=False)[0]
    return Todo(Kind.ADMIN_KEY, hint.text, hint.command)
