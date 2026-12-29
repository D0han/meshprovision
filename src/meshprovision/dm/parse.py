"""Read the replies to the fork's admin commands, as far as their format is known.

The formats are documented nowhere and may change with any nightly build.
So there is one small recogniser per format that was really captured, each
with an id (``ver/1``), the versions it was seen on, and at least one
captured reply, anonymised, in ``tests/unit/dm_replies``. A changed format
gets a new recogniser (``ver/2``); the old one stays, for the old replies.

A line is read only when the whole of it has the known form. Every other
line is returned as it came, in :attr:`ParsedReply.unparsed`: text nobody
has seen before is a normal result, never an error and never a guess.

The states of an image in ``ota/1`` and the answers about transfers and installs (their lines
are in :mod:`meshprovision.dm.seed_lines`) are complete by the source of the fork, so they
include some that no node was seen to send. The states of a transfer were not in that source.

Pure: the standard library, that module and :mod:`meshprovision.firmware` only.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from meshprovision.dm.seed_lines import (
    ActAnswer,
    read_install_answer,
    read_seed_answer,
    read_seed_result,
    read_stop_answer,
    read_transfer,
)
from meshprovision.firmware import bootloader_version_text, build_env_text, fork_build_time

__all__ = [
    "NEIGHBOR_RE",
    "RECOGNISERS",
    "SEED_RESULT_PARSER",
    "DmCommand",
    "ParsedReply",
    "Recogniser",
    "device_facts",
    "missing_pages",
    "parse_reply",
]


class DmCommand(StrEnum):
    """An admin command whose replies are kept; sent with a leading ``!``."""

    VER = "ver"
    HELP = "help"
    OTA = "ota"
    DIRECTS = "directs"
    SEED = "seed"
    SEED_STOP = "seed-stop"
    INSTALL = "install"

    @property
    def text(self) -> str:
        """The message it is sent as; ``!seed`` is followed by the id of the receiver."""
        return "!seed stop" if self is DmCommand.SEED_STOP else f"!{self.value}"


@dataclass(frozen=True, slots=True)
class ParsedReply:
    """What a reply says, as far as its format is known.

    Attributes:
        parser: The id of the recogniser that read it, ``None`` when none
            knows the format.
        fields: What it read, all JSON values. A field the reply does not
            have is missing.
        unparsed: The lines it did not read, in order, without the blank
            ones. All of them when ``parser`` is ``None``.
    """

    parser: str | None = None
    fields: Mapping[str, object] = field(default_factory=dict)
    unparsed: tuple[str, ...] = ()

    def to_json_dict(self) -> dict[str, object]:
        """Render the result for ``--json``.

        Returns:
            ``parser``, ``fields`` and ``unparsed``.
        """
        return {
            "parser": self.parser,
            "fields": dict(self.fields),
            "unparsed": list(self.unparsed),
        }


_Fields = dict[str, object]
_Read = tuple[_Fields, tuple[str, ...]]
"""The fields, and the lines not read."""

_LineReader = Callable[[str], _Fields | None]
"""Reads one line of one kind; ``None`` when it is not such a line."""


@dataclass(frozen=True, slots=True)
class Recogniser:
    """Reads one known format of one command's reply.

    Attributes:
        id: ``<command>/<number>``.
        command: The command it reads the replies of; ``None`` for a message a node sends
            without having been asked, which can come after any command.
        seen_on: The firmware versions the format was captured from.
        read: Reads the lines; ``None`` when they are not this format.
    """

    id: str
    command: DmCommand | None
    seen_on: tuple[str, ...]
    read: Callable[[tuple[str, ...]], _Read | None]


_LINE_BREAK_RE: Final[re.Pattern[str]] = re.compile(r"\r\n|\n|\r")

_FORK_VERSION: Final[str] = r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{10}"
"""Bounded: the version is recorded, and code that reads it back turns it into numbers."""

_BOOTLOADER_RE: Final[re.Pattern[str]] = re.compile(
    r"BL ([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}) \(0x([0-9a-f]{6})\) @(0x[0-9a-f]{1,8})"
)
_SOFTDEVICE_RE: Final[re.Pattern[str]] = re.compile(
    r"SD FWID (0x[0-9a-f]{4}) v([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})"
)
_FIRMWARE_RE: Final[re.Pattern[str]] = re.compile(
    rf"FW ({_FORK_VERSION}) @([0-9a-f]{{7,40}}) (\S+)"
)
_UPTIME_RE: Final[re.Pattern[str]] = re.compile(
    r"up ([0-9]{1,5})d ([01][0-9]|2[0-3])h([0-5][0-9])m, reset (\S.*)"
)
_OTA_RE: Final[re.Pattern[str]] = re.compile(
    rf"OTA (none|rx|verify|ready|failed|installed) ({_FORK_VERSION}) "
    r"([0-9]{1,6})/([0-9]{1,6})( seed)?"
)
_OTA_NONE: Final[str] = "OTA none"
"""The whole line of a node that never held an image."""

_NODE_PHASE_RE: Final[re.Pattern[str]] = re.compile(
    r"node (idle|receiving|verifying|ready|failed|installing)"
)
_RESUMES_RE: Final[re.Pattern[str]] = re.compile(
    r"resumes: seed ([0-9]{1,6}) \(nodeinfo ([0-9]{1,6})\), rx ([0-9]{1,6}); "
    r"keys restored ([0-9]{1,6})"
)
_DUTY_RE: Final[re.Pattern[str]] = re.compile(r"!seed duty ([0-9]{1,3}\.[0-9])%")
_PAGE_RE: Final[re.Pattern[str]] = re.compile(
    r"DIR ([0-9]{1,3})/([0-9]{1,3}) n=([0-9]{1,4})(?: ([!-~]{1,16}))?"
)
"""The heading of a page. ``clk?`` was seen as the last word, which is kept as written."""

_AGE_UNKNOWN: Final[str] = "?"
NEIGHBOR_RE: Final[re.Pattern[str]] = re.compile(
    r"!([0-9a-f]{8}) (.{1,4}) (-?[0-9]{1,3}\.[0-9]) ([0-9]{1,5}[mh]|\?)"
)
"""A neighbour of ``!directs``: id, short name (at most 4 bytes), SNR, age or ``?``."""

_COMMANDS_RE: Final[re.Pattern[str]] = re.compile(
    r"(![a-z_]+(?:\|![a-z_]+)*)(?: (?:\[page\]|ID|help))?"
)
_MIN_HELP_LINES: Final[int] = 2
"""One command on a line of its own is as likely a person's text as a list."""


