"""Which ``admin_nodes`` entries ``mesh admin bootstrap --ref`` leaves out of its plan."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest

from meshprovision.cli.provision_keys import BootstrapTemplate, template_for_bootstrap
from meshprovision.config.template import TemplateConfig, load_template
from meshprovision.db.schema import KeyType, ref_for

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from meshprovision.db.keys import KeyRepository


class _Keys:
    """A key repository holding an ``_pub`` row for each registered ref."""

    def __init__(self, *registered: str) -> None:
        self._refs = {ref_for(ref, KeyType.ADMIN_PUBLIC) for ref in registered}

    def find(self, key_ref: str) -> object | None:
        return object() if key_ref in self._refs else None


def _keys(*registered: str) -> KeyRepository:
    return cast("KeyRepository", _Keys(*registered))


@pytest.fixture
def template(write_template: Callable[..., Path]) -> Callable[..., TemplateConfig]:
    def _load(*admin_nodes: str, is_managed: bool = False) -> TemplateConfig:
        security: dict[str, Any] = {"is_managed": is_managed}
        return load_template(write_template(admin_nodes=list(admin_nodes), security=security))

    return _load


def test_a_listed_ref_that_is_already_registered_keeps_the_template(
    template: Callable[..., TemplateConfig],
) -> None:
    config = template("ADMIN1", "ADMIN2")

    result = template_for_bootstrap(config, _keys("ADMIN1", "ADMIN2"), "ADMIN1")

    assert result == BootstrapTemplate(config, None)
    assert result.template is config


def test_an_unlisted_ref_with_no_keys_row_keeps_the_template(
    template: Callable[..., TemplateConfig],
) -> None:
    config = template("ADMIN1")

    result = template_for_bootstrap(config, _keys("ADMIN1"), "ADMIN9")

    assert result.template is config
    assert result.note is None


def test_a_managed_bootstrap_proceeds_while_another_registered_admin_remains(
    template: Callable[..., TemplateConfig],
) -> None:
    config = template("ADMIN1", "ADMIN2", is_managed=True)

    result = template_for_bootstrap(config, _keys("ADMIN2"), "ADMIN1")

    assert result.template.admin_nodes == ("ADMIN2",)
    assert result.template.security.is_managed is True
    assert result.note is not None
    assert "ADMIN2" in result.note
