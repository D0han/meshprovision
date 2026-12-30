"""``mesh next`` and the nodes that could be asked over the radio who and where they are.

Every command it names is run, as the dry run that it is, and must not be refused.
"""

from __future__ import annotations

import shlex
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest

from meshprovision.cli.probe_options import MAX_NODES
from meshprovision.db.schema import ManagementMode
from meshprovision.dm.airtime import write_journal
from meshprovision.errors import ExitCode
from meshprovision.learn.asked import ASKED_FILENAME, Asked, note_asked
from meshprovision.learn.decide import Skip, Trust
from meshprovision.learn.journal import Entry, EntryKind, append_entries, database_name
from meshprovision.remote.airtime_share import AirtimeCharge
from tests.e2e.conftest import invoke
from tests.e2e.test_e2e_dm_seed import _node
from tests.e2e.test_e2e_todo import (
    _NOW,
    Fleet,
    Page,
    Show,
    _keys,
    _no_socket,
    _note,
    _still,
    cache,
    page,
)

if TYPE_CHECKING:
    from click.testing import CliRunner

pytestmark = pytest.mark.e2e
__all__ = ["_no_socket", "_still", "cache", "page"]

_WHOLE: Final[dict[str, Any]] = {
    "long_name": "Hilltop",
    "hw_model": "RAK4631",
    "gps_lat": 50.1,
    "gps_lon": 20.1,
    "last_updated_ts": _NOW - timedelta(days=9),
}
_OBSERVED: Final[dict[str, Any]] = {
    **_WHOLE,
    "management": ManagementMode.OBSERVED,
    "firmware_version": "2.7.11",
    "build_env": "rak4631",
}
_ASKED = Asked("deadbe0a", "deadbe01", _NOW - timedelta(hours=13), True, True)


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("meshprovision.cli.probe_select.time.time", _NOW.timestamp)


@pytest.fixture
def one(seed_db: Fleet) -> Any:
    """A gateway whose row is whole, and a node whose row has the changes given."""

    def _seed(**changes: Any) -> Path:
        return seed_db(
            nodes=[
                _node("deadbe01", "HILL", **{**_OBSERVED, "fleet": "hills", **changes}),
                _node("deadbe0a", "BASE", **{**_WHOLE, "fleet": "hills"}),
            ],
            keys=_keys("deadbe01", "deadbe0a"),
        )

    return _seed


def _probes(shown: Page) -> list[dict[str, Any]]:
    return [item for item in shown.items if (item["command"] or "").startswith("mesh probe")]


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"long_name": ""}, "no name"),
        ({"short_name": ""}, "no name"),
        ({"hw_model": ""}, "no hardware"),
        ({"gps_lat": None, "gps_lon": None}, "no position"),
        ({"hw_model": "", "gps_lat": None, "gps_lon": None}, "no hardware, position"),
        ({"last_updated_ts": None}, "nothing ever confirmed its row"),
    ],
)
def test_a_row_that_lacks_something_leads_to_a_dry_run_that_is_allowed(
    runner: CliRunner, env: dict[str, str], page: Show, one: Any, changes: Any, why: str
) -> None:
    one(**changes)

    [item] = _probes(page())

    assert item["command"] == "mesh probe deadbe01 --gateway deadbe0a"
    assert (item["kind"], item["node_id"]) == ("database", "deadbe01")
    assert f"deadbe01: {why})" in item["text"]
    result = invoke(runner, shlex.split(item["command"])[1:], env)
    assert result.exit_code == ExitCode.OK, result.output


@pytest.mark.parametrize("changes", [{}, {"firmware_version": ""}])
def test_a_whole_row_and_an_empty_version_are_no_reason(page: Show, one: Any, changes: Any) -> None:
    one(**changes)
    assert _probes(page()) == []


@pytest.mark.parametrize(
    ("entry", "is_named"),
    [
        (_ASKED, True),  # answered, but the answer went nowhere
        (replace(_ASKED, at=_NOW - timedelta(hours=11)), False),
        (replace(_ASKED, at=_NOW - timedelta(hours=11), is_answered=False), False),
        (replace(_ASKED, at=_NOW - timedelta(hours=11), is_received=False), False),
        (replace(_ASKED, is_answered=False), True),
        (replace(_ASKED, recorded_in="here"), False),  # it has no position; do not ask for ever
    ],
)
def test_one_question_settles_it(
    page: Show, one: Any, cache: Path, entry: Asked, is_named: bool
) -> None:
    path = one(gps_lat=None, gps_lon=None)
    here = database_name(path) if entry.recorded_in else ""
    assert note_asked(cache, replace(entry, recorded_in=here))
    assert bool(_probes(page())) is is_named


