"""``mesh db renumber``'s admin_nodes reminder when the template cannot be read (rs88 S12)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

import pytest

from meshprovision.cli.db_renumber import _admin_nodes_hint
from meshprovision.db.renumber import Renumbered
from meshprovision.db.schema import KeyType, ref_for
from meshprovision.nodeid import NodeId

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext

pytestmark = pytest.mark.unit

_OLD = NodeId.from_hex("cfa44f18")
_NEW = NodeId.from_hex("08513d05")
_REMINDER = f"If your template's admin_nodes names {_OLD.hex}, change it to {_NEW.hex}."


@dataclass
class _Context:
    said: list[str] = field(default_factory=list)

    def read_template_quietly(self) -> None:
        return None

    def info(self, message: str) -> None:
        self.said.append(message)


def _hint(*, keys: tuple[str, ...], referencing: tuple[str, ...]) -> list[str]:
    ctx = _Context()
    moved = Renumbered(_OLD, _NEW, keys=keys, referencing=referencing, note="")
    assert _admin_nodes_hint(cast("CliContext", ctx), moved) is None
    return ctx.said


def test_rows_whose_admin_keys_named_the_old_id_get_the_reminder() -> None:
    """No public key of its own moved, but another row's authorized_admin_keys were rewritten."""
    assert _hint(keys=(), referencing=("aaaa0001",)) == [_REMINDER]


def test_its_public_key_moving_gets_the_reminder() -> None:
    assert _hint(keys=(ref_for(_NEW.hex, KeyType.ADMIN_PUBLIC),), referencing=()) == [_REMINDER]


def test_nothing_that_admin_nodes_could_name_moved_gets_no_reminder() -> None:
    assert _hint(keys=(ref_for(_NEW.hex, KeyType.ADMIN_PRIVATE),), referencing=()) == []
