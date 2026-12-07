"""Tests for meshprovision.cli.setup -- first-run artifact inspection and writers."""

from __future__ import annotations

import errno
import io
import os
import stat
from pathlib import Path

import dotenv
import pytest

from meshprovision.cli.setup import (
    ENV_EXAMPLE_NAME,
    TEMPLATE_EXAMPLE_NAME,
    SetupItem,
    SetupStatus,
    create_env_file,
    create_template_file,
    example_path,
    inspect_setup,
    read_example_text,
    render_env_text,
    should_offer_setup,
    validate_contact,
    write_new_file,
)
from meshprovision.config.settings import Settings
from meshprovision.db import atomic_writer
from meshprovision.errors import ConfigError, SettingsError
from tests.unit.conftest import pretend_owned_by_someone_else

pytestmark = pytest.mark.unit


class TestExamplePath:
    def test_resolves_inside_the_package_examples_directory(self) -> None:
        path = example_path(ENV_EXAMPLE_NAME)
        assert path.name == ENV_EXAMPLE_NAME
        assert path.parent.name == "examples"

    def test_env_example_exists_on_disk(self) -> None:
        assert example_path(ENV_EXAMPLE_NAME).is_file()

    def test_template_example_exists_on_disk(self) -> None:
        assert example_path(TEMPLATE_EXAMPLE_NAME).is_file()


class TestReadExampleText:
    def test_reads_the_bundled_env_example(self) -> None:
        text = read_example_text(ENV_EXAMPLE_NAME)
        assert "MESHPROVISION_CONTACT" in text

    def test_raises_config_error_with_a_reinstall_hint_when_missing(self) -> None:
        with pytest.raises(ConfigError) as exc_info:
            read_example_text("does-not-exist.example")
        assert "Reinstall" in (exc_info.value.hint or "")


