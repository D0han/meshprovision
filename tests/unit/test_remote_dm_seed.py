"""The offline rules of ``!seed`` and ``!seed stop``: what they refuse, and what they state."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from meshprovision.dm.parse import DmCommand
from meshprovision.remote.budget import MAX_REPLY_BYTES, REQUEST_BYTES
from meshprovision.remote.dm_plan import MESSAGE_FRAMING_BYTES, DmPlan, plan_dm
from meshprovision.remote.dm_render import dm_plan_to_json, render_dm_text
from meshprovision.remote.dm_seed import SEED_DUTY_PERCENT, SEED_SECONDS_PER_HOUR
from meshprovision.remote.ledger import command_ledger
from meshprovision.remote.plan_types import (
    AirUtilReading,
    DirectsList,
    SeedFacts,
    SeedNote,
    SeedTarget,
    Verdict,
)
from tests.unit.test_remote_dm_plan import (
    NODE,
    NOW,
    TINY,
    _charge,
    _dest,
    _gateway,
    _inputs,
    _message,
    _notes,
    _refusals,
)

pytestmark = pytest.mark.unit

TARGET = "!deadbe02"
OLDER = "2.8.4.2612010000"


def _target(**overrides: Any) -> SeedTarget:
    fields: dict[str, Any] = {
        "label": TARGET,
        "found": True,
        "firmware": OLDER,
        "build_env": TINY,
        **overrides,
    }
    return SeedTarget(**fields)


def _seed(
    *,
    target: SeedTarget | None = None,
    notes: tuple[SeedNote, ...] | None = (),
    directs: DirectsList | None = None,
    **overrides: Any,
) -> DmPlan:
    facts = SeedFacts(target or _target(), notes, directs)
    return plan_dm(_inputs(**{"command": DmCommand.SEED, "seed": facts, **overrides}))


def _stop(**overrides: Any) -> DmPlan:
    return plan_dm(_inputs(**{"command": DmCommand.SEED_STOP, **overrides}))


def test_an_allowed_seed_and_its_exact_text() -> None:
    plan = _seed()

    assert _refusals(plan) == []
    assert plan.verdict is Verdict.ALLOWED
    assert plan.text == "!seed !deadbe02"
    assert len(plan.text) + MESSAGE_FRAMING_BYTES - 10 <= REQUEST_BYTES  # no ids to answer to
    assert _notes(plan) == ["path_unknown", "seed_airtime"]


def test_the_stop_and_its_exact_text() -> None:
    plan = _stop()

    assert (_refusals(plan), plan.text) == ([], "!seed stop")
    assert "seed_airtime" not in _notes(plan)


@pytest.mark.parametrize(
    ("overrides", "codes"),
    [
        ({"target": _target(label=NODE)}, ["target_is_node"]),
        ({"target": SeedTarget(TARGET, False)}, ["target_not_in_database"]),
        ({"target": _target(archived=True)}, ["target_not_in_database"]),
        ({"build_env": "", "target": _target()}, ["no_lora_ota"]),
        ({"target": _target(build_env="")}, ["target_no_lora_ota"]),
        ({"target": _target(build_env="  ")}, ["target_no_lora_ota"]),
        (
            {"build_env": "rak4631", "target": _target(build_env="rak4631")},
            ["no_lora_ota", "target_no_lora_ota"],
        ),
        ({"target": _target(build_env="rak4631")}, ["target_no_lora_ota", "build_mismatch"]),
        ({"target": _target(build_env="rak4631-tiny-router")}, ["build_mismatch"]),
        ({"build_env": "seeed_solar-tiny-router"}, ["build_mismatch"]),
        # A hub passes images on, but cannot install one.
        (
            {"build_env": "rak4631-ota-hub", "target": _target(build_env="rak4631-ota-hub")},
            ["target_no_lora_ota"],
        ),
        ({"target": _target(firmware="2.8.4.2612262108")}, ["same_version"]),
        ({"target": _target(firmware=" 2.8.4.2612262108 ")}, ["same_version"]),
        ({"notes": None}, ["seed_active"]),
        ({"notes": (SeedNote(NODE, "!deadbe03", NOW - 90_000, OLDER),)}, ["seed_active"]),
        ({"notes": (SeedNote(NODE, TARGET, NOW - 5, OLDER, confirmed=True),)}, ["seed_active"]),
        ({"notes": (SeedNote("!deadbe04", TARGET, NOW - 5, OLDER),)}, ["seed_active"]),
        ({"gateway": _gateway(label=NODE)}, ["gateway_is_destination"]),
        ({"journal": (_charge(5),)}, ["too_soon"]),
        ({"journal": (_charge(600, 36.0),)}, ["budget_spent"]),
    ],
)
def test_each_seed_refusal(overrides: dict[str, Any], codes: list[str]) -> None:
    assert _refusals(_seed(**overrides)) == codes


def test_an_unrecorded_target_version_does_not_refuse() -> None:
    assert _refusals(_seed(target=_target(firmware=""))) == []


def test_two_unrecorded_versions_are_not_called_the_same() -> None:
    plan = _seed(destination=_dest(firmware=""), target=_target(firmware=""))

    assert _refusals(plan) == ["not_a_fork_build"]


def test_the_refusals_name_what_is_wrong() -> None:
    mismatch = _message(_seed(target=_target(build_env="rak4631-tiny-router")), "build_mismatch")
    same = _message(_seed(target=_target(firmware="2.8.4.2612262108")), "same_version")
    unknown = _message(_seed(target=_target(build_env="")), "target_no_lora_ota")

    assert TINY in mismatch
    assert "rak4631-tiny-router" in mismatch
    assert f"the image {NODE} holds" in same
    assert "`mesh dm import deadbe02 ver FILE --record`" in unknown


@pytest.mark.parametrize(
    ("age", "said"),
    [(-50.0, "0 min ago"), (3_599.0, "59 min ago"), (3_600.0, "1 h ago"), (180_000.0, "50 h ago")],
)
def test_a_running_transfer_is_named_with_how_to_end_it(age: float, said: str) -> None:
    message = _message(_seed(notes=(SeedNote(NODE, "!deadbe03", NOW - age, OLDER),)), "seed_active")

    assert f"{NODE} was asked to send the image it holds to !deadbe03 {said}" in message
    assert "`mesh dm seed-stop deadbe01 " in message
    assert "dm/seeds.json" in message


def test_the_nodes_own_transfer_is_named_before_that_of_another() -> None:
    notes = (
        SeedNote("!deadbe04", "!deadbe05", NOW, OLDER),
        SeedNote(NODE, "!deadbe03", NOW, OLDER),
    )

    assert "!deadbe03" in _message(_seed(notes=notes), "seed_active")


def test_the_airtime_exception_is_stated() -> None:
    assert SEED_DUTY_PERCENT == 2
    assert SEED_SECONDS_PER_HOUR == 72
    message = _message(_seed(), "seed_airtime")

    for phrase in ("2 %", "72 s per hour", "twice", "exception", "hours to days", "direct neighbo"):
        assert phrase in message
    assert "`mesh dm seed-stop deadbe01 --gateway deadbe0a" in message


_DAY = 24 * 3600


@pytest.mark.parametrize(
    ("directs", "warns"),
    [
        (None, False),
        (DirectsList(NOW - 60, frozenset({"!deadbe03"})), True),
        (DirectsList(NOW - 60, frozenset()), True),
        (DirectsList(NOW - 60, frozenset({"!deadbe03", TARGET})), False),
        (DirectsList(NOW - _DAY, frozenset({"!deadbe03"})), True),
        (DirectsList(NOW - _DAY - 1, frozenset({"!deadbe03"})), False),
    ],
)
def test_a_target_the_sender_did_not_list_is_a_warning_and_never_a_refusal(
    directs: DirectsList | None, warns: bool
) -> None:
    plan = _seed(directs=directs)

    assert _refusals(plan) == []
    assert ("target_not_listed" in _notes(plan)) is warns


def test_the_warning_names_the_age_of_the_list_and_how_to_get_a_new_one() -> None:
    old = DirectsList(NOW - 7_300, frozenset())

    message = _message(_seed(directs=old), "target_not_listed")

    assert f"{TARGET} is not in the list of direct neighbours of {NODE}, stored 2 h ago" in message
    assert "NOT DIRECT" in message
    assert "`mesh dm ask deadbe01 directs --gateway deadbe0a --transmit`" in message


def test_a_gateway_as_target_is_allowed_with_a_warning() -> None:
    plan = _seed(target=_target(label="!deadbe0a"))

    assert _refusals(plan) == []
    assert "target_is_gateway" in _notes(plan)
    assert "target_is_gateway" not in _notes(_seed())


@pytest.mark.parametrize("build", ["", "rak4631", "rak4631-ota-hub"])
def test_a_stop_needs_no_recorded_build_and_ignores_the_notes(build: str) -> None:
    assert _refusals(_stop(build_env=build)) == []


@pytest.mark.parametrize("spent", [20.0, 36.0, 500.0])
def test_a_stop_is_not_held_back_by_the_spent_budget(spent: float) -> None:
    """It ends 72 s of airtime an hour. That it goes over the share is still said."""
    over = _stop(journal=(_charge(600, spent),))

    assert _refusals(over) == []
    assert "largest_replies_over_share" in _notes(over) or spent == 20.0
    assert _refusals(_seed(journal=(_charge(600, 36.0),))) == ["budget_spent"]


def test_a_stop_is_not_held_back_by_a_busy_node() -> None:
    """Sending the image is part of what keeps it busy."""
    busy = _dest(air_util_tx=AirUtilReading(9.0, 600.0))

    assert _refusals(_stop(destination=busy)) == []
    assert _refusals(_seed(destination=busy)) == ["destination_busy"]
    assert _refusals(_stop(destination=busy, journal=(_charge(5),))) == ["too_soon"]
    assert _refusals(_stop(destination=busy, journal=None)) == ["budget_spent"]
    assert "busy_unknown" in _notes(_stop(destination=_dest(air_util_tx=None)))


def test_a_stop_over_the_share_by_itself_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    def _dear(*args: Any, **kwargs: Any) -> Any:
        ledger = command_ledger(*args, **kwargs)
        return dataclasses.replace(ledger, relay_seconds=40.0)

    monkeypatch.setattr("meshprovision.remote.dm_plan.command_ledger", _dear)

    assert _refusals(_stop()) == []
    assert _refusals(_seed()) == ["over_polite_share"]


@pytest.mark.parametrize(
    ("journal", "code"), [((_charge(59, 0.1),), "too_soon"), (None, "budget_spent")]
)
def test_a_stop_still_waits_for_the_gap_and_needs_a_readable_journal(
    journal: Any, code: str
) -> None:
    """Without the journal it could not be charged, and when the last command went is unknown."""
    assert _refusals(_stop(journal=journal)) == [code]


def test_a_seed_without_a_target_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="target"):
        plan_dm(_inputs(command=DmCommand.SEED))


@pytest.mark.parametrize("plan", [_seed(), _stop()])
def test_an_answer_is_charged_as_the_largest_packet_as_a_result_may_follow(plan: DmPlan) -> None:
    assert plan.reply.reply_bytes == (MAX_REPLY_BYTES,)
    assert plan.estimate is not None
    ledger = plan.estimate.ledger
    assert ledger.relay_seconds == ledger.relay_largest_replies_seconds
    assert "answer_not_seen" not in _notes(plan)


def test_the_reports_name_the_target() -> None:
    plan = _seed()
    document = dm_plan_to_json(plan)

    assert render_dm_text(plan).startswith("Dry run of !seed !deadbe02 to !deadbe01: ")
    assert (document["command"], document["seed_target"]) == ("seed", TARGET)
    assert "seed_target" not in dm_plan_to_json(_stop())
    assert "seed_target" not in dm_plan_to_json(plan_dm(_inputs()))


def test_other_commands_do_not_look_at_the_transfers() -> None:
    inputs = dataclasses.replace(_inputs(), seed=SeedFacts(_target(label=NODE), None))

    assert _refusals(plan_dm(inputs)) == []