def _bootloader(line: str) -> _Fields | None:
    match = _BOOTLOADER_RE.fullmatch(line)
    # The version is there twice; two that differ are not the format we know.
    if match is None or bootloader_version_text(int(match[2], 16)) != match[1]:
        return None
    return {"bootloader_version": match[1], "bootloader_address": match[3]}


def _softdevice(line: str) -> _Fields | None:
    match = _SOFTDEVICE_RE.fullmatch(line)
    return None if match is None else {"softdevice_fwid": match[1], "softdevice_version": match[2]}


def _firmware(line: str) -> _Fields | None:
    match = _FIRMWARE_RE.fullmatch(line)
    if match is None or fork_build_time(match[1]) is None or not build_env_text(match[3]):
        return None
    return {"firmware_version": match[1], "commit": match[2], "build_env": match[3]}


def _uptime(line: str) -> _Fields | None:
    match = _UPTIME_RE.fullmatch(line)
    if match is None:
        return None
    minutes = (int(match[1]) * 24 + int(match[2])) * 60 + int(match[3])
    return {"uptime_minutes": minutes, "reset_reason": match[4]}


def _ota_copy(line: str) -> _Fields | None:
    if line == _OTA_NONE:
        return {"ota_state": "none"}
    match = _OTA_RE.fullmatch(line)
    if match is None or fork_build_time(match[2]) is None:
        return None
    done, total = int(match[3]), int(match[4])
    if not 0 < total >= done:
        return None
    return {
        "ota_state": match[1],
        "ota_version": match[2],
        "ota_done": done,
        "ota_total": total,
        "ota_seedable": match[5] is not None,
    }


def _node_phase(line: str) -> _Fields | None:
    match = _NODE_PHASE_RE.fullmatch(line)
    return None if match is None else {"node_phase": match[1]}


