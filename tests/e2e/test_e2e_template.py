"""``mesh template validate`` -- device-free, database-free template checking."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

pytestmark = pytest.mark.e2e


def test_template_validate_ok(
    runner: CliRunner, env: dict[str, str], write_template: Callable[..., Path]
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template())

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 0
    assert "Template OK" in result.stderr


def test_template_validate_json_reports_the_resolved_template(
    runner: CliRunner, env: dict[str, str], write_template: Callable[..., Path]
) -> None:
    template_path = write_template(admin_nodes=["ADMIN1"])
    env["MESHPROVISION_TEMPLATE_PATH"] = str(template_path)

    result = invoke(runner, ["template", "validate", "--json"], env)

    assert result.exit_code == 0
    document = json.loads(result.stdout)
    assert document["template_path"] == str(template_path)
    assert document["admin_nodes"] == ["ADMIN1"]
    assert document["warnings"] == []


def test_template_validate_missing_file_exits_two(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(tmp_path / "does-not-exist.yaml")

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 2
    assert "Template file not found" in result.stderr
    missing = tmp_path / "does-not-exist.yaml"
    assert f"Run `mesh init` to create a starter template at {missing}" in result.stderr
    assert "--template-path or MESHPROVISION_TEMPLATE_PATH" in result.stderr
    assert "src/meshprovision/examples" not in result.stderr


def test_template_validate_names_a_fifo_as_one(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    fifo = tmp_path / "fifo.yaml"
    os.mkfifo(fifo)
    env["MESHPROVISION_TEMPLATE_PATH"] = str(fifo)

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 2
    assert f"Template is not a regular file: {fifo}" in " ".join(result.stderr.split())
    assert "mesh init" not in result.stderr


def test_template_validate_malformed_yaml_exits_two(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    broken = tmp_path / "broken.yaml"
    broken.write_text("not: [valid yaml", encoding="utf-8")
    env["MESHPROVISION_TEMPLATE_PATH"] = str(broken)

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 2
    assert "not valid YAML" in result.stderr


def test_template_validate_refuses_an_impossible_date(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    dated = tmp_path / "dated.yaml"
    dated.write_text("version: 1\nlong_name_pattern: 2026-13-45\n", encoding="utf-8")
    env["MESHPROVISION_TEMPLATE_PATH"] = str(dated)

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 2, result.output
    assert "is not valid YAML: a value cannot be read" in result.stderr


def test_template_validate_refuses_a_boolean_transmit_power(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    template = tmp_path / "on.yaml"
    template.write_text("version: 1\nlora:\n  tx_power: on\n", encoding="utf-8")
    env["MESHPROVISION_TEMPLATE_PATH"] = str(template)

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 2, result.output
    assert "lora.tx_power: Value error, Input should be a number" in result.stderr


def test_template_validate_refuses_a_repeated_key(
    runner: CliRunner, env: dict[str, str], tmp_path: Path, write_template: Callable[..., Path]
) -> None:
    example = write_template().read_text(encoding="utf-8")
    doubled = tmp_path / "doubled.yaml"
    doubled.write_text(example.replace("\nlora:\n", "\nlora:\n  region: US\n", 1), encoding="utf-8")
    env["MESHPROVISION_TEMPLATE_PATH"] = str(doubled)

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 2, result.output
    assert "found duplicate key 'region'" in result.stderr


def test_template_validate_empty_file_exits_two(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    env["MESHPROVISION_TEMPLATE_PATH"] = str(empty)

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 2
    assert "is empty" in result.stderr


def test_template_validate_reports_a_capacity_warning(
    runner: CliRunner, env: dict[str, str], write_template: Callable[..., Path]
) -> None:
    """A non-fatal TemplateWarning (not a raised error) must still surface, in both modes."""
    template_path = write_template(
        short_name_pattern="MT{n}", name_min_capacity=100, name_capacity_strict=False
    )
    env["MESHPROVISION_TEMPLATE_PATH"] = str(template_path)

    result = invoke(runner, ["template", "validate"], env)
    assert result.exit_code == 0
    assert "warning:" in result.stderr.lower()

    json_result = invoke(runner, ["template", "validate", "--json"], env)
    assert json_result.exit_code == 0
    document = json.loads(json_result.stdout)
    assert document["warnings"]
    assert document["warnings"][0]["code"]


def test_a_template_warning_is_printed_once(
    runner: CliRunner, env: dict[str, str], write_template: Callable[..., Path]
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(disabled_options=["not_a_real_module"]))

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 0
    assert result.stderr.count("'not_a_real_module' is not a known Meshtastic module option") == 1


def test_template_validate_warns_that_a_hidden_node_never_announces_itself(
    runner: CliRunner, env: dict[str, str], write_template: Callable[..., Path]
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(device={"role": "CLIENT_HIDDEN"}))

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 0
    assert "CLIENT_HIDDEN" in result.stderr
    assert "periodic node info broadcast" in result.stderr


def test_template_validate_typo_in_modem_preset_exits_nonzero(
    runner: CliRunner, env: dict[str, str], write_template: Callable[..., Path]
) -> None:
    """A typo'd enum field is caught at `template validate`, not mid-`mesh provision`."""
    template_path = write_template(lora={"modem_preset": "long_fsat"})
    env["MESHPROVISION_TEMPLATE_PATH"] = str(template_path)

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code != 0
    assert "lora.modem_preset" in result.stderr


def test_template_validate_uses_the_global_template_path_flag(
    runner: CliRunner, env: dict[str, str], write_template: Callable[..., Path]
) -> None:
    """--template-path is a global `mesh` option, not a per-command one -- confirm it's honored."""
    template_path = write_template()
    del env["MESHPROVISION_TEMPLATE_PATH"]

    result = invoke(runner, ["--template-path", str(template_path), "template", "validate"], env)

    assert result.exit_code == 0
    assert "Template OK" in result.stderr


def test_template_validate_refuses_an_out_of_range_field(
    runner: CliRunner, env: dict[str, str], write_template: Callable[..., Path]
) -> None:
    """A uint32 overflow is caught at `template validate`, not mid-`mesh provision`."""
    template_path = write_template(device={"node_info_broadcast_secs": 5_000_000_000})
    env["MESHPROVISION_TEMPLATE_PATH"] = str(template_path)

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 2
    assert "device.node_info_broadcast_secs" in result.stderr


def test_template_validate_four_admin_nodes_exits_two(
    runner: CliRunner, env: dict[str, str], write_template: Callable[..., Path]
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["A", "B", "C", "D"]))

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 2
    assert "admin_nodes has 4 entries" in result.stderr


def test_template_validate_a_newer_version_exits_two(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    template = tmp_path / "newer.yaml"
    template.write_text("version: 2\n", encoding="utf-8")
    env["MESHPROVISION_TEMPLATE_PATH"] = str(template)

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 2
    assert "Template version 2 is newer than this meshprovision understands" in result.stderr
