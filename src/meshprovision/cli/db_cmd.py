"""``mesh db`` group -- ``verify``, ``backup``, ``restore``, ``list``, ``forget``, ``renumber``.

``mesh db verify`` re-validates a database that may already have loaded
successfully (schema/validation/duplicate-row failures already raised out
of :meth:`~meshprovision.cli.common.CliContext.open_database` as
:class:`~meshprovision.errors.SchemaError`/
:class:`~meshprovision.errors.DbValidationError`/
:class:`~meshprovision.errors.DuplicateNodeError`/
:class:`~meshprovision.errors.DbIntegrityError`, reaching the CLI's error
boundary as exit 4) and layers on cross-reference checks, a weak-key
audit over every key row, and alias-aware cross-fleet duplicate
detection. ``mesh db backup`` writes only into the backup directory; it
never rewrites the database itself. ``mesh db restore`` is the only
command in this group that rewrites the live database directly (not via
the normal load-modify-save session), so unlike ``backup`` it *does* take
the cross-process write lock -- see :func:`~meshprovision.db.atomic_writer
.restore_backup`'s docstring and :mod:`meshprovision.db.locking`. ``mesh
db list`` is the offline counterpart to ``mesh status``: a plain dump of
the ``Nodes`` sheet's own content, with no device connection or external
data source involved. ``mesh db forget`` archives (soft-deletes) a node:
its row is never removed, only its ``archived_at`` cell is set, so
``authorized_admin_keys``/``notes`` survive for audit history while
:attr:`~meshprovision.db.nodes.NodeRecord.is_archived` gates whether
``mesh status``/``mesh provision``/``mesh admin bootstrap``/``mesh adopt``
still act on it. ``mesh db renumber`` (defined in
:mod:`meshprovision.cli.db_renumber`, registered here) moves a node's row
to the id firmware 2.8 derived from its key.

Beyond the timestamped backups ``backup``/``restore`` manage, a single
known-good safety copy (see :func:`~meshprovision.db.known_good
.refresh_known_good`) is refreshed by every successful database load,
anywhere in the codebase -- not just through this module. ``mesh db
restore --known-good`` restores it without needing its path, and it is
exactly what a load-failure error's hint (see
:meth:`~meshprovision.cli.common.CliContext.open_database`) points an
operator at after a hand-edit breaks the live file -- but only when a
provenance sidecar (see :func:`~meshprovision.db.known_good
.known_good_status`) confirms the copy actually belongs to this
database; ``restore --known-good`` refuses otherwise. Both the backup
directory and the known-good copy live next to the database itself (see
:func:`~meshprovision.db.backups.backup_dir_for`), never at a
single CWD-relative location shared by every same-named database.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import click
from rich import box
from rich.table import Table

from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    echo_json,
    handle_cli_errors,
    node_id_callback,
    pass_cli,
)
from meshprovision.cli.db_discard import discard_extra_content_option, discarded_json
from meshprovision.cli.db_renumber import db_renumber
from meshprovision.cli.help_format import MeshGroup
from meshprovision.config.fleets import fleets_path, read_fleets
from meshprovision.db import atomic_writer, backups, locking, ods, schema
from meshprovision.db.known_good import (
    KnownGoodProvenance,
    known_good_path,
    known_good_status,
    provenance_reason,
)
from meshprovision.db.verify import DbProblem, ProblemSeverity, verify_database
from meshprovision.db.verify_fleets import check_fleets, fleets_unavailable
from meshprovision.errors import (
    AdminKeyCapacityError,
    AtomicWriteError,
    ConfigError,
    MeshprovisionError,
    SchemaError,
    TemplateValidationError,
)
from meshprovision.nodeid import NODE_ID_HEX_WIDTH
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.config.template import TemplateConfig
    from meshprovision.nodeid import NodeId

__all__ = [
    "db",
    "db_backup",
    "db_forget",
    "db_list",
    "db_renumber",
    "db_restore",
    "db_verify",
]


@click.group(name="db", cls=MeshGroup, context_settings=CONTEXT_SETTINGS)
def db() -> None:
    """Database integrity and backup helpers for the ODS node database."""


@db.command(name="verify")
@click.option(
    "--strict",
    is_flag=True,
    default=False,
    help="Treat a bare warning (no error or critical problem) as a failing exit code too.",
)
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)
@pass_cli
@handle_cli_errors
def db_verify(ctx: CliContext, *, strict: bool, json_output: bool) -> None:
    """Verify the ODS database's schema, cross-references, and key hygiene.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        strict: Whether a bare warning also produces a non-zero exit,
            from ``--strict``.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        SystemExit: With the report's exit code, when it is non-zero.
    """
    with ctx.open_database() as db_session:
        template: TemplateConfig | None
        template_error: str | None = None
        try:
            template = ctx.load_template()
        # Any template failure must degrade to a warning, never abort: verifying
        # a database has to work without a usable template. AdminKeyCapacityError
        # is a ProvisioningError, not a ConfigError, so ConfigError alone misses
        # it -- extend this tuple if a new TemplateConfig validator raises outside
        # the ConfigError branch. Deliberately not `except MeshprovisionError`:
        # ctx.load_template() runs inside the open database session, and a broad
        # catch here would downgrade a real DbError into "template unavailable"
        # and then report a falsely clean verification.
        except (ConfigError, AdminKeyCapacityError) as exc:
            ctx.warn(f"Could not load template for cross-checking: {exc.user_message}")
            template = None
            template_error = exc.user_message

        fleet_problems: list[DbProblem]
        try:
            template_path = ctx.settings.template_path
            fleets, expected = read_fleets(template_path), fleets_path(template_path)
            fleet_problems = check_fleets(db_session.nodes, fleets, expected=expected)
        except TemplateValidationError as exc:
            ctx.warn(f"Could not load the fleets for cross-checking: {exc.user_message}")
            fleet_problems = [fleets_unavailable()]

        known_bad = ctx.known_bad_keys()
        report = verify_database(
            path=db_session.path,
            warnings=db_session.db.warnings,
            nodes=db_session.nodes,
            keys=db_session.keys,
            template=template,
            known_bad=known_bad,
            template_error=template_error,
            fleet_problems=fleet_problems,
        )

    if json_output:
        echo_json(report.to_json_dict())
    elif not report.problems:
        ctx.success("Database OK.")
    else:
        emitters: tuple[tuple[ProblemSeverity, Callable[[str], None]], ...] = (
            (ProblemSeverity.CRITICAL, ctx.error),
            (ProblemSeverity.ERROR, ctx.error),
            (ProblemSeverity.WARNING, ctx.warn),
        )
        for severity, emit in emitters:
            items = [problem for problem in report.problems if problem.severity is severity]
            if not items:
                continue
            # The emitter's own prefix is only "error:" or "warning:".
            emit(f"{len(items)} problem(s) ({severity}):")
            for problem in items:
                emit(f"  {_problem_line(problem)}")
    if not json_output:
        ctx.require_report_written()

    code = report.exit_code(strict=strict)
    if code:
        raise SystemExit(code)


def _problem_line(problem: DbProblem) -> str:
    """Render one verify problem as ``"<sheet>.<ref>: <message>"``.

    A load warning's ref is already a full cell (``"Nodes.E2"``) or the
    sheet itself, and its message already starts with it, so neither is
    repeated.
    """
    ref = problem.ref or ""
    if not problem.sheet or ref == problem.sheet or ref.startswith(f"{problem.sheet}."):
        location = ref or (problem.sheet or "")
    else:
        location = f"{problem.sheet}.{ref}"
    if not location or problem.message.startswith(f"{location}: "):
        return problem.message
    return f"{location}: {problem.message}"


def _backup_info_json(info: backups.BackupInfo) -> dict[str, object]:
    """Describe one backup (or the known-good copy) for ``db backup --list --json``.

    Args:
        info: The backup's metadata.

    Returns:
        Its ``path``, ``created_at`` and ``size_bytes``, in that key order.
    """
    return {
        "path": str(info.path),
        "created_at": schema.utc_timestamp(info.created_at),
        "size_bytes": info.size_bytes,
    }


def _print_backup_list(
    ctx: CliContext,
    path: Path,
    *,
    resolved_backup_dir: Path,
    backup_dir: Path | None,
    json_output: bool,
) -> None:
    """Report the existing backups and the known-good copy, for ``db backup --list``.

    Args:
        ctx: The shared CLI context.
        path: The database path.
        resolved_backup_dir: The backup directory to list.
        backup_dir: The ``--backup-dir`` override as given (``None`` when
            absent), for the legacy-location notice.
        json_output: Whether to emit JSON, from ``--json``.
    """
    infos = backups.list_backups(path, backup_dir=resolved_backup_dir)
    # Deliberately not resolved_backup_dir: the known-good copy always
    # lives at this database's own default-resolved location
    # (load_database() never sees a per-invocation --backup-dir
    # override), independent of what this specific --backup-dir names.
    status = known_good_status(path)
    notice = backups.legacy_backup_notice(path, backup_dir=backup_dir)
    if json_output:
        payload: dict[str, object] = {"backups": [_backup_info_json(info) for info in infos]}
        if status is not None:
            payload["known_good"] = {
                **_backup_info_json(status.info),
                "provenance": status.provenance.value,
            }
        if notice is not None:
            payload["legacy_backup_notice"] = notice
        echo_json(payload)
    else:
        if status is not None:
            ctx.print_out(
                f"known-good: {status.info.path}  "
                f"{schema.utc_timestamp(status.info.created_at)}  "
                f"{status.info.size_bytes} bytes  "
                f"[{status.provenance.value}]"
            )
        if not infos:
            # The known-good copy above is not one of the timestamped backups.
            ctx.print_out("No timestamped backups found." if status else "No backups found.")
        else:
            for info in infos:
                ctx.print_out(
                    f"{info.path}  {schema.utc_timestamp(info.created_at)}  {info.size_bytes} bytes"
                )
        if notice is not None:
            ctx.print_out(notice)


@db.command(name="backup")
@click.option(
    "--backup-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory to store backups under. Defaults to a backups/ directory next to the database.",
)
@click.option(
    "--retention",
    type=click.IntRange(min=0),
    default=backups.DEFAULT_RETENTION,
    show_default=True,
    help="Number of backups to retain; 0 keeps them all.",
)
@click.option(
    "--list",
    "list_only",
    is_flag=True,
    default=False,
    help="List existing backups instead of creating one.",
)
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)
@pass_cli
@handle_cli_errors
def db_backup(
    ctx: CliContext, *, backup_dir: Path | None, retention: int, list_only: bool, json_output: bool
) -> None:
    """Create an on-demand backup of the ODS database, or list existing backups.

    Writes only into the backup directory; never rewrites the database
    itself. It takes no lock: a backup made while another ``mesh``
    command writes the database is still a consistent snapshot of some
    version of it.

    ``--list`` also reports the known-good safety copy, when one exists,
    ahead of the timestamped backups it is not one of -- ``mesh db
    restore --known-good`` restores it directly, without needing to name
    its path -- tagged with its provenance, so an unverified copy is
    visibly not one ``--known-good`` will accept. It also prints a
    one-line notice when matching backups are sitting in the old,
    pre-per-database ``data/backups`` location for a non-default
    ``--db-path``.

    Note:
        Deliberately does not take the cross-process write lock (see
        :mod:`meshprovision.db.locking`): the backup copy (made by
        :func:`~meshprovision.db.backups.create_backup`) reads whichever
        inode it opened through to completion even if a concurrent
        writer's ``os.replace`` re-points the path mid-copy. Do not "fix"
        this by adding a lock. The known-good copy is the one
        :func:`~meshprovision.db.known_good.refresh_known_good` writes,
        its provenance :func:`~meshprovision.db.known_good.known_good_status`,
        the notice :func:`~meshprovision.db.backups.legacy_backup_notice`.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        backup_dir: Backup directory override, from ``--backup-dir``.
        retention: Number of backups to retain, from ``--retention``.
        list_only: Whether to list existing backups instead of creating
            one, from ``--list``.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        AtomicWriteError: If the database file does not exist (nothing to
            back up), or the backup copy fails.
    """
    path = ctx.settings.db_path
    resolved_backup_dir = backups.backup_dir_for(path, backup_dir)

    if list_only:
        _print_backup_list(
            ctx,
            path,
            resolved_backup_dir=resolved_backup_dir,
            backup_dir=backup_dir,
            json_output=json_output,
        )
        return

    if not path.is_file():
        reason = "is not a regular file" if path.exists() else "does not exist"
        raise AtomicWriteError(f"Nothing to back up: {path} {reason}.", path=str(path))

    # Pruned only once the copy is known to load: a broken database backed up
    # by cron must not push the last good backups out.
    backup_info = backups.create_backup(path, backup_dir=resolved_backup_dir, retention=0)
    if backup_info is None:
        raise AtomicWriteError(f"Nothing to back up: {path} does not exist.", path=str(path))

    ctx.success(f"Backed up {path} -> {backup_info.path} ({backup_info.size_bytes} bytes)")
    problem = _load_problem(backup_info.path, source=path)
    if problem is None:
        backups.prune_backups_quietly(
            path, backup_dir=resolved_backup_dir, retention=retention, keep=backup_info.path
        )
    else:
        ctx.warn(
            f"{path} does not load as a valid database ({problem}); it was backed up as it "
            "is, and no older backup was pruned. Fix it, or `mesh db restore --known-good`."
        )
    if json_output:
        echo_json(
            {
                "source": str(path),
                "backup": str(backup_info.path),
                "created_at": schema.utc_timestamp(backup_info.created_at),
                "size_bytes": backup_info.size_bytes,
            }
        )


def _load_problem(copy: Path, *, source: Path) -> str | None:
    """Say why a backup copy does not load as a database, if it does not.

    Args:
        copy: The backup just written.
        source: The database it was copied from, for the message.

    Returns:
        ``None`` when the copy loads; otherwise the reason.
    """
    try:
        ods.parse_database(copy.read_bytes(), source=source)
    except OSError as exc:
        return exc.strerror or str(exc)
    except MeshprovisionError as exc:
        return exc.user_message
    return None


@db.command(name="restore")
@click.argument(
    "backup", required=False, type=click.Path(exists=True, dir_okay=False, path_type=Path)
)
@click.option(
    "--known-good",
    "use_known_good",
    is_flag=True,
    default=False,
    help="Restore the known-good safety copy instead of naming a BACKUP path.",
)
@click.option("-y", "--yes", is_flag=True, default=False, help="Assume yes to the confirmation.")
@click.option(
    "--backup-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help=(
        "Directory the pre-restore safety backup is stored under. Defaults to a backups/ "
        "directory next to the database."
    ),
)
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)
@pass_cli
@handle_cli_errors
def db_restore(
    ctx: CliContext,
    *,
    backup: Path | None,
    use_known_good: bool,
    yes: bool,
    backup_dir: Path | None,
    json_output: bool,
) -> None:
    """Restore the ODS database from a backup file, overwriting the live database.

    Unlike ``mesh db backup``, this rewrites the live database directly,
    so it holds the cross-process write lock for the whole operation --
    excluding a concurrent ``mesh provision``/``mesh admin`` run the same
    way those commands exclude each other. ``BACKUP``'s bytes are
    validated *before* anything is written, so a bad ``backup`` file
    (wrong format, fails schema validation) is refused with the live
    database left completely untouched, rather than replacing it with
    something broken. Once that check passes, the current database is
    itself backed up first, so the restore is always reversible via
    ``mesh db backup --list``. After restoring, the result is loaded back
    once more, to confirm it is actually a valid database on disk too.

    Pass either ``BACKUP`` (a specific file, typically copied from
    ``mesh db backup --list``) or ``--known-good``, never both: the
    latter restores the safety copy every successful database load
    refreshes -- exactly what a load-failure error's hint points at,
    without needing to first hunt down its path. ``--known-good``
    additionally refuses, before the confirmation prompt and without
    touching the database, when that copy's recorded provenance is not
    verified -- for example after a database directory was copied or
    renamed, or the sidecar is missing or stale. An explicit ``BACKUP``
    path is never provenance-checked: naming a file by path is itself
    the operator's own verification.

    Note:
        ``BACKUP`` is validated by :func:`~meshprovision.db.ods.parse_database`
        and the pre-restore backup made by
        :func:`~meshprovision.db.atomic_writer.restore_backup`; the safety
        copy is the one :func:`~meshprovision.db.known_good.refresh_known_good`
        writes, its provenance
        :func:`~meshprovision.db.known_good.known_good_status`.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        backup: Path to the backup file to restore from, or ``None`` when
            ``--known-good`` is used instead.
        use_known_good: Whether to restore the known-good safety copy,
            from ``--known-good``.
        yes: Whether to assume yes to the confirmation, from ``-y``/``--yes``.
        backup_dir: Pre-restore safety-backup directory override, from
            ``--backup-dir``. Never affects where the known-good copy
            itself is looked up -- that is always this database's own
            default-resolved location (see :func:`~meshprovision.db
            .backups.backup_dir_for`), when ``--known-good`` is
            used.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        click.UsageError: If neither ``BACKUP`` nor ``--known-good`` is
            given, or both are.
        AtomicWriteError: If the resolved backup file cannot be read
            ("Nothing was restored", before validation), the restore
            write fails after the backup validated ("Could not restore
            ...": the live database was not replaced and the backup is
            fine), ``--known-good`` was given but no known-good copy
            exists yet, or its provenance is not verified.
        SchemaError: If ``BACKUP``'s content fails validation -- nothing
            is written, and the live database is untouched -- or, in the
            unlikely case that passes but the file on disk still does
            not load afterwards, that the pre-restore backup is still
            available via ``mesh db backup --list``.
    """
    ctx = ctx.with_assume_yes(yes)
    path = ctx.settings.db_path
    resolved_backup_dir = backups.backup_dir_for(path, backup_dir)

    list_hint = (
        f"mesh db backup --list --backup-dir {shlex.quote(str(backup_dir))}"
        if backup_dir is not None
        else "mesh db backup --list"
    )

    if use_known_good and backup is not None:
        raise click.UsageError("Pass either BACKUP or --known-good, not both.")
    if use_known_good:
        # Deliberately not resolved_backup_dir -- see the matching
        # comment in db_backup(): the known-good copy always lives at
        # this database's own default-resolved location, independent of
        # --backup-dir (which here only controls where the *pre-restore*
        # safety backup lands).
        status = known_good_status(path)
        if status is None:
            raise AtomicWriteError(
                f"No known-good copy exists yet under {known_good_path(path).parent}.",
                path=str(path),
                hint=f"Pick a backup: `{list_hint}`",
            )
        if status.provenance is not KnownGoodProvenance.VERIFIED:
            raise AtomicWriteError(
                f"The known-good copy at {status.info.path} could not be confirmed as this "
                f"database's ({provenance_reason(status)}). If you have checked it really is "
                f"this database's, restore it by path: "
                f"`mesh db restore {shlex.quote(str(status.info.path))}`",
                path=str(path),
            )
        resolved_backup = status.info.path
    elif backup is not None:
        resolved_backup = backup
    else:
        raise click.UsageError("Pass either BACKUP or --known-good.")

    question = (
        f"Restore {path} from {resolved_backup}? The current database is backed up first, "
        "but this overwrites the live database."
    )
    if not ctx.confirm(question, default=False):
        raise click.Abort()

    # Set once the backup's content validated, so a write failure after it
    # is never blamed on the backup (no validation error is an
    # AtomicWriteError; a read failure before it is).
    validated = False

    def _validate(data: bytes) -> None:
        nonlocal validated
        ods.parse_database(data, source=resolved_backup)
        validated = True

    with locking.exclusive_lock(path):
        try:
            pre_restore = atomic_writer.restore_backup(
                resolved_backup, path, backup_dir=resolved_backup_dir, validate=_validate
            )
        except AtomicWriteError as exc:
            if validated:
                raise AtomicWriteError(
                    f"Could not restore {path} from {resolved_backup}: {exc.message}",
                    path=str(path),
                    hint=(
                        f"{path} was not replaced; the backup itself is fine. Fix the problem "
                        "above (permissions, free space) and re-run."
                    ),
                ) from exc
            raise AtomicWriteError(
                f"Nothing was restored: {exc.message}",
                path=str(path),
                hint=(
                    f"{path} was not touched. Check that {resolved_backup} still exists and is "
                    f"readable, or pick another: `{list_hint}`."
                ),
            ) from exc
        except MeshprovisionError as exc:
            raise SchemaError(
                f"{resolved_backup} is not a valid database; nothing was restored: "
                f"{exc.user_message}",
                hint=f"{path} was not touched. Pick a different backup: `{list_hint}`.",
            ) from exc
        try:
            ods.load_database(path)
        except MeshprovisionError as exc:
            raise SchemaError(
                f"Restored {resolved_backup} but it does not load as a valid database: "
                f"{exc.user_message}",
                hint=(
                    f"The previous database was backed up to {resolved_backup_dir} before the "
                    f"restore; run `{list_hint}` to find it and restore again."
                ),
            ) from exc

    ctx.success(f"Restored {path} from {resolved_backup}.")
    if pre_restore is not None:
        ctx.info(f"The previous database was backed up to {pre_restore.path}.")
    if json_output:
        echo_json(
            {
                "target": str(path),
                "restored_from": str(resolved_backup),
                "pre_restore_backup": None if pre_restore is None else str(pre_restore.path),
            }
        )


@db.command(name="list")
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of a table."
)
@pass_cli
@handle_cli_errors
def db_list(ctx: CliContext, *, json_output: bool) -> None:
    """List every node recorded in the database, with no device or network dependency.

    The offline counterpart to ``mesh status``: a plain dump of the
    ``Nodes`` sheet's own content -- for when an operator just wants to
    see what's recorded without opening the ``.ods`` by hand, without
    ``MESHPROVISION_CONTACT`` configured, or without any of the fleet
    actually reachable over the network.

    Its ten columns need a wide terminal: piped, or below about 150
    columns, long cells are cut short (node ids never are). Set COLUMNS,
    as in COLUMNS=200 mesh db list, or use --json, which also gives each
    node's notes, firmware build and fleet.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        json_output: Whether to emit JSON, from ``--json``.
    """
    with ctx.open_database() as db:
        records = db.nodes.all()

    if json_output:
        echo_json(
            {
                "nodes": [
                    {
                        "node_id": record.node_id,
                        "short_name": record.short_name,
                        "long_name": record.long_name,
                        "hw_model": record.hw_model,
                        "firmware_type": record.firmware_type.value,
                        "firmware_version": record.firmware_version,
                        "management": record.management.value,
                        "region": record.region,
                        "role": record.role,
                        "authorized_admin_keys": list(record.authorized_admin_keys),
                        "notes": record.notes,
                        "archived_at": (
                            None
                            if record.archived_at is None
                            else schema.utc_timestamp(record.archived_at)
                        ),
                        "build_env": record.build_env,
                        "bootloader_version": record.bootloader_version,
                        "lora_ota": record.lora_ota or "",
                        "fleet": record.fleet,
                        "watch": record.watch,
                    }
                    for record in records
                ]
            }
        )
        return

    if not records:
        ctx.info("No nodes found.")
        ctx.require_report_written()
        return

    table = Table(box=box.SIMPLE_HEAVY, header_style="bold")
    table.add_column("Node", no_wrap=True, min_width=NODE_ID_HEX_WIDTH)
    table.add_column("Short")
    table.add_column("Long")
    table.add_column("Mgmt")
    table.add_column("HW model")
    table.add_column("Firmware")
    table.add_column("Region")
    table.add_column("Role")
    table.add_column("Admin keys")
    table.add_column("Archived")
    for record in records:
        table.add_row(
            record.node_id,
            terminal_safe(record.short_name) if record.short_name else "-",
            terminal_safe(record.long_name) if record.long_name else "-",
            record.management.value,
            record.hw_model or "-",
            terminal_safe(record.firmware_version) if record.firmware_version else "-",
            record.region or "-",
            record.role or "-",
            ", ".join(record.authorized_admin_keys) or "-",
            schema.utc_timestamp(record.archived_at) if record.archived_at else "-",
        )
    ctx.err.print(table, markup=False, highlight=False)
    ctx.require_report_written()


@db.command(name="forget")
@click.argument("node_id", callback=node_id_callback)
@click.option("-y", "--yes", is_flag=True, default=False, help="Assume yes to the confirmation.")
@discard_extra_content_option
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)
@pass_cli
@handle_cli_errors
def db_forget(
    ctx: CliContext, *, node_id: NodeId, yes: bool, discard_extra_content: bool, json_output: bool
) -> None:
    """Archive (soft-delete) a node: status/health/network leave it out, writes refuse it.

    mesh status, mesh health and mesh network leave it out of their default
    reports; mesh provision, mesh adopt and mesh admin bootstrap refuse it.

    Never deletes the row: every field, including ``authorized_admin_keys``
    and ``notes``, is preserved for audit history -- only ``archived_at``
    is set. ``mesh db list`` still shows an archived node, with its
    ``Archived`` column filled in.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node id to archive, already parsed by
            :func:`~meshprovision.cli.common.node_id_callback` (so a
            malformed id is a usage error, exit code 2, before the
            database is opened).
        yes: Whether to assume yes to the confirmation, from ``-y``/``--yes``.
        discard_extra_content: Whether to save over content mesh does not
            keep, from ``--discard-extra-content``.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        NodeNotFoundError: If ``node_id`` does not resolve to a row in
            the database.
    """
    ctx = ctx.with_assume_yes(yes)

    with ctx.open_database(for_write=True, discard_extra_content=discard_extra_content) as db:
        record = db.nodes.get(node_id)
        display = record.node

        already_archived_at = record.archived_at
        if already_archived_at is not None:
            archived_at = already_archived_at
        else:
            question = (
                # No backticks: these are not commands to run (they would get the global options).
                f"Archive {display.display}? It will be left out of status, health and network "
                "reports, and refused by mesh provision, mesh admin bootstrap and mesh adopt, "
                "but its row (admin keys, notes) stays in the database."
            )
            if not ctx.confirm(question, default=False):
                raise click.Abort()

            archived_at = datetime.now(tz=UTC)
            db.nodes.upsert(record.with_updates(archived_at=archived_at))
            db.db.save()

    if already_archived_at is not None:
        ctx.info(f"Node {display.display} is already archived; nothing to do.")
    else:
        ctx.success(f"Archived {display.display}.")
    if json_output:
        echo_json(
            {
                "node_id": display.hex,
                "archived_at": schema.utc_timestamp(archived_at),
                "discarded_extra_content": discarded_json(db.discarded),
            }
        )


db.add_command(db_renumber)
