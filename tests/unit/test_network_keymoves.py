"""``key_moves``: our nodes heard on their key-derived id that the database has not followed."""

from __future__ import annotations

import dataclasses
from typing import Final

import pytest

from meshprovision.health.history import DAY_SECONDS, HOUR_SECONDS, floor_hour
from meshprovision.network.keycheck import KeyMove, key_moves
from meshprovision.network.keys import (
    FindingKind,
    FleetKey,
    KeyFinding,
    KeyScan,
    KeySeen,
    Severity,
    scan_keys,
)
from meshprovision.network.render_keycheck import (
    MOVE_HINTS_SHOWN,
    move_command,
    move_hint,
    move_json,
    move_lines,
)

pytestmark = pytest.mark.unit

_OLD: Final = "cf1a2b18"
_NEW: Final = "081a2b05"
_DIGEST: Final = "sha256:" + "a" * 16
_OTHER: Final = "sha256:" + "b" * 16
_T0: Final = 1_800_000_000.0
_START: Final = _T0 - 30 * DAY_SECONDS


def _seen(node: str, first: float, last: float, *, derived: bool, digest: str = _DIGEST) -> KeySeen:
    hours = tuple(range(floor_hour(first), floor_hour(last) + 1, HOUR_SECONDS))
    return KeySeen(node, digest, first, last, hours, derived=derived)


_BEFORE: Final = _seen(_OLD, _T0, _T0 + 5 * HOUR_SECONDS, derived=False)
_AFTER: Final = _seen(_NEW, _T0 + 8 * HOUR_SECONDS, _T0 + 20 * HOUR_SECONDS, derived=True)
_OURS: Final = (FleetKey(_OLD, _DIGEST),)


def _scans(
    regions: dict[str, tuple[KeySeen, ...]], fleet: tuple[FleetKey, ...] = _OURS
) -> list[tuple[str, KeyScan]]:
    return [(region, scan_keys(seen, fleet, start=_START)) for region, seen in regions.items()]


def _moves(
    regions: dict[str, tuple[KeySeen, ...]], fleet: tuple[FleetKey, ...] = _OURS
) -> tuple[KeyMove, ...]:
    return key_moves(_scans(regions, fleet), fleet)


def test_our_node_heard_before_its_key_derived_id_is_a_confirmed_move() -> None:
    moves = _moves({"PL": (_BEFORE, _AFTER)})

    assert moves == (KeyMove(_OLD, _NEW, True, _AFTER.last, ("PL",)),)


def test_a_key_derived_id_heard_while_our_node_was_not_is_an_unconfirmed_move() -> None:
    moves = _moves({"PL": (_AFTER,)})

    assert moves == (KeyMove(_OLD, _NEW, False, _AFTER.last, ("PL",)),)


def test_our_node_heard_with_its_key_after_the_new_id_is_no_move() -> None:
    later = _seen(_OLD, _AFTER.last + HOUR_SECONDS, _AFTER.last + 2 * HOUR_SECONDS, derived=False)

    assert _moves({"PL": (_BEFORE, _AFTER, later)}) == ()


def test_our_key_on_an_id_not_derived_from_it_is_no_move() -> None:
    elsewhere = _seen(_NEW, _AFTER.first, _AFTER.last, derived=False)

    assert _moves({"PL": (_BEFORE, elsewhere)}) == ()
    assert _moves({"PL": (elsewhere,)}) == ()


def test_a_new_id_that_is_one_of_our_rows_is_no_move() -> None:
    fleet = (*_OURS, FleetKey(_NEW, None))

    assert _moves({"PL": (_BEFORE, _AFTER)}, fleet) == ()
    assert _moves({"PL": (_AFTER,)}, fleet) == ()


def test_a_row_without_a_key_or_with_another_key_has_no_move() -> None:
    assert _moves({"PL": (_BEFORE, _AFTER)}, (FleetKey(_OLD, None),)) == ()
    assert _moves({"PL": (_BEFORE, _AFTER)}, (FleetKey(_OLD, _OTHER),)) == ()


