"""The offline planner of one admin command: every refusal, every note, and the airtime.

The airtime goldens were computed by a script that imports nothing from
``meshprovision.remote``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from meshprovision.dm.parse import DmCommand
from meshprovision.remote.dm_plan import (
    COMMAND_REPLIES,
    DM_NOTE_ORDER,
    DM_REFUSAL_ORDER,
    MAX_EXTRA_PAGES,
    MESSAGE_FRAMING_BYTES,
    MIN_COMMAND_GAP_SECONDS,
    AirtimeCharge,
    DmInputs,
    DmPlan,
    extra_pages,
    extra_pages_seconds,
    plan_dm,
    seconds_since_command,
    spent_seconds,
    with_charge,
)
from meshprovision.remote.plan_types import (
    AirUtilReading,
    Destination,
    DmNoteCode,
    DmRefusalCode,
    Gateway,
    GatewayAuthorization,
    NoteCode,
    RefusalCode,
    Verdict,
)

pytestmark = pytest.mark.unit

KEY = bytes(range(32))
NODE = "!deadbe01"
FORK = "2.8.4.2612262108"
TINY = "seeed_solar-tiny-router-gps"
NOW = 1_800_000_000.0


def _dest(**overrides: Any) -> Destination:
    fields: dict[str, Any] = {
        "label": NODE,
        "found": True,
        "template_managed": True,
        "firmware": FORK,
        "authorized_keys": frozenset({KEY}),
        "key_recorded": True,
        "air_util_tx": AirUtilReading(1.0, 60.0),
        **overrides,
    }
    return Destination(**fields)


def _gateway(**overrides: Any) -> Gateway:
    fields: dict[str, Any] = {
        "label": "!deadbe0a",
        "found": True,
        "firmware": "2.8.4",
        "public_key": KEY,
        **overrides,
    }
    return Gateway(**fields)


def _inputs(**overrides: Any) -> DmInputs:
    fields: dict[str, Any] = {
        "destination": _dest(),
        "gateway": _gateway(),
        "region": "EU_868",
        "preset": "LONG_FAST",
        "hop_limit": 3,
        "override_duty_cycle": False,
        "command": DmCommand.VER,
        "build_env": TINY,
        "journal": (),
        "now": NOW,
        **overrides,
    }
    return DmInputs(**fields)


def _plan(**overrides: Any) -> DmPlan:
    return plan_dm(_inputs(**overrides))


def _refusals(plan: DmPlan) -> list[str]:
    return [finding.code.value for finding in plan.refusals]


def _notes(plan: DmPlan) -> list[str]:
    return [finding.code.value for finding in plan.notes]


def _message(plan: DmPlan, code: str) -> str:
    return next(f.message for f in (*plan.refusals, *plan.notes) if f.code.value == code)


def _charge(age: float, seconds: float = 1.0, node: str = NODE) -> AirtimeCharge:
    return AirtimeCharge(time=NOW - age, node=node, relay_seconds=seconds)


def test_an_allowed_command() -> None:
    plan = _plan()

    assert plan.verdict is Verdict.ALLOWED
    assert _refusals(plan) == []
    assert plan.text == "!ver"
    assert plan.gateway_authorization is GatewayAuthorization.AUTHORIZED
    assert plan.gateway_attempts == 5
    assert _notes(plan) == ["path_unknown"]


@pytest.mark.parametrize(
    ("overrides", "codes"),
    [
        ({"destination": Destination(NODE, False)}, ["not_in_database"]),
        ({"destination": _dest(archived=True)}, ["archived"]),
        ({"destination": _dest(template_managed=False)}, ["not_template_managed"]),
        ({"destination": _dest(firmware="2.8.4.9634bd4")}, ["not_a_fork_build"]),
        ({"destination": _dest(firmware="")}, ["not_a_fork_build"]),
        ({"destination": _dest(firmware="2.8.4")}, ["not_a_fork_build"]),
        ({"command": DmCommand.OTA, "build_env": "rak4631"}, ["no_lora_ota"]),
        ({"command": DmCommand.OTA, "build_env": ""}, ["no_lora_ota"]),
        ({"destination": _dest(key_recorded=False)}, ["target_key_unknown"]),
        ({"region": "US"}, ["region_not_modelled"]),
        ({"region": "US", "journal": None}, ["region_not_modelled", "budget_spent"]),
        ({"preset": None, "journal": None}, ["preset_not_modelled", "budget_spent"]),
        ({"preset": None}, ["preset_not_modelled"]),
        ({"preset": "SHORT_TURBO"}, ["preset_not_modelled"]),
        ({"override_duty_cycle": True}, ["override_duty_cycle"]),
        ({"gateway": _gateway(label=NODE)}, ["gateway_is_destination"]),
        ({"gateway": Gateway("!deadbe0a", False)}, ["gateway_not_in_database"]),
        ({"gateway": _gateway(archived=True)}, ["gateway_not_in_database"]),
        ({"gateway": _gateway(public_key=None)}, ["gateway_key_unknown"]),
        ({"destination": _dest(authorized_keys=frozenset())}, ["gateway_not_authorized"]),
        ({"destination": _dest(air_util_tx=AirUtilReading(5.1, 60.0))}, ["destination_busy"]),
        ({"command": DmCommand.DIRECTS, "preset": "LONG_SLOW"}, ["over_polite_share"]),
        ({"journal": (_charge(600, 34.0),)}, ["budget_spent"]),
        ({"journal": None}, ["budget_spent"]),
        ({"journal": (_charge(59),)}, ["too_soon"]),
    ],
)
def test_each_refusal(overrides: dict[str, Any], codes: list[str]) -> None:
    plan = _plan(**overrides)

    assert _refusals(plan) == codes
    assert plan.verdict is Verdict.REFUSED


def test_refusals_are_reported_together_in_report_order() -> None:
    plan = _plan(
        destination=_dest(
            archived=True,
            template_managed=False,
            firmware="",
            authorized_keys=frozenset(),
            key_recorded=False,
            air_util_tx=AirUtilReading(9.0, 60.0),
        ),
        command=DmCommand.OTA,
        build_env="",
        override_duty_cycle=True,
        journal=(_charge(5, 36.0),),
    )

    assert _refusals(plan) == [
        "archived",
        "not_template_managed",
        "not_a_fork_build",
        "no_lora_ota",
        "target_key_unknown",
        "override_duty_cycle",
        "gateway_not_authorized",
        "destination_busy",
        "budget_spent",
        "too_soon",
    ]


def test_every_code_of_this_planner_has_a_place_in_the_report() -> None:
    assert set(DmRefusalCode) <= set(DM_REFUSAL_ORDER)
    assert set(DmNoteCode) <= set(DM_NOTE_ORDER)
    assert len(set(DM_REFUSAL_ORDER)) == len(DM_REFUSAL_ORDER)
    assert len(set(DM_NOTE_ORDER)) == len(DM_NOTE_ORDER)
    never = {
        RefusalCode.FIRMWARE_UNKNOWN,
        RefusalCode.FIRMWARE_TOO_OLD,
        RefusalCode.SECTION_NOT_IN_TEMPLATE,
        RefusalCode.FULL_DIFF_ON_SLOW_PRESET,
        RefusalCode.SECURITY_BELOW_2_8,
    }
    assert set(RefusalCode) - set(DM_REFUSAL_ORDER) == never
    assert set(NoteCode) - set(DM_NOTE_ORDER) == {
        NoteCode.SECURITY_SKIPPED,
        NoteCode.NEVER_WRITTEN,
    }


def test_an_unknown_version_says_how_to_record_it_and_an_upstream_one_does_not() -> None:
    unknown = _message(_plan(destination=_dest(firmware="")), "not_a_fork_build")
    upstream = _message(_plan(destination=_dest(firmware="2.8.4.9634bd4")), "not_a_fork_build")

    assert "none recorded" in unknown
    assert "`mesh dm import deadbe01 ver FILE --record`" in unknown
    assert "`mesh adopt`" in unknown
    assert "2.8.4.9634bd4" in upstream
    assert "--record" not in upstream


def test_an_unknown_build_says_how_to_record_it_and_a_known_one_does_not() -> None:
    unknown = _message(_plan(command=DmCommand.OTA, build_env=""), "no_lora_ota")
    known = _message(_plan(command=DmCommand.OTA, build_env="rak4631"), "no_lora_ota")

    assert "--record" in unknown
    assert "rak4631" in known
    assert "--record" not in known


@pytest.mark.parametrize("command", [DmCommand.VER, DmCommand.HELP, DmCommand.DIRECTS])
@pytest.mark.parametrize("build", ["", "rak4631", "rak4631-ota-hub"])
def test_other_commands_need_only_a_fork_build_but_say_what_was_never_seen(
    command: DmCommand, build: str
) -> None:
    plan = _plan(command=command, build_env=build)

    assert plan.verdict is Verdict.ALLOWED
    assert "answer_not_seen" in _notes(plan)
    assert (build or "no build is recorded") in _message(plan, "answer_not_seen")


def test_ota_is_allowed_on_a_hub_with_a_note_and_on_a_node_without() -> None:
    hub = _plan(command=DmCommand.OTA, build_env="rak4631-ota-hub")
    node = _plan(command=DmCommand.OTA)

    assert (hub.verdict, "answer_not_seen" in _notes(hub)) == (Verdict.ALLOWED, True)
    assert (node.verdict, "answer_not_seen" in _notes(node)) == (Verdict.ALLOWED, False)


@pytest.mark.parametrize("destination", [Destination(NODE, False), _dest(firmware="2.8.4.9634bd4")])
def test_no_build_note_for_a_node_refused_as_no_fork_build(destination: Destination) -> None:
    assert "answer_not_seen" not in _notes(_plan(destination=destination, build_env="rak4631"))


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"gateway": _gateway(firmware="")}, "gateway_assumed"),
        ({"destination": _dest(firmware="2.7.26.2606010000")}, "admin_key_fallback"),
        ({"preset": "LONG_MODERATE"}, "two_frequency_slots"),
        ({"destination": _dest(air_util_tx=None)}, "busy_unknown"),
        ({"command": DmCommand.DIRECTS}, "page_count_unknown"),
        (
            {"command": DmCommand.OTA, "journal": (_charge(600, 33.5),)},
            "largest_replies_over_share",
        ),
        ({"journal": (_charge(600, 33.0),)}, "worst_case_over_share"),
    ],
)
def test_each_note(overrides: dict[str, Any], code: str) -> None:
    plan = _plan(**overrides)

    assert plan.verdict is Verdict.ALLOWED
    assert code in _notes(plan)
    assert code not in _notes(_plan())


def test_notes_are_in_report_order() -> None:
    plan = _plan(
        destination=_dest(air_util_tx=None, firmware="2.7.26.2606010000"),
        gateway=_gateway(firmware=""),
        command=DmCommand.DIRECTS,
        build_env="",
        preset="LONG_MODERATE",
        journal=(_charge(600, 5.0),),
    )

    others = {
        DmNoteCode.IMAGE_OLDER,
        DmNoteCode.IMAGE_SAME,
        DmNoteCode.IMAGE_AGE_UNKNOWN,
        DmNoteCode.SEED_AIRTIME,
        DmNoteCode.TARGET_NOT_LISTED,
        DmNoteCode.TARGET_IS_GATEWAY,
        DmNoteCode.INSTALL_REBOOTS,
    }
    assert _notes(plan) == [code.value for code in DM_NOTE_ORDER if code not in others]


# --- airtime ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("preset", "command", "typical", "worst", "largest"),
    [
        ("SHORT_FAST", "ver", 0.236288, 0.236288, 0.259328),
        ("SHORT_FAST", "directs", 0.544256, 0.544256, 0.667136),
        ("LONG_FAST", "ver", 2.551808, 3.752952, 2.797568),
        ("LONG_FAST", "ota", 2.142208, 3.150552, 2.797568),
        ("LONG_FAST", "help", 2.060288, 3.030072, 2.797568),
        ("LONG_FAST", "directs", 5.881856, 8.650464, 7.110656),
        ("LONG_MODERATE", "directs", 27.966144, 35.102048, 34.214592),
        ("LONG_SLOW", "ver", 25.378368, 29.22064, 27.79296),
    ],
)
def test_the_airtime_of_a_command(
    preset: str, command: str, typical: float, worst: float, largest: float
) -> None:
    estimate = _plan(preset=preset, command=DmCommand(command)).estimate

    assert estimate is not None
    assert estimate.ledger.relay_seconds == pytest.approx(typical, abs=5e-6)
    assert estimate.ledger_worst_case.relay_seconds == pytest.approx(worst, abs=5e-6)
    assert estimate.ledger.relay_largest_replies_seconds == pytest.approx(largest, abs=5e-6)
    assert (estimate.ledger.cw, estimate.ledger_worst_case.cw) == (7, 8)


def test_how_many_packets_each_reply_is_charged_as() -> None:
    assert {c.value: (len(r.reply_bytes), r.max_packets) for c, r in COMMAND_REPLIES.items()} == {
        "ver": (1, 1),
        "ota": (1, 1),
        "help": (1, 1),
        "directs": (3, 3),
        "seed": (1, 1),
        "seed-stop": (1, 1),
        "install": (1, 1),
    }


def test_no_captured_reply_is_longer_than_what_is_charged() -> None:
    for path in (Path(__file__).parent / "dm_replies").glob("*.json"):
        reply = json.loads(path.read_text(encoding="utf-8"))
        if reply["command"] is None:
            continue  # nobody asked for it, so no command is charged for it
        charged = COMMAND_REPLIES[DmCommand(reply["command"])].reply_bytes

        assert len(reply["parts"]) <= len(charged), path.name
        longest = max(len(part.encode()) for part in reply["parts"])
        assert longest + MESSAGE_FRAMING_BYTES <= max(charged), path.name


def test_the_deadlines_cover_every_link_count_the_hop_limit_allows() -> None:
    estimate = _plan(hop_limit=3).estimate

    assert estimate is not None
    assert [timing.links for timing in estimate.timings] == [1, 2, 3, 4]
    assert estimate.timings[0].deadline_worst_case == pytest.approx(7.413568, abs=5e-6)
    assert estimate.timings[3].deadline_typical < estimate.timings[3].deadline_worst_case
    assert estimate.timings[3].deadline_worst_case == pytest.approx(87.614272, abs=5e-6)


@pytest.mark.parametrize("overrides", [{"region": "US"}, {"preset": None}])
def test_no_estimate_outside_the_model(overrides: dict[str, Any]) -> None:
    plan = _plan(**overrides)

    assert plan.estimate is None
    assert "path_unknown" not in _notes(plan)


# --- the journal ------------------------------------------------------------------


def test_the_budget_counts_every_target_and_is_spent_only_above_the_share() -> None:
    cost = _plan().estimate
    assert cost is not None
    room = 36.0 - cost.ledger.relay_seconds
    other = "!deadbe02"

    fits = _plan(journal=(_charge(600, room / 2), _charge(700, room / 2, other)))
    over = _plan(journal=(_charge(600, room / 2), _charge(700, room / 2 + 0.001, other)))

    assert _refusals(fits) == []
    assert _refusals(over) == ["budget_spent"]
    assert fits.estimate is not None
    assert fits.estimate.spent_seconds == pytest.approx(room)


def test_a_charge_leaves_the_budget_after_an_hour() -> None:
    assert _refusals(_plan(journal=(_charge(3599.0, 36.0),))) == ["budget_spent"]
    assert _refusals(_plan(journal=(_charge(3600.0, 36.0),))) == []


def test_a_command_too_dear_on_its_own_is_not_also_called_spent() -> None:
    plan = _plan(command=DmCommand.DIRECTS, preset="LONG_SLOW", journal=(_charge(600, 30.0),))

    assert _refusals(plan) == ["over_polite_share"]


def test_too_soon_is_per_target_and_ends_at_the_gap() -> None:
    assert MIN_COMMAND_GAP_SECONDS == 60
    assert _refusals(_plan(journal=(_charge(60.0),))) == []
    assert _refusals(_plan(journal=(_charge(1.0, node="!deadbe02"),))) == []
    assert "45 s" in _message(_plan(journal=(_charge(300.0), _charge(15.0))), "too_soon")
    assert "Wait 1 s." in _message(_plan(journal=(_charge(59.7),)), "too_soon")


def test_a_charge_from_the_future_counts_as_made_now() -> None:
    """A clock set back must not free the budget."""
    ahead = (_charge(-7200.0, 36.0),)

    assert spent_seconds(ahead, NOW) == 36.0
    assert seconds_since_command(ahead, NODE, NOW) == 0.0


def test_a_charge_from_the_future_is_named_as_such() -> None:
    """Waiting does not help until its date, so the message must not promise it."""
    ahead = _plan(journal=(_charge(-7200.0, 36.0),))
    to_another = _plan(journal=(_charge(-7200.0, 36.0, "!deadbe02"), _charge(5.0, 0.1)))

    for code in ("too_soon", "budget_spent"):
        message = _message(ahead, code)
        assert "in the future" in message
        assert "dm/airtime.json" in message
        assert "Wait" not in message
        assert "wait until" not in message
    assert "in the future" in _message(to_another, "budget_spent")
    assert "Wait 55 s." in _message(to_another, "too_soon")


def test_a_missing_target_key_says_how_to_record_it() -> None:
    message = _message(_plan(destination=_dest(key_recorded=False)), "target_key_unknown")

    assert "!deadbe01" in message
    assert "`mesh adopt`" in message


def test_a_journal_that_cannot_be_read_is_no_empty_one() -> None:
    plan = _plan(journal=None)

    assert "cannot be read" in _message(plan, "budget_spent")
    assert plan.estimate is not None
    assert plan.estimate.spent_seconds is None


def test_seconds_since_a_node_never_asked() -> None:
    assert seconds_since_command((_charge(5.0, node="!deadbe02"),), NODE, NOW) is None


def test_with_charge_adds_one_and_drops_what_left_the_hour() -> None:
    old, recent, new = _charge(3600.0), _charge(3599.0), _charge(0.0, 2.5)
    journal = (old, recent)

    assert with_charge(journal, new) == (recent, new)
    assert journal == (old, recent)


@pytest.mark.parametrize(
    "overrides",
    [
        {"hop_limit": 8},
        {"hop_limit": -1},
        {"gateway": None},
        {"destination": _dest(air_util_tx=AirUtilReading(1.0, -1.0))},
    ],
)
def test_an_input_out_of_range_is_a_programming_error(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="must"):
        _plan(**overrides)


def test_loading_the_planner_loads_nothing_that_can_connect() -> None:
    """At run time too, whatever its imports load in turn.

    ``socket`` and ``ssl`` are not listed: the standard library's own ``email`` and
    ``zipfile`` import ``socket`` on Python 3.11 and 3.12 whatever the planner does.
    The static import test above is what keeps a connection out of this code.
    """
    code = (
        "import sys, meshprovision.remote.dm_plan, meshprovision.remote.dm_render;"
        "print([m for m in ('meshtastic','serial','bleak','pubsub','httpx',"
        "'asyncio','subprocess') if m in sys.modules])"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_a_target_key_nobody_looked_up_counts_as_unknown() -> None:
    destination = Destination(
        NODE, True, template_managed=True, firmware=FORK, authorized_keys=frozenset({KEY})
    )

    assert _refusals(_plan(destination=destination)) == ["target_key_unknown"]


@pytest.mark.parametrize("preset", ["SHORT_FAST", "LONG_FAST", "LONG_MODERATE"])
def test_a_page_beyond_the_charged_ones_costs_what_a_charged_one_does(preset: str) -> None:
    plan = _plan(command=DmCommand.DIRECTS, preset=preset)
    page = {"SHORT_FAST": 0.162944, "LONG_FAST": 1.746944, "LONG_MODERATE": 8.423472}[preset]

    assert [extra_pages_seconds(plan, pages) for pages in (0, 1, 3)] == [0.0, 0.0, 0.0]
    assert extra_pages_seconds(plan, 4) == pytest.approx(page, abs=5e-6)
    assert extra_pages_seconds(plan, 6) == pytest.approx(3 * page, abs=5e-6)


def test_a_node_stating_hundreds_of_pages_is_charged_for_three_more_at_most() -> None:
    assert MAX_EXTRA_PAGES == 3
    plan = _plan(command=DmCommand.DIRECTS)

    assert [extra_pages(plan, pages) for pages in (0, 3, 4, 6, 7, 999)] == [0, 0, 1, 3, 3, 3]
    assert extra_pages_seconds(plan, 999) == extra_pages_seconds(plan, 6)


def test_without_an_estimate_no_page_has_a_cost() -> None:
    assert extra_pages_seconds(_plan(command=DmCommand.DIRECTS, region="US"), 9) == 0.0
