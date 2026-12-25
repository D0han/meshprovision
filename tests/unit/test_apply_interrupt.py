"""An interrupt never leaves ``apply_plan``'s settings transaction open without a word.

Firmware before 2.8 keeps an uncommitted write in memory only, where the next run
reads it as current and plans nothing; the next power cycle then reverts it.
"""

from __future__ import annotations

import dataclasses
import errno
import inspect
import logging
import sys
from typing import TYPE_CHECKING, Any, Final

import pytest

from meshprovision.provisioning import detect
from meshprovision.provisioning.apply import FAILED_COMMIT_HINT, InPlaceSession, apply_plan
from meshprovision.provisioning.plan import (
    ChangePlan,
    FieldChange,
    PlanInputs,
    SectionChange,
    build_plan,
)
from tests.unit.apply_fakes import FakeIfaceForApply, FakeLocalNode, minimal_template
from tests.unit.conftest import make_security

if TYPE_CHECKING:
    from types import FrameType

pytestmark = pytest.mark.unit

_INTERRUPT: Final = KeyboardInterrupt


class _ScriptedNode(FakeLocalNode):
    """Raises the scripted errors, one per call, before anything is sent."""

    def __init__(self, iface: FakeIfaceForApply) -> None:
        super().__init__(iface)
        self.begin_script: list[BaseException] = []
        self.write_script: list[BaseException] = []
        self.commit_script: list[BaseException] = []
        self.commit_attempts = 0

    def beginSettingsTransaction(self) -> None:  # noqa: N802 -- real method name
        super().beginSettingsTransaction()
        if self.begin_script:
            raise self.begin_script.pop(0)

    def writeConfig(self, section: str) -> None:  # noqa: N802 -- real method name
        super().writeConfig(section)
        if self.write_script:
            raise self.write_script.pop(0)

    def commitSettingsTransaction(self) -> None:  # noqa: N802 -- real method name
        self.commit_attempts += 1
        if self.commit_script:
            raise self.commit_script.pop(0)
        super().commitSettingsTransaction()


def _node() -> tuple[FakeIfaceForApply, _ScriptedNode]:
    iface = FakeIfaceForApply()
    node = _ScriptedNode(iface)
    iface.localNode = node
    return iface, node


def _lora_plan(make_live) -> ChangePlan:
    template = minimal_template()
    live = make_live(template, security=make_security(empty=True))
    plan = build_plan(
        PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    )
    lora = SectionChange(
        section="lora",
        kind=detect.SectionKind.CONFIG,
        changes=(FieldChange(section="lora", field="hop_limit", current=3, desired=5),),
    )
    return dataclasses.replace(
        plan,
        sections=(lora,),
        key_plan=dataclasses.replace(plan.key_plan, regenerate=False),
    )


def _interrupted_run(
    plan: ChangePlan, iface: FakeIfaceForApply, caplog: pytest.LogCaptureFixture
) -> list[str]:
    with (
        caplog.at_level(logging.WARNING, logger="meshprovision.provisioning.apply"),
        pytest.raises(KeyboardInterrupt),
    ):
        apply_plan(plan, InPlaceSession(iface))  # type: ignore[arg-type]
    return [r.getMessage() for r in caplog.records]


def test_an_interrupt_before_the_commit_is_sent_commits_once_more(
    make_live, caplog: pytest.LogCaptureFixture
) -> None:
    iface, node = _node()
    node.commit_script = [_INTERRUPT()]

    messages = _interrupted_run(_lora_plan(make_live), iface, caplog)

    assert node.transaction_calls[-2:] == ["lora", "<commit>"]
    assert node.commit_attempts == 2
    assert "sending the commit once more" in messages[0]
    assert messages[1].startswith("The settings commit was sent;")
    assert FAILED_COMMIT_HINT not in " ".join(messages)


def test_a_second_interrupt_during_the_cleanup_commit_commits_once_more(
    make_live, caplog: pytest.LogCaptureFixture
) -> None:
    iface, node = _node()
    node.write_script = [_INTERRUPT()]
    node.commit_script = [_INTERRUPT()]

    _interrupted_run(_lora_plan(make_live), iface, caplog)

    assert node.transaction_calls[-2:] == ["lora", "<commit>"]
    assert node.commit_attempts == 2


@pytest.mark.parametrize(
    ("second", "opening"),
    [
        (KeyboardInterrupt(), "Interrupted again: the settings may not be committed; "),
        (
            OSError(errno.EIO, "simulated commit failure"),
            "Could not commit the settings transaction: [Errno 5] simulated commit failure; ",
        ),
    ],
)
def test_a_repeated_commit_that_does_not_go_out_says_to_power_cycle(
    make_live, caplog: pytest.LogCaptureFixture, second: BaseException, opening: str
) -> None:
    iface, node = _node()
    node.commit_script = [_INTERRUPT(), second]

    messages = _interrupted_run(_lora_plan(make_live), iface, caplog)

    assert "<commit>" not in node.transaction_calls
    assert node.commit_attempts == 2  # one extra attempt, never a loop
    assert messages[-1] == f"{opening}{FAILED_COMMIT_HINT}"


