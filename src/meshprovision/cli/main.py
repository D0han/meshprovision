"""The ``mesh`` console script's top-level click group.

Defines the ``cli`` group object that ``pyproject.toml``'s
``[project.scripts]`` entry (``mesh = "meshprovision.cli.main:cli"``)
invokes directly -- there is deliberately no separate ``main()``
wrapper. Declares every global option, builds the layered
:class:`~meshprovision.cli.common.Settings` and the shared
:class:`~meshprovision.cli.common.CliContext`, and registers the
subcommands: ``provision``, ``status``, ``health``, ``network``, ``remote``, ``admin``,
``db``, ``adopt``, ``template``, ``init``, ``peers``, ``fleet``, ``ota``, ``dm``,
``probe``, ``next``.

The group callback does no I/O beyond building settings and configuring
logging on a help-only invocation -- ``mesh --help`` and ``mesh <cmd>
--help`` (at any nesting depth) stay instant and side-effect free. On an
*interactive* run of an actual command, it additionally offers to create
whatever first-run artifacts (``.env``, the template, the database) are
still missing, via :func:`~meshprovision.cli.init_cmd.maybe_offer_setup`
-- see that module for the wizard itself.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import Any, Final

import click

from meshprovision import __version__
from meshprovision.cli.admin import admin
from meshprovision.cli.adopt import adopt
from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    CliContext,
    build_settings,
    exit_for_os_error,
    handle_cli_errors,
    resolve_non_interactive,
)
from meshprovision.cli.db_cmd import db
from meshprovision.cli.dm import dm
from meshprovision.cli.dm_ask import dm_ask
from meshprovision.cli.dm_install import dm_install
from meshprovision.cli.dm_listen import dm_listen
from meshprovision.cli.dm_progress import dm_progress
from meshprovision.cli.dm_record import dm_record
from meshprovision.cli.dm_seed import dm_seed, dm_seed_status, dm_seed_stop
from meshprovision.cli.fleet import fleet
from meshprovision.cli.health import health
from meshprovision.cli.help_format import MeshGroup, help_requested
from meshprovision.cli.init_cmd import init, maybe_offer_setup
from meshprovision.cli.logging_setup import LOG_LEVELS, configure_logging, resolve_log_level
from meshprovision.cli.network import network
from meshprovision.cli.ota import ota
from meshprovision.cli.peers import peers
from meshprovision.cli.probe import probe
from meshprovision.cli.provision import provision
from meshprovision.cli.remote import remote
from meshprovision.cli.status import status
from meshprovision.cli.streams import replace_unencodable
from meshprovision.cli.template_cmd import template
from meshprovision.cli.todo import next_command
from meshprovision.errors import SettingsError

__all__ = ["cli"]

_LOG_LEVEL_CHOICES: Final[tuple[str, ...]] = tuple(level.lower() for level in LOG_LEVELS)
"""Lower-cased log-level choices: ``case_sensitive=False`` returns the
lowercase form actually passed to ``click.Choice``, so the choices
themselves are declared lowercase to match."""


def _refuse_a_deleted_cwd() -> None:
    """Refuse to run in a working directory that was deleted.

    The ``.env`` search, the default relative paths and the blocklist
    lookup all start from it, and each failed with a bare
    ``FileNotFoundError`` and no hint.

    Raises:
        SettingsError: If the working directory no longer exists.
    """
    try:
        Path.cwd()
    except FileNotFoundError as exc:
        raise SettingsError(
            "The current working directory no longer exists.",
            hint="Change to an existing directory (`cd`) and re-run.",
        ) from exc


_START_HERE: Final[str] = """\b
Start here, in this order
  mesh init                  create the settings, the template and the database
  mesh template validate     check the template after you edited it
  mesh db verify             check the database
  mesh provision --dry-run   see what would change on a connected device
  mesh status                see which of your nodes are online

\b
At any time
  mesh next                  see what to do now; asks no node and changes nothing

Most commands then say what to do next. The usual jobs, step by step:
  https://github.com/D0han/meshprovision/blob/master/docs/cookbook.md
