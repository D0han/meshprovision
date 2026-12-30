"""The warning that an image is older than what the node that gets it runs."""

from __future__ import annotations

from typing import Any

import pytest

from meshprovision.dm.parse import DmCommand
from meshprovision.remote.dm_plan import DmPlan, plan_dm
from meshprovision.remote.plan_types import (
    InstallFacts,
    KnownVersion,
    SeedFacts,
    Verdict,
    VersionSource,
)
from tests.unit.test_remote_dm_install import _copy
from tests.unit.test_remote_dm_plan import (
    FORK,
    NODE,
    NOW,
    _dest,
    _inputs,
    _message,
    _notes,
    _refusals,
)
from tests.unit.test_remote_dm_seed import TARGET, _target

pytestmark = pytest.mark.unit

A = "2.8.4.2612010000"
B = "2.8.4.2612262108"
_CODES = {"image_older", "image_same", "image_age_unknown"}
_HOUR = 3600


def _known(
    version: str,
    source: VersionSource = VersionSource.DATABASE,
    age: float | None = 60,
    **more: Any,
) -> KnownVersion:
    return KnownVersion(version, source, None if age is None else NOW - age, **more)


def _seed(holds: KnownVersion | None, runs: KnownVersion | None, **target: Any) -> DmPlan:
    facts = SeedFacts(_target(**target), (), None, holds, runs)
    return plan_dm(_inputs(command=DmCommand.SEED, seed=facts))


def _said(plan: DmPlan) -> list[str]:
    return [code for code in _notes(plan) if code in _CODES]


@pytest.mark.parametrize("held_by", list(VersionSource))
@pytest.mark.parametrize("run_by", list(VersionSource))
@pytest.mark.parametrize("age", [60, 90 * 24 * _HOUR, None])
@pytest.mark.parametrize(
    ("holds", "runs", "codes"),
    [
        (A, B, ["image_older"]),
        (B, B, ["image_same"]),
        (B, A, []),
        (B, "", ["image_age_unknown"]),
        ("", B, ["image_age_unknown"]),
        (B, "2.8.4", ["image_age_unknown"]),
    ],
)
def test_the_note_of_a_seed_whatever_the_sources_and_their_age(
    held_by: VersionSource,
    run_by: VersionSource,
    age: float | None,
    holds: str,
    runs: str,
    codes: list[str],
) -> None:
    plan = _seed(_known(holds, held_by, age), _known(runs, run_by, age))

    assert _said(plan) == codes
    assert plan.verdict is Verdict.ALLOWED  # never a refusal


def test_the_whole_warning_of_a_seed() -> None:
    holds = _known(A, VersionSource.OTA, 3 * _HOUR, state="installed")

    message = _message(_seed(holds, _known(B, age=50 * _HOUR)), "image_older")

    assert message == (
        f"this is a downgrade: the image {NODE} holds is {A} (its answer to !ota, 3 h ago), older "
        f"than what {TARGET} runs now, {B} (the database, updated 2 d ago)."
    )


def test_an_image_nobody_named_is_told_as_assumed() -> None:
    message = _message(_seed(_known(A, age=None, is_assumed=True), _known(B)), "image_older")

    assert f"(taken to be what {NODE} runs, by the database, no date)" in message
    assert "(the database, updated 1 min ago)" in message


@pytest.mark.parametrize(
    ("age", "text"),
    [(-5, "dated in the future"), (0, "less than a minute ago"), (59, "less than"), (7200, "2 h")],
)
def test_the_age_of_a_source(age: float, text: str) -> None:
    plan = _seed(_known(A, VersionSource.VER, age), _known(B))

    assert f"its answer to !ver, {text}" in _message(plan, "image_older")


