"""Replace the node ids and the known names in a reply, keeping its shape.

For a copy that is to leave this computer, such as a test fixture. Every id
becomes ``deadbeNN``, the same one everywhere, in whichever of its spellings
it stands: ``!`` and eight hex digits, those digits alone, the decimal
number, or the last four digits that firmware puts in a default name. Every
name the caller knows becomes ``N01``, ``N02`` and so on, and so does the
name in each neighbour line of ``!directs``, known or not.

A name nobody told us about stays, as does anything else a person wrote: the
result must be read before it is shared. Too much may be replaced (a word
that is also a node's name); that is the side to err on. Only a known name
of nothing but ASCII digits, punctuation and spaces is left in running text,
since replacing every ``8`` would destroy the numbers of a reply.

Pure: the standard library, :mod:`meshprovision.nodeid` and
:mod:`meshprovision.dm.parse` only.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Final

from meshprovision.dm.parse import NEIGHBOR_RE
from meshprovision.nodeid import NodeId

__all__ = ["anonymise"]

_FIRST_ID: Final[int] = 0xDEADBE01

_LINE_BREAKS_RE: Final[re.Pattern[str]] = re.compile(r"(\r\n|\n|\r)")

_ID_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\w)(?:0x)?([0-9a-fA-F]{8})(?!\w)")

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
    in_text = (NodeId.from_hex(digits) for part in parts for digits in _ID_RE.findall(part))
    pattern = _pattern(names, ids := tuple(dict.fromkeys((node, *in_text, *known))))
    by_number = {str(item.num): item for item in ids}
    by_tail: dict[str, NodeId] = {}
    for item in ids:
        by_tail.setdefault(item.hex[-4:], item)

    def replace(match: re.Match[str]) -> str:
        text = match[0]
        if match.lastgroup in ("marked", "digits"):
            return aliases.id(NodeId.from_hex(text)).hex
        if match.lastgroup == "name":
            return aliases.name(text)
        if match.lastgroup == "number":
            return str(aliases.id(by_number[text]).num)
        return aliases.id(by_tail[text.lower()]).hex[-4:]

    def replace_line(line: str) -> str:
        neighbor = NEIGHBOR_RE.fullmatch(line.strip(" \t"))
        if neighbor is None:
            return pattern.sub(replace, line)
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
                r"(?<=!)(?P<marked>[0-9a-fA-F]{8})(?!\w)",
                *([f"(?P<name>{spelled})"] if spelled else []),
                r"(?:(?<!\w)|(?<=\b0x))(?P<digits>[0-9a-fA-F]{8})(?!\w)",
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
