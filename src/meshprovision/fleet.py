"""The two values that group a node: its fleet's name, and how closely it is watched.

Both are the operator's own, typed in the ``Nodes`` sheet or set by ``mesh
fleet``. The rules here only tell a recognized value from any other text.
Text that is not one is kept as typed and reported, never refused: it may be
a typo, or a value a later mesh writes, and neither may stop the database
from loading.

A leaf module (stdlib only).
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Final

__all__ = [
    "FLEET_NAME_MAX_LENGTH",
    "FLEET_NAME_RULE",
    "Watch",
    "canonical_fleet",
    "canonical_watch",
    "fleet_problem",
    "watch_level",
    "watch_problem",
]

FLEET_NAME_MAX_LENGTH: Final[int] = 32
"""Longest accepted fleet name, in characters."""

FLEET_NAME_RULE: Final[str] = (
    f"letters a-z, digits and dashes, at most {FLEET_NAME_MAX_LENGTH}, not starting with a dash"
)
"""What a fleet name may be, for messages."""

_FLEET_NAME: Final[re.Pattern[str]] = re.compile(
    rf"[A-Za-z0-9][A-Za-z0-9-]{{0,{FLEET_NAME_MAX_LENGTH - 1}}}"
)


class Watch(StrEnum):
    """How closely a node is watched; no value means its fleet's default."""

    CRITICAL = "critical"
    NORMAL = "normal"
    QUIET = "quiet"


def canonical_fleet(text: str) -> str:
    """Normalize a fleet name.

    Args:
        text: The name as typed.

    Returns:
        The name trimmed and in lower case, ``""`` for none; text that is
        not a fleet name only trimmed.
    """
    stripped = text.strip()
    return stripped.lower() if _FLEET_NAME.fullmatch(stripped) else stripped


def fleet_problem(text: str) -> str | None:
    """Say why a text is not a fleet name.

    Args:
        text: The name as typed.

    Returns:
        ``None`` for a fleet name or no text, else what is wrong.
    """
    stripped = text.strip()
    if not stripped or _FLEET_NAME.fullmatch(stripped):
        return None
    return f"{stripped!r} is not a fleet name ({FLEET_NAME_RULE})"


def watch_level(text: str) -> Watch | None:
    """Read a ``watch`` value, in any letter case.

    Args:
        text: The value as typed.

    Returns:
        The level, or ``None`` for no text or one this mesh does not know.
    """
    try:
        return Watch(text.strip().lower())
    except ValueError:
        return None


def canonical_watch(text: str) -> str:
    """Normalize a ``watch`` value.

    Args:
        text: The value as typed.

    Returns:
        The level's own spelling; any other text only trimmed.
    """
    level = watch_level(text)
    return text.strip() if level is None else level.value


def watch_problem(text: str) -> str | None:
    """Say why a text is not a ``watch`` value.

    Args:
        text: The value as typed.

    Returns:
        ``None`` for a known value or no text, else what is wrong.
    """
    stripped = text.strip()
    if not stripped or watch_level(stripped) is not None:
        return None
    return f"{stripped!r} is not one of {', '.join(Watch)}"