def test_what_is_missing_is_named_with_the_command_to_learn_it() -> None:
    gateway = _inputs().gateway
    assert gateway is not None
    via = f"--gateway {gateway.label.removeprefix('!')} --transmit"

    runs = _message(_seed(_known(B), _known("")), "image_age_unknown")
    short = _message(_seed(_known(B), _known("2.8.4")), "image_age_unknown")
    failed = _known("", VersionSource.OTA, state="failed")
    holds = _message(_seed(failed, _known(B)), "image_age_unknown")

    assert f"what {TARGET} runs is not known" in runs
    for message in (runs, short):
        assert "mesh dm ask" not in message  # refused without a fork version on record
        assert "`mesh dm import deadbe02 ver FILE`" in message
        assert "`mesh adopt`" in message
    assert "as its answer to !ota, 1 min ago, says failed" in holds
    assert holds.endswith(
        f"To learn it: `mesh dm ask {NODE.removeprefix('!')} ota {via}`, with the options that "
        "reach the gateway."
    )


def test_sources_that_disagree_are_told_with_both() -> None:
    said = _known(A, VersionSource.OTA, 3 * _HOUR, state="installed")
    runs = _known(FORK, age=50 * _HOUR, disputed_by=said)

    message = _message(_seed(_known(A, VersionSource.OTA), runs), "image_older")

    assert message.endswith(
        f"{FORK} (the database, updated 2 d ago). The sources disagree: its answer to !ota, 3 h "
        f"ago, says that {TARGET} installed {A}. A new answer to !ver tells what it runs."
    )


@pytest.mark.parametrize(
    ("image", "code", "text"),
    [
        ("2.8.4.2612281054", "image_older", "this may be a downgrade"),
        (B, "image_same", "this may be the same version, with nothing to gain"),
        (A, "", ""),
    ],
)
def test_an_image_the_receiver_may_run_by_now_is_warned_of(
    image: str, code: str, text: str
) -> None:
    """The other way round of the above: by the database this is an update."""
    said = _known(image, VersionSource.OTA, _HOUR, state="installed")
    runs = _known("2.8.3.2611010000", age=50 * _HOUR, disputed_by=said)
    plan = _seed(_known(B, VersionSource.OTA), runs)

    assert _said(plan) == ([code] if code else [])
    if code:
        message = _message(plan, code)
        assert message.startswith(text)
        assert f"says that {TARGET} installed {image}" in message


def test_a_gateway_is_not_told_to_ask_itself() -> None:
    gateway = _inputs().gateway
    assert gateway is not None

    message = _message(_seed(_known(B), _known(""), label=gateway.label), "image_age_unknown")

    assert "mesh dm ask" not in message
    assert "`mesh adopt`" in message


def test_one_version_recorded_for_both_is_refused_and_not_told_twice() -> None:
    plan = _seed(_known(FORK), _known(FORK), firmware=FORK)

    assert (_refusals(plan), _said(plan)) == (["same_version"], [])


def test_nothing_is_compared_without_both_rows() -> None:
    assert _said(_seed(_known(B), _known(""), found=False)) == []
    facts = SeedFacts(_target(), (), None, _known(""), _known(B))
    gone = _dest(found=False)
    plan = plan_dm(_inputs(command=DmCommand.SEED, seed=facts, destination=gone))
    assert _said(plan) == []


@pytest.mark.parametrize(
    ("runs", "codes"),
    [(B, ["image_older"]), (A, ["image_same"]), ("2.8.4.2611010000", []), (None, [])],
)
def test_the_note_of_an_install(runs: str | None, codes: list[str]) -> None:
    plan = _install_with(runs)

    assert _said(plan) == codes
    assert plan.verdict is Verdict.ALLOWED
    assert _notes(plan)[-1] == "install_reboots"


def _install_with(runs: str | None, **reply: Any) -> DmPlan:
    known = None if runs is None else _known(runs, VersionSource.VER, 5 * _HOUR)
    facts = InstallFacts(_copy(version=A, **reply), (), runs=known)
    return plan_dm(_inputs(command=DmCommand.INSTALL, install=facts))


def test_the_whole_warning_of_an_install() -> None:
    assert _message(_install_with(B), "image_older") == (
        f"this is a downgrade: the image {NODE} holds is {A} (its answer to !ota, 2 min ago), "
        f"older than what {NODE} runs now, {B} (its answer to !ver, 5 h ago)."
    )


def test_no_image_waits_so_nothing_is_compared() -> None:
    plan = _install_with(B, state="installed")

    assert (_refusals(plan), _said(plan)) == (["not_ready_to_install"], [])
