"""The planner of ``mesh next``: order, cap, and commands the real program accepts."""

from __future__ import annotations

from dataclasses import replace
from typing import Final

import pytest

from meshprovision import todo
from meshprovision.dm.estimate import Basis, Estimate
from meshprovision.dm.seed_lines import ENDED_STATES, SeedState
from meshprovision.todo import MAX_SHOWN, Access, Kind, Running, Todo, in_order, shown
from tests.hint_lines import require_runnable

pytestmark = pytest.mark.unit

_ONE: Final = Access(gateways=("deadbe0a",))
_TWO: Final = Access(gateways=("deadbe0a", "deadbe0b"))
_NONE: Final = Access(blocked_by=("too_soon", "budget_spent"))
_A: Final = "deadbe01"
_B: Final = "deadbe02"


def _items(access: Access) -> list[Todo]:
    """Return an item of every situation."""
    return [
        todo.files_missing([".env"]),
        todo.not_loaded("The template", "bad", "template", "validate"),
        todo.db_problems(2, "one."),
        todo.first_node(),
        todo.notes_unreadable(),
        todo.transfer_running(Running(_A, _B, 60.0), access),
        todo.transfer_running(Running(_A, _B, 60.0, is_busy=True), access),
        *(todo.transfer_over(_A, _B, state, access) for state in sorted(ENDED_STATES)),
        todo.transfer_over(_A, _B, SeedState.SENT, access),
        todo.image_waits(_B, "2.8.4", access),
        todo.image_may_wait(_B, "2.8.4", 7200.0, access),
        todo.install_noted(_B, 60.0, access, is_recent=True),
        todo.critical_unlooked([_A, _B], None, has_contact=True),
        todo.critical_unlooked([_A], 60.0, has_contact=False),
        todo.critical_unheard(_A, 60.0, access),
        todo.critical_unheard(_A, None, None),
        todo.critical_image_failed(_A, 60.0),
        todo.node_behind(_A, _B, ("2.8.5", "2.8.4"), access, others=["deadbe03"]),
        todo.image_no_update(_A, _B, ("2.8.5", "2.8.4"), "2.8.3", 9e5, access),
        todo.answer_not_recorded(_A, 60.0, [("firmware_version", "2.8.5"), ("build_env", "x")]),
        todo.answer_not_recorded(_A, 60.0, [("firmware_version", "2.8.3")], newer="2.8.4"),
        todo.answer_not_recorded(
            _A, 60.0, [("build_env", "x")], is_unproven=True, is_partly_read=True
        ),
        todo.fleet_gap([_A, _B], ["hilltops", "town"]),
        todo.watch_gap([_A]),
        todo.admin_keys_missing(["ADMIN1", "ADMIN2"]),
    ]


@pytest.mark.parametrize("access", [_ONE, _TWO, _NONE], ids=["one", "two", "none"])
def test_every_command_parses_and_every_text_is_one_line(access: Access) -> None:
    for item in _items(access):
        require_runnable(item.command)
        assert "\n" not in item.text
        assert item.text[-1] in ":."


@pytest.mark.parametrize("access", [_ONE, _TWO, _NONE], ids=["one", "two", "none"])
def test_a_radio_command_is_named_only_where_a_gateway_may_send_it(access: Access) -> None:
    radio = [item for item in _items(access) if "--gateway" in item.command]

    assert bool(radio) == bool(access.gateways)
    for item in radio:
        assert item.blocked_by == ()
        assert "--dry-run" in item.command
        assert ("deadbe0a" in item.command) == (access is _ONE)
        if access is _TWO:
            assert "--gateway <GATEWAY>" in item.command
            assert "(gateway: deadbe0a, deadbe0b)" in item.text


def test_a_stored_answer_is_recorded_without_the_radio() -> None:
    item = todo.answer_not_recorded(_A, 60.0, [("firmware_version", "2.8.5"), ("build_env", "x")])

    assert item.command == "mesh dm record deadbe01"
    assert item.text.startswith("deadbe01 answered 1 min ago: firmware_version 2.8.5, build_env x.")
    assert not [item for item in _items(_ONE) if "--transmit" in item.command]


