"""What ``mesh probe`` says about its answers, and why one did not come."""

from __future__ import annotations

import io

import pytest
from rich.console import Console

from meshprovision.cli.common import CliContext
from meshprovision.cli.probe_output import _values, _why_not, print_result
from meshprovision.config.settings import Settings
from meshprovision.nodeid import NodeId
from meshprovision.probe.collect import Outcome, ProbeReply, ProbeResult, Trust
from meshprovision.probe.messages import MetricFacts, PositionFacts, UserFacts
from meshprovision.remote.probe_plan import Encryption, ProbeKind, plan_probe
from tests.unit.test_remote_dm_plan import _inputs

pytestmark = pytest.mark.unit

_NODE, _GATEWAY = NodeId.from_hex("deadbe01"), NodeId.from_hex("deadbe0a")


def _refused(kind: ProbeKind, reason: str, *, by_node: bool) -> ProbeReply:
    return ProbeReply(kind, Outcome.REFUSED, reason=reason, is_acknowledged=by_node)


def test_telemetry_under_the_channels_key_may_fail_for_either_key() -> None:
    """The gateway encrypts it to the node by itself when it knows a key the database lacks."""
    reply = _refused(ProbeKind.TELEMETRY, "NO_CHANNEL", by_node=True)
    said = _why_not(reply, Encryption.CHANNEL)
    assert "the gateway's channel or its key, or it has no key or another key" in said


def test_an_error_of_the_gateway_says_nothing_about_the_node() -> None:
    reply = _refused(ProbeKind.TELEMETRY, "NO_CHANNEL", by_node=False)
    said = _why_not(reply, Encryption.NODE_KEY)
    assert said == "telemetry: the gateway reports NO_CHANNEL."


def test_a_silent_node_info_names_both_limits() -> None:
    reply = ProbeReply(ProbeKind.NODE_INFO, Outcome.NO_ANSWER, is_acknowledged=True)
    said = _why_not(reply, Encryption.CHANNEL)
    assert "12 hours to the same asker" in said
    assert "not within 30 minutes of sending it to anybody" in said


@pytest.mark.parametrize(("bits", "metres"), [(None, None), (32, 0), (15, 729)])
def test_a_rounding_that_is_not_stated_is_null(bits: int | None, metres: int | None) -> None:
    facts = PositionFacts(50.0, 20.0, None, bits, None)
    values = _values(ProbeReply(ProbeKind.POSITION, Outcome.ANSWERED, facts=facts))
    assert (values["precision_bits"], values["tolerance_m"]) == (bits, metres)


def _printed(reply: ProbeReply) -> str:
    """Return what the report says when that is the only answer."""
    err = Console(file=io.StringIO(), width=200)
    ctx = CliContext(
        settings=Settings(),
        non_interactive=True,
        force_refresh=False,
        assume_yes=False,
        out=Console(file=io.StringIO()),
        err=err,
    )
    plan = plan_probe(_inputs(), (reply.kind,), version=False)
    print_result(ctx, "Hilltop", plan, ProbeResult(_NODE, _GATEWAY, (reply,)), ())
    assert isinstance(err.file, io.StringIO)
    return err.file.getvalue()


def test_answers_with_proof_bring_no_line_about_the_channels_key() -> None:
    facts = MetricFacts(80, False, None, None, None, None)
    reply = ProbeReply(ProbeKind.TELEMETRY, Outcome.ANSWERED, trust=Trust.KEY, facts=facts)
    assert "Channel key only" not in _printed(reply)


def test_a_named_key_is_only_new_when_the_database_has_none() -> None:
    facts = UserFacts({"long_name": "Hilltop"}, bytes(range(32)))
    reply = ProbeReply(ProbeKind.NODE_INFO, Outcome.ANSWERED, trust=Trust.CHANNEL, facts=facts)
    printed = _printed(reply)
    assert "It names key" not in printed
    assert "Nothing it answered differs from the database." in printed