def test_a_move_the_database_already_followed_is_no_move() -> None:
    fleet = (FleetKey(_NEW, _DIGEST, derived=True),)

    assert _moves({"PL": (_BEFORE, _AFTER)}, fleet) == ()


def test_a_move_seen_only_across_regions_is_confirmed() -> None:
    """PL heard our node, DE the new id: neither region alone calls it a migration."""
    moves = _moves({"PL": (_BEFORE,), "DE": (_AFTER,)})

    assert moves == (KeyMove(_OLD, _NEW, True, _AFTER.last, ("DE",)),)


def test_our_node_heard_after_the_new_id_in_another_region_is_no_move() -> None:
    later = _seen(_OLD, _AFTER.last + HOUR_SECONDS, _AFTER.last + 2 * HOUR_SECONDS, derived=False)

    assert _moves({"PL": (later,), "DE": (_AFTER,)}) == ()


def test_a_move_heard_in_two_regions_names_both_and_the_latest_sighting() -> None:
    newer = _seen(_NEW, _AFTER.first, _AFTER.last + 3 * HOUR_SECONDS, derived=True)

    moves = _moves({"PL": (newer,), "DE": (_BEFORE, _AFTER)})

    assert moves == (KeyMove(_OLD, _NEW, True, newer.last, ("PL", "DE")),)


def test_a_clue_in_one_region_and_a_contradiction_in_another_is_no_move() -> None:
    clash = _seen(_OLD, _AFTER.first, _AFTER.last, derived=False)

    assert _moves({"PL": (_BEFORE, _AFTER), "DE": (clash, _AFTER)}) == ()


def test_moves_are_by_old_id() -> None:
    other_old, other_new = "aa000001", "bb000002"
    fleet = (*_OURS, FleetKey(other_old, _OTHER))
    second = _seen(other_new, _AFTER.first, _AFTER.last, derived=True, digest=_OTHER)

    moves = _moves({"PL": (second, _BEFORE, _AFTER)}, fleet)

    assert [move.old for move in moves] == [other_old, _OLD]
    assert moves[0].confirmed is False
    assert moves[1].confirmed is True


def test_moves_are_by_old_id_whatever_order_the_findings_come_in() -> None:
    """rs87 T6: the region listed first hears the row with the higher id."""
    low_old, low_new = "aa000001", "bb000002"
    high_old, high_new = "ff000001", "cc000002"
    fleet = (FleetKey(low_old, _OTHER), FleetKey(high_old, _DIGEST))
    scans = _scans(
        {
            "PL": (_seen(high_new, _AFTER.first, _AFTER.last, derived=True),),
            "DE": (_seen(low_new, _AFTER.first, _AFTER.last, derived=True, digest=_OTHER),),
        },
        fleet,
    )
    found = [finding.nodes[0] for _, scan in scans for finding in scan.findings]
    assert found == [high_old, low_old]

    moves = key_moves(scans, fleet)

    assert [move.old for move in moves] == [low_old, high_old]


def test_a_name_with_control_characters_is_escaped_in_the_hint() -> None:
    """rs87 T3."""
    move = KeyMove(_OLD, _NEW, True, _AFTER.last, ("PL",))

    hint = move_hint(move, "D\x1b[2J")

    assert "\x1b" not in hint
    assert hint.startswith(f"!{_OLD} D\\x1b[2J: now !{_NEW}")


def test_no_scan_no_move() -> None:
    assert key_moves([], _OURS) == ()


def test_the_hint_names_the_node_its_new_id_and_the_command() -> None:
    move = KeyMove(_OLD, _NEW, True, _AFTER.last, ("PL",))

    assert move_command(move) == f"mesh db renumber {_OLD}"
    assert move_hint(move, "Nod4") == (
        f"!{_OLD} Nod4: now !{_NEW} on firmware 2.8; run `mesh db renumber {_OLD}`"
    )
    assert move_hint(move, None).startswith(f"!{_OLD}: now !{_NEW}")


