"""A human report that cannot be written fails with exit code 1, quietly.

Rich buffers what it prints to a file, so on a full disk the write error
used to surface only in the interpreter's own flush at exit: exit 120 and
``Exception ignored in ... <stdout>``. ``/dev/full`` stands in for the full
disk under ``mesh health > report.txt`` from cron.
"""

from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ManagementMode, ref_for

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full"),
]

_SRC = Path(__file__).resolve().parents[2] / "src"


def _seed(seed_db: Callable[..., Path]) -> None:
    seed_db(
        nodes=[
            NodeRecord(
                node_id="deadbe01",
                management=ManagementMode.TEMPLATE,
                firmware_version="2.8.3",
                authorized_admin_keys=("deadbe0a_pub",),
            ),
            NodeRecord(
                node_id="deadbe0a", management=ManagementMode.TEMPLATE, firmware_version="2.8.3"
            ),
        ],
        keys=[
            KeyRecord(
                key_ref=ref_for("deadbe0a", KeyType.ADMIN_PUBLIC),
                owner_node_id="deadbe0a",
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=base64.b64encode(bytes(range(32))).decode("ascii"),
            )
        ],
    )


def _run_into_dev_full(
    args: list[str], env: dict[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    full_env = {
        **os.environ,
        **env,
        "PYTHONPATH": str(_SRC),
        "HOME": str(cwd),
        "HTTPS_PROXY": "http://127.0.0.1:9",
    }
    with Path("/dev/full").open("w", encoding="utf-8") as full:
        return subprocess.run(
            [sys.executable, "-c", "from meshprovision.cli.main import cli; cli()", *args],
            env=full_env,
            cwd=cwd,
            timeout=120,
            check=False,
            stdout=full,
            stderr=subprocess.PIPE,
            text=True,
        )


@pytest.mark.parametrize(
    "args",
    [
        ["health", "--no-fetch"],
        ["network", "keys", "--no-fetch", "--region", "PL"],
        ["remote", "diff", "deadbe01", "--dry-run"],
        ["db", "backup", "--list"],
    ],
    ids=["health", "network", "remote-diff", "backup-list"],
)
def test_a_report_on_a_full_disk_exits_one_without_shutdown_noise(
    env: dict[str, str], seed_db: Callable[..., Path], tmp_path: Path, args: list[str]
) -> None:
    _seed(seed_db)

    proc = _run_into_dev_full(["--non-interactive", *args], env, tmp_path)

    assert proc.returncode == 1, proc.stderr
    assert "Exception ignored" not in proc.stderr
    assert proc.stderr.endswith("OSError: [Errno 28] No space left on device\n"), proc.stderr


@pytest.mark.parametrize(
    "args", [["--help"], ["db", "--help"], ["--version"]], ids=["help", "db-help", "version"]
)
def test_eager_help_or_version_on_a_full_disk_exits_one_without_a_traceback(
    env: dict[str, str], tmp_path: Path, args: list[str]
) -> None:
    """Printed while parsing, before any command's own error handling."""
    proc = _run_into_dev_full(args, env, tmp_path)

    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    assert "Exception ignored" not in proc.stderr
    assert proc.stderr == "OSError: [Errno 28] No space left on device\n"
