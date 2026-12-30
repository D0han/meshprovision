"""The plan of a probe of several nodes: what they cost together, and what refuses them all."""

from __future__ import annotations

import dataclasses

import pytest

from meshprovision.remote.airtime_share import AirtimeCharge
from meshprovision.remote.plan_types import Finding, ProbeNoteCode, RefusalCode
from meshprovision.remote.probe_group import (
    PAUSE_SECONDS,
    GroupPlan,
    LeftOutNode,
    group_to_json,
    plan_group,
    render_group_text,
)
from meshprovision.remote.probe_plan import ProbeKind, ProbePlan, plan_probe
from tests.unit.test_remote_dm_plan import _inputs

pytestmark = pytest.mark.unit

_ASKED = (ProbeKind.NODE_INFO, ProbeKind.POSITION, ProbeKind.TELEMETRY)
_SILENT = Finding(ProbeNoteCode.NODE_INFO_LEFT_OUT, "node info is left out: asked 3 h ago.")


def _plan(label: str = "!deadbe01", *, spent: float = 0.0, **given: object) -> ProbePlan:
    inputs = _inputs()
    charges = (AirtimeCharge(inputs.now - 600, "!deadbe77", spent),) if spent else ()
    options: dict[str, object] = {"kinds": _ASKED, "no_node_info": None, **given}
    plan = plan_probe(
        dataclasses.replace(inputs, journal=charges),
        options["kinds"],  # type: ignore[arg-type]
        version=False,
        no_node_info=options["no_node_info"],  # type: ignore[arg-type]
    )
    return dataclasses.replace(plan, destination=label)


def _cost(plan: ProbePlan) -> float:
    assert plan.estimate is not None
    return plan.estimate.ledger.relay_seconds


def _budget(plan: ProbePlan) -> float:
    assert plan.estimate is not None
    budget = plan.estimate.ledger.budget_seconds
    assert budget is not None
    return budget


def _group(count: int, **given: object) -> GroupPlan:
    return plan_group("!deadbe0a", [_plan(f"!deadbe{n:02x}", **given) for n in range(1, count + 1)])  # type: ignore[arg-type]


def test_the_cost_of_a_run_is_that_of_all_its_nodes() -> None:
    one, group = _plan(), _group(3)
    assert group.relay_seconds == pytest.approx(3 * _cost(one))
    assert group.budget_seconds == _budget(one)
    assert not group.is_refused
    waits = sum(packet.wait_seconds or 0 for packet in one.packets)
    assert group.longest_seconds == pytest.approx(3 * waits + 2 * PAUSE_SECONDS)


def test_a_run_within_the_share_to_the_last_node_is_allowed_and_one_more_is_not() -> None:
    fitting = int(_budget(_plan()) // _cost(_plan()))
    assert not _group(fitting).is_refused
    over = _group(fitting + 1)
    [refusal] = over.refusals
    assert refusal.code == "budget_spent"
    assert f"the first {fitting} of them fit now" in refusal.message


def test_what_earlier_commands_cost_counts() -> None:
    spent = _budget(_plan()) - 1.5 * _cost(_plan())
    assert not _group(1, spent=spent).is_refused
    [refusal] = _group(2, spent=spent).refusals
    assert refusal.code == "budget_spent"
    assert "the first 1 of them fit now" in refusal.message


def test_what_refuses_one_node_refuses_the_run() -> None:
    refused = dataclasses.replace(_plan(), refusals=(Finding(RefusalCode.ARCHIVED, "archived"),))
    group = plan_group("!deadbe0a", [_plan(), refused])
    assert group.refusals == ()
    assert group.is_refused
    assert "refused: archived: archived" in render_group_text(group)


def test_a_node_with_nothing_left_to_ask_is_left_out_and_refuses_nothing() -> None:
    only_info = _plan("!deadbe02", kinds=(ProbeKind.NODE_INFO,), no_node_info=_SILENT)
    group = plan_group("!deadbe0a", [_plan(), only_info])
    assert [plan.destination for plan in group.plans] == ["!deadbe01"]
    assert group.left_out == (LeftOutNode("!deadbe02", "nothing_to_ask", _SILENT.message),)
    assert not group.is_refused

    nobody = plan_group("!deadbe0a", [only_info])
    assert [found.code for found in nobody.refusals] == ["nothing_to_ask"]
    render_group_text(nobody)
    group_to_json(nobody)


def test_node_info_that_is_left_out_costs_nothing() -> None:
    with_it, without = _plan(), _plan(no_node_info=_SILENT)
    assert [packet.kind for packet in without.packets] == [ProbeKind.POSITION, ProbeKind.TELEMETRY]
    assert _SILENT in without.notes
    assert _cost(without) < _cost(with_it)


def test_the_report_and_the_document_have_the_whole_plan() -> None:
    group = _group(2)
    text = render_group_text(group)
    for part in ("!deadbe01", "!deadbe02", "All together:", f"{PAUSE_SECONDS} s apart"):
        assert part in text
    document = group_to_json(group)
    assert (document["dry_run"], document["sent"], document["verdict"]) == (True, False, "allowed")
    results = document["results"]
    assert isinstance(results, list)
    assert [one["node"] for one in results] == ["!deadbe01", "!deadbe02"]