def _seen(path: Path, **changes: Any) -> Entry:
    fields: dict[str, Any] = {
        "column": "long_name",
        "before": "Hilltop",
        "after": "New hill",
        "trust": Trust.HEARD,
        **changes,
    }
    at = _NOW - timedelta(hours=1)
    return Entry(
        EntryKind.DIFFERS,
        at,
        database_name(path),
        "deadbe01",
        "Hilltop",
        fields["column"],
        fields["before"],
        fields["after"],
        "gateway deadbe0a",
        fields["trust"],
        at,
        reason=Skip.NOT_DATED,
    )


@pytest.mark.parametrize(
    ("changes", "is_named"),
    [
        ({}, True),
        ({"trust": Trust.AGGREGATOR}, False),
        ({"column": "key"}, False),  # a probe would be refused or be a conflict
        ({"before": "Older hill"}, False),  # the cell was changed since
    ],
)
def test_what_a_scan_saw_differ_after_the_last_question_is_a_reason(
    page: Show, one: Any, cache: Path, changes: Any, is_named: bool
) -> None:
    path = one()
    assert note_asked(cache, replace(_ASKED, recorded_in=database_name(path)))
    assert append_entries(cache, [_seen(path, **changes)])

    found = _probes(page())

    assert bool(found) is is_named
    if is_named:
        assert "a device heard something else of it" in found[0]["text"]


def test_a_difference_from_before_the_last_question_is_settled(
    page: Show, one: Any, cache: Path
) -> None:
    path = one()
    assert append_entries(cache, [replace(_seen(path), at=_NOW - timedelta(hours=20))])
    assert note_asked(cache, replace(_ASKED, recorded_in=database_name(path)))
    assert _probes(page()) == []


def test_a_node_that_is_silent_now_is_not_named_for_a_later_difference(
    page: Show, one: Any, cache: Path
) -> None:
    path = one()
    lately = replace(_ASKED, at=_NOW - timedelta(hours=2), recorded_in=database_name(path))
    assert note_asked(cache, lately)
    assert append_entries(cache, [_seen(path)])
    assert _probes(page()) == []


def test_a_node_that_may_not_be_asked_yet_is_not_named(
    page: Show, seed_db: Fleet, cache: Path
) -> None:
    _many(seed_db, 2)
    (cache / "dm").mkdir(mode=0o700, exist_ok=True)
    just_now = AirtimeCharge(_NOW.timestamp() - 20, "!deadbe11", 1.0)
    assert write_journal(cache, (just_now,))
    assert [item["command"] for item in _probes(page())] == [
        "mesh probe deadbe12 --gateway deadbe0a"
    ]


def test_no_more_nodes_are_named_than_mesh_probe_takes(
    page: Show, seed_db: Fleet, env: dict[str, str]
) -> None:
    template = Path(env["MESHPROVISION_TEMPLATE_PATH"])
    template.write_text(template.read_text().replace("LONG_FAST", "SHORT_FAST"))
    _many(seed_db, 7)
    [item] = _probes(page())
    assert len(item["command"].split()) == len(["mesh", "probe", "--gateway", "id"]) + MAX_NODES
    assert "and 2 more" in item["text"]


def test_the_gateway_of_the_settings_need_not_be_typed(
    page: Show, one: Any, env: dict[str, str]
) -> None:
    one(hw_model="")
    env["MESHPROVISION_GATEWAY"] = "deadbe0a"
    assert [item["command"] for item in _probes(page())] == ["mesh probe deadbe01"]


def test_a_gateway_that_would_be_refused_is_not_named(
    page: Show, one: Any, env: dict[str, str]
) -> None:
    one(hw_model="")
    env["MESHPROVISION_GATEWAY"] = "deadbe77"
    assert _probes(page()) == []