def test_a_refused_command_leaves_its_codes_in_the_item() -> None:
    item = todo.image_waits(_B, "2.8.4", _NONE)

    assert item.command == "mesh dm show deadbe02"
    assert item.blocked_by == ("too_soon", "budget_spent")
    assert "mesh would refuse that now (too soon, budget spent)" in item.text


def test_the_most_urgent_kind_comes_first_and_a_kind_keeps_its_order() -> None:
    order = ["setup", "transfer", "install", "critical", "firmware", "fleet", "admin_key"]
    items = [Todo(Kind(kind), f"{n}", f"{kind} {n}") for n in "12" for kind in reversed(order)]

    ordered = in_order(items)

    assert [item.command for item in ordered] == [f"{kind} {n}" for kind in order for n in "12"]


def test_a_question_is_listed_once_by_the_most_urgent_item() -> None:
    ask = "mesh dm ask deadbe01 ota --gateway deadbe0a --dry-run"
    late, early = Todo(Kind.INSTALL, "late", ask), Todo(Kind.TRANSFER, "early", ask)

    assert in_order([late, early]) == (early,)


@pytest.mark.parametrize(
    "command", ["mesh template validate", "mesh dm show deadbe01", "mesh fleet firmware", ""]
)
def test_two_items_with_another_command_in_common_are_both_listed(command: str) -> None:
    both = Todo(Kind.INSTALL, "a", command), Todo(Kind.CRITICAL, "b", command)

    assert in_order(both) == both


@pytest.mark.parametrize(
    ("count", "show_all", "listed", "more"),
    [(0, False, 0, 0), (7, False, 7, 0), (8, False, 7, 1), (12, False, 7, 5), (12, True, 12, 0)],
)
def test_the_list_is_cut_after_seven(count: int, show_all: bool, listed: int, more: int) -> None:
    items = [Todo(Kind.FLEET, str(n)) for n in range(count)]

    assert MAX_SHOWN == 7
    assert shown(items, show_all=show_all) == (tuple(items[:listed]), more)


def _estimate(basis: Basis = Basis.ONE_SAMPLE) -> Estimate:
    return Estimate(basis, samples=1, ask_again_seconds=3600.0)


@pytest.mark.parametrize(
    ("age", "basis", "is_due"),
    [
        (3599.0, Basis.ONE_SAMPLE, False),
        (3600.0, Basis.ONE_SAMPLE, True),
        (10.0, Basis.NOT_RUNNING, True),
    ],
)
def test_a_transfer_is_asked_about_when_the_estimate_says(
    age: float, basis: Basis, is_due: bool
) -> None:
    facts = Running(_A, _B, 9e4, False, age, "sending", 3, 277, _estimate(basis))

    item = todo.transfer_running(facts, _ONE)

    assert facts.is_due is is_due
    assert ("dm ask" in item.command) is is_due
    assert replace(facts, answer_age=None).is_due


def test_a_yaml_error_becomes_one_line() -> None:
    item = todo.not_loaded("The template", "not valid:\n  line 3\n    ^", "template", "validate")

    assert item.text == (
        "The template does not load: not valid: line 3. Once that is put right, check it:"
    )


def test_the_hint_of_an_error_stays_a_sentence_of_its_own() -> None:
    item = todo.not_loaded("The database", "no zip file\nHint: Run: mesh x.", "db", "verify")

    assert item.text.startswith("The database does not load: no zip file. Hint: Run: mesh x. Once")


@pytest.mark.parametrize(
    ("state", "done", "is_whole"),
    [("ready", 277, True), ("ready", 276, False), ("failed", 277, False), ("verify", 277, False)],
)
def test_only_a_checked_and_complete_image_is_whole(state: str, done: int, is_whole: bool) -> None:
    received = todo.Received(60.0, state, done, 277)

    item = todo.transfer_running(Running(_A, _B, 9e4, received=received), _ONE)

    assert received.is_whole is is_whole
    assert ("the whole image" in item.text) is is_whole
    assert ("Its check failed" in item.text) is (state == "failed")
