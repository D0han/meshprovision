"""docs/commands.md lists every plan warning code and every ``mesh status`` option."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import click
import pytest

import meshprovision
from meshprovision.cli.dm_progress import estimate_json
from meshprovision.cli.dm_transmit import not_sent_json
from meshprovision.cli.main import cli
from meshprovision.cli.probe_output import _values, conflict_json, result_json
from meshprovision.cli.probe_record import _WHY, _WHY_NOTHING, ProbeRecorded
from meshprovision.dm.ask import (
    CLOCK_TOLERANCE_SECONDS,
    PAGE_QUIET_SECONDS,
    PAGES_EXTRA_SECONDS,
    QUIET_SECONDS,
    Outcome,
)
from meshprovision.dm.autorecord import Skip
from meshprovision.dm.estimate import (
    GAP_SECONDS,
    MIN_PARTS,
    MIN_SPAN_SECONDS,
    MIN_WAIT_SECONDS,
    STALL_SECONDS,
    USUAL_AIRTIME,
    Basis,
    Break,
    Sample,
    estimate,
)
from meshprovision.dm.listen import IgnoreReason
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import CLOCK_SLACK_SECONDS
from meshprovision.lora_regions import REGION_BANDS
from meshprovision.probe.collect import Outcome as ProbeOutcome
from meshprovision.probe.collect import ProbeReply, Trust
from meshprovision.probe.compare import _SCATTER_METRES
from meshprovision.probe.messages import (
    MetricFacts,
    PositionFacts,
    RouteFacts,
    RouteHop,
    UserFacts,
)
from meshprovision.probe.record import WRITABLE, KeyDoubt, LeftOut
from meshprovision.provisioning.plan import PlanWarningCode
from meshprovision.remote import render
from meshprovision.remote.budget import TYPICAL_CW, relay_budget_seconds
from meshprovision.remote.dm_install import INSTALL_GAP_SECONDS, OTA_REPLY_SECONDS
from meshprovision.remote.dm_plan import (
    COMMAND_REPLIES,
    DM_NOTE_ORDER,
    DM_REFUSAL_ORDER,
    MAX_EXTRA_PAGES,
    MESSAGE_FRAMING_BYTES,
    DmInputs,
    plan_dm,
)
from meshprovision.remote.dm_render import dm_plan_to_json
from meshprovision.remote.dm_seed import SEED_DUTY_PERCENT, SEED_SECONDS_PER_HOUR
from meshprovision.remote.plan import (
    BUSY_EVIDENCE_MAX_AGE_SECONDS,
    BUSY_SHARE_OF_DUTY,
    MAX_REPLY_BYTES,
    SECURITY_REPLY_BYTES,
    plan_dry_run,
)
from meshprovision.remote.plan_types import (
    Destination,
    DmLiveRefusalCode,
    DryRunInputs,
    Gateway,
    NoteCode,
    ProbeNoteCode,
    RefusalCode,
    ReplySize,
)
from meshprovision.remote.probe_plan import PORT_NAMES, ProbeKind, plan_probe
from tests.unit.test_followup_constants import _standalone

pytestmark = pytest.mark.unit

_DOCS = (Path(__file__).resolve().parents[2] / "docs" / "commands.md").read_text(encoding="utf-8")


def _after(marker: str) -> str:
    """Return the text from ``marker`` to the next ``##`` heading."""
    start = _DOCS.index(marker) + len(marker)
    following = re.search(r"^## ", _DOCS[start:], flags=re.MULTILINE)
    return _DOCS[start : None if following is None else start + following.start()]


def test_every_plan_warning_code_has_a_row() -> None:
    table = _after("**Plan warnings.**")
    rows = re.findall(r"^\| `(\w+)` \|", table, flags=re.MULTILINE)

    assert sorted(rows) == sorted(code.value for code in PlanWarningCode)


