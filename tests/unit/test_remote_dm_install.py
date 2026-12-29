"""The offline rules of ``!install``: only a complete copy the node reported within the hour."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from meshprovision.dm.parse import DmCommand
from meshprovision.remote.dm_install import INSTALL_GAP_SECONDS, OTA_REPLY_SECONDS
from meshprovision.remote.dm_plan import DmPlan, plan_dm
from meshprovision.remote.dm_render import dm_plan_to_json
from meshprovision.remote.plan_types import InstallFacts, InstallNote, OtaReply, Verdict
from tests.unit.test_remote_dm_plan import (
    FORK,
    NODE,
    NOW,
    _charge,
    _dest,
    _gateway,
    _inputs,
    _message,
    _notes,
    _refusals,
)

pytestmark = pytest.mark.unit

OTHER = "!deadbe02"


def _copy(**overrides: Any) -> OtaReply:
    fields: dict[str, Any] = {
        "id": "deadbe01-20270115T080000Z",
        "stored_at": NOW - 120,
        "parts": ("raw",),
        "state": "ready",
        "version": FORK,
        "done": 277,
        "total": 277,
        **overrides,
    }
    return OtaReply(**fields)


def _install(
    *,
    reply: OtaReply | None = None,
    notes: tuple[InstallNote, ...] | None = (),
    confirmed_id: str = "",
    later: OtaReply | None = None,
    declined: str = "",
    **overrides: Any,
) -> DmPlan:
    facts = InstallFacts(reply, notes, confirmed_id, later, declined)
    return plan_dm(_inputs(**{"command": DmCommand.INSTALL, "install": facts, **overrides}))


def test_an_allowed_install_and_its_exact_text() -> None:
    plan = _install(reply=_copy())

    assert (_refusals(plan), plan.verdict, plan.text) == ([], Verdict.ALLOWED, "!install")
    assert _notes(plan) == ["path_unknown", "install_reboots"]
    assert dm_plan_to_json(plan)["command"] == "install"


def test_the_note_says_what_an_install_does_and_risks() -> None:
    said = _message(_install(reply=_copy()), "install_reboots")

    for phrase in ("reboots", "about a minute", "site visit", "USB", "exception", FORK):
        assert phrase in said


@pytest.mark.parametrize(
    ("overrides", "codes"),
    [
        ({"reply": None}, ["no_fresh_ota_reply"]),
        ({"reply": _copy(stored_at=NOW - 61 * 60)}, ["no_fresh_ota_reply"]),
        ({"reply": _copy(stored_at=NOW - OTA_REPLY_SECONDS - 1)}, ["no_fresh_ota_reply"]),
        ({"reply": _copy(stored_at=NOW - OTA_REPLY_SECONDS)}, []),
        ({"reply": _copy(stored_at=NOW + 1)}, ["no_fresh_ota_reply"]),
        ({"reply": _copy(state="installed")}, ["not_ready_to_install"]),
        ({"reply": _copy(state="")}, ["not_ready_to_install"]),
        ({"reply": _copy(state="receiving")}, ["not_ready_to_install"]),
        ({"reply": _copy(done=276)}, ["not_ready_to_install"]),
        ({"reply": _copy(done=0, total=0)}, ["not_ready_to_install"]),
        ({"reply": _copy(), "confirmed_id": "another"}, ["no_fresh_ota_reply"]),
        ({"reply": _copy(), "confirmed_id": _copy().id}, []),
        ({"reply": _copy(), "build_env": "rak4631"}, ["no_lora_ota"]),
        ({"reply": _copy(), "build_env": ""}, ["no_lora_ota"]),
        ({"reply": _copy(), "notes": None}, ["install_recent"]),
        (
            {"reply": _copy(), "notes": (InstallNote(NODE, NOW - 1),)},
            ["no_fresh_ota_reply", "install_recent"],
        ),
        (
            {"reply": _copy(), "notes": (InstallNote(NODE, NOW + 9_000),)},
            ["no_fresh_ota_reply", "install_recent"],
        ),
        (
            {"reply": _copy(), "notes": (InstallNote(NODE, NOW - INSTALL_GAP_SECONDS + 1),)},
            ["install_recent"],
        ),
        ({"reply": _copy(), "notes": (InstallNote(NODE, NOW - INSTALL_GAP_SECONDS),)}, []),
        (
            {"reply": _copy(), "notes": (InstallNote(NODE, NOW - 9_000), InstallNote(NODE, NOW))},
            ["no_fresh_ota_reply", "install_recent"],
        ),
        ({"reply": _copy(), "notes": (InstallNote(OTHER, NOW - 1),)}, []),
        ({"reply": _copy(), "gateway": _gateway(label=NODE)}, ["gateway_is_destination"]),
        ({"reply": _copy(), "journal": (_charge(5),)}, ["too_soon"]),
        ({"reply": _copy(), "journal": (_charge(600, 36.0),)}, ["budget_spent"]),
        ({"reply": _copy(), "destination": _dest(archived=True)}, ["archived"]),
        (
            {"reply": None, "build_env": "rak4631", "notes": None},
            ["no_lora_ota", "no_fresh_ota_reply", "install_recent"],
        ),
    ],
)
def test_each_install_refusal(overrides: dict[str, Any], codes: list[str]) -> None:
    assert _refusals(_install(**overrides)) == codes


@pytest.mark.parametrize("reply", [None, _copy(stored_at=NOW - 3 * 3600), _copy(state="installed")])
def test_a_refused_reply_names_the_command_that_gets_a_new_one(reply: OtaReply | None) -> None:
    plan = _install(reply=reply)

    ask = "`mesh dm ask deadbe01 ota --gateway deadbe0a --transmit`"
    assert ask in plan.refusals[0].message
    assert "install_reboots" not in _notes(plan)  # there is nothing to install


@pytest.mark.parametrize(
    ("asked", "codes"), [(-1, []), (0, ["no_fresh_ota_reply"]), (1, ["no_fresh_ota_reply"])]
)
def test_an_answer_counts_only_after_the_last_install(asked: float, codes: list[str]) -> None:
    """The copy it speaks of may be installed by now, or gone."""
    reply = _copy(stored_at=NOW - 2400)
    plan = _install(reply=reply, notes=(InstallNote(NODE, reply.stored_at + asked),))

    assert _refusals(plan) == codes
    if codes:
        assert "asked to install since" in plan.refusals[0].message
        assert "`mesh dm ask deadbe01 ota" in plan.refusals[0].message


def test_an_install_on_another_node_leaves_the_answer_valid() -> None:
    assert _refusals(_install(reply=_copy(), notes=(InstallNote(OTHER, NOW - 60),))) == []


@pytest.mark.parametrize(
    ("state", "codes"), [("installed", ["not_ready_to_install"]), ("ready", [])]
)
def test_a_later_ver_answer_may_contradict_it(state: str, codes: list[str]) -> None:
    plan = _install(reply=_copy(), later=_copy(id="later", stored_at=NOW - 60, state=state))

    assert _refusals(plan) == codes
    assert ("install_reboots" in _notes(plan)) is not codes
    if codes:
        assert "!ver" in plan.refusals[0].message


def test_a_later_ver_answer_that_says_ready_never_decides() -> None:
    """Whatever its date, the ``!ota`` answer is the one a person is shown."""
    ahead = _copy(id="later", stored_at=NOW + 9_000)
    behind = _copy(id="later", stored_at=NOW - 60)

    assert _refusals(_install(reply=_copy(), later=ahead)) == []
    assert _refusals(_install(reply=_copy(done=276), later=behind)) == ["not_ready_to_install"]


@pytest.mark.parametrize("which", ["reply", "later"])
def test_an_answer_from_the_future_names_the_file_to_delete(which: str) -> None:
    """Asking again does not help: it stays the newest until the clock passes its date."""
    ahead = _copy(id="deadbe01-ahead", stored_at=NOW + 9_000, state="installed")
    plan = _install(**{"reply": _copy(), which: ahead})

    assert _refusals(plan) == ["no_fresh_ota_reply"]
    assert "delete dm/replies/deadbe01-ahead.json" in plan.refusals[0].message


def test_the_waits_are_an_hour_and_ten_minutes() -> None:
    assert (OTA_REPLY_SECONDS, INSTALL_GAP_SECONDS) == (3600, 600)


def test_an_install_without_its_facts_is_a_programming_error() -> None:
    inputs = _inputs(command=DmCommand.INSTALL)

    with pytest.raises(ValueError, match="install"):
        plan_dm(inputs)


def test_the_facts_of_an_install_do_not_touch_another_command() -> None:
    inputs = _inputs(install=InstallFacts(None, None))

    assert _refusals(plan_dm(dataclasses.replace(inputs, command=DmCommand.OTA))) == []


@pytest.mark.parametrize("declined", ["not_ready", "already_installed"])
def test_a_ready_copy_the_node_has_denied_since_is_not_installed(declined: str) -> None:
    plan = _install(reply=_copy(), declined=declined)

    assert _refusals(plan) == ["no_fresh_ota_reply"]
    assert "install_reboots" not in _notes(plan)
    said = _message(plan, "no_fresh_ota_reply")
    assert "declined to install since its last stored answer to !ota" in said
    assert "ota --gateway" in said
