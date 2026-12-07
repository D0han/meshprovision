"""Rich must never turn a ``:name:`` run in mesh output into an emoji.

``markup=False`` does not stop Rich's emoji replacement; only
``Console(emoji=False)`` does. A database path such as ``site:ab:1.ods``
or a BLE address such as ``C0:AB:CD:12:34:56`` is copied back into a
command by the operator, so it must print exactly as given.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from meshprovision.nodeid import NodeId
from meshprovision.status import render
from meshprovision.status.merge import MergedNode
from meshprovision.status.report import StatusReport
from tests.unit.test_status_detail import _report

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[2] / "src" / "meshprovision"


def _console_calls_without_emoji_off(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    missing: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        # OperatorConsole (cli/streams.py) included: any *Console a module builds.
        if not (isinstance(name, str) and name.endswith("Console")):
            continue
        emoji = next((kw.value for kw in node.keywords if kw.arg == "emoji"), None)
        if not (isinstance(emoji, ast.Constant) and emoji.value is False):
            missing.append(node.lineno)
    return missing


def test_every_console_mesh_builds_turns_emoji_codes_off() -> None:
    offenders = {
        str(path.relative_to(_SRC)): lines
        for path in sorted(_SRC.rglob("*.py"))
        if (lines := _console_calls_without_emoji_off(path))
    }

    assert offenders == {}
    # The walk must actually see the consoles it guards.
    assert not _console_calls_without_emoji_off(_SRC / "cli" / "common.py")
    assert "Console(" in (_SRC / "cli" / "common.py").read_text(encoding="utf-8")
    assert "OperatorConsole(stderr=True" in (_SRC / "cli" / "common.py").read_text(encoding="utf-8")


def test_a_status_table_text_cell_keeps_a_colon_code_on_the_default_console(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "250")
    report: StatusReport = _report(
        MergedNode(node_id=NodeId.from_hex("ab446357"), short_name=":ab:", long_name="x:cd:y")
    )

    render.render_console(report)

    out = capsys.readouterr().out
    assert ":ab:" in out
    assert "x:cd:y" in out