def _resumes(line: str) -> _Fields | None:
    match = _RESUMES_RE.fullmatch(line)
    if match is None:
        return None
    names = ("resumes_seed", "resumes_nodeinfo", "resumes_rx", "keys_restored")
    return {name: int(value) for name, value in zip(names, match.groups(), strict=True)}


def _seed_duty(line: str) -> _Fields | None:
    match = _DUTY_RE.fullmatch(line)
    return None if match is None else {"seed_duty_percent": float(match[1])}


def _read_kinds(lines: tuple[str, ...], readers: Sequence[_LineReader]) -> _Read | None:
    """Read lines that each are of one of some kinds, each kind at most once.

    Returns:
        ``None`` when a kind comes twice: that is more than one reply, and
        which of the two holds is not for us to choose.
    """
    fields: _Fields = {}
    unparsed = []
    for line in lines:
        found = next((read for reader in readers if (read := reader(line)) is not None), None)
        if found is None:
            unparsed.append(line)
        elif fields.keys() & found.keys():
            return None
        else:
            fields |= found
    return fields, tuple(unparsed)


def _read_ver(lines: tuple[str, ...]) -> _Read | None:
    read = _read_kinds(lines, (_bootloader, _softdevice, _firmware, _uptime, _ota_copy))
    return read if read is not None and "firmware_version" in read[0] else None


def _read_ota(lines: tuple[str, ...]) -> _Read | None:
    read = _read_kinds(lines, (_ota_copy, read_transfer, _node_phase, _resumes, _seed_duty))
    # "node ready" alone is as likely a person's text.
    return read if read is not None and read[0].keys() - {"node_phase"} else None


def _one_line(reader: _LineReader) -> Callable[[tuple[str, ...]], _Read | None]:
    """Read replies of a single line of a known form; the same line again says nothing new."""

    def read(lines: tuple[str, ...]) -> _Read | None:
        found = [(line, fields) for line in dict.fromkeys(lines) if (fields := reader(line))]
        if len(found) != 1:
            return None
        [(known, fields)] = found
        return fields, tuple(line for line in lines if line != known)

    return read


def _read_help(lines: tuple[str, ...]) -> _Read | None:
    commands: list[str] = []
    unparsed = []
    for line in lines:
        match = _COMMANDS_RE.fullmatch(line)
        # "!help" alone is the question, pasted with its answer.
        if match is None or line == f"!{DmCommand.HELP}":
            unparsed.append(line)
        else:
            commands.extend(name.removeprefix("!") for name in match[1].split("|"))
    if len(lines) - len(unparsed) < _MIN_HELP_LINES:
        return None
    return {"commands": commands}, tuple(unparsed)


def _neighbor(match: re.Match[str]) -> _Fields:
    return {
        "node_id": match[1],
        "short_name": match[2],
        "snr": float(match[3]),
        "age": None if match[4] == _AGE_UNKNOWN else match[4],
    }


def _read_directs(lines: tuple[str, ...]) -> _Read | None:
    pages: dict[int, list[_Fields]] = {}
    totals: set[tuple[int, int]] = set()
    tokens: dict[int, str] = {}
    current: list[_Fields] | None = None
    unparsed = []
    for line in lines:
        if (heading := _PAGE_RE.fullmatch(line)) is not None:
            page = int(heading[1])
            if page in pages:
                return None
            current = pages[page] = []
            totals.add((int(heading[2]), int(heading[3])))
            if heading[4] is not None:
                tokens[page] = heading[4]
        elif current is not None and (match := NEIGHBOR_RE.fullmatch(line)) is not None:
            current.append(_neighbor(match))
        else:
            unparsed.append(line)
    if len(totals) != 1:
        return None
    [(total, count)] = totals
    received = sorted(pages)
    if received[0] < 1 or received[-1] > total:
        return None
    neighbors = [neighbor for page in received for neighbor in pages[page]]
    fields: _Fields = {
        "pages": total,
        "pages_received": received,
        "neighbor_count": count,
        "complete": len(received) == total and len(neighbors) == count,
        "neighbors": neighbors,
    }
    if tokens:
        # Once each, in page order: nothing says that every page has the same.
        fields["header_tokens"] = list(dict.fromkeys(tokens[page] for page in sorted(tokens)))
    return fields, tuple(unparsed)