_JSON_KEY_WRITERS: dict[str, tuple[str, ...]] = {
    "## `mesh status`": (
        "cli/learning.py",
        "db/schema.py",
        "learn/decide.py",
        "status/render.py",
        "status/merge.py",
        "health/render.py",
        "network/render_keycheck.py",
    ),
    "## `mesh health`": (
        "db/schema.py",
        "learn/decide.py",
        "health/render.py",
        "health/drift.py",
        "network/render_keycheck.py",
    ),
    "## `mesh network`": (
        "learn/decide.py",
        "network/render.py",
        "network/render_common.py",
        "network/render_graph.py",
        "network/render_impact.py",
        "network/graph.py",
    ),
}
"""Each command's section, and the modules that write the keys of its ``--json``."""


def _string_constants(files: tuple[str, ...]) -> set[str]:
    package = Path(meshprovision.__file__).parent
    return {
        node.value
        for name in files
        for node in ast.walk(ast.parse((package / name).read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


@pytest.mark.parametrize(
    ("heading", "files"), _JSON_KEY_WRITERS.items(), ids=["status", "health", "network"]
)
def test_every_documented_json_key_is_one_its_command_writes(
    heading: str, files: tuple[str, ...]
) -> None:
    """A renamed or dropped key leaves no stale name in the docs (not every key is documented)."""
    documented = set(re.findall(r"`([a-z][a-z0-9]*(?:_[a-z0-9]+)+)`", _after(heading)))

    assert sorted(documented - _string_constants(files)) == []


def test_every_status_option_has_a_row() -> None:
    status = cli.commands["status"]
    section = _after("## `mesh status`")
    rows = {
        name
        for cell in re.findall(r"^\| (`--[^|]*) \|", section, flags=re.MULTILINE)
        for name in re.findall(r"`(--[\w-]+)`", cell)
    }

    options = {
        name
        for param in status.params
        if isinstance(param, click.Option)
        for name in param.opts + param.secondary_opts
        if name.startswith("--") and name != "--help"
    }
    assert rows == options


def _remote_section() -> str:
    return _after("## `mesh remote`")


def _between(text: str, start: str, end: str) -> str:
    begin = text.index(start) + len(start)
    return text[begin : text.index(end, begin)]


def test_every_remote_diff_option_has_a_row() -> None:
    diff = cli.commands["remote"].commands["diff"]  # type: ignore[attr-defined]
    rows = {
        name
        for cell in re.findall(r"^\| (`--[^|]*) \|", _remote_section(), flags=re.MULTILINE)
        for name in re.findall(r"`(--[\w-]+)`", cell)
    }

    options = {
        name
        for param in diff.params
        if isinstance(param, click.Option)
        for name in param.opts + param.secondary_opts
        if name.startswith("--") and name != "--help"
    }
    assert rows == options


def test_every_remote_refusal_code_has_a_row() -> None:
    table = _between(_remote_section(), "**Refusals.**", "**Notes.**")
    rows = re.findall(r"^\| `(\w+)` \|", table, flags=re.MULTILINE)

    assert rows == [code.value for code in RefusalCode]


def test_every_remote_note_code_has_a_row() -> None:
    table = _between(_remote_section(), "**Notes.**", "**JSON.**")
    rows = re.findall(r"^\| `(\w+)` \|", table, flags=re.MULTILINE)

    assert rows == [code.value for code in NoteCode]


def test_the_remote_json_keys_are_documented() -> None:
    plan = plan_dry_run(
        DryRunInputs(
            destination=Destination("!deadbe01", True, template_managed=True, firmware="2.8.3"),
            gateway=Gateway("!deadbe0a", True, firmware="2.8.3"),
            region="EU_868",
            preset="LONG_FAST",
            hop_limit=3,
            override_duty_cycle=False,
            template_sections=frozenset({"owner", "lora"}),
            requested_sections=frozenset({"lora"}),
        )
    )
    document: dict[str, object] = render.plan_to_json(plan)
    estimate = document["estimate"]
    assert isinstance(estimate, dict)
    keys = set(document) | set(estimate) | set(estimate["ledger"]) | set(estimate["timings"][0])
    section = _remote_section()

    missing = sorted(key for key in keys if f"`{key}`" not in section)

    assert missing == []


def test_every_remote_reply_size_is_documented() -> None:
    listed = re.search(r"`reply_size`: ([^)]*)\)", _remote_section())

    assert listed is not None
    assert re.findall(r"`([a-z]+)`", listed.group(1)) == [size.value for size in ReplySize]


@pytest.mark.parametrize(
    "phrase",
    [
        f"a polite share of {relay_budget_seconds('EU_868'):g} s per rolling hour",
        f"largest possible packet ({MAX_REPLY_BYTES} B)",
        f"signature policy, {SECURITY_REPLY_BYTES} B.",
        f"above {REGION_BANDS['EU_868'].duty_cycle * BUSY_SHARE_OF_DUTY:g} %",
        f"in the last {BUSY_EVIDENCE_MAX_AGE_SECONDS / 3600:g} hours",
        f"contention window {TYPICAL_CW}",
        render.ESTIMATE_LINE,
    ],
)
def test_the_remote_section_states_each_value(phrase: str) -> None:
    assert _standalone(phrase, _remote_section()) == 1


def _ask_section() -> str:
    return _between(_DOCS, "### Planning a command", "### Sending a command")


def test_the_dm_listen_options_and_reasons_are_documented() -> None:
    section = _between(_DOCS, "### Listening for replies", "### Planning a command")
    listen = cli.commands["dm"].commands["listen"]  # type: ignore[attr-defined]
    provision = {name for param in cli.commands["provision"].params for name in param.opts}
    rows = re.findall(r"^\| `(--[\w-]+)`", section, flags=re.MULTILINE)
    text = " ".join(section.split())

    assert sorted(rows) == sorted(
        name for param in listen.params for name in param.opts if name not in provision
    )
    assert [reason.value for reason in IgnoreReason if reason.value not in text] == []


_DM_INPUTS = DmInputs(
    destination=Destination("!deadbe01", True, template_managed=True),
    gateway=Gateway("!deadbe0a", True),
    region="EU_868",
    preset="LONG_FAST",
    hop_limit=3,
    override_duty_cycle=False,
    command=DmCommand.VER,
    build_env="",
    journal=(),
    now=0.0,
)


def test_every_reason_for_not_recording_a_reply_is_documented() -> None:
    section = _between(_DOCS, "#### What a reply changes in the database", "**To switch it off**")
    of_websites = {
        Skip.DIRECT_IS_NEWER,
        Skip.NOT_DATED,
        Skip.MODEL_IS_RECORDED,
        Skip.CHANGED_SINCE,
        Skip.DATABASE_OPEN,
    }

    assert set(re.findall(r"`(\w+)`(?=[^|\n]*\| )", section)) >= {
        skip.value for skip in set(Skip) - of_websites
    }


def test_every_dm_ask_option_has_a_row() -> None:
    ask = cli.commands["dm"].commands["ask"]  # type: ignore[attr-defined]
    transport = {
        name
        for param in cli.commands["dm"].commands["listen"].params  # type: ignore[attr-defined]
        for name in param.opts
    } - {"--gateway", "--record"}
    rows = re.findall(r"^\| `(--[\w-]+)`", _ask_section(), flags=re.MULTILINE)

    assert sorted(rows) == sorted(
        name
        for param in ask.params
        if isinstance(param, click.Option)
        for name in param.opts
        if name not in transport and name.startswith("--")
    )


def test_what_transmit_adds_is_documented() -> None:
    section = _between(_DOCS, "### Sending a command", "### Sending a firmware image")
    refusals, document = section.split("**JSON.**")
    text = " ".join(section.split())
    plan = plan_dm(_DM_INPUTS)
    added = set(not_sent_json(plan)) - set(dm_plan_to_json(plan))

    assert re.findall(r"^\| `(\w+)` \|", refusals, flags=re.MULTILINE) == list(DmLiveRefusalCode)
    assert set(re.findall(r"^\| `(\w+)` \|", document, flags=re.MULTILINE)) == added | {"sent"}
    assert [outcome.value for outcome in Outcome if f"`{outcome}`" not in document] == []
    assert f"quiet for {QUIET_SECONDS:.0f} s" in text
    assert f"no new page has come for {PAGE_QUIET_SECONDS:.0f} s" in text
    assert f"at most {PAGES_EXTRA_SECONDS:.0f} s past the deadline" in text
    charged = len(COMMAND_REPLIES[DmCommand.DIRECTS].reply_bytes)
    planning = " ".join(_ask_section().split())
    assert f"at most {MAX_EXTRA_PAGES} more, so {charged + MAX_EXTRA_PAGES} in all" in planning
    assert f"up to {CLOCK_TOLERANCE_SECONDS} s before" in text


def test_the_seed_section_states_the_cost_and_that_nothing_answers_for_a_person() -> None:
    section = _between(_DOCS, "### Sending a firmware image", "### Installing a received image")
    text = " ".join(section.replace("> ", "").split())
    group = cli.commands["dm"].commands  # type: ignore[attr-defined]

    assert f"{SEED_DUTY_PERCENT} % of the time, {SEED_SECONDS_PER_HOUR} s in every hour" in text
    assert "There is no `--yes`" in text
    assert "advises against Bluetooth updates" in text
    for name in ("seed", "seed-stop", "seed-status"):
        options = {opt for param in group[name].params for opt in param.opts}
        assert not options & {"--yes", "-y", "--force"}
        assert f"mesh dm {name}" in text


def test_the_install_section_states_the_rules_and_the_risk() -> None:
    section = _between(_DOCS, "### Installing a received image", "## `mesh template`")
    text = " ".join(section.replace("> ", "").split())
    install = cli.commands["dm"].commands["install"]  # type: ignore[attr-defined]

    assert not {opt for param in install.params for opt in param.opts} & {"--yes", "-y", "--force"}
    assert "There is no `--yes`" in text
    assert "reboots" in text
    assert "site visit" in text
    assert "`OK installing`" in text
    assert f"{OTA_REPLY_SECONDS // 60} minutes" in text
    assert f"{INSTALL_GAP_SECONDS // 60} minutes" in text


def test_the_limits_of_the_estimate_and_its_codes_are_documented() -> None:
    section = _between(_DOCS, "### Following a transfer", "### Installing a received image")
    text = " ".join(section.split())

    for code in (*Basis, *Break):
        assert f"`{code}`" in text
    for key in estimate_json(estimate([Sample(0.0)])) or {}:
        assert f"`{key}`" in text
    assert f"more than {GAP_SECONDS // 3600} h apart" in text
    assert f"for {STALL_SECONDS // 60} minutes or more" in text
    assert f"at least {MIN_WAIT_SECONDS // 60} minutes" in text
    assert f"{MIN_SPAN_SECONDS // 60} minutes or more apart, with at least {MIN_PARTS} new" in text
    assert f"a share of airtime under {USUAL_AIRTIME:g} %" in text
    assert f"more than {CLOCK_SLACK_SECONDS // 60} minutes in the future" in text


def test_every_dm_ask_code_has_a_row_in_report_order() -> None:
    section = _ask_section()
    refusals = _between(section, "**Refusals.**", "**Notes.**")
    notes = _between(section, "**Notes.**", "**JSON.**")

    for table, order in ((refusals, DM_REFUSAL_ORDER), (notes, DM_NOTE_ORDER)):
        rows = re.findall(r"^\| `(\w+)` \|", table, flags=re.MULTILINE)
        assert rows == [code.value for code in order]


def test_the_answer_sizes_charged_are_documented() -> None:
    rows = re.findall(
        r"^\| `([\w-]+)` \| (\d+) \| (\d+) B \| (\d+) \|", _ask_section(), flags=re.MULTILINE
    )

    assert rows == [
        (
            command.value,
            str(len(reply.reply_bytes)),
            str(max(reply.reply_bytes) - MESSAGE_FRAMING_BYTES),
            str(reply.max_packets),
        )
        for command, reply in COMMAND_REPLIES.items()
    ]


def test_the_dm_ask_json_keys_are_documented() -> None:
    plan = plan_dm(_DM_INPUTS)
    document: dict[str, object] = dm_plan_to_json(plan)
    keys = set(document)
    for name in ("firmware", "gateway", "estimate"):
        part = document[name]
        assert isinstance(part, dict)
        keys |= set(part)
    requests = document["requests"]
    assert isinstance(requests, list)
    keys |= set(requests[0])

    assert sorted(key for key in keys if f"`{key}`" not in _ask_section()) == []


def _probe_section() -> str:
    return _between(_DOCS, "## `mesh probe`", "## `mesh template`")


def _probe_values() -> set[str]:
    position = PositionFacts(50.0, 20.0, 300, 32, 5)
    metrics = MetricFacts(80, False, 4.0, 1.0, 1.0, 60)
    route = RouteFacts((RouteHop(1, 1.0),), ())
    columns = dict.fromkeys(("long_name", "short_name", "hw_model", "role"), "x")
    facts = (UserFacts(columns, b""), position, metrics, route)
    kinds = (ProbeKind.NODE_INFO, ProbeKind.POSITION, ProbeKind.TELEMETRY, ProbeKind.TRACE)
    replies = tuple(
        ProbeReply(kind, ProbeOutcome.ANSWERED, facts=fact)
        for kind, fact in zip(kinds, facts, strict=True)
    )
    return {key for reply in replies for key in _values(reply)}


def test_every_probe_option_has_a_row() -> None:
    transport = {name for param in cli.commands["peers"].params for name in param.opts}
    first_table = _probe_section().split("It takes the same connection options")[0]
    rows = re.findall(r"^\| (`.*?) \|", first_table, flags=re.MULTILINE)
    named = {name for row in rows for name in re.findall(r"`(--[\w-]+)", row)}
    options = {
        name
        for param in cli.commands["probe"].params
        if isinstance(param, click.Option)
        for name in (*param.opts, *param.secondary_opts)
        if name.startswith("--")
    }

    assert named - options == set()
    assert options - named - transport == set()


def test_what_a_probe_reports_is_documented() -> None:
    section = _probe_section()
    text = " ".join(section.split())
    plan = plan_probe(_DM_INPUTS, (ProbeKind.NODE_INFO,), version=False)
    document = result_json(plan, None, recorded=ProbeRecorded().to_json_dict())

    assert [word for word in (*ProbeKind, *ProbeOutcome, *Trust) if f"`{word}`" not in text] == []
    assert [code for code in ProbeNoteCode if f"`{code}`" not in text] == []
    assert [port for port in PORT_NAMES.values() if f"`{port}`" not in text] == []
    assert [key for key in document if f"`{key}`" not in text] == []
    assert [key for key in _probe_values() if f"`{key}`" not in text] == []
    assert f"beyond {_SCATTER_METRES} m" in text


def test_what_a_probe_writes_and_leaves_out_is_documented() -> None:
    section = _probe_section()
    table = section.split("| Column | From | With `trust` |")[1].split("\n\n")[0]

    named = {word for word in re.findall(r"`(\w+)`", table) if word not in set(Trust)}
    assert named == WRITABLE - {"lora_ota"}  # that one follows from the build
    reasons = {*LeftOut, *_WHY, *_WHY_NOTHING, Skip.WRONG_KEY, Skip.DATABASE_ERROR}
    assert [reason for reason in reasons if f"`{reason}`" not in section] == []
    conflicts = [doubt for doubt in KeyDoubt if doubt.is_conflict]
    assert [doubt for doubt in conflicts if f"`{doubt}`" not in section] == []
    conflict = conflict_json("", b"", b"", None)
    assert [key for key in conflict if f"`{key}`" not in section] == []
