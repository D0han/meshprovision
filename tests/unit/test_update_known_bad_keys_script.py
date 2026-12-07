"""Tests for ``scripts/update_known_bad_keys.py``'s file reading.

``scripts/`` is not a package on ``sys.path`` (it is not shipped), so
the module is loaded directly from its file, as
``test_generate_example_db.py`` does.
"""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from meshprovision.crypto.keys import generate_keypair
from meshprovision.crypto.known_bad_keys import load_known_bad_keys

if TYPE_CHECKING:
    from types import ModuleType

pytestmark = pytest.mark.unit

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "update_known_bad_keys.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("update_known_bad_keys", _SCRIPT_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_BOM = "﻿"


def test_bom_prefixed_source_and_target_merge_cleanly(tmp_path: Path) -> None:
    script = _load_script()
    old = generate_keypair()
    new = generate_keypair()
    target = tmp_path / "known_bad_keys.txt"
    target.write_bytes(f"{_BOM}# curated header\n{old.public_b64}\n".encode())
    source = tmp_path / "candidates.txt"
    source.write_bytes(f"{_BOM}# from a scan\n{new.public_b64}\n".encode())

    code = script.main(["--source", str(source), "--target", str(target), "--comment", "test"])

    assert code == 0
    assert load_known_bad_keys(target) >= {old.public, new.public}


def test_bom_prefixed_stdin_source_merges_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _load_script()
    new = generate_keypair()
    target = tmp_path / "known_bad_keys.txt"
    target.write_text("# curated header\n", encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{_BOM}# from a scan\n{new.public_b64}\n"))

    code = script.main(["--source", "-", "--target", str(target), "--comment", "test"])

    assert code == 0
    assert new.public in load_known_bad_keys(target)


def test_non_utf8_target_is_a_usage_error_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _load_script()
    target = tmp_path / "known_bad_keys.txt"
    target.write_bytes("# Blokováno\n".encode("cp1250"))
    source = tmp_path / "candidates.txt"
    source.write_text(f"{generate_keypair().public_b64}\n")

    code = script.main(["--source", str(source), "--target", str(target)])

    assert code == 2
    assert str(target) in capsys.readouterr().err


def test_non_utf8_source_is_a_usage_error_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _load_script()
    target = tmp_path / "known_bad_keys.txt"
    source = tmp_path / "candidates.txt"
    source.write_bytes("# Blokováno\n".encode("cp1250"))

    code = script.main(["--source", str(source), "--target", str(target)])

    assert code == 2
    assert str(source) in capsys.readouterr().err


def test_a_merge_names_the_file_it_wrote(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Whether mesh reads the merged keys depends on which file this was."""
    script = _load_script()
    target = tmp_path / "known_bad_keys.txt"
    source = tmp_path / "candidates.txt"
    source.write_text(f"{generate_keypair().public_b64}\n", encoding="utf-8")

    code = script.main(["--source", str(source), "--target", str(target)])

    assert code == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"target {target}"
    assert out[-1] == f"wrote 1 new key(s) to {target}"


def test_target_help_points_an_installed_mesh_at_the_database_directory(
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = _load_script()

    with pytest.raises(SystemExit):
        script.main(["--help"])

    help_text = " ".join(capsys.readouterr().out.split())
    assert "--target <database directory>/known_bad_keys.txt" in help_text
