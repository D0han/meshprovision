"""Unreadable settings input becomes a named error, never a traceback.

A ``.env`` saved in a legacy code page and a path starting with ``~user``
for a user that does not exist both used to escape as a raw
``UnicodeDecodeError`` / ``RuntimeError``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from meshprovision.cli.setup import inspect_setup
from meshprovision.config.settings import Settings, load_settings
from meshprovision.config.template import load_template
from meshprovision.crypto.known_bad_keys import KNOWN_BAD_KEYS_ENV, default_known_bad_keys_path
from meshprovision.errors import SettingsError, TemplateValidationError

pytestmark = pytest.mark.unit

NO_SUCH_USER = "~meshprovision-no-such-user-r73"
"""A ``~user`` prefix that names no account on any test host."""

CP1250_ENV = "MESHPROVISION_CONTACT=Zażółć@example.com\n".encode("cp1250")
"""A ``.env`` body that is valid cp1250 but not valid UTF-8."""


def test_an_explicit_env_file_that_is_not_utf8_is_named(tmp_path: Path) -> None:
    env_file = tmp_path / "legacy.env"
    env_file.write_bytes(CP1250_ENV)

    with pytest.raises(SettingsError, match=r"legacy\.env must be UTF-8 encoded\.$"):
        load_settings(env_file=env_file, environ={}, search_dotenv=False)


def test_a_discovered_env_file_that_is_not_utf8_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_bytes(CP1250_ENV)
    (tmp_path / ".env").chmod(0o600)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SettingsError, match=r"\.env must be UTF-8 encoded\.$") as exc_info:
        load_settings(environ={})

    assert exc_info.value.hint is not None
    assert "UTF-8" in exc_info.value.hint


@pytest.mark.parametrize(
    "variable", ["MESHPROVISION_DB_PATH", "MESHPROVISION_TEMPLATE_PATH", "MESHPROVISION_CACHE_DIR"]
)
def test_an_unknown_tilde_user_in_a_path_variable_names_the_variable(variable: str) -> None:
    with pytest.raises(SettingsError) as exc_info:
        load_settings(environ={variable: f"{NO_SUCH_USER}/x"}, search_dotenv=False)

    message = str(exc_info.value)
    assert f"{variable} (from the environment): its leading ~ names a user" in message
    assert NO_SUCH_USER not in message


def test_an_unknown_tilde_user_on_the_command_line_is_named() -> None:
    with pytest.raises(SettingsError, match=r"db_path \(from the command line\): its leading ~"):
        load_settings(
            environ={}, search_dotenv=False, overrides={"db_path": Path(f"{NO_SUCH_USER}/x")}
        )


def test_an_unknown_tilde_user_in_the_blocklist_variable_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(KNOWN_BAD_KEYS_ENV, f"{NO_SUCH_USER}/bad.txt")

    with pytest.raises(SettingsError, match=rf"^{KNOWN_BAD_KEYS_ENV}: its leading ~ names"):
        default_known_bad_keys_path()


def test_an_unknown_tilde_user_in_the_template_path_is_named() -> None:
    with pytest.raises(TemplateValidationError, match=r"^Template path: its leading ~ names"):
        load_template(Path(f"{NO_SUCH_USER}/template.yaml"))


def test_an_unknown_tilde_user_in_env_file_is_named_by_setup(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match=r"^--env-file: its leading ~ names"):
        inspect_setup(Settings(), env_file=Path(f"{NO_SUCH_USER}/.env"), cwd=tmp_path)