def test_an_unconfirmed_hint_says_a_clone_looks_the_same() -> None:
    move = KeyMove(_OLD, _NEW, False, _AFTER.last, ("PL",))

    hint = move_hint(move, "Nod4")

    assert hint.startswith(f"!{_OLD} Nod4: may now be !{_NEW} on firmware 2.8")
    assert f"its old id was not heard in the week before !{_NEW} was" in hint
    assert "a clone looks like too" in hint
    assert hint.endswith(f"run `mesh db renumber {_OLD}`")


def test_the_json_of_a_move() -> None:
    move = KeyMove(_OLD, _NEW, False, 1_800_000_000.0, ("PL", "DE"))

    assert move_json(move, "") == {
        "old": _OLD,
        "new": _NEW,
        "short_name": None,
        "confirmed": False,
        "last_heard": "2027-01-15T08:00:00Z",
        "regions": ["PL", "DE"],
        "command": f"mesh db renumber {_OLD}",
        "refused": None,
    }


def test_a_refused_move_says_why_instead_of_the_command() -> None:
    move = KeyMove(_OLD, _NEW, True, _AFTER.last, ("PL",), refused="Node !081a2b05 is \x1b[2Jx.")

    hint = move_hint(move, "Nod4")

    assert hint == (
        f"!{_OLD} Nod4: heard as !{_NEW} on firmware 2.8, but a renumber is refused: "
        "Node !081a2b05 is \\x1b[2Jx."
    )
    assert "mesh db renumber" not in hint
    assert move_hint(move, None, "last heard x, PL").startswith(
        f"!{_OLD}: heard as !{_NEW} on firmware 2.8 (last heard x, PL), but"
    )
    assert move_json(move, None)["refused"] == "Node !081a2b05 is \x1b[2Jx."


def test_a_migration_in_one_region_outweighs_an_unheard_hint_in_another() -> None:
    """PL stored our node's sighting from before the window: the move is confirmed there."""
    start = _BEFORE.last + HOUR_SECONDS
    scans = [
        (region, scan_keys(seen, _OURS, start=start))
        for region, seen in {"PL": (_BEFORE, _AFTER), "DE": (_AFTER,)}.items()
    ]
    assert _OLD not in scans[0][1].fleet_seen

    moves = key_moves(scans, _OURS)

    assert [move.confirmed for move in moves] == [True]


def _quiet_for(gap: float) -> tuple[KeySeen, KeySeen]:
    """Our node last heard ``gap`` seconds before its key-derived id first was."""
    old = _seen(_OLD, _T0, _T0 + 5 * HOUR_SECONDS, derived=False)
    first = old.last + gap
    return old, _seen(_NEW, first, first + 2 * HOUR_SECONDS, derived=True)


@pytest.mark.parametrize(
    ("days", "confirmed"),
    [
        pytest.param(6, True, id="6-days"),
        pytest.param(7, True, id="exactly-7-days"),
        pytest.param(25, False, id="25-days"),
    ],
)
def test_a_move_is_confirmed_only_within_a_week_of_our_node_going_quiet(
    days: int, confirmed: bool
) -> None:
    """rs87 L1: a key-derived id first heard weeks after our node went quiet may be a clone."""
    old, new = _quiet_for(days * DAY_SECONDS)

    moves = _moves({"PL": (old, new)})

    assert moves == (KeyMove(_OLD, _NEW, confirmed, new.last, ("PL",)),)


def test_a_late_move_with_our_node_heard_after_it_elsewhere_is_no_move() -> None:
    old, new = _quiet_for(25 * DAY_SECONDS)
    later = _seen(_OLD, new.last + HOUR_SECONDS, new.last + 2 * HOUR_SECONDS, derived=False)

    assert _moves({"PL": (old, new), "DE": (later,)}) == ()