def _many(seed_db: Fleet, count: int) -> None:
    ids = [f"deadbe{n:02x}" for n in range(0x11, 0x11 + count)]
    lacking = {**_OBSERVED, "hw_model": "", "fleet": "hills"}
    seed_db(
        nodes=[
            *(_node(node, node[-2:], **lacking) for node in ids),
            _node("deadbe0a", "BASE", **{**_WHOLE, "fleet": "hills"}),
        ],
        keys=_keys(*ids, "deadbe0a"),
    )


def test_only_as_many_are_named_as_the_hour_has_room_for(
    runner: CliRunner, env: dict[str, str], page: Show, seed_db: Fleet, cache: Path
) -> None:
    _many(seed_db, 7)
    [item] = _probes(page())
    assert item["command"] == ("mesh probe deadbe11 deadbe12 deadbe13 deadbe14 --gateway deadbe0a")
    assert "and 3 more" in item["text"]
    result = invoke(runner, shlex.split(item["command"])[1:], env)
    assert result.exit_code == ExitCode.OK, result.output

    (cache / "dm").mkdir(mode=0o700, exist_ok=True)
    spent = AirtimeCharge(_NOW.timestamp() - 600, "!deadbe77", 25.0)
    assert write_journal(cache, (spent,))
    assert [item["command"] for item in _probes(page())] == [
        "mesh probe deadbe11 --gateway deadbe0a"
    ]


def test_a_node_in_a_transfer_is_left_alone(page: Show, seed_db: Fleet, cache: Path) -> None:
    lacking = {**_WHOLE, "hw_model": ""}
    seed_db(
        nodes=[
            _node("deadbe01", "EX01", **lacking),
            _node("deadbe02", "EX02", firmware_version="2.8.4.2612010000", **lacking),
            _node("deadbe0a", "BASE", **_WHOLE),
        ],
        keys=_keys("deadbe01", "deadbe02", "deadbe0a"),
    )
    _note(cache, 1)
    assert _probes(page()) == []


def test_two_nodes_of_your_own_that_could_ask_are_both_named(page: Show, seed_db: Fleet) -> None:
    seed_db(
        nodes=[
            _node("deadbe01", "HILL", **{**_OBSERVED, "hw_model": ""}),
            _node("deadbe0a", "BASE", **_WHOLE),
            _node("deadbe0b", "ROOF", **_WHOLE),
        ],
        keys=_keys("deadbe01", "deadbe0a", "deadbe0b"),
    )
    [item] = _probes(page())
    assert item["command"] == "mesh probe deadbe01 --gateway <GATEWAY>"
    assert "(gateway: deadbe0a, deadbe0b)" in item["text"]


def test_the_gateway_used_last_is_named_among_several(
    page: Show, seed_db: Fleet, cache: Path
) -> None:
    seed_db(
        nodes=[
            _node("deadbe01", "HILL", **{**_OBSERVED, "hw_model": ""}),
            _node("deadbe0a", "BASE", **_WHOLE),
            _node("deadbe0b", "ROOF", **_WHOLE),
        ],
        keys=_keys("deadbe01", "deadbe0a", "deadbe0b"),
    )
    assert note_asked(cache, replace(_ASKED, gateway="deadbe0b"))
    [item] = _probes(page())
    assert item["command"] == "mesh probe deadbe01 --gateway deadbe0b"
    assert (cache / ASKED_FILENAME).exists()


def test_a_friends_node_is_no_gateway_to_name(page: Show, seed_db: Fleet, cache: Path) -> None:
    seed_db(
        nodes=[
            _node("deadbe01", "HILL", **{**_OBSERVED, "hw_model": ""}),
            _node("deadbe02", "MILL", **_OBSERVED),
        ],
        keys=_keys("deadbe01", "deadbe02"),
    )
    assert _probes(page()) == []


def test_the_gateway_used_last_is_not_asked_through_another(
    page: Show, seed_db: Fleet, cache: Path
) -> None:
    seed_db(
        nodes=[
            _node("deadbe01", "HILL", **_WHOLE),
            _node("deadbe0a", "BASE", **{**_WHOLE, "hw_model": ""}),
        ],
        keys=_keys("deadbe01", "deadbe0a"),
    )
    assert note_asked(cache, _ASKED)
    assert _probes(page()) == []


def test_one_fleet_only(page: Show, one: Any) -> None:
    one(hw_model="", fleet="town")
    assert _probes(page("--fleet", "hills")) == []
    assert len(_probes(page("--fleet", "town"))) == 1
