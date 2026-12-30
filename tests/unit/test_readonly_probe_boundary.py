"""``mesh probe`` sends from one place, one packet a call, and records from another.

``cli/probe_transmit.py`` has the only ``sendData``. Neither it nor any other module of the
command names another way to send or an admin message. Only ``cli/probe_record.py``, which reaches
no transport, asks for a database write, by the shared writer.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Final

import pytest

from tests.library_sends import mesh_senders
from tests.unit.test_readonly_dm_boundary import _PACKAGE, _TRANSPORT
from tests.unit.test_remote_write_free import _identifiers, _imported, _tree

pytestmark = pytest.mark.unit

_COMMAND: Final[Path] = _PACKAGE / "cli" / "probe.py"
_OPTIONS: Final[Path] = _PACKAGE / "cli" / "probe_options.py"
_READERS: Final[tuple[Path, ...]] = tuple(
    _PACKAGE / "cli" / f"probe_{name}.py" for name in ("asked", "report", "run", "select")
)
_OUTPUT: Final[Path] = _PACKAGE / "cli" / "probe_output.py"
_SENDER: Final[Path] = _PACKAGE / "cli" / "probe_transmit.py"
_RECORD: Final[Path] = _PACKAGE / "cli" / "probe_record.py"
_PURE: Final[tuple[Path, ...]] = tuple(sorted((_PACKAGE / "probe").glob("*.py")))
_ALL: Final[tuple[Path, ...]] = (_COMMAND, _OPTIONS, _OUTPUT, _SENDER, *_READERS, *_PURE)


def test_the_command_only_declares_the_transport_options() -> None:
    assert _identifiers(_tree(_COMMAND)) & _TRANSPORT == set()
    assert _identifiers(_tree(_OPTIONS)) & _TRANSPORT == {"transport_options"}


@pytest.mark.parametrize("path", [_OUTPUT, _RECORD, *_READERS, *_PURE], ids=lambda path: path.name)
def test_what_reads_and_prints_the_answers_names_no_transport(path: Path) -> None:
    assert _identifiers(_tree(path)) & (_TRANSPORT - {"getattr"}) == set()


def test_the_sender_has_one_call_that_sends_and_names_no_other_way() -> None:
    tree = _tree(_SENDER)
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr in mesh_senders()
    ]

    assert [node.attr for node in calls] == ["sendData"]
    never = {"ToRadio", "_sendToRadio", "_sendToRadioImpl", "sendHeartbeat", "localNode"}
    assert _identifiers(tree) & never == set()


def test_the_request_is_sent_from_no_loop_of_its_own() -> None:
    """A loop or a retry around ``sendData`` would send a request twice."""
    [function] = [
        node
        for node in ast.walk(_tree(_SENDER))
        if isinstance(node, ast.FunctionDef) and "iface.sendData(" in ast.unparse(node)
    ]
    assert function.name == "_send"
    assert not any(isinstance(node, ast.For | ast.While) for node in ast.walk(function))


@pytest.mark.parametrize("path", _ALL, ids=lambda path: path.name)
def test_no_module_names_an_admin_message_or_a_database_write(path: Path) -> None:
    names = _identifiers(_tree(path))
    assert names & {"admin_pb2", "AdminMessage", "ADMIN_APP"} == set()
    assert names & {"upsert", "save", "for_write", "record_observations", "save_changes"} == set()
    assert not [name for name in _imported(_tree(path)) if "ods_write" in name]
    keywords = {
        keyword.arg
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Call)
        for keyword in node.keywords
    }
    assert "for_write" not in keywords


def test_the_recording_module_writes_by_the_shared_writer_only() -> None:
    names = _identifiers(_tree(_RECORD))
    assert "record_observations" in names
    assert names & {"upsert", "save", "for_write", "save_changes", "open_database"} == set()
    assert names & {"admin_pb2", "AdminMessage", "ADMIN_APP", "transmit_probe"} == set()


def test_only_the_command_itself_starts_the_sending() -> None:
    callers = [
        (path.relative_to(_PACKAGE).as_posix(), function.name)
        for path in sorted(_PACKAGE.rglob("*.py"))
        for function in ast.walk(_tree(path))
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("transmit_probe")
    ]
    assert callers == [("cli/probe.py", "probe")]
