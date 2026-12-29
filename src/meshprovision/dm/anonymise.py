"""Replace the node ids and the known names in a reply, keeping its shape.

For a copy that is to leave this computer, such as a test fixture. Every id
becomes ``deadbeNN``, the same one everywhere, in whichever of its spellings
it stands: ``!`` and eight hex digits, those digits alone, the decimal
number, or the last four digits that firmware puts in a default name. Every
name the caller knows becomes ``N01``, ``N02`` and so on, and text that looks
like a key becomes ``[key]``.

A name nobody told us about is most likely to stand beside its node's id, in
a line whose format may be new: that is what a fixture is made for. So in a
line that holds an id, known format or not, every word is taken for a name,
except numbers, also with a unit; and the first word after an id is one
whatever it looks like. That loses words such as ``snr``: too much replaced
is the side to err on. Only a line about a transfer whose whole form is known
(``seed !ID verified 277/277``, ``ALREADY seeding !ID``) keeps its words: it holds no name.
The words of a mode suffix in such a line are replaced like any other text.

In a line without an id such a name stays, as does anything else a person
wrote: the result must be read before it is shared. There a known name of
nothing but ASCII digits, punctuation and spaces is left too, since
replacing every ``8`` would destroy the numbers of a reply.

Pure: the standard library, :mod:`meshprovision.nodeid`,
:mod:`meshprovision.dm.parse` and :mod:`meshprovision.dm.seed_lines` only.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Final

from meshprovision.dm.parse import NEIGHBOR_RE
from meshprovision.dm.seed_lines import ID_LINES
from meshprovision.nodeid import NodeId

__all__ = ["anonymise"]

_FIRST_ID: Final[int] = 0xDEADBE01

_LINE_BREAKS_RE: Final[re.Pattern[str]] = re.compile(r"(\r\n|\n|\r)")

_BARE_ID: Final[str] = r"(?:0x)?[0-9a-fA-F]{8}(?![0-9A-Za-z])"
"""An id without its ``!``: whole, or it is part of something longer."""

_ID_RE: Final[re.Pattern[str]] = re.compile(rf"![0-9a-fA-F]{{8}}|(?<![0-9A-Za-z]){_BARE_ID}")

_ID_LINE_RE: Final[re.Pattern[str]] = re.compile(rf"![0-9a-fA-F]{{8}}|(?<![0-9A-Za-z@]){_BARE_ID}")
"""A line about a node. After an ``@`` stands a commit or an address, not an id."""

_KEY: Final[str] = r"[A-Za-z0-9+/_-]{40,}={0,2}"
"""Base64 or hex long enough to be a key: 32 bytes are 43 or 64 characters."""

_WORD_RE: Final[re.Pattern[str]] = re.compile(r"[^\s,;|=:()\[\]]+")

_QUANTITY_RE: Final[re.Pattern[str]] = re.compile(r"[+-]?[0-9.]+(?:dB|%|(?:[smhdw][0-9]*)+)")
"""A number with a unit, such as ``4m``, ``1d2h`` or ``-7dB``."""

_ONLY_DIGITS_AND_SIGNS_RE: Final[re.Pattern[str]] = re.compile(r"[ -@\[-`{-~]*")
"""ASCII text without a letter, the empty one included."""


def anonymise(
    parts: Sequence[str], *, node: NodeId, names: Iterable[str], known: Iterable[NodeId]
) -> tuple[str, ...]:
    """Replace the ids and the known names in a reply.

    Args:
        parts: The raw text of the reply, one item per message.
        node: The node that sent it; it becomes ``deadbe01``.
        names: The names to replace, long and short.
        known: Ids to replace also where only their decimal number or their
            last four digits stand. Any other id is found by its eight.

    Returns:
        The same parts, with the replacements.
    """
    aliases = _Aliases(node)
    in_text = (NodeId.from_hex(found[-8:]) for part in parts for found in _ID_RE.findall(part))
    pattern = _pattern(names, ids := tuple(dict.fromkeys((node, *in_text, *known))))
    by_number = {str(item.num): item for item in ids}
    by_tail: dict[str, NodeId] = {}
    for item in ids:
        by_tail.setdefault(item.hex[-4:], item)

    def replace(match: re.Match[str]) -> str:
        text = match[0]
        if match.lastgroup == "key":
            return "[key]"
        if match.lastgroup in ("id", "bare"):
            return text[:-8] + aliases.id(NodeId.from_hex(text[-8:])).hex
        if match.lastgroup == "name":
            return aliases.name(text)
        if match.lastgroup == "number":
            return str(aliases.id(by_number[text]).num)
        return aliases.id(by_tail[text.lower()]).hex[-4:]

    def replace_words(line: str) -> str:
        done = []
        end, after_id = 0, False
        for match in pattern.finditer(line):
            done += [aliases.words(line[end : match.start()], after_id=after_id), replace(match)]
            end, after_id = match.end(), match.lastgroup in ("id", "bare")
        return "".join([*done, aliases.words(line[end:], after_id=after_id)])

    def replace_id(line: re.Match[str]) -> str:
        """Replace the id of a line whose form is known, and the suffix if it has one."""
        text, (start, end) = line[0], line.span("id")
        alias = aliases.id(NodeId.from_hex(line["id"])).hex
        suffix = line.groupdict().get("suffix")
        if not suffix:
            return f"{text[:start]}{alias}{text[end:]}"
        first, last = line.span("suffix")
        return f"{text[:start]}{alias}{text[end:first]}{replace_words(suffix)}{text[last:]}"

    def replace_line(line: str) -> str:
        for form in ID_LINES:
            known_line = form.fullmatch(line.strip(" \t"))
            if known_line is not None and known_line["id"]:
                return replace_id(known_line)
        neighbor = NEIGHBOR_RE.fullmatch(line.strip(" \t"))
        if neighbor is None:
            return replace_words(line) if _ID_LINE_RE.search(line) else pattern.sub(replace, line)
        digits, name, snr, age = neighbor.groups()
        return f"{aliases.id(NodeId.from_hex(digits)).display} {aliases.name(name)} {snr} {age}"

    return tuple("".join(map(replace_line, _LINE_BREAKS_RE.split(part))) for part in parts)


class _Aliases:
    """Hands out one replacement per id and per name, in the order they are met."""

    def __init__(self, node: NodeId) -> None:
        self._ids = {node: NodeId.from_int(_FIRST_ID)}
        self._names: dict[str, str] = {}

    def id(self, node: NodeId) -> NodeId:
        """Return the id that stands for ``node``."""
        return self._ids.setdefault(node, NodeId.from_int(_FIRST_ID + len(self._ids)))

    def name(self, name: str) -> str:
        """Return the name that stands for ``name``."""
        return self._names.setdefault(name, f"N{len(self._names) + 1:02d}")

    def words(self, text: str, *, after_id: bool) -> str:
        """Replace every word but the numbers; right after an id, the first one always."""
        is_first = after_id

        def replace(match: re.Match[str]) -> str:
            nonlocal is_first
            word = match[0]
            is_number = _ONLY_DIGITS_AND_SIGNS_RE.fullmatch(word) or _QUANTITY_RE.fullmatch(word)
            if is_number and match.start() == 0:
                return word  # Joined to the id, such as a full stop.
            is_name = is_first or not is_number
            is_first = False
            return self.name(word) if is_name else word

        return _WORD_RE.sub(replace, text)


def _pattern(names: Iterable[str], ids: Sequence[NodeId]) -> re.Pattern[str]:
    """Build the one pattern that finds everything to replace, in one pass.

    One pass, so that no replacement is taken for something to replace. An
    id after its ``!`` is tried before the names, as a name may be the id.
    """
    known = {name for name in names if not _ONLY_DIGITS_AND_SIGNS_RE.fullmatch(name)}
    spelled = "|".join(_bounded(name) for name in sorted(known, key=lambda n: (-len(n), n)))
    numbers = "|".join(str(item.num) for item in ids)
    tails = "|".join(item.hex[-4:] for item in ids)
    return re.compile(
        "|".join(
            [
                f"(?P<key>{_KEY})",
                rf"(?P<id>(?!!{_KEY})![0-9a-fA-F]{{8}})",
                *([f"(?P<name>{spelled})"] if spelled else []),
                rf"(?<![0-9A-Za-z])(?P<bare>{_BARE_ID})",
                rf"(?<![\w.])(?P<number>{numbers})(?!\w)",
                rf"(?<!\w)(?P<tail>(?i:{tails}))(?!\w)",
            ]
        )
    )


def _bounded(name: str) -> str:
    """Match a name as a whole word, at an end where it has a letter or digit."""
    before = r"(?<!\w)" if re.match(r"\w", name) else ""
    after = r"(?!\w)" if re.search(r"\w\Z", name) else ""
    return f"{before}{re.escape(name)}{after}"