def test_a_late_move_heard_while_another_region_heard_our_node_is_no_move() -> None:
    """DE alone sees a migration, but DE heard our node after PL first heard the new id."""
    old, new = _quiet_for(25 * DAY_SECONDS)
    there = _seen(_OLD, new.first + HOUR_SECONDS, new.first + 2 * HOUR_SECONDS, derived=False)
    later = _seen(_NEW, new.first + 10 * HOUR_SECONDS, new.last + DAY_SECONDS, derived=True)

    assert _moves({"PL": (old, new), "DE": (there, later)}) == ()


def test_our_key_long_after_on_an_id_not_derived_from_it_is_no_move() -> None:
    old, new = _quiet_for(25 * DAY_SECONDS)
    elsewhere = _seen(_NEW, new.first, new.last, derived=False)

    scan = scan_keys((old, elsewhere), _OURS, start=_START)

    assert [finding.late for finding in scan.findings] == [False]
    assert _moves({"PL": (old, elsewhere)}) == ()


def test_a_late_move_with_our_node_heard_long_before_in_two_regions_is_unconfirmed() -> None:
    old, new = _quiet_for(25 * DAY_SECONDS)
    earlier = _seen(_OLD, old.first, old.last - HOUR_SECONDS, derived=False)

    moves = _moves({"PL": (old, new), "DE": (earlier, new)})

    assert moves == (KeyMove(_OLD, _NEW, False, new.last, ("PL", "DE")),)


def test_a_late_move_with_our_node_heard_just_before_elsewhere_is_confirmed() -> None:
    old, new = _quiet_for(25 * DAY_SECONDS)
    recent = _seen(_OLD, new.first - 3 * HOUR_SECONDS, new.first - HOUR_SECONDS, derived=False)

    moves = _moves({"PL": (old, new), "DE": (recent,)})

    assert [move.confirmed for move in moves] == [True]


@pytest.mark.parametrize(
    ("gap", "confirmed"),
    [
        pytest.param(7 * DAY_SECONDS, True, id="exactly-7-days"),
        pytest.param(7 * DAY_SECONDS + 1, False, id="7-days-and-a-second"),
        pytest.param(25 * DAY_SECONDS, False, id="25-days"),
    ],
)
def test_a_move_split_across_two_regions_is_dated_over_both(gap: float, confirmed: bool) -> None:
    """r87-check 1: PL heard only our node, DE only the new id, weeks later: a hint, unconfirmed."""
    old, new = _quiet_for(gap)

    moves = _moves({"PL": (old,), "DE": (new,)})

    assert moves == (KeyMove(_OLD, _NEW, confirmed, new.last, ("DE",)),)


def test_a_late_split_move_with_our_node_heard_again_before_it_is_confirmed() -> None:
    """Our node's latest sighting in any region dates the move, not its first region's."""
    old, new = _quiet_for(25 * DAY_SECONDS)
    recent = _seen(_OLD, new.first - 3 * HOUR_SECONDS, new.first - HOUR_SECONDS, derived=False)

    moves = _moves({"PL": (old,), "SE": (recent,), "DE": (new,)})

    assert [move.confirmed for move in moves] == [True]


def test_a_late_split_move_with_our_node_heard_after_it_in_a_third_region_is_no_move() -> None:
    old, new = _quiet_for(25 * DAY_SECONDS)
    later = _seen(_OLD, new.last + HOUR_SECONDS, new.last + 2 * HOUR_SECONDS, derived=False)

    assert _moves({"PL": (old,), "SE": (later,), "DE": (new,)}) == ()


def test_a_late_split_move_with_our_node_heard_after_it_with_another_key_is_no_move() -> None:
    old, new = _quiet_for(25 * DAY_SECONDS)
    later = _seen(
        _OLD, new.last + HOUR_SECONDS, new.last + 2 * HOUR_SECONDS, derived=False, digest=_OTHER
    )

    assert _moves({"PL": (old, later), "DE": (new,)}) == ()


