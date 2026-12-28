"""The rules of the ``fleet`` and ``watch`` cells (:mod:`meshprovision.fleet`)."""

from __future__ import annotations

import pytest

from meshprovision.fleet import (
    FLEET_NAME_MAX_LENGTH,
    Watch,
    canonical_fleet,
    canonical_watch,
    fleet_problem,
    watch_level,
    watch_problem,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("", ""),
        ("  ", ""),
        ("hilltops", "hilltops"),
        (" Hilltops ", "hilltops"),
        ("hilltops\n", "hilltops"),
        ("4x4-club", "4x4-club"),
        ("a", "a"),
        ("x" * FLEET_NAME_MAX_LENGTH, "x" * FLEET_NAME_MAX_LENGTH),
    ],
)
def test_a_fleet_name_is_trimmed_and_lowercased(typed: str, expected: str) -> None:
    assert canonical_fleet(typed) == expected
    assert fleet_problem(typed) is None


@pytest.mark.parametrize(
    "typed",
    [
        "Hill Tops",
        "-hill",
        "hill_tops",
        "hill.tops",
        "wzgórza",
        "hill\ntops",
        "x" * (FLEET_NAME_MAX_LENGTH + 1),
        # Lowercases to a plain ASCII "k": still not what was typed.
        "\u212ailo",
    ],
)
def test_text_that_is_no_fleet_name_is_kept_as_typed_and_named(typed: str) -> None:
    assert canonical_fleet(typed) == typed
    problem = fleet_problem(typed)
    assert problem is not None
    assert repr(typed) in problem


@pytest.mark.parametrize(
    ("typed", "text", "level"),
    [
        ("", "", None),
        (" ", "", None),
        ("critical", "critical", Watch.CRITICAL),
        ("Critical ", "critical", Watch.CRITICAL),
        ("NORMAL", "normal", Watch.NORMAL),
        ("quiet", "quiet", Watch.QUIET),
    ],
)
def test_a_known_watch_value(typed: str, text: str, level: Watch | None) -> None:
    assert canonical_watch(typed) == text
    assert watch_level(typed) is level
    assert watch_problem(typed) is None


def test_a_watch_value_a_later_mesh_adds_is_kept_and_named() -> None:
    assert canonical_watch("Paged") == "Paged"
    assert watch_level("Paged") is None
    problem = watch_problem("Paged")
    assert problem is not None
    assert "'Paged'" in problem
    assert "critical, normal, quiet" in problem


def test_the_watch_values_are_the_shipped_ones() -> None:
    assert [level.value for level in Watch] == ["critical", "normal", "quiet"]