def test_an_interrupted_write_with_a_failed_commit_says_to_power_cycle(
    make_live, caplog: pytest.LogCaptureFixture
) -> None:
    iface, node = _node()
    node.write_script = [_INTERRUPT()]
    node.commit_script = [OSError(errno.EIO, "simulated commit failure")]

    messages = _interrupted_run(_lora_plan(make_live), iface, caplog)

    assert node.commit_attempts == 1
    assert messages == [
        "Could not commit the settings transaction: [Errno 5] simulated commit failure; "
        f"{FAILED_COMMIT_HINT}"
    ]


def test_an_interrupted_write_with_a_good_commit_is_not_committed_twice(
    make_live, caplog: pytest.LogCaptureFixture
) -> None:
    iface, node = _node()
    node.write_script = [_INTERRUPT()]

    messages = _interrupted_run(_lora_plan(make_live), iface, caplog)

    assert node.commit_attempts == 1
    assert messages == []


def test_an_interrupt_while_the_transaction_opens_closes_it(
    make_live, caplog: pytest.LogCaptureFixture
) -> None:
    iface, node = _node()
    node.begin_script = [_INTERRUPT()]

    _interrupted_run(_lora_plan(make_live), iface, caplog)

    assert node.transaction_calls == ["<begin>", "<commit>"]


def test_an_interrupt_at_any_line_leaves_no_write_uncommitted(make_live) -> None:
    """Raises at each line of ``apply_plan`` in turn, until a run ends before that line.

    Bare ``try:`` lines are left out: they compile to a no-op outside the
    exception table, and CPython delivers a signal only at calls and jumps.
    """
    plan = _lora_plan(make_live)
    source, first_line = inspect.getsourcelines(apply_plan)
    bare_try = {first_line + i for i, text in enumerate(source) if text.strip() == "try:"}
    interrupted_after_a_write = 0
    for target in range(1, 1000):
        iface, node = _node()
        seen = 0

        def _trace(frame: FrameType, event: str, _arg: Any, *, stop_at: int = target) -> Any:
            nonlocal seen
            if frame.f_code is not apply_plan.__code__:
                return None
            if event == "line" and frame.f_lineno not in bare_try:
                seen += 1
                if seen == stop_at:
                    raise KeyboardInterrupt
            return _trace

        previous = sys.gettrace()
        sys.settrace(_trace)
        try:
            apply_plan(plan, InPlaceSession(iface))  # type: ignore[arg-type]
        except KeyboardInterrupt:
            pass
        else:
            break
        finally:
            sys.settrace(previous)
        calls = node.transaction_calls
        if "lora" in calls:
            interrupted_after_a_write += 1
            assert calls[-1] == "<commit>", f"line event {target}: {calls}"
        elif "<begin>" in calls:
            assert calls[-1] == "<commit>", f"line event {target}: {calls}"
    else:
        pytest.fail("apply_plan never ran to its end")
    assert interrupted_after_a_write > 3


def test_an_interrupt_in_a_plan_with_no_transaction_sends_no_commit(
    make_live, caplog: pytest.LogCaptureFixture
) -> None:
    iface, node = _node()
    node.write_script = [_INTERRUPT()]
    plan = _lora_plan(make_live)
    security_only = dataclasses.replace(
        plan,
        sections=(
            SectionChange(
                section="security",
                kind=detect.SectionKind.CONFIG,
                changes=(
                    FieldChange(
                        section="security",
                        field="admin_channel_enabled",
                        current=False,
                        desired=True,
                    ),
                ),
            ),
        ),
    )

    _interrupted_run(security_only, iface, caplog)

    assert node.commit_attempts == 0


def test_an_interrupt_while_the_second_commit_is_announced_is_still_reported(
    make_live, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from meshprovision.provisioning import apply as apply_module

    iface, node = _node()
    node.commit_script = [_INTERRUPT()]
    real = apply_module._logger.warning
    calls = {"n": 0}

    def noisy(msg: str, *args: Any, **kwargs: Any) -> None:
        calls["n"] += 1
        if "sending the commit once more" in msg:
            raise KeyboardInterrupt
        real(msg, *args, **kwargs)

    monkeypatch.setattr(apply_module._logger, "warning", noisy)

    messages = _interrupted_run(_lora_plan(make_live), iface, caplog)

    assert any(FAILED_COMMIT_HINT in m for m in messages)
