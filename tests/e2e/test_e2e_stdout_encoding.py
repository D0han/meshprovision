"""A STDOUT that cannot encode every character (``LANG`` with ISO-8859-2, say).

Human output prints ``?`` for what it cannot encode; ``--json`` stays the
same document, written in ASCII. A UTF-8 STDOUT is unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from click.testing import CliRunner

from meshprovision.db import ods
from tests.e2e.conftest import FakeMeshInterface, invoke

if TYPE_CHECKING:
    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_NAME: Final[str] = "Łódź … \U0001f600"


def test_adopt_json_on_an_ascii_stdout_is_the_same_document(
    env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface("deadbe01", short_name="AB01", long_name=_NAME))

    result = invoke(
        CliRunner(charset="ascii"), ["adopt", "--port", "/dev/ttyFAKE0", "--yes", "--json"], env
    )

    assert result.exit_code == 0, result.stderr
    assert result.stdout_bytes.isascii()
    assert "\\u0141" in result.stdout
    document = json.loads(result.stdout)
    assert document["node_id"] == "deadbe01"
    assert _NAME in json.dumps(document, ensure_ascii=False)
    loaded = ods.load_database(Path(env["MESHPROVISION_DB_PATH"]))
    assert [row["node_id"] for row in loaded.nodes] == ["deadbe01"]


def test_adopt_json_on_a_utf8_stdout_keeps_the_text_readable(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface("deadbe01", short_name="AB01", long_name=_NAME))

    result = invoke(runner, ["adopt", "--port", "/dev/ttyFAKE0", "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert _NAME.encode() in result.stdout_bytes
    assert "\\u0141" not in result.stdout


def test_a_provision_plan_on_an_ascii_stdout_replaces_what_it_cannot_print(
    env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface("deadbe01", short_name="AB01", long_name=_NAME))

    result = invoke(
        CliRunner(charset="ascii"), ["provision", "--port", "/dev/ttyFAKE0", "--dry-run"], env
    )

    assert result.exit_code == 0, result.stderr
    assert "Traceback" not in result.output
    assert "?d? ? ?" in result.stdout
