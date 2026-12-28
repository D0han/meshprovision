"""The methods of the pinned meshtastic library that lead to a packet on the mesh."""

from __future__ import annotations

import ast
import functools
from pathlib import Path
from typing import Final

import meshtastic

__all__ = ["called_names", "library_functions", "mesh_senders"]

_MODULES: Final[tuple[str, ...]] = (
    "mesh_interface.py",
    "node.py",
    "stream_interface.py",
    "tcp_interface.py",
    "serial_interface.py",
    "ble_interface.py",
)
_ROOT: Final[str] = "_sendPacket"


def called_names(tree: ast.AST) -> set[str]:
    """Return the name of everything called in a piece of source, whatever it is called on.

    Except on a ``.socket``, whose ``shutdown`` is not the node's.
    """
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                if not ast.unparse(node.func.value).endswith(".socket"):
                    names.add(node.func.attr)
            elif isinstance(node.func, ast.Name):
                names.add(node.func.id)
    return names


@functools.cache
def library_functions() -> dict[str, list[ast.FunctionDef]]:
    """Return every function of the interface and node modules, by name."""
    functions: dict[str, list[ast.FunctionDef]] = {}
    for module in _MODULES:
        source = (Path(meshtastic.__file__).parent / module).read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.FunctionDef):
                functions.setdefault(node.name, []).append(node)
    return functions


@functools.cache
def mesh_senders() -> frozenset[str]:
    """Return the names of ``_sendPacket`` and of all that calls it, directly or not."""
    calls = {
        name: set().union(*(called_names(node) for node in nodes))
        for name, nodes in library_functions().items()
    }
    found = {_ROOT}
    while more := {name for name, called in calls.items() if called & found} - found:
        found |= more
    return frozenset(found)