"""
"""Shown below the commands by a bare ``mesh`` and by ``mesh --help``."""


class _RootGroup(MeshGroup):
    """The ``mesh`` group: an eager ``--help``/``--version`` that cannot print exits 1.

    Those options print while the arguments are parsed, before any
    callback's :func:`~meshprovision.cli.common.handle_cli_errors` runs:
    ``mesh --help > /dev/full`` was a traceback and exit code ``120``.
    Click itself already exits 1 for a closed pipe (``EPIPE``).
    """

    def main(self, *args: Any, **kwargs: Any) -> Any:
        """Run :meth:`click.Group.main`, reporting an unhandled ``OSError`` as exit 1.

        Args:
            *args: Forwarded to :meth:`click.Group.main`.
            **kwargs: Forwarded to :meth:`click.Group.main`.

        Returns:
            Whatever :meth:`click.Group.main` returns.
        """
        try:
            return super().main(*args, **kwargs)
        except OSError as exc:
            exit_for_os_error(exc)


@click.group(name="mesh", cls=_RootGroup, context_settings=CONTEXT_SETTINGS, epilog=_START_HERE)
@click.version_option(version=__version__, prog_name="mesh", message="%(prog)s %(version)s")
@click.option(
    "--log-level",
    type=click.Choice(_LOG_LEVEL_CHOICES, case_sensitive=False),
    default=None,
    help="Logging verbosity (default: MESHPROVISION_LOG_LEVEL, else WARNING).",
)
@click.option(
    "-v",
    "--verbose",
    count=True,
    help=(
        "Increase log detail; repeatable. -v: this tool's own logs (INFO). "
        "-vv: DEBUG, plus meshtastic/httpx. -vvv: also bleak/httpcore/urllib3. "
        "Overridden by an explicit --log-level."
    ),
)
@click.option(
    "--db-path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Override the ODS node database path.",
)
@click.option(
    "--template-path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Override the provisioning template path.",
)
@click.option(
    "--cache-ttl",
    type=click.FloatRange(min=0.0),
    default=None,
    help="HTTP response cache time-to-live, in seconds.",
)
@click.option(
    "--no-cache",
    is_flag=True,
    default=False,
    help="Bypass cache reads; responses are still written back to the cache.",
)
@click.option(
    "--force-refresh",
    is_flag=True,
    default=False,
    help="Alias for --no-cache.",
)
@click.option(
    "--non-interactive/--interactive",
    "non_interactive",
    default=None,
    help="Turn every prompt into an error. Auto-enabled when stdin is not a TTY.",
)
@click.option(
    "--env-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help=(
        "Explicit .env file to read instead of searching upward from the CWD; must exist, "
        "except for `mesh init`, which creates it."
    ),
)
@click.option(
    "--no-hints",
    is_flag=True,
    default=False,
    help="Do not say what to do next after a command (also: MESHPROVISION_NO_HINTS=1).",
)
@click.pass_context
@handle_cli_errors
def cli(
    ctx: click.Context,
    *,
    log_level: str | None,
    verbose: int,
    db_path: Path | None,
    template_path: Path | None,
    cache_ttl: float | None,
    no_cache: bool,
    force_refresh: bool,
    non_interactive: bool | None,
    env_file: Path | None,
    no_hints: bool,
) -> None:
    """Provision and monitor Meshtastic mesh nodes on the PL mesh.

    Run interactively with setup incomplete, it offers to create
    whatever's missing (``.env``, the template, the database) before the
    command you asked for gets a chance to fail. Run ``mesh init``
    directly to do the same thing on your own terms.

    Args:
        ctx: The click context. ``ctx.obj`` is set to the shared
            :class:`~meshprovision.cli.common.CliContext` every
            subcommand receives via :data:`~meshprovision.cli.common.
            pass_cli`.
        log_level: Logging verbosity override, from ``--log-level``.
            Wins over ``verbose`` when both are given -- see
            :func:`~meshprovision.cli.logging_setup.resolve_log_level`.
        verbose: The ``-v``/``--verbose`` count. With no explicit
            ``--log-level``, a count of 1 raises this project's own
            loggers to ``INFO``, 2 or 3 to ``DEBUG``; a count of 2 or 3
            additionally unmutes third-party loggers -- see
            :func:`~meshprovision.cli.logging_setup.configure_logging`.
        db_path: ODS database path override, from ``--db-path``.
        template_path: Provisioning template path override, from
            ``--template-path``.
        cache_ttl: HTTP cache TTL override, from ``--cache-ttl``.
        no_cache: Whether to bypass cache reads, from ``--no-cache``.
        force_refresh: Alias for ``no_cache``, from ``--force-refresh``.
        non_interactive: Whether every prompt should error instead of
            prompting, from ``--non-interactive``/``--interactive``.
            ``None`` auto-resolves from whether stdin is a TTY.
        env_file: Explicit ``.env`` file to read, from ``--env-file``.
        no_hints: Whether to leave out what to do next, from ``--no-hints``.

    Raises:
        SettingsError: If the working directory was deleted, if
            ``env_file`` is not an existing file (except
            for ``mesh init``, which creates it, and a help request), or
            the layered settings fail validation.
    """
    # Before anything prints: a STDOUT that cannot encode every character
    # prints `?` for one instead of failing the command (a UTF one is untouched).
    replace_unencodable(sys.stdout)
    _refuse_a_deleted_cwd()
    if (
        env_file is not None
        and not env_file.is_file()
        and ctx.invoked_subcommand != "init"
        and not help_requested(ctx)
    ):
        raise SettingsError(
            f"--env-file {env_file} is not an existing file; refusing to fall back to "
            "the default settings.",
            hint=(
                "Check the path, or create it with "
                f"`mesh --env-file {shlex.quote(str(env_file))} init`."
            ),
        )
    settings = build_settings(
        env_file=env_file,
        db_path=db_path,
        template_path=template_path,
        cache_ttl=cache_ttl,
        log_level=resolve_log_level(log_level, verbose),
        no_hints=no_hints,
    )
    configure_logging(settings.log_level, verbosity=verbose)
    cli_ctx = CliContext.build(
        settings=settings,
        non_interactive=resolve_non_interactive(non_interactive),
        force_refresh=no_cache or force_refresh,
        env_file=env_file,
        verbosity=verbose,
    )

    outcome = maybe_offer_setup(cli_ctx, click_ctx=ctx)
    if outcome is not None and outcome.contact is not None:
        # A fresh .env was written and a contact prompted for: layer it
        # onto the live settings rather than re-reading the .env it just
        # wrote, so it takes effect for the rest of this run.
        cli_ctx = cli_ctx.with_settings(settings.with_overrides(contact=outcome.contact))
    ctx.obj = cli_ctx


dm.add_command(dm_ask)
dm.add_command(dm_listen)
dm.add_command(dm_seed)
dm.add_command(dm_seed_stop)
dm.add_command(dm_seed_status)
dm.add_command(dm_progress)
dm.add_command(dm_record)
dm.add_command(dm_install)

for command in (
    provision,
    status,
    health,
    network,
    remote,
    admin,
    db,
    adopt,
    template,
    init,
    peers,
    fleet,
    ota,
    dm,
    probe,
    next_command,
):
    cli.add_command(command)
