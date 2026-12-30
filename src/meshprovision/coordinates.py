"""How exact a coordinate is, as far as its own digits show, and how a line says so.

A node that rounds its position for privacy clears the low bits of each coordinate, which it
counts in 1e-7 degrees, and sets the first of them (``PositionModule`` in the firmware). So the
value is the middle of the area the node is in, and shows by itself how large that is. It must be
kept as it is: with digits cut off, it would look more exact than it is.

Pure: no I/O and no clock.
"""

from __future__ import annotations

from typing import Final

__all__ = [
    "real_bits",
    "rounding_text",
    "stated_bits",
    "tolerance_degrees",
    "tolerance_metres",
    "within_text",
]

_SCALE: Final[int] = 10**7
_BITS: Final[int] = 32
_METRES_PER_DEGREE: Final[float] = 111_320.0
_WORTH_TELLING_METRES: Final[int] = 20
"""Below it a receiver's scatter hides a rounding, and exact values end in as many zero bits."""


def real_bits(degrees: float) -> int:
    """Return how many leading bits of a coordinate are real.

    Args:
        degrees: The coordinate. One typed with few decimals looks more exact than it is.
    """
    number = abs(round(degrees * _SCALE))
    if number == 0:
        return 0
    cleared = (number & -number).bit_length() - 1
    return max(0, _BITS - 1 - cleared)


def stated_bits(latitude: float, longitude: float) -> int:
    """Return how many leading bits of a position are real; a node cuts both numbers alike.

    Args:
        latitude: Degrees.
        longitude: Degrees.
    """
    return max(real_bits(latitude), real_bits(longitude))


def tolerance_degrees(bits: int) -> float:
    """Return how far off a coordinate with so many real bits may be.

    Args:
        bits: How many leading bits are real, 32 for all.
    """
    return 2.0 ** (_BITS - bits) / _SCALE / 2


def tolerance_metres(bits: int) -> int:
    """Return the same in metres of latitude, ``0`` when less than one.

    Args:
        bits: How many leading bits are real, 32 for all.
    """
    return int(tolerance_degrees(bits) * _METRES_PER_DEGREE)


def within_text(metres: int) -> str:
    """Return a rounding in words, to one digit; ``""`` for none worth telling.

    Args:
        metres: How far off a place may be.
    """
    if metres < 1:
        return ""
    rounded = round(metres, 1 - len(str(metres)))
    return f"within about {rounded // 1000} km" if rounded >= 1000 else f"within about {rounded} m"


def rounding_text(degrees: str) -> str:
    """Return how exact a written coordinate is, ``""`` for an exact one.

    Args:
        degrees: The coordinate as text.
    """
    metres = tolerance_metres(real_bits(float(degrees)))
    return within_text(metres) if metres >= _WORTH_TELLING_METRES else ""
