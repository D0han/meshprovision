"""The lines a node writes about image transfers: progress, results and answers to commands.

The answers are read from the source of the fork, its modules for the text commands and for
LoRaOTA. The names of the states of a transfer are not in those files: some were seen in
captured replies, the others were only described. Only a whole line of a known form with a known
state counts; anything else is left to the caller as text. A build can add a mode suffix and
flags to a line about a transfer. They are read by their shape, whatever the words are: a word
with a share of airtime and a repeat count, then flags. A suffix of any other shape is kept as
text, ``seed_suffix``.

Pure: the standard library only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

__all__ = [
    "ENDED_STATES",
    "ID_LINES",
    "ActAnswer",
    "SeedResult",
    "SeedState",
    "read_install_answer",
    "read_seed_answer",
    "read_seed_result",
    "read_stop_answer",
    "read_transfer",
    "seed_results",
]


class SeedState(StrEnum):
    """The states of a transfer, on the node that sends."""

    IDLE = "idle"
    STARTING = "starting"
    SENDING = "sending"
    SENT = "sent"
    VERIFIED = "verified"
    FAILED = "failed"
    ABORTED = "aborted"
    TIMEOUT = "timeout"
    REFUSED = "refused"
    NO_IMAGE = "no-image"
    STOPPED = "stopped"
    BUSY = "busy"


_RUNNING: Final[frozenset[SeedState]] = frozenset(
    {SeedState.STARTING, SeedState.SENDING, SeedState.SENT}
)

ENDED_STATES: Final[frozenset[SeedState]] = frozenset(SeedState) - _RUNNING - {SeedState.IDLE}
"""The states after which nothing more is sent. ``sent`` is none: the receiver still checks."""

_NEEDS_PARTS: Final[frozenset[SeedState]] = frozenset(
    {SeedState.SENDING, SeedState.SENT, SeedState.VERIFIED}
)
"""The states that cannot be with an image of no parts."""


class ActAnswer(StrEnum):
    """What a node answers to a command that changes something; the ``result`` of ``--json``."""

    OK = "ok"
    ALREADY = "already"
    NO_IMAGE = "no_image"
    BUSY = "busy"
    NOT_DIRECT = "not_direct"
    BAD_ID = "bad_id"
    NONE_RUNNING = "none_running"
    ALREADY_INSTALLED = "already_installed"
    NOT_READY = "not_ready"
    NOT_SUPPORTED = "not_supported"
    UNKNOWN = "unknown"


_ID: Final[str] = r"!(?P<id>[0-9a-f]{8})"
_STATE: Final[str] = rf"(?P<state>{'|'.join(SeedState)})"
_COUNT: Final[str] = r"(?P<done>[0-9]{1,6})/(?P<total>[0-9]{1,6})"
_SUFFIX: Final[str] = r"(?: (?P<suffix>\S.{0,199}))?"
_PERCENT: Final[str] = r"(?P<percent>[0-9]{1,3}(?:\.[0-9]{1,2})?)%"
_MODE_RE: Final[re.Pattern[str]] = re.compile(
    rf"(?P<mode>[a-z]+) {_PERCENT}(?: x(?P<repeat>[0-9]{{1,3}}))?(?: (?P<rest>.+))?"
)
_FLAG_WORD_RE: Final[re.Pattern[str]] = re.compile(r"[a-z]+")

_TRANSFER_RE: Final[re.Pattern[str]] = re.compile(rf"seed {_ID} {_STATE} {_COUNT}{_SUFFIX}")
_RESULT_RE: Final[re.Pattern[str]] = re.compile(rf"OTA seed {_ID} {_STATE} {_COUNT}{_SUFFIX}")
_STARTED_RE: Final[re.Pattern[str]] = re.compile(
    rf"OK seeding {_ID}{_SUFFIX} at {_PERCENT} airtime; result follows\. "
    r"!ota shows progress"
)
_ALREADY_RE: Final[re.Pattern[str]] = re.compile(rf"ALREADY seeding {_ID}{_SUFFIX}")
_NOT_DIRECT_RE: Final[re.Pattern[str]] = re.compile(rf"NOT DIRECT {_ID} \(see !directs\)")
_NO_PACKAGE_RE: Final[re.Pattern[str]] = re.compile(
    r"NO PACKAGE [^ ]{0,11} \(see !ota for #n, or a unique sha8 prefix\)"
)
_BAD_ID_RE: Final[re.Pattern[str]] = re.compile(rf"BAD ID(?: (?:{_ID}|.{{1,200}}))?")

ID_LINES: Final[tuple[re.Pattern[str], ...]] = (
    _TRANSFER_RE,
    _RESULT_RE,
    _STARTED_RE,
    _ALREADY_RE,
    _NOT_DIRECT_RE,
    _BAD_ID_RE,
)
"""Every form with a node's id. Its group ``id`` holds the digits; the group ``suffix``, where
there is one, holds the mode and flags; the rest are words of the firmware."""

_SEED_ANSWERS: Final[tuple[tuple[re.Pattern[str], ActAnswer], ...]] = (
    (_STARTED_RE, ActAnswer.OK),
    (_ALREADY_RE, ActAnswer.ALREADY),
    (_NOT_DIRECT_RE, ActAnswer.NOT_DIRECT),
    (_BAD_ID_RE, ActAnswer.BAD_ID),
)
_NOT_SUPPORTED: Final[Mapping[str, ActAnswer]] = {
    "LoRaOTA not running": ActAnswer.NOT_SUPPORTED,
    "LoRaOTA not supported on this build": ActAnswer.NOT_SUPPORTED,
}
"""What a node without the updater answers to each of the commands."""

_SEED_TEXTS: Final[Mapping[str, ActAnswer]] = {
    **_NOT_SUPPORTED,
    "NO IMAGE to seed (needs a ready or installed one, see !ota)": ActAnswer.NO_IMAGE,
    "BUSY (another transfer or seed running, see !ota)": ActAnswer.BUSY,
}
_STOP_TEXTS: Final[Mapping[str, ActAnswer]] = {
    **_NOT_SUPPORTED,
    "OK seed stopped": ActAnswer.OK,
    "NO seed running": ActAnswer.NONE_RUNNING,
}
_INSTALL_TEXTS: Final[Mapping[str, ActAnswer]] = {
    **_NOT_SUPPORTED,
    "NOT HERE: a LoRaOTA hub only stores packages for other boards": ActAnswer.NOT_SUPPORTED,
    "OK installing, rebooting in a few seconds": ActAnswer.OK,
    "ALREADY installed (running this image)": ActAnswer.ALREADY_INSTALLED,
    "NOT READY (image incomplete or unverified, see !ota)": ActAnswer.NOT_READY,
    "BUSY (transfer or seed running, see !ota)": ActAnswer.BUSY,
}

_Fields = dict[str, object]


def _flags(text: str) -> _Fields:
    """Read words that each are a flag; ``not WORD yet`` is a single one."""
    words = text.split(" ")
    if not all(map(_FLAG_WORD_RE.fullmatch, words)):
        return {"seed_suffix": text}
    flags: list[str] = []
    while words:
        size = 3 if words[0] == "not" and words[2:3] == ["yet"] else 1
        flags.append(" ".join(words[:size]))
        words = words[size:]
    return {"seed_flags": flags}


def _suffix_fields(suffix: str | None) -> _Fields:
    """Read the mode, its share of airtime, its repeat count and the flags, as far as given."""
    if not suffix:
        return {}
    match = _MODE_RE.fullmatch(suffix)
    if match is None:
        return _flags(suffix)
    rest = _flags(match["rest"]) if match["rest"] else {}
    if "seed_suffix" in rest:
        return {"seed_suffix": suffix}
    repeat: _Fields = {} if match["repeat"] is None else {"seed_repeat": int(match["repeat"])}
    percent = float(match["percent"])
    return {"seed_mode": match["mode"], "seed_airtime_percent": percent, **repeat, **rest}


def _progress(match: re.Match[str] | None) -> _Fields | None:
    if match is None:
        return None
    state, done, total = SeedState(match["state"]), int(match["done"]), int(match["total"])
    if done > total or (not total and state in _NEEDS_PARTS):
        return None
    return {
        "seed_target": match["id"],
        "seed_state": state.value,
        "seed_done": done,
        "seed_total": total,
        **_suffix_fields(match["suffix"]),
    }


def read_transfer(line: str) -> _Fields | None:
    """Read the line of ``!ota`` about the image a node sends.

    Args:
        line: The line.

    Returns:
        ``seed_target``, ``seed_state``, ``seed_done`` and ``seed_total``, and as far as the
        line has them ``seed_mode``, ``seed_airtime_percent``, ``seed_repeat`` and
        ``seed_flags``, or ``seed_suffix``; ``None`` for any other line.
    """
    return _progress(_TRANSFER_RE.fullmatch(line))


def read_seed_result(line: str) -> _Fields | None:
    """Read the message a sending node writes by itself once a transfer has ended.

    Args:
        line: The line.

    Returns:
        The fields of :func:`read_transfer`, ``None`` for any other line.
    """
    return _progress(_RESULT_RE.fullmatch(line))


def read_seed_answer(line: str) -> _Fields | None:
    """Read an answer to ``!seed ID``.

    Args:
        line: The line.

    Returns:
        ``answer`` (an :class:`ActAnswer`) and, if the answer has them, ``seed_target``,
        ``seed_airtime_percent`` and what a suffix says; ``None`` for any other line.
    """
    for pattern, answer in _SEED_ANSWERS:
        if (match := pattern.fullmatch(line)) is not None:
            named: _Fields = {"seed_target": match["id"]} if match["id"] else {}
            groups = match.groupdict()
            if groups.get("percent"):
                named["seed_airtime_percent"] = float(groups["percent"])
            suffix = groups.get("suffix")
            # Before the airtime stand flags only.
            read = _flags(suffix) if suffix and groups.get("percent") else _suffix_fields(suffix)
            return {"answer": answer.value, **named, **read}
    if _NO_PACKAGE_RE.fullmatch(line):
        return {"answer": ActAnswer.NO_IMAGE.value}
    return _read_text(line, _SEED_TEXTS)


def read_stop_answer(line: str) -> _Fields | None:
    """Read an answer to ``!seed stop``: ``answer``, or ``None`` for any other line.

    Args:
        line: The line.
    """
    return _read_text(line, _STOP_TEXTS)


def read_install_answer(line: str) -> _Fields | None:
    """Read an answer to ``!install``: ``answer``, or ``None`` for any other line.

    Args:
        line: The line.
    """
    return _read_text(line, _INSTALL_TEXTS)


def _read_text(line: str, texts: Mapping[str, ActAnswer]) -> _Fields | None:
    answer = texts.get(line)
    return None if answer is None else {"answer": answer.value}


@dataclass(frozen=True, slots=True)
class SeedResult:
    """How a transfer ended, as its sender wrote by itself.

    Attributes:
        target: The ``!hex`` label of the node that was to receive the image.
        state: The state it ended in.
        done: The parts the receiver confirmed.
        total: The parts there are.
    """

    target: str
    state: SeedState
    done: int
    total: int


def seed_results(parts: Sequence[str]) -> tuple[SeedResult, ...]:
    """Find the results among the messages of a node, whatever else is there.

    A node sends them when a transfer ends, so one can come together with the answer to any
    command.

    Args:
        parts: The text, one item per message.

    Returns:
        The results, in order, each once.
    """
    found = []
    for line in (line.strip(" \t") for part in parts for line in re.split(r"[\r\n]+", part)):
        match = _RESULT_RE.fullmatch(line)
        if match is not None and _progress(match) is not None:
            done, total = int(match["done"]), int(match["total"])
            found.append(SeedResult(f"!{match['id']}", SeedState(match["state"]), done, total))
    return tuple(dict.fromkeys(found))