def test_a_split_move_is_dated_by_the_new_id_with_our_key_only() -> None:
    """The new id heard a day after our node with another key does not shorten the silence."""
    old, new = _quiet_for(25 * DAY_SECONDS)
    other = _seen(
        _NEW, old.last + DAY_SECONDS, old.last + 2 * DAY_SECONDS, derived=False, digest=_OTHER
    )

    moves = _moves({"PL": (old,), "DE": (other, new)})

    assert [(move.new, move.confirmed) for move in moves] == [(_NEW, False)]


def test_a_late_move_with_our_node_heard_elsewhere_as_the_new_id_appeared_is_no_move() -> None:
    """rs88 S6a: our node's last sighting at the very second the new id was first heard."""
    old, new = _quiet_for(25 * DAY_SECONDS)
    same = _seen(_OLD, new.first - HOUR_SECONDS, new.first, derived=False)

    assert _moves({"PL": (old, new), "DE": (same,)}) == ()


def test_a_late_move_is_dated_by_the_new_id_with_our_key_only() -> None:
    """rs88 S6b: the new id heard with another key before our node's later sighting elsewhere."""
    old, new = _quiet_for(25 * DAY_SECONDS)
    other = _seen(
        _NEW, old.last + DAY_SECONDS, old.last + 2 * DAY_SECONDS, derived=False, digest=_OTHER
    )
    between = _seen(_OLD, old.last + 3 * DAY_SECONDS, old.last + 4 * DAY_SECONDS, derived=False)

    moves = _moves({"PL": (old, other, new), "DE": (between,)})

    assert [(move.new, move.confirmed) for move in moves] == [(_NEW, False)]


def test_the_new_id_heard_with_another_key_does_not_date_the_move() -> None:
    other = _seen(_NEW, _AFTER.last, _AFTER.last + 9 * HOUR_SECONDS, derived=False, digest=_OTHER)

    (move,) = _moves({"PL": (_BEFORE, _AFTER, other)})

    assert move.last_heard == _AFTER.last


def test_any_other_finding_naming_the_two_ids_with_our_key_rules_the_move_out() -> None:
    clone = KeyFinding(
        FindingKind.CLONE, Severity.CRITICAL, _DIGEST, (_OLD, _NEW), fleet=True, unheard=True
    )
    odd = KeyScan(seen=(), findings=(clone,), fleet_seen=(), derived=())

    assert key_moves([*_scans({"PL": (_BEFORE, _AFTER)}), ("DE", odd)], _OURS) == ()


def _numbered(count: int) -> list[KeyMove]:
    return [KeyMove(f"aa0000{n:02x}", f"bb0000{n:02x}", True, _T0, ("PL",)) for n in range(count)]


def test_up_to_three_hints_are_shown_in_full() -> None:
    moves = _numbered(MOVE_HINTS_SHOWN)

    lines = move_lines(moves, {"aa000000": "A0"})

    assert lines[0] == move_hint(moves[0], "A0")
    assert lines == tuple(move_hint(m, "A0" if m.old == "aa000000" else None) for m in moves)


def test_more_hints_than_three_are_counted_with_where_to_see_them() -> None:
    moves = _numbered(MOVE_HINTS_SHOWN + 2)

    lines = move_lines(moves, {})

    assert lines[:MOVE_HINTS_SHOWN] == tuple(move_hint(m, None) for m in moves[:MOVE_HINTS_SHOWN])
    assert lines[MOVE_HINTS_SHOWN:] == (
        "2 more node(s) on their firmware 2.8 id: `mesh db renumber` lists them",
    )