_CAPTURED_ON: Final[tuple[str, ...]] = ("2.8.4.2612262108",)
_CAPTURED_LATER_TOO: Final[tuple[str, ...]] = (*_CAPTURED_ON, "2.8.4.2612281054")

_FROM_SOURCE: Final[tuple[str, ...]] = ("dc1a0f4",)
"""Read in the fork's source at this commit; some of the answers were captured too."""

SEED_RESULT_PARSER: Final[str] = "seed-result/1"
"""The id of the recogniser of what a node writes by itself when a transfer has ended."""

_VER_1: Final = Recogniser("ver/1", DmCommand.VER, _CAPTURED_LATER_TOO, _read_ver)
_DIRECTS_1: Final = Recogniser("directs/1", DmCommand.DIRECTS, _CAPTURED_LATER_TOO, _read_directs)

RECOGNISERS: Final[tuple[Recogniser, ...]] = (
    _VER_1,
    Recogniser("ota/1", DmCommand.OTA, _CAPTURED_LATER_TOO, _read_ota),
    _DIRECTS_1,
    Recogniser("help/1", DmCommand.HELP, _CAPTURED_ON, _read_help),
    Recogniser("seed/1", DmCommand.SEED, _FROM_SOURCE, _one_line(read_seed_answer)),
    Recogniser("seed-stop/1", DmCommand.SEED_STOP, _FROM_SOURCE, _one_line(read_stop_answer)),
    Recogniser("install/1", DmCommand.INSTALL, _FROM_SOURCE, _one_line(read_install_answer)),
    Recogniser(SEED_RESULT_PARSER, None, _FROM_SOURCE, _one_line(read_seed_result)),
)
"""Every known format. The first one of a command that fits is used, then one of no command."""

_FACTS: Final[tuple[str, ...]] = ("firmware_version", "build_env", "bootloader_version")


def parse_reply(command: DmCommand | None, parts: Sequence[str]) -> ParsedReply:
    """Read a reply.

    Args:
        command: The command it answers, ``None`` when nobody told mesh. Then
            a format counts as known only if every line of the reply is of it:
            some lines are in the replies to more than one command.
        parts: Its text, one item per message received. The pages of
            ``!directs`` may be in any order, or pasted into one text.

    Returns:
        What it says. Text of an unknown format gives a result without a
        parser, whose ``unparsed`` holds every line.
    """
    stripped = (line.strip(" \t") for part in parts for line in _LINE_BREAK_RE.split(part))
    lines = tuple(line for line in stripped if line)
    for recogniser in RECOGNISERS:
        if command is not None and recogniser.command not in (command, None):
            continue
        read = recogniser.read(lines)
        if read is not None:
            fields, unparsed = read
            # Other commands answer these too.
            is_vague = fields.get("answer") in (ActAnswer.BAD_ID, ActAnswer.NOT_SUPPORTED)
            if (command is None and is_vague) or (
                unparsed and None in (command, recogniser.command)
            ):
                continue
            return ParsedReply(parser=recogniser.id, fields=fields, unparsed=unparsed)
    return ParsedReply(unparsed=lines)


def device_facts(parsed: ParsedReply) -> dict[str, str]:
    """Return what a reply says about the device that the ``Nodes`` sheet has a column for.

    Args:
        parsed: The reply, as :func:`parse_reply` read it.

    Returns:
        Some of ``firmware_version``, ``build_env`` and
        ``bootloader_version``, never blank: one the reply does not state
        is missing. Empty unless ``ver/1`` read the reply.
    """
    if parsed.parser != _VER_1.id:
        return {}
    return {name: str(parsed.fields[name]) for name in _FACTS if name in parsed.fields}


def missing_pages(parsed: ParsedReply) -> tuple[int, ...] | None:
    """Return which pages of a ``!directs`` reply did not come.

    Args:
        parsed: The reply, as :func:`parse_reply` read it.

    Returns:
        Their numbers, none when every page is there; ``None`` when the reply is not known
        to have pages.
    """
    received, total = parsed.fields.get("pages_received"), parsed.fields.get("pages")
    if parsed.parser != _DIRECTS_1.id or not isinstance(received, list):
        return None
    return tuple(page for page in range(1, int(str(total)) + 1) if page not in received)
