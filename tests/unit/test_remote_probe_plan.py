"""The offline plan of ``mesh probe``: what it asks, what it costs, and what refuses it."""

from __future__ import annotations

from typing import Any

import pytest

from meshprovision.dm.parse import DmCommand
from meshprovision.remote.budget import (
    MAX_REPLY_BYTES,
    REQUEST_BYTES,
    WORST_CASE_CW,
    air_time_seconds,
    deadline_seconds,
    slot_ms,
)
from meshprovision.remote.plan import PATH_CAD_SYMBOLS
from meshprovision.remote.plan_types import (
    AirUtilReading,
    DmLiveRefusalCode,
    Finding,
    Verdict,
)
from meshprovision.remote.probe_plan import PACKET_SIZES, ProbeKind, ProbePlan, plan_probe
from meshprovision.remote.probe_render import probe_plan_to_json, render_probe_text
from tests.unit.test_remote_dm_plan import NODE, _charge, _dest, _gateway, _inputs

pytestmark = pytest.mark.unit

BASIC = (ProbeKind.NODE_INFO, ProbeKind.POSITION, ProbeKind.TELEMETRY)
_NO_KEY = Finding(DmLiveRefusalCode.TARGET_UNKNOWN_TO_GATEWAY, "the gateway has no key for it.")


def _plan(
    kinds: tuple[ProbeKind, ...] = BASIC,
    *,
    version: bool | None = None,
    no_key: Finding | None = None,
    **inputs: Any,
) -> ProbePlan:
    return plan_probe(_inputs(**inputs), kinds, version=version, no_key=no_key)


def _kinds(plan: ProbePlan) -> list[str]:
    return [packet.kind.value for packet in plan.packets]


def _codes(findings: tuple[Finding, ...]) -> list[str]:
    return [finding.code.value for finding in findings]


def test_a_node_with_lora_ota_is_asked_everything_by_default() -> None:
    plan = _plan()

    assert plan.verdict is Verdict.ALLOWED
    assert _kinds(plan) == ["node_info", "position", "telemetry", "version"]
    assert [p.encryption.value for p in plan.packets] == [
        "channel",
        "channel",
        "node_key",
        "node_key",
    ]


@pytest.mark.parametrize(
    ("build", "version", "asked"),
    [
        ("rak4631-tiny-router", None, True),
        ("rak4631-tiny-router", False, False),
        ("rak4631", None, False),
        ("", None, False),
        ("rak4631", True, True),
    ],
)
def test_the_version_is_asked_for_by_build_or_by_name(
    build: str, version: bool | None, asked: bool
) -> None:
    plan = _plan(build_env=build, version=version)
    assert ("version" in _kinds(plan)) is asked
    assert ("answer_not_seen" in _codes(plan.notes)) is (asked and "tiny" not in build)


@pytest.mark.parametrize(
    ("facts", "code"),
    [
        ({"destination": _dest(template_managed=False)}, "not_template_managed"),
        ({"destination": _dest(authorized_keys=frozenset())}, "gateway_not_authorized"),
        ({"destination": _dest(firmware="2.7.11")}, "not_a_fork_build"),
        ({"destination": _dest(key_recorded=False)}, "target_key_unknown"),
    ],
)
def test_what_forbids_only_the_version_leaves_the_rest(facts: dict[str, Any], code: str) -> None:
    by_default, by_name = _plan(**facts), _plan(version=True, **facts)

    assert by_default.verdict is Verdict.ALLOWED
    assert "version" not in _kinds(by_default)
    assert "version_left_out" in _codes(by_default.notes)
    assert _codes(by_name.refusals) == [code]
    assert _plan(version=False, **facts).refusals == ()
    assert "version_left_out" not in _codes(_plan(version=False, **facts).notes)