def test_confirmed_hints_come_first_and_a_hidden_doubt_is_said() -> None:
    """rs89 D89-2: the count must not assert a move a clone could explain."""
    moves = _numbered(MOVE_HINTS_SHOWN + 2)
    doubtful = [dataclasses.replace(m, confirmed=n not in (0, 3)) for n, m in enumerate(moves)]

    lines = move_lines(doubtful, {})

    assert lines == (
        *(move_hint(doubtful[n], None) for n in (1, 2, 4)),
        "2 more node(s) on their firmware 2.8 id, some possibly clones: `mesh db renumber` "
        "lists them",
    )


def test_one_doubtful_move_among_the_hidden_is_enough_to_say_so() -> None:
    """r89-check C3: the rest is one sure move and one a clone could explain."""
    moves = _numbered(MOVE_HINTS_SHOWN + 2)
    moves[1] = dataclasses.replace(moves[1], confirmed=False)

    lines = move_lines(moves, {})

    assert lines == (
        *(move_hint(moves[n], None) for n in (0, 2, 3)),
        "2 more node(s) on their firmware 2.8 id, some possibly clones: `mesh db renumber` "
        "lists them",
    )


def test_an_unconfirmed_hint_that_is_shown_casts_no_doubt_on_the_hidden() -> None:
    moves = _numbered(MOVE_HINTS_SHOWN)
    doubtful = [dataclasses.replace(moves[0], confirmed=False), *moves[1:]]

    lines = move_lines(doubtful, {})

    assert lines == tuple(move_hint(m, None) for m in (moves[1], moves[2], doubtful[0]))


def test_the_hint_cap_is_three() -> None:
    assert MOVE_HINTS_SHOWN == 3


def test_the_command_repeats_the_global_options_given() -> None:
    """rs88 D88-1: the text and the JSON name the same command."""
    move = KeyMove(_OLD, _NEW, True, _T0, ("PL",))
    options = "--db-path 'my nodes.ods'"
    command = f"mesh --db-path 'my nodes.ods' db renumber {_OLD}"

    assert move_command(move, options) == command
    assert move_json(move, "Nod4", options=options)["command"] == command
    assert f"run `{command}`" in move_hint(move, "Nod4", options=options)
    assert move_lines([move], {}, options=options) == (move_hint(move, None, options=options),)


def test_an_unconfirmed_move_s_command_repeats_the_global_options_too() -> None:
    """rs89 T8: the hint tells the operator to run it, on the same database."""
    move = KeyMove(_OLD, _NEW, False, _T0, ("PL",))
    options = "--db-path /x.ods"
    command = f"mesh {options} db renumber {_OLD}"

    hint = move_hint(move, None, options=options)

    assert "may now be" in hint
    assert hint.endswith(f"run `{command}`")
    assert move_lines([move], {}, options=options) == (hint,)
    assert move_json(move, None, options=options)["command"] == command


def test_a_hint_is_terminal_safe_in_its_ids_and_options() -> None:
    """rs89 T9."""
    move = KeyMove("cfa4\x1b[31m", "0851\x1b[31m", True, _T0, ("PL",))

    lines = move_lines([move] * (MOVE_HINTS_SHOWN + 1), {}, options="--db-path 'a\x1b[2J.ods'")

    assert len(lines) == MOVE_HINTS_SHOWN + 1
    assert not any("\x1b" in line for line in lines)


def test_the_count_of_more_hints_repeats_the_global_options_given() -> None:
    lines = move_lines(_numbered(MOVE_HINTS_SHOWN + 1), {}, options="--db-path x.ods")

    assert lines[-1].endswith("`mesh --db-path x.ods db renumber` lists them")


def test_our_node_heard_with_another_key_after_the_new_id_in_another_region_is_no_move() -> None:
    other = _seen(
        _OLD,
        _AFTER.last + 10 * HOUR_SECONDS,
        _AFTER.last + 20 * HOUR_SECONDS,
        derived=False,
        digest=_OTHER,
    )

    assert _moves({"PL": (_BEFORE, _AFTER), "DE": (other,)}) == ()