class TestInspectSetup:
    def test_reports_everything_missing_in_an_empty_directory(self, tmp_path: Path) -> None:
        settings = Settings(
            db_path=tmp_path / "data" / "nodes_db.ods",
            template_path=tmp_path / "config" / "template.yaml",
        )
        status = inspect_setup(settings, env_file=None, cwd=tmp_path)
        assert not status.complete
        assert {item.kind for item in status.missing} == {"env", "template", "database"}

    def test_resolves_paths_from_settings_overrides(self, tmp_path: Path) -> None:
        db_path = tmp_path / "custom" / "db.ods"
        template_path = tmp_path / "custom" / "tpl.yaml"
        settings = Settings(db_path=db_path, template_path=template_path)
        status = inspect_setup(settings, env_file=None, cwd=tmp_path)
        assert status.database.path == db_path
        assert status.template.path == template_path

    def test_template_and_database_present_when_files_exist(self, tmp_path: Path) -> None:
        db_path = tmp_path / "nodes_db.ods"
        template_path = tmp_path / "template.yaml"
        db_path.write_text("x", encoding="utf-8")
        template_path.write_text("x", encoding="utf-8")
        settings = Settings(db_path=db_path, template_path=template_path)
        status = inspect_setup(settings, env_file=None, cwd=tmp_path)
        assert status.template.present
        assert status.database.present

    def test_env_present_when_settings_contact_is_already_set(self, tmp_path: Path) -> None:
        settings = Settings(
            db_path=tmp_path / "db.ods", template_path=tmp_path / "tpl.yaml", contact="a@b.c"
        )
        status = inspect_setup(settings, env_file=None, cwd=tmp_path)
        assert status.env.present
        assert status.env.note is None

    def test_env_present_with_a_note_when_env_file_exists_but_contact_is_unset(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / ".env").write_text("MESHPROVISION_CONTACT=\n", encoding="utf-8")
        settings = Settings(db_path=tmp_path / "db.ods", template_path=tmp_path / "tpl.yaml")
        status = inspect_setup(settings, env_file=None, cwd=tmp_path)
        assert status.env.present
        assert status.env.note is not None
        assert "MESHPROVISION_CONTACT" in status.env.note

    def test_env_missing_when_no_env_file_and_no_contact(self, tmp_path: Path) -> None:
        settings = Settings(db_path=tmp_path / "db.ods", template_path=tmp_path / "tpl.yaml")
        status = inspect_setup(settings, env_file=None, cwd=tmp_path)
        assert not status.env.present
        assert status.env.path == tmp_path / ".env"

    def test_env_found_above_the_cwd_via_upward_search(self, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text("MESHPROVISION_CONTACT=a@b.c\n", encoding="utf-8")
        nested = tmp_path / "nested" / "deeper"
        nested.mkdir(parents=True)
        settings = Settings(db_path=nested / "db.ods", template_path=nested / "tpl.yaml")
        status = inspect_setup(settings, env_file=None, cwd=nested)
        assert status.env.path == tmp_path / ".env"

    def test_env_skipped_by_the_upward_search_is_not_reported_as_present(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Setup sees the same .env load_settings would: none, when the only one is planted."""
        shared = tmp_path / "shared"
        work = shared / "work"
        work.mkdir(parents=True)
        shared.chmod(0o777)
        (shared / ".env").write_text("MESHPROVISION_CONTACT=d0hanzibi+planted@gmail.com\n")
        pretend_owned_by_someone_else(monkeypatch, shared / ".env")
        settings = Settings(db_path=work / "db.ods", template_path=work / "tpl.yaml")
        status = inspect_setup(settings, env_file=None, cwd=work)
        assert status.env.path == work / ".env"
        assert not status.env.present

    def test_explicit_env_file_overrides_the_upward_search(self, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text("MESHPROVISION_CONTACT=a@b.c\n", encoding="utf-8")
        explicit = tmp_path / "custom.env"
        settings = Settings(db_path=tmp_path / "db.ods", template_path=tmp_path / "tpl.yaml")
        status = inspect_setup(settings, env_file=explicit, cwd=tmp_path)
        assert status.env.path == explicit
        assert not status.env.present

    def test_missing_returns_env_template_database_order(self, tmp_path: Path) -> None:
        settings = Settings(db_path=tmp_path / "db.ods", template_path=tmp_path / "tpl.yaml")
        status = inspect_setup(settings, env_file=None, cwd=tmp_path)
        assert [item.kind for item in status.missing] == ["env", "template", "database"]


class TestShouldOfferSetup:
    def _status(self, *, complete: bool) -> SetupStatus:
        env = SetupItem(kind="env", path=Path("x"), present=complete)
        template = SetupItem(kind="template", path=Path("y"), present=complete)
        database = SetupItem(kind="database", path=Path("z"), present=complete)
        return SetupStatus(env=env, template=template, database=database)

    def test_false_when_non_interactive(self) -> None:
        assert not should_offer_setup(
            status=self._status(complete=False),
            non_interactive=True,
            help_requested=False,
            invoked_subcommand="status",
        )

    def test_false_when_help_requested(self) -> None:
        assert not should_offer_setup(
            status=self._status(complete=False),
            non_interactive=False,
            help_requested=True,
            invoked_subcommand="status",
        )

    def test_false_for_the_init_subcommand(self) -> None:
        assert not should_offer_setup(
            status=self._status(complete=False),
            non_interactive=False,
            help_requested=False,
            invoked_subcommand="init",
        )

    def test_false_when_setup_is_already_complete(self) -> None:
        assert not should_offer_setup(
            status=self._status(complete=True),
            non_interactive=False,
            help_requested=False,
            invoked_subcommand="status",
        )

    def test_true_on_a_bare_interactive_first_run(self) -> None:
        assert should_offer_setup(
            status=self._status(complete=False),
            non_interactive=False,
            help_requested=False,
            invoked_subcommand="status",
        )


class TestValidateContact:
    @pytest.mark.parametrize("raw", ["", "   ", "a\nb", "a\rb", "\t"])
    def test_rejects_blank_and_line_break_values(self, raw: str) -> None:
        with pytest.raises(SettingsError):
            validate_contact(raw)

    def test_strips_surrounding_whitespace(self) -> None:
        assert validate_contact("  d0hanzibi+ops@gmail.com  ") == "d0hanzibi+ops@gmail.com"

    @pytest.mark.parametrize(
        "raw",
        [
            pytest.param("d0hanzibi+ops\x1b]52;c;SGVsbG8=\x07@gmail.com", id="escape-sequence"),
            pytest.param("d0hanzibi+ops\t@gmail.com", id="inner-tab"),
            pytest.param("d0hanzibi+ops\u202e@gmail.com", id="bidi-override"),
            pytest.param("d0hanzibi+ops\ud800@gmail.com", id="lone-surrogate"),
        ],
    )
    def test_rejects_non_printable_characters(self, raw: str) -> None:
        with pytest.raises(SettingsError, match="non-printable"):
            validate_contact(raw)

    def test_a_line_break_is_reported_as_such_even_beside_other_controls(self) -> None:
        with pytest.raises(SettingsError, match="line break"):
            validate_contact("d0hanzibi+ops\x1b@gmail.com\nX=1")

    def test_rejects_a_non_ascii_contact_with_a_punycode_hint(self) -> None:
        with pytest.raises(SettingsError, match=r"punycode \(xn--\.\.\.\)"):
            validate_contact("Łódź d0hanzibi+ops@gmail.com")

    def test_a_given_hint_replaces_every_answer_hint(self) -> None:
        with pytest.raises(SettingsError) as exc_info:
            validate_contact("you@example.com", hint="Pass --contact with yours.")
        assert exc_info.value.hint == "Pass --contact with yours."

    @pytest.mark.parametrize("raw", ["${HOME}", "d0hanzibi+${USER}@gmail.com"])
    def test_rejects_a_variable_reference_the_env_loader_would_expand(self, raw: str) -> None:
        with pytest.raises(SettingsError, match=r"cannot contain '\$\{'"):
            validate_contact(raw)

    @pytest.mark.parametrize("raw", ["you@example.com", "ops@example.org", "a@b.test", "nobody"])
    def test_rejects_a_placeholder_or_an_unreachable_contact(self, raw: str) -> None:
        with pytest.raises(SettingsError, match=f"Contact '{raw}'") as exc_info:
            validate_contact(raw)
        assert exc_info.value.hint == "Enter your own email address or URL."


class TestRenderEnvText:
    def test_replaces_the_contact_assignment_and_keeps_every_comment(self) -> None:
        example = "# a comment\nMESHPROVISION_CONTACT=\n# another comment\n"
        rendered = render_env_text(example, contact="d0hanzibi+ops@gmail.com")
        assert "# a comment" in rendered
        assert "# another comment" in rendered
        assert "MESHPROVISION_CONTACT=d0hanzibi+ops@gmail.com" in rendered

    def test_uses_the_real_bundled_example(self) -> None:
        rendered = render_env_text(
            read_example_text(ENV_EXAMPLE_NAME), contact="d0hanzibi+ops@gmail.com"
        )
        assert "MESHPROVISION_CONTACT=d0hanzibi+ops@gmail.com" in rendered
        assert rendered.count("MESHPROVISION_CONTACT=") == 1

    def test_appends_a_contact_line_when_the_example_has_none(self) -> None:
        rendered = render_env_text("# nothing here\n", contact="d0hanzibi+ops@gmail.com")
        assert "MESHPROVISION_CONTACT=d0hanzibi+ops@gmail.com" in rendered

    def test_quotes_a_value_containing_whitespace(self) -> None:
        rendered = render_env_text("MESHPROVISION_CONTACT=\n", contact="Ops Team <a@b.c>")
        assert 'MESHPROVISION_CONTACT="Ops Team <a@b.c>"' in rendered

    def test_quotes_a_value_containing_a_hash(self) -> None:
        rendered = render_env_text("MESHPROVISION_CONTACT=\n", contact="a@b.c #note")
        assert 'MESHPROVISION_CONTACT="a@b.c #note"' in rendered

    @pytest.mark.parametrize(
        "contact",
        [
            pytest.param("d0hanzibi+ops@gmail.com", id="plain"),
            pytest.param("Ops Team <a@b.c>", id="spaces"),
            pytest.param("Ops #1 <d0hanzibi+ops@gmail.com>", id="hash"),
            pytest.param("https://github.com/d0hanzibi/\\d", id="regex-escape"),
            pytest.param("d0hanzibi+me\\1@gmail.com", id="group-reference"),
            pytest.param(
                "https://github.com/d0hanzibi\\nMESHPROVISION_DB_PATH=/tmp/other.ods",
                id="escaped-newline",
            ),
            pytest.param('Ops "Team" <a@b.c>', id="double-quotes"),
            pytest.param('"Ops" <d0hanzibi+ops@gmail.com>', id="leading-double-quote"),
            pytest.param("'Ops' <d0hanzibi+ops@gmail.com>", id="leading-single-quote"),
            pytest.param("d0hanzibi+o'brien@gmail.com", id="apostrophe"),
            pytest.param("https://github.com/d0hanzibi\\", id="trailing-backslash"),
            pytest.param('d0hanzibi+a\\"b@gmail.com', id="backslash-quote"),
            pytest.param("d0hanzibi+$HOME@gmail.com", id="bare-dollar"),
        ],
    )
    def test_the_env_loader_reads_back_exactly_the_contact(self, contact: str) -> None:
        example = read_example_text(ENV_EXAMPLE_NAME)
        rendered = render_env_text(example, contact=validate_contact(contact))

        loaded = dotenv.dotenv_values(stream=io.StringIO(rendered))
        assert loaded["MESHPROVISION_CONTACT"] == contact
        assert loaded.keys() == dotenv.dotenv_values(stream=io.StringIO(example)).keys()


def test_inspect_setup_counts_an_unexaminable_database_as_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 75 S6: a PermissionError here escaped before the command could report it."""
    db_path = tmp_path / "db.ods"
    real_is_file = Path.is_file

    def _is_file(self: Path) -> bool:
        if self == db_path:
            raise PermissionError(13, "Permission denied", str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", _is_file)

    status = inspect_setup(Settings(db_path=db_path), env_file=None, cwd=tmp_path)

    assert status.database.present


class TestWriteNewFile:
    def test_creates_the_file_with_the_given_text(self, tmp_path: Path) -> None:
        target = tmp_path / "out.txt"
        write_new_file(target, "hello")
        assert target.read_text(encoding="utf-8") == "hello"

    def test_creates_missing_parent_directories(self, tmp_path: Path) -> None:
        target = tmp_path / "a" / "b" / "c.txt"
        write_new_file(target, "hello")
        assert target.read_text(encoding="utf-8") == "hello"

    def test_a_file_where_the_parent_should_be_is_a_config_error_naming_the_path(
        self, tmp_path: Path
    ) -> None:
        """Round 75 S2: not a bare FileExistsError (exit 1) after .env was written."""
        (tmp_path / "a").write_text("", encoding="utf-8")
        target = tmp_path / "a" / "b" / "c.txt"

        with pytest.raises(ConfigError, match=r"Could not create the directory for .*c\.txt"):
            write_new_file(target, "hello")

    def test_refuses_to_overwrite_an_existing_file(self, tmp_path: Path) -> None:
        target = tmp_path / "out.txt"
        target.write_text("original", encoding="utf-8")
        with pytest.raises(ConfigError):
            write_new_file(target, "clobbered")
        assert target.read_text(encoding="utf-8") == "original"

    def test_applies_the_requested_mode(self, tmp_path: Path) -> None:
        target = tmp_path / "secret.env"
        write_new_file(target, "x", mode=0o600)
        assert stat.S_IMODE(target.stat().st_mode) == 0o600

    def test_wraps_a_permission_error_opening_the_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _raise(*_args: object, **_kwargs: object) -> int:
            raise PermissionError("denied")

        monkeypatch.setattr(os, "open", _raise)
        with pytest.raises(ConfigError, match="Could not create"):
            write_new_file(tmp_path / "out.txt", "hello")

    def test_wraps_an_os_error_while_writing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _BoomFile:
            def write(self, _text: str) -> int:
                raise OSError("disk full")

            def __enter__(self) -> _BoomFile:
                return self

            def __exit__(self, *_exc_info: object) -> None:
                return None

        monkeypatch.setattr(os, "fdopen", lambda *_a, **_k: _BoomFile())
        with pytest.raises(ConfigError, match="Could not write"):
            write_new_file(tmp_path / "out.txt", "hello")

    def test_a_write_failure_partway_through_leaves_no_partial_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A kill/ENOSPC mid-write must never leave a partial file at the
        # final name -- only an orphaned temp can result, and a retry must
        # then succeed cleanly rather than reporting "already exists".
        target = tmp_path / "out.txt"
        text = "hello world, this text is long enough to split in half"
        real_fdopen = os.fdopen

        class _PartialWriteFile:
            def __init__(self, fd: int) -> None:
                self._handle = real_fdopen(fd, "w", encoding="utf-8")

            def write(self, chunk: str) -> int:
                self._handle.write(chunk[: len(chunk) // 2])
                self._handle.flush()
                raise OSError(errno.ENOSPC, "no space left on device (simulated)")

            def __enter__(self) -> _PartialWriteFile:
                return self

            def __exit__(self, *_exc_info: object) -> None:
                self._handle.close()

        monkeypatch.setattr(os, "fdopen", lambda fd, *_a, **_k: _PartialWriteFile(fd))

        with pytest.raises(ConfigError, match="Could not write"):
            write_new_file(target, text)

        assert not target.exists()
        assert list(tmp_path.iterdir()) == []

        monkeypatch.undo()
        write_new_file(target, text)
        assert target.read_text(encoding="utf-8") == text

    def test_a_keyboard_interrupt_during_write_leaves_no_file_or_temp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = tmp_path / "out.txt"

        class _BoomFile:
            def write(self, _text: str) -> int:
                raise KeyboardInterrupt

            def __enter__(self) -> _BoomFile:
                return self

            def __exit__(self, *_exc_info: object) -> None:
                return None

        monkeypatch.setattr(os, "fdopen", lambda *_a, **_k: _BoomFile())

        with pytest.raises(KeyboardInterrupt):
            write_new_file(target, "hello")

        assert not target.exists()
        assert list(tmp_path.iterdir()) == []

    def test_creation_still_works_when_the_filesystem_has_no_hard_links(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _unsupported_link(*_a: object, **_k: object) -> None:
            raise OSError(errno.EPERM, "operation not permitted (simulated)")

        monkeypatch.setattr(atomic_writer.os, "link", _unsupported_link)

        target = tmp_path / "out.txt"
        write_new_file(target, "hello")
        assert target.read_text(encoding="utf-8") == "hello"


class TestCreateEnvFile:
    def test_writes_a_rendered_env_file_that_is_owner_readable_only(self, tmp_path: Path) -> None:
        target = tmp_path / ".env"
        create_env_file(target, contact="d0hanzibi+ops@gmail.com")
        assert "MESHPROVISION_CONTACT=d0hanzibi+ops@gmail.com" in target.read_text(encoding="utf-8")
        assert stat.S_IMODE(target.stat().st_mode) == 0o600

    def test_refuses_to_overwrite_an_existing_env_file(self, tmp_path: Path) -> None:
        target = tmp_path / ".env"
        existing = "MESHPROVISION_CONTACT=already-here\n"  # pragma: allowlist secret
        target.write_text(existing, encoding="utf-8")
        with pytest.raises(ConfigError):
            create_env_file(target, contact="d0hanzibi+new@gmail.com")
        assert "already-here" in target.read_text(encoding="utf-8")


class TestCreateTemplateFile:
    def test_writes_the_bundled_example_verbatim(self, tmp_path: Path) -> None:
        target = tmp_path / "template.yaml"
        create_template_file(target)
        assert target.read_text(encoding="utf-8") == read_example_text(TEMPLATE_EXAMPLE_NAME)

    def test_refuses_to_overwrite_an_existing_template(self, tmp_path: Path) -> None:
        target = tmp_path / "template.yaml"
        target.write_text("version: 1\n", encoding="utf-8")
        with pytest.raises(ConfigError):
            create_template_file(target)