@pytest.mark.parametrize(
    "facts",
    [
        {"destination": _dest(template_managed=False)},
        {"destination": _dest(authorized_keys=frozenset())},
        {"destination": _dest(firmware="2.7.11")},
        {"destination": _dest(key_recorded=False)},
        {"no_key": _NO_KEY},
    ],
)
def test_a_version_that_may_be_dropped_refuses_nothing(facts: dict[str, Any]) -> None:
    no_key = facts.get("no_key")
    inputs = _inputs(**{name: value for name, value in facts.items() if name != "no_key"})

    plan = plan_probe(inputs, BASIC, version=True, may_drop_version=True, no_key=no_key)

    assert plan.verdict is Verdict.ALLOWED
    assert _kinds(plan) == ["node_info", "position", "telemetry"]
    assert "!ver is left out: " in plan.why_left_out
    assert plan.estimate == _plan(version=False).estimate


def test_a_version_that_may_be_dropped_is_asked_where_nothing_forbids_it() -> None:
    plan = plan_probe(_inputs(), BASIC, version=True, may_drop_version=True)
    assert _kinds(plan)[-1] == "version"
    assert plan.why_left_out == ""


def test_what_forbids_the_whole_probe_is_not_dropped_with_the_version() -> None:
    inputs = _inputs(destination=_dest(archived=True))
    plan = plan_probe(inputs, BASIC, version=True, may_drop_version=True)
    assert "archived" in _codes(plan.refusals)


def test_a_gateway_without_the_key_asks_telemetry_under_the_channels_key() -> None:
    plan = _plan(no_key=_NO_KEY)

    assert _kinds(plan) == ["node_info", "position", "telemetry"]
    assert {p.encryption.value for p in plan.packets} == {"channel"}
    assert _codes(_plan(no_key=_NO_KEY, version=True).refusals) == ["target_unknown_to_gateway"]


def test_a_node_without_a_recorded_key_can_be_asked_but_not_proven() -> None:
    plan = _plan(destination=_dest(key_recorded=False), build_env="")

    assert plan.verdict is Verdict.ALLOWED
    assert "key_not_checked" in _codes(plan.notes)
    assert {p.encryption.value for p in plan.packets} == {"channel"}
    assert "key_not_checked" not in _codes(_plan().notes)


@pytest.mark.parametrize(
    ("facts", "code"),
    [
        ({"destination": _dest(archived=True)}, "archived"),
        ({"region": "US"}, "region_not_modelled"),
        ({"preset": None}, "preset_not_modelled"),
        ({"override_duty_cycle": True}, "override_duty_cycle"),
        ({"gateway": _gateway(label=NODE)}, "gateway_is_destination"),
        ({"gateway": _gateway(found=False)}, "gateway_not_in_database"),
        ({"gateway": _gateway(public_key=None)}, "gateway_key_unknown"),
        ({"destination": _dest(air_util_tx=AirUtilReading(9.0, 60))}, "destination_busy"),
        ({"journal": None}, "budget_spent"),
        ({"journal": (_charge(600, 35.0, "!deadbe02"),)}, "budget_spent"),
        ({"journal": (_charge(59),)}, "too_soon"),
    ],
)
def test_what_refuses_the_whole_probe(facts: dict[str, Any], code: str) -> None:
    assert _codes(_plan(version=False, **facts).refusals) == [code]


def test_the_budget_counts_all_requests_together() -> None:
    """The room left is enough for the cheapest request, not for the whole probe."""
    cost = _plan(version=False).estimate
    assert cost is not None
    room = cost.ledger.relay_seconds
    fits = (_charge(600, 36.0 - room - 0.01, "!deadbe02"),)
    over = (_charge(600, 36.0 - room + 0.01, "!deadbe02"),)

    assert _plan(version=False, journal=fits).refusals == ()
    assert _codes(_plan(version=False, journal=over).refusals) == ["budget_spent"]
    single = _plan((ProbeKind.TELEMETRY,), version=False, journal=over)
    assert single.refusals == ()


