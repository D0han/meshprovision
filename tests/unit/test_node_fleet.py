"""Which fleet applies to a node, and whose names it takes (``provisioning.node_fleet``)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from meshprovision.config.template import load_template
from meshprovision.db.nodes import NodeRecord
from meshprovision.errors import PlanConflictError, TemplateValidationError
from meshprovision.nodeid import NodeId
from meshprovision.provisioning.node_fleet import NodeTemplates, choose_names, name_holders
from tests.conftest import EXAMPLE_TEMPLATE

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.unit


class _Nodes:
    """The one method of a node repository that :func:`name_holders` uses."""

    def __init__(self, *records: NodeRecord) -> None:
        self._records = records

    def all(self) -> tuple[NodeRecord, ...]:
        return self._records


@pytest.fixture
def templates(tmp_path: Path) -> NodeTemplates:
    (tmp_path / "fleets.yaml").write_text(
        "fleets: {town: {set: {device: {role: ROUTER}}}, friends: {manage: false}}",
        encoding="utf-8",
    )
    return NodeTemplates.load(tmp_path / "template.yaml", load_template(EXAMPLE_TEMPLATE))


def test_no_fleet_is_the_template_object_itself(templates: NodeTemplates) -> None:
    for record in (None, NodeRecord(node_id="deadbe01")):
        choice = templates.choose(record, requested=None)
        assert choice.name is None
        assert choice.template is templates.template


def test_a_fleet_shares_every_admin_setting(templates: NodeTemplates) -> None:
    town = templates.choose(None, requested="town").template

    assert town.device.role == "ROUTER"
    assert town.admin_nodes == templates.template.admin_nodes
    assert town.security == templates.template.security


def test_a_fleet_asked_for_without_a_file_is_an_error(tmp_path: Path) -> None:
    alone = NodeTemplates.load(tmp_path / "template.yaml", load_template(EXAMPLE_TEMPLATE))

    with pytest.raises(TemplateValidationError):
        alone.choose(None, requested="town")
    with pytest.raises(TemplateValidationError):
        alone.choose(NodeRecord(node_id="deadbe01", fleet="town"), requested=None)
    assert alone.choose(NodeRecord(node_id="deadbe01"), requested=None).name is None


def test_the_option_takes_a_node_out_of_an_observed_fleet(templates: NodeTemplates) -> None:
    friend = NodeRecord(node_id="deadbe01", fleet="friends")

    with pytest.raises(PlanConflictError):
        templates.choose(friend, requested=None)
    assert templates.choose(friend, requested="town").name == "town"


def test_two_given_names_need_no_free_pattern_name(templates: NodeTemplates) -> None:
    # _Nodes cannot allocate a name: trying to would fail.
    assert choose_names(
        _Nodes(),  # type: ignore[arg-type]
        templates.choose(None, requested="town"),
        existing=None,
        rename=False,
        short_name="PEAK",
        long_name="Example Peak",
    ) == ("PEAK", "Example Peak")


def test_only_other_active_nodes_hold_a_name() -> None:
    nodes = _Nodes(
        NodeRecord(node_id="deadbe01", short_name="AB", long_name="Alpha"),
        NodeRecord(node_id="deadbe02", short_name="ab", long_name="ALPHA"),
        NodeRecord(
            node_id="deadbe03", short_name="AB", archived_at=datetime(2026, 1, 1, tzinfo=UTC)
        ),
    )
    node = NodeId.parse("deadbe01")

    assert name_holders(nodes, node, short_name="AB", long_name="Alpha") == (  # type: ignore[arg-type]
        "Short name 'AB' is already the name of !deadbe02.",
        "Long name 'Alpha' is already the name of !deadbe02.",
    )
    assert name_holders(nodes, node, short_name=None, long_name=None) == ()  # type: ignore[arg-type]
