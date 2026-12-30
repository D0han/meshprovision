"""A packet from an older ``meshtastic`` library lacks ``xeddsa_signed``; a probe must go on."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from meshprovision.cli.probe_transmit import _is_signed


def _packet(**fields: object) -> Any:
    return cast("Any", SimpleNamespace(**fields))


def test_a_packet_without_the_field_is_not_claimed_as_signed() -> None:
    assert _is_signed(_packet()) is False


def test_a_packet_that_says_it_is_signed_is_signed() -> None:
    assert _is_signed(_packet(xeddsa_signed=True)) is True


def test_a_packet_that_says_it_is_not_signed_is_not() -> None:
    assert _is_signed(_packet(xeddsa_signed=False)) is False