def test_the_charge_is_every_request_and_every_answer_once() -> None:
    plan = _plan(version=False)
    assert plan.estimate is not None
    ledger = plan.estimate.ledger
    sizes = [PACKET_SIZES[kind] for kind in BASIC]
    requests = sum(air_time_seconds("LONG_FAST", size.request_bytes) for size in sizes)
    replies = sum(air_time_seconds("LONG_FAST", size.reply_bytes) for size in sizes)

    assert ledger.relay_seconds == pytest.approx((requests + replies) * ledger.spurious_factor)
    assert ledger.gateway_seconds == pytest.approx(requests * ledger.spurious_factor)
    assert ledger.destination_seconds == pytest.approx(replies * ledger.spurious_factor)
    assert ledger.gateway_unanswered_seconds == pytest.approx(requests * plan.gateway_attempts)
    assert all(size.reply_bytes <= MAX_REPLY_BYTES for size in PACKET_SIZES.values())


def test_the_wait_is_the_longest_deadline_and_grows_with_size_and_links() -> None:
    near, far = _plan(hop_limit=0), _plan(hop_limit=3)
    waits = {packet.kind: packet.wait_seconds or 0 for packet in far.packets}

    assert waits[ProbeKind.NODE_INFO] > waits[ProbeKind.TELEMETRY]
    assert all(
        (a.wait_seconds or 0) < (b.wait_seconds or 0)
        for a, b in zip(near.packets, far.packets, strict=True)
    )
    assert far.estimate is not None
    assert far.estimate.timings[-1].deadline_worst_case == max(waits.values())
    assert len(far.estimate.timings) == 4


def test_nothing_to_ask_and_another_command_are_programming_errors() -> None:
    with pytest.raises(ValueError, match="asks for something"):
        _plan((), version=False)
    with pytest.raises(ValueError, match="!ver"):
        _plan(command=DmCommand.OTA)


def test_the_report_names_every_packet_and_escapes_what_was_recorded() -> None:
    text = render_probe_text(_plan((*BASIC, ProbeKind.TRACE)))

    assert "nothing was sent" in text
    ports = ("NODEINFO_APP", "POSITION_APP", "TELEMETRY_APP", "TRACEROUTE_APP", "TEXT_MESSAGE_APP")
    assert [text.count(port) for port in ports] == [1] * 5
    assert "36.00 s per relay" in text
    refused = render_probe_text(_plan(region="US\x1b[2J"))
    assert "\x1b" not in refused
    assert "No airtime estimate" in refused


def test_the_document_has_the_requests_and_no_key() -> None:
    document = probe_plan_to_json(_plan())

    assert document["dry_run"] is True
    assert document["sent"] is False
    requests = document["requests"]
    assert isinstance(requests, list)
    assert requests[0]["port"] == "NODEINFO_APP"
    assert requests[0]["encryption"] == "channel"
    assert probe_plan_to_json(_plan(region="US"))["estimate"] is None


def test_a_request_longer_than_the_models_takes_longer_on_every_link() -> None:
    size = PACKET_SIZES[ProbeKind.NODE_INFO]
    slot = slot_ms("LONG_FAST", PATH_CAD_SYMBOLS)
    modelled = deadline_seconds(
        "LONG_FAST", 4, slot_ms=slot, cw=WORST_CASE_CW, reply_bytes=size.reply_bytes
    )
    longer = air_time_seconds("LONG_FAST", size.request_bytes) - air_time_seconds(
        "LONG_FAST", REQUEST_BYTES
    )

    assert longer > 0
    assert _plan().packets[0].wait_seconds == pytest.approx(modelled + 4 * longer)


@pytest.mark.parametrize(
    ("firmware", "problem"), [("", "is not recorded"), (" ", "is not recorded"), ("x", "not parse")]
)
def test_a_gateway_version_that_is_missing_is_not_called_unreadable(
    firmware: str, problem: str
) -> None:
    [note] = [
        note
        for note in _plan(gateway=_gateway(firmware=firmware)).notes
        if note.code.value == "gateway_assumed"
    ]
    assert problem in note.message
