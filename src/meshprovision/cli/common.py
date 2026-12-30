"""Shared CLI runtime plumbing for every ``mesh`` subcommand.

For the ``--help`` text customization (:class:`~meshprovision.cli.
help_format.MeshCommand`/:class:`~meshprovision.cli.help_format.MeshGroup`),
see :mod:`meshprovision.cli.help_format`. For the process-wide structlog
configuration (:func:`~meshprovision.cli.logging_setup.configure_logging`),
see :mod:`meshprovision.cli.logging_setup`.

Every log line and every human-facing message this module prints goes to
**STDERR**. That keeps STDOUT free for machine-readable output --
``--json`` documents and the ``mesh status`` rich table -- so a
downstream ``jq`` pipeline never has to filter out a stray log line or
prompt. See :class:`CliContext` (``out``/``err`` consoles) and
:func:`echo_json` (always ``click.echo``, always STDOUT).

The error boundary, :func:`handle_cli_errors`, never prints a raw
Python traceback for a deliberate :class:`~meshprovision.errors.
MeshprovisionError` -- it prints ``exc.user_message`` and exits with the
error's mapped code. An exception that is *not* one of the four kinds
this boundary catches is, by the project's own exception discipline, a
bug: it is allowed to propagate as an ordinary traceback rather than
being masked, and that traceback is safe because every value this
project routes through :class:`~meshprovision.crypto.redact.SecretBytes`
already renders redacted regardless of context.

This module imports nothing from :mod:`meshprovision.cli.main` or any
command module -- only downward, from the earlier layers.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import logging
import math
import sys
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final, NoReturn, ParamSpec, TypeVar

import click
from rich.console import Console

from meshprovision.cli.command_text import with_invocation_globals
from meshprovision.cli.help_format import command_words
from meshprovision.cli.known_nodes import (
    ID_FORM_HINT,
    ID_ONLY_HINT,
    NEW_ID_FORM_HINT,
    known_node_hint,
)
from meshprovision.cli.node_names import (
    ID_ONLY_COMMANDS,
    UnusableNameError,
    resolve_name,
)
from meshprovision.cli.signals import TerminationSignal
from meshprovision.cli.streams import (
    OperatorConsole,
    encodes_unicode,
    print_operator_line,
    silence_stream,
)
from meshprovision.config import template as template_module
from meshprovision.config.settings import Settings, load_settings
from meshprovision.crypto import known_bad_keys, redact
from meshprovision.errors import (
    AmbiguousDeviceError,
    AtomicWriteError,
    DbError,
    DbReadError,
    ExitCode,
    MeshprovisionError,
    NodeIdError,
    NonInteractiveError,
    exit_code_for,
)
from meshprovision.nodeid import NodeId
from meshprovision.status.cadence import MAX_EXPECTED_INTERVAL, template_interval
from meshprovision.termsafe import json_ascii, json_dumps_safe, terminal_safe

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from meshprovision.cache.http import CachedHTTPClient
    from meshprovision.cli.db_discard import DiscardedContent
    from meshprovision.config.template import TemplateConfig
    from meshprovision.db.keys import KeyRepository
    from meshprovision.db.nodes import NodeRepository
    from meshprovision.db.ods import OdsDatabase

__all__ = [
    "CONTEXT_SETTINGS",
    "DEFAULT_JSON_INDENT",
    "EXPECTED_INTERVAL_MAX_HOURS",
    "CliContext",
    "DbSession",
    "build_settings",
    "echo_json",
    "echo_json_text",
    "exit_for_os_error",
    "expected_interval_option",
    "finite_float_callback",
    "handle_cli_errors",
    "new_node_id_callback",
    "node_id_callback",
    "node_ids_callback",
    "pass_cli",
    "resolve_non_interactive",
    "template_hints",
]

_logger = logging.getLogger(__name__)

CONTEXT_SETTINGS: Final[dict[str, Any]] = {
    "help_option_names": ["-h", "--help"],
    "max_content_width": 100,
}
"""Shared click context settings for the ``mesh`` group and every subcommand."""

DEFAULT_JSON_INDENT: Final[int] = 2
"""Indent width of :func:`echo_json`."""


def _err_console() -> Console:
    """A fresh stderr console for :func:`_emit_error`.

    Fresh per call: an :class:`~meshprovision.cli.streams.OperatorConsole`
    goes quiet for good once a write fails, and a module-level one would then
    stay quiet for every later command run in the same process.

    Every ``Console`` mesh builds passes ``emoji=False``: ``markup=False``
    does not stop Rich from replacing ``:name:`` codes, so a path such as
    ``site:ab:1.ods`` or a BLE address such as ``C0:AB:CD:...`` would print
    with an emoji in it (a unit test walks ``src`` for this).

    Returns:
        A new STDERR console.
    """
    return OperatorConsole(stderr=True, emoji=False)


def resolve_non_interactive(flag: bool | None) -> bool:
    """Resolve the effective ``--non-interactive`` setting.

    Args:
        flag: The value of the ``--non-interactive/--interactive`` click
            option, or ``None`` when the operator did not pass either.

    Returns:
        ``flag`` when it is not ``None``; otherwise ``True`` unless
        stdin is a TTY. A closed or detached stdin (raising
        ``AttributeError``, ``OSError``, or ``ValueError``) is treated as
        non-interactive.
    """
    if flag is not None:
        return flag
    try:
        return not sys.stdin.isatty()
    except (AttributeError, OSError, ValueError):
        return True


def build_settings(
    *,
    env_file: Path | None = None,
    db_path: Path | None = None,
    template_path: Path | None = None,
    cache_ttl: float | None = None,
    log_level: str | None = None,
    no_hints: bool = False,
) -> Settings:
    """Build a :class:`Settings` instance from ``.env``, the environment, and CLI overrides.

    Args:
        env_file: An explicit ``.env`` file to read, from ``--env-file``.
        db_path: Override for the ODS database path, from ``--db-path``.
        template_path: Override for the template path, from
            ``--template-path``.
        cache_ttl: Override for the HTTP cache TTL, from ``--cache-ttl``.
        log_level: Override for the log level, from ``--log-level``.
            Upper-cased before being passed through.
        no_hints: Leave out what to do next, from ``--no-hints``.

    Returns:
        The validated, layered :class:`Settings`.

    Raises:
        SettingsError: If the layered values fail validation.
    """
    overrides = {
        key: value
        for key, value in (
            ("db_path", db_path),
            ("template_path", template_path),
            ("cache_ttl", cache_ttl),
            ("log_level", log_level.upper() if log_level else None),
            ("no_hints", no_hints or None),
        )
        if value is not None
    }
    return load_settings(env_file=env_file, overrides=overrides)


def echo_json(payload: object) -> None:
    r"""Print a JSON document to STDOUT.

    Always ``click.echo`` to STDOUT, never a rich ``Console`` -- so
    markup is never interpreted and lines are never wrapped, keeping the
    output machine-parseable. Terminal control characters in strings are
    ``\uNNNN``-escaped (see :func:`~meshprovision.termsafe.json_dumps_safe`).

    Args:
        payload: The value to serialize. Anything ``json.dumps`` cannot
            natively encode (a ``datetime``, a ``Path``, ...) is rendered
            via ``str()`` rather than raising. Indented by
            :data:`DEFAULT_JSON_INDENT`.
    """
    echo_json_text(json_dumps_safe(payload, indent=DEFAULT_JSON_INDENT, default=str))


def echo_json_text(document: str) -> None:
    r"""Print an already serialized JSON document to STDOUT.

    On a STDOUT whose encoding cannot hold every character, non-ASCII is
    written as ``\uNNNN`` escapes (see
    :func:`~meshprovision.termsafe.json_ascii`): the same document, never
    a ``?`` or an encoding error. Otherwise the text is printed unchanged.

    Args:
        document: The JSON document.
    """
    if not encodes_unicode(sys.stdout):
        document = json_ascii(document)
    try:
        click.echo(document)
    except OSError:
        # Still fails the command (handle_cli_errors reports it); silencing
        # only stops the interpreter's flush at exit failing a second time.
        silence_stream(sys.stdout)
        raise


def _parse_node_id_param(
    value: str, param: click.Parameter, *, ctx: click.Context | None = None
) -> NodeId:
    """Parse one operator-typed node, failing as a click usage error.

    What reads as an id is an id, also when a node has that for its name.
    A command of :data:`~meshprovision.cli.node_names.ID_ONLY_COMMANDS`
    takes no name.

    Args:
        value: The raw command-line value.
        param: The option or argument it was given for, named in the
            error.
        ctx: The click context, to look for a node of that short name;
            ``None`` for the id of a node that is not in the database yet,
            where no name is taken.

    Returns:
        The node's id.

    Raises:
        click.BadParameter: If ``value`` is not a node id in any accepted
            form, nor the short name of exactly one node -- a usage error
            (exit code 2), not the unexpected-error exit code 1 a
            :class:`~meshprovision.errors.NodeIdError` escaping a command
            body would get.
    """
    try:
        return NodeId.parse(value)
    except NodeIdError as exc:
        if ctx is None:
            message = f"{exc.message}. {NEW_ID_FORM_HINT}"
            raise click.BadParameter(terminal_safe(message), param=param) from exc
        shared: CliContext | None = ctx.find_root().obj
        if command_words(ctx) in ID_ONLY_COMMANDS:
            message = f"{exc.message}. {ID_ONLY_HINT}{known_node_hint(value, shared)}"
            raise click.BadParameter(terminal_safe(message), param=param) from exc
        try:
            node = resolve_name(value, shared)
        except UnusableNameError as unusable:
            message = f"{unusable}."
            raise click.BadParameter(terminal_safe(message), param=param) from unusable
        if node is not None:
            return node
        message = f"{exc.message}. {ID_FORM_HINT}{known_node_hint(value, shared)}"
        raise click.BadParameter(terminal_safe(message), param=param) from exc


def node_id_callback(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> NodeId | None:
    """Click callback for a node of the database, by id or short name, at the CLI boundary.

    A callback rather than a :class:`click.ParamType`: ``ParamType`` is
    generic only from click 8.4 on, and this package does not pin click.
    Data-path parsing (a device's own node number, database cells) stays
    with :meth:`~meshprovision.nodeid.NodeId.parse` and its
    :class:`~meshprovision.errors.NodeIdError`.

    Args:
        ctx: The click context, to look for a node of the name typed.
        param: The option or argument being parsed.
        value: The raw value, or ``None`` when an option was not given.

    Returns:
        The parsed node id, or ``None`` when ``value`` is ``None``.

    Raises:
        click.BadParameter: If ``value`` is neither a node id nor the short
            name of exactly one node (exit code 2).
    """
    return None if value is None else _parse_node_id_param(value, param, ctx=ctx)


def new_node_id_callback(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> NodeId | None:
    """Click callback for the id of a node the database may not have yet; it takes no name.

    Args:
        ctx: The click context (unused).
        param: The option or argument being parsed.
        value: The raw value, or ``None`` when an option was not given.

    Returns:
        The parsed node id, or ``None`` when ``value`` is ``None``.

    Raises:
        click.BadParameter: If ``value`` is not a node id (exit code 2). No
            node of the database is suggested.
    """
    del ctx
    return None if value is None else _parse_node_id_param(value, param)


def node_ids_callback(
    ctx: click.Context, param: click.Parameter, value: tuple[str, ...]
) -> tuple[NodeId, ...]:
    """Click callback for several nodes of the database, by id or short name.

    See :func:`node_id_callback`. Duplicates are kept: de-duplicating
    equivalent spellings is the command's own job.

    Args:
        ctx: The click context, to look for a node of the name typed.
        param: The option being parsed.
        value: Every raw value given, in order.

    Returns:
        The parsed node ids, in the same order.

    Raises:
        click.BadParameter: On the first value that is neither a node id
            nor the short name of exactly one node (exit code 2).
    """
    return tuple(_parse_node_id_param(item, param, ctx=ctx) for item in value)


def finite_float_callback(
    ctx: click.Context, param: click.Parameter, value: float | None
) -> float | None:
    """Reject a non-finite float option value as a usage error.

    ``click.FloatRange`` lets ``nan`` through (every comparison with it is
    false), and ``nan`` or ``inf`` would otherwise reach ``timedelta`` or
    ``time.sleep`` and crash with a traceback.

    Args:
        ctx: The click context (unused).
        param: The option being parsed.
        value: The already range-checked value, or ``None`` when the
            option was not given.

    Returns:
        ``value`` unchanged.

    Raises:
        click.BadParameter: If ``value`` is ``nan`` or infinite (exit code
            2, with click's ``Usage:`` line).
    """
    del ctx
    if value is not None and not math.isfinite(value):
        raise click.BadParameter(f"{value} is not a finite number.", param=param)
    return value


def _emit_error(text: str) -> None:
    """Print one error line to stderr, redacted, unstyled by markup.

    Args:
        text: The error text to print. Passed through
            :func:`meshprovision.termsafe.terminal_safe` and then
            :func:`meshprovision.crypto.redact.scrub_text` as defence in
            depth before being printed. A ``mesh`` command it names gets
            this invocation's file options (see
            :func:`~meshprovision.cli.command_text.with_invocation_globals`).
    """
    safe_text = terminal_safe(with_invocation_globals(text), allow_newlines=True)
    print_operator_line(
        _err_console(),
        redact.scrub_text(safe_text),
        style="red",
        markup=False,
        highlight=False,
        soft_wrap=True,
    )


P = ParamSpec("P")
R = TypeVar("R")


EXPECTED_INTERVAL_MAX_HOURS: Final[float] = MAX_EXPECTED_INTERVAL.total_seconds() / 3600
"""Upper bound on ``--expected-interval``, in hours (the longest expected interval)."""


def expected_interval_option(*, help_text: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Build the ``--expected-interval HOURS`` option of ``mesh status`` and ``mesh health``.

    Args:
        help_text: The option's help text.

    Returns:
        The ``click`` option decorator: above 0, at most
        :data:`EXPECTED_INTERVAL_MAX_HOURS`, finite, default ``None``.
    """
    return click.option(
        "--expected-interval",
        type=click.FloatRange(min=0.0, min_open=True, max=EXPECTED_INTERVAL_MAX_HOURS),
        default=None,
        callback=finite_float_callback,
        metavar="HOURS",
        help=help_text,
    )


def template_hints(template: TemplateConfig | None) -> tuple[timedelta | None, str | None]:
    """Take what ``mesh status`` and ``mesh health`` use from the template.

    Args:
        template: The template, or ``None`` when none was read.

    Returns:
        ``(node-info interval, modem preset)`` of the template-managed
        nodes: the interval per
        :func:`~meshprovision.status.cadence.template_interval`, the preset
        only when ``lora.use_preset`` is on; ``(None, None)`` without a
        template.
    """
    if template is None:
        return None, None
    interval = template_interval(template.device.node_info_broadcast_secs, template.device.role)
    preset = template.lora.modem_preset if template.lora.use_preset else None
    return interval, preset


def handle_cli_errors(func: Callable[P, R]) -> Callable[P, R | None]:
    """Wrap a click callback with the CLI's single error-to-exit-code boundary.

    Catches exactly four exception kinds, in this order, and nothing
    else -- an exception outside this list is a bug and is allowed to
    propagate as an ordinary traceback:

    - :class:`~meshprovision.errors.MeshprovisionError`: prints
      ``exc.user_message`` to stderr, logs the full traceback at DEBUG,
      and exits with the error's own mapped code.
    - ``click.Abort``: prints ``"Aborted."`` and exits
      :attr:`~meshprovision.errors.ExitCode.INTERRUPTED`.
    - ``KeyboardInterrupt``: prints ``"Interrupted."`` and exits
      :attr:`~meshprovision.errors.ExitCode.INTERRUPTED`. A silent exit
      here used to be indistinguishable from a hang or a crash --
      especially after a long, quiet BLE connect -- so this arm now
      matches ``click.Abort``'s. This arm is the default backstop, not
      the only pattern: a command whose Ctrl-C has domain-specific
      meaning catches it locally instead and never reaches here --
      ``mesh status --watch`` converts Ctrl-C into the last observed
      fleet's exit code, because stopping a monitor loop is the expected
      way to end it, not an abnormal interruption. A SIGTERM or SIGHUP
      during a device session arrives as a ``KeyboardInterrupt`` too
      (:class:`~meshprovision.cli.signals.TerminationSignal`) and prints
      ``"Interrupted by SIGTERM."`` (or ``SIGHUP``), with the same code.
    - ``OSError``: prints ``f"{type(exc).__name__}: {exc}"``, logs the
      full traceback at DEBUG, and exits
      :attr:`~meshprovision.errors.ExitCode.ERROR`. STDOUT is flushed
      before the command returns (or exits on purpose), so a report that
      cannot be written lands here too, not in the interpreter's flush.

    Deliberately does not catch ``SystemExit`` (or
    ``click.exceptions.Exit``): commands raise ``SystemExit(code)``
    themselves for a deliberate non-zero result, and
    ``click.testing.CliRunner`` records that code directly.

    Args:
        func: The click callback to wrap.

    Returns:
        A wrapped callback with the same signature, returning ``None``
        on every path that raises ``SystemExit`` instead of returning
        normally.
    """

    @functools.wraps(func)
    def _wrapper(*args: P.args, **kwargs: P.kwargs) -> R | None:
        try:
            return _run_then_flush_stdout(func, *args, **kwargs)
        except MeshprovisionError as exc:
            _emit_error(exc.user_message)
            _logger.debug("command failed", exc_info=True)
            raise SystemExit(exit_code_for(exc)) from None
        except click.Abort:
            _emit_error("Aborted.")
            raise SystemExit(int(ExitCode.INTERRUPTED)) from None
        except TerminationSignal as exc:
            _emit_error(f"Interrupted by {exc.signal_name}.")
            raise SystemExit(int(ExitCode.INTERRUPTED)) from None
        except KeyboardInterrupt:
            _emit_error("Interrupted.")
            raise SystemExit(int(ExitCode.INTERRUPTED)) from None
        except OSError as exc:
            exit_for_os_error(exc)

    return _wrapper


def exit_for_os_error(exc: OSError) -> NoReturn:
    """Report an ``OSError`` no layer below handled, and exit 1.

    STDOUT is silenced first when what is buffered for it cannot be
    written, so the interpreter's flush at exit does not fail again
    (exit code ``120``).

    Args:
        exc: The error.

    Raises:
        SystemExit: Always, with :attr:`ExitCode.ERROR`.
    """
    _drop_unwritable_stdout()
    _emit_error(f"{type(exc).__name__}: {exc}")
    _logger.debug("command failed", exc_info=True)
    raise SystemExit(int(ExitCode.ERROR)) from None


def _run_then_flush_stdout(func: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    """Run a command, then flush STDOUT, also after a deliberate ``SystemExit``.

    rich buffers a report printed to a file: without this a full disk
    surfaced only in the interpreter's flush at exit (exit code ``120``
    and ``Exception ignored ...``), not as this command's exit code ``1``.

    Returns:
        What ``func`` returned.

    Raises:
        OSError: If STDOUT could not be flushed.
    """
    try:
        result = func(*args, **kwargs)
    except SystemExit:
        _flush_stdout()
        raise
    _flush_stdout()
    return result


def _flush_stdout() -> None:
    """Flush STDOUT, silencing it when that fails so exit does not fail again.

    Raises:
        OSError: If STDOUT could not be flushed.
    """
    stream = sys.stdout
    if stream is None:
        return
    try:
        stream.flush()
    except OSError:
        silence_stream(stream)
        raise


def _drop_unwritable_stdout() -> None:
    """Silence STDOUT if what is buffered for it cannot be written."""
    with contextlib.suppress(OSError):
        _flush_stdout()


@dataclass(frozen=True, slots=True)
class DbSession:
    """A bundle of the open database plus its two typed repositories.

    Returned by :meth:`CliContext.open_database` so a command can reach
    the raw session (for ``db.save()``), the node repository, and the
    key repository without three separate lookups.

    A context manager: ``with ctx.open_database(for_write=True) as db:``
    releases the write lock (a no-op when ``for_write`` was false) on
    exit, including on an exception. Explicit release matters here, not
    just as hygiene -- ``tests/e2e/`` drives the CLI in-process via
    ``click.testing.CliRunner``, so relying on process-exit fd cleanup
    would leave the lock held across test cases and deadlock the next
    one that needs it.

    Attributes:
        db: The open, loaded :class:`~meshprovision.db.ods.OdsDatabase`
            session.
        nodes: A :class:`~meshprovision.db.nodes.NodeRepository` over
            ``db``.
        keys: A :class:`~meshprovision.db.keys.KeyRepository` over
            ``db``.
        discarded: What ``--discard-extra-content`` lets this session's
            save delete, with the backup taken first; ``None`` otherwise
            (see :mod:`meshprovision.cli.db_discard`).
    """

    db: OdsDatabase
    nodes: NodeRepository
    keys: KeyRepository
    discarded: DiscardedContent | None = None

    @property
    def path(self) -> Path:
        """Path to the underlying ``.ods`` file.

        Returns:
            ``self.db.path``.
        """
        return self.db.path

    def __enter__(self) -> DbSession:
        """Enter as a context manager.

        Returns:
            This instance.
        """
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Release the write lock, if held.

        Args:
            *exc_info: The exception triple, unused -- the lock is
                released the same way whether the block raised or not.
        """
        self.db.unlock()


@dataclass(frozen=True, slots=True)
class CliContext:
    """The object every ``mesh`` subcommand receives via :data:`pass_cli`.

    Immutable, per the project's convention: a command that needs a
    changed field (currently only ``assume_yes``, via the per-command
    ``--yes`` flag) calls :meth:`with_assume_yes` to get a new instance
    rather than mutating this one.

    Attributes:
        settings: The layered, validated application settings.
        non_interactive: Whether every prompt should raise
            :class:`~meshprovision.errors.NonInteractiveError` instead of
            prompting. Resolved once, globally, in ``cli.main.cli``.
        force_refresh: Whether the HTTP cache should bypass reads
            (``--no-cache``/``--force-refresh``). Reads are bypassed;
            writes still happen.
        assume_yes: Whether :meth:`confirm` should short-circuit to
            ``True`` without prompting. Per-command, via ``--yes``.
        out: A ``rich`` console bound to STDOUT -- machine-readable
            output only.
        err: A ``rich`` console bound to STDERR -- logging, prompts,
            warnings, and errors.
        env_file: The explicit ``--env-file`` value, or ``None`` to
            search upward from the CWD -- the same value
            :func:`build_settings` was called with. Carried here (not
            just consumed once while building ``settings``) so a
            subcommand -- ``mesh init`` in particular -- can target the
            same ``.env`` path the root group would have read from,
            without redoing the upward search itself.
        verbosity: The ``-v``/``--verbose`` count from the root group,
            carried here so a command can size its own progress output
            (e.g. how chatty a heartbeat should be) without re-deriving
            it from ``settings.log_level``, which only reflects the
            *resolved* level, not how many ``-v``s produced it.
    """

    settings: Settings
    non_interactive: bool
    force_refresh: bool
    assume_yes: bool
    out: Console
    err: Console
    env_file: Path | None = None
    verbosity: int = 0

    @classmethod
    def build(
        cls,
        *,
        settings: Settings,
        non_interactive: bool,
        force_refresh: bool,
        env_file: Path | None = None,
        verbosity: int = 0,
    ) -> CliContext:
        """Construct a :class:`CliContext` with fresh consoles and ``assume_yes=False``.

        Args:
            settings: The layered, validated application settings.
            non_interactive: The resolved ``--non-interactive`` setting.
            force_refresh: The resolved cache-bypass setting.
            env_file: The explicit ``--env-file`` value, or ``None``.
            verbosity: The ``-v``/``--verbose`` count from ``--verbose``.

        Returns:
            A new :class:`CliContext`.
        """
        return cls(
            settings=settings,
            non_interactive=non_interactive,
            force_refresh=force_refresh,
            assume_yes=False,
            out=Console(emoji=False),
            err=OperatorConsole(stderr=True, emoji=False),
            env_file=env_file,
            verbosity=verbosity,
        )

    def with_assume_yes(self, value: bool) -> CliContext:
        """Return a copy of this context with ``assume_yes`` replaced.

        Args:
            value: The new ``assume_yes`` value.

        Returns:
            A new :class:`CliContext`; ``self`` is never mutated.
        """
        return replace(self, assume_yes=value)

    def with_settings(self, settings: Settings) -> CliContext:
        """Return a copy of this context with :attr:`settings` replaced.

        Used after the first-run setup wizard writes a fresh ``.env``:
        the newly prompted ``contact`` is layered onto the *live*
        settings via :meth:`~meshprovision.config.settings.Settings.
        with_overrides` rather than re-reading ``.env`` from disk, so a
        contact answered interactively takes effect for the rest of the
        run without a second parse.

        Args:
            settings: The replacement settings.

        Returns:
            A new :class:`CliContext`; ``self`` is never mutated.
        """
        return replace(self, settings=settings)

    def info(self, message: str, *, soft_wrap: bool = True) -> None:
        """Print an informational message to stderr, unstyled.

        Args:
            message: The message to print. Passed through
                :func:`~meshprovision.termsafe.terminal_safe` first --
                this may echo a device- or datasource-reported string.
            soft_wrap: Leave long lines to the terminal instead of wrapping
                them at the console width, so a path or command stays whole
                (the default).
        """
        print_operator_line(
            self.err,
            terminal_safe(with_invocation_globals(message), allow_newlines=True),
            markup=False,
            highlight=False,
            soft_wrap=soft_wrap,
        )

    def warn(self, message: str) -> None:
        """Print a warning message to stderr, prefixed and styled yellow.

        Args:
            message: The message to print. Passed through
                :func:`~meshprovision.termsafe.terminal_safe` first --
                this may echo a device- or datasource-reported string.
        """
        print_operator_line(
            self.err,
            f"warning: {terminal_safe(with_invocation_globals(message), allow_newlines=True)}",
            style="yellow",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )

    def error(self, message: str) -> None:
        """Print an error message to stderr, prefixed and styled red.

        Args:
            message: The message to print. Passed through
                :func:`~meshprovision.termsafe.terminal_safe` first --
                this may echo a device- or datasource-reported string.
        """
        print_operator_line(
            self.err,
            f"error: {terminal_safe(with_invocation_globals(message), allow_newlines=True)}",
            style="red",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )

    def success(self, message: str, *, soft_wrap: bool = True) -> None:
        """Print a success message to stderr, styled green.

        Args:
            message: The message to print. Passed through
                :func:`~meshprovision.termsafe.terminal_safe` first --
                this may echo a device- or datasource-reported string.
            soft_wrap: Leave long lines to the terminal instead of wrapping
                them at the console width, so a path or command stays whole
                (the default).
        """
        print_operator_line(
            self.err,
            terminal_safe(message, allow_newlines=True),
            style="green",
            markup=False,
            highlight=False,
            soft_wrap=soft_wrap,
        )

    def print_out(self, text: str) -> None:
        """Print machine-relevant human text to STDOUT.

        Args:
            text: The text to print. Not JSON -- use :func:`echo_json`
                for that. Passed through
                :func:`~meshprovision.termsafe.terminal_safe` first --
                this may echo a device- or datasource-reported string.
        """
        self.out.print(
            terminal_safe(text, allow_newlines=True), markup=False, highlight=False, soft_wrap=True
        )

    @property
    def stderr_closed(self) -> bool:
        """Whether an operator line has already failed to reach STDERR.

        Returns:
            ``True`` once a write to :attr:`err` failed (it is quiet from
            then on, see :mod:`meshprovision.cli.streams`).
        """
        return bool(self.err.quiet)

    def require_report_written(self) -> None:
        """Fail a command whose human-readable result went to a closed STDERR.

        ``mesh db list``, ``mesh fleet list``, ``mesh fleet firmware``, ``mesh
        ota inspect``, ``mesh admin list``, ``mesh db verify``, ``mesh template
        validate``, ``mesh dm show``, ``mesh dm fixture``, ``mesh dm listen``,
        ``mesh dm seed-status``, ``mesh dm ask``, ``seed``, ``seed-stop`` and
        ``install`` with ``--transmit``, and ``mesh init`` print their result there, not on
        STDOUT; dropping it like a progress line would exit 0 having reported nothing.

        Raises:
            BrokenPipeError: If :attr:`stderr_closed` (exit code 1 via
                :func:`handle_cli_errors`).
        """
        if self.stderr_closed:
            raise BrokenPipeError(
                errno.EPIPE, "STDERR is closed; this command's result could not be written"
            )

    def _refuse_without_stderr(self, question: str, hint: str) -> None:
        """Refuse a prompt nobody can see, as a non-interactive run does.

        Args:
            question: The prompt that would have been shown.
            hint: What to pass instead.

        Raises:
            NonInteractiveError: If :attr:`stderr_closed`: the prompt would
                go to ``/dev/null`` while a typed answer is still read.
        """
        if self.stderr_closed:
            raise NonInteractiveError(
                f"Input required but STDERR, where the prompt goes, is closed: {question}",
                prompt=question,
                hint=hint,
            )

    def confirm(self, question: str, *, default: bool = False, hint: str | None = None) -> bool:
        """Ask a yes/no question, honouring ``assume_yes`` and ``non_interactive``.

        Args:
            question: The question to ask.
            default: The default answer if the operator just presses
                enter.
            hint: What a non-interactive run should pass instead; by
                default, ``--yes``.

        Returns:
            ``True`` immediately if :attr:`assume_yes` is set (logged at
            DEBUG rather than prompted). Otherwise the operator's answer.
            A declined confirmation returns ``False`` -- the caller
            decides what to do next (typically raising ``click.Abort()``).

        Raises:
            NonInteractiveError: If :attr:`non_interactive` is set and
                :attr:`assume_yes` is not.
        """
        if self.assume_yes:
            _logger.debug("auto-confirming (assume_yes set): %s", question)
            return True
        self._refuse_without_stderr(question, hint or "Pass --yes to confirm without prompting.")
        if self.non_interactive:
            raise NonInteractiveError(
                f"Confirmation required but this run is non-interactive: {question}",
                prompt=question,
                hint=hint or "Pass --yes to confirm without prompting.",
            )
        return bool(click.confirm(question, default=default, err=True))

    def prompt(self, question: str, *, default: str | None = None, hint: str | None = None) -> str:
        """Ask an open-ended question, honouring ``non_interactive``.

        Args:
            question: The question to ask.
            default: The default answer if the operator just presses
                enter.
            hint: The option a non-interactive run should pass instead; by
                default, a generic "use a command-line option".

        Returns:
            The operator's stripped answer.

        Raises:
            NonInteractiveError: If :attr:`non_interactive` is set, or
                STDERR is closed.
        """
        self._refuse_without_stderr(
            question, hint or "Supply the value via a command-line option instead."
        )
        if self.non_interactive:
            raise NonInteractiveError(
                f"Input required but this run is non-interactive: {question}",
                prompt=question,
                hint=hint or "Supply the value via a command-line option instead.",
            )
        answer = click.prompt(
            question, default=default, err=True, show_default=default is not None, type=str
        )
        return str(answer).strip()

    def choose(self, summaries: Sequence[str], prompt: str) -> int:
        """Ask the operator to pick one of several candidates.

        Args:
            summaries: One human-readable summary line per candidate,
                shown numbered starting at 1.
            prompt: The prompt shown after the numbered list.

        Returns:
            The zero-based index of the chosen candidate.

        Raises:
            NonInteractiveError: If :attr:`non_interactive` is set.
            AmbiguousDeviceError: If ``summaries`` is empty -- there is
                nothing to choose from, interactive or not.
        """
        self._refuse_without_stderr(
            prompt, "Narrow the selection with a more specific option instead."
        )
        if self.non_interactive:
            raise NonInteractiveError(
                f"Selection required but this run is non-interactive: {prompt}",
                prompt=prompt,
                hint="Narrow the selection with a more specific option instead.",
            )
        if not summaries:
            raise AmbiguousDeviceError("Nothing to choose from.", candidates=())
        for index, summary in enumerate(summaries, start=1):
            self.err.print(f"  [{index}] {terminal_safe(summary)}", markup=False, highlight=False)
        index = click.prompt(prompt, type=click.IntRange(1, len(summaries)), err=True)
        return int(index) - 1

    @property
    def chooser(self) -> Callable[[Sequence[str], str], int] | None:
        """This context's :meth:`choose` method, or ``None`` when non-interactive.

        Matches ``meshprovision.provisioning.connection.Chooser``, so it
        can be passed directly to ``connection.select_backend``.

        Returns:
            ``None`` when :attr:`non_interactive` is set (so transport
            ambiguity becomes a hard error rather than a prompt);
            otherwise :meth:`choose` bound to this instance.
        """
        if self.non_interactive:
            return None
        return self.choose

    def read_template_quietly(self) -> TemplateConfig | None:
        """Read the provisioning template for a read-only report, if there is one.

        ``mesh status`` and ``mesh health`` only take the node-info interval,
        role and modem preset from it, so a template that is missing is
        silently skipped and one that fails to load is skipped with one
        warning, never an error.

        Returns:
            The template, or ``None`` when the file does not exist or does
            not load.
        """
        path = self.settings.template_path
        if not path.is_file():
            return None
        try:
            return template_module.load_template(path)
        except MeshprovisionError as exc:
            self.warn(f"Not using the template {path}: {exc.user_message}")
            return None

    def load_template(self) -> TemplateConfig:
        """Load and validate the configured provisioning template.

        Returns:
            The validated :class:`~meshprovision.config.template.
            TemplateConfig`. Every
            :class:`~meshprovision.name_pattern.TemplateWarning` the
            template raises is printed through :meth:`warn` first, so a
            template problem is surfaced the same way a database
            integrity warning is -- always on stderr, regardless of
            ``--log-level``.

        Raises:
            TemplateValidationError: If the template fails validation.
            NamePatternError: If a name pattern overflows its firmware
                byte limit.
            NameCapacityError: If a name pattern's namespace capacity is
                below the configured floor.
        """
        template = template_module.load_template(self.settings.template_path)
        for warning in template.collect_warnings():
            self.warn(warning.message)
        return template

    def known_bad_keys(self) -> frozenset[bytes]:
        """Load the effective known-bad-keys blocklist for this run.

        Passes :attr:`settings`'s ``db_path`` through to
        :func:`~meshprovision.crypto.known_bad_keys.load_known_bad_keys`,
        so an installed ``mesh`` run finds an operator-maintained
        blocklist file next to the database it was pointed at
        (``--db-path``/``MESHPROVISION_DB_PATH``), regardless of the
        current working directory. The single call site every ``mesh``
        subcommand should use instead of calling
        :func:`~meshprovision.crypto.known_bad_keys.load_known_bad_keys`
        directly.

        Returns:
            The effective blocklist; see
            :func:`~meshprovision.crypto.known_bad_keys.load_known_bad_keys`.

        Raises:
            KeyMaterialError: If the resolved file exists but could not
                be read, or contains a malformed entry.
            SettingsError: If ``MESHPROVISION_KNOWN_BAD_KEYS`` is set to
                a path that does not exist.
        """
        return known_bad_keys.load_known_bad_keys(db_path=self.settings.db_path)

    @staticmethod
    def libreoffice_lock_marker(path: Path) -> Path | None:
        """Return the marker LibreOffice keeps next to ``path`` while it has it open.

        Args:
            path: The database path to check next to.

        Returns:
            ``None`` when there is no marker, or the path cannot be resolved.
        """
        from meshprovision.db.fs_primitives import resolve_path

        try:
            resolved = resolve_path(path)
        except AtomicWriteError:
            return None
        lock_marker = resolved.parent / f".~lock.{resolved.name}#"
        return lock_marker if lock_marker.exists() else None

    def _warn_if_libreoffice_lock_marker_present(self, path: Path) -> None:
        """Warn if LibreOffice's own lock-marker file is present next to ``path``.

        LibreOffice Calc creates a ``.~lock.<filename>#`` marker file in
        the same directory as a document it has open, and removes it on
        close -- distinct from, and unrelated to, ``mesh``'s own sidecar
        write lock (see :func:`meshprovision.db.locking.lock_path_for`),
        which LibreOffice neither takes nor honors. A marker's presence
        does not block or even delay anything here: it is only a hint
        that a save later in this run may be refused by
        :meth:`~meshprovision.db.ods.OdsDatabase.save`'s own concurrent-
        modification check if the file has unsaved changes open in Calc.
        Best-effort: a path that cannot be resolved is silently skipped
        rather than failing the caller's write.

        Args:
            path: The database path to check next to.
        """
        from meshprovision.db.fs_primitives import resolve_path

        lock_marker = self.libreoffice_lock_marker(path)
        if lock_marker is not None:
            resolved = resolve_path(path)
            self.warn(
                f"{resolved} appears to be open in LibreOffice (found {lock_marker.name}). "
                "If it has unsaved changes there, a save by mesh later in this run may be "
                "refused once it notices the file changed on disk."
            )

    def open_database(
        self,
        *,
        must_exist: bool = True,
        for_write: bool = False,
        discard_extra_content: bool = False,
        refresh_copy: bool = True,
        lock_timeout: float | None = None,
        is_quiet: bool = False,
    ) -> DbSession:
        """Open (and load) the configured ODS database.

        Imports the ``db`` layer function-locally so that
        ``meshprovision.cli.common``'s own import graph does not
        eagerly pull in the whole database layer -- keeping ``mesh
        status``'s import surface honest.

        Read-only callers should leave ``for_write`` false: every write
        to the database is a single ``os.replace``, so a reader always
        sees a complete pre- or post-write file, and taking a lock would
        only make a read-only command block behind a long-running write.
        A caller that will modify the database and may run concurrently
        with another ``mesh`` process must pass ``for_write=True`` and
        use the returned :class:`DbSession` as a context manager so the
        lock is held across the whole load-modify-save cycle and
        released on every exit path. Creating a missing database is
        itself a write, so a caller that passes ``must_exist=False``
        gets the same lock even with ``for_write`` left false, closing
        the same race against a concurrent ``mesh db restore`` onto the
        not-yet-created file.

        Args:
            must_exist: When ``True`` (the default), a missing database
                file is a hard error. When ``False``, the existence
                check and the creation of a brand-new, empty database
                both happen under the write lock, so a concurrent
                writer that creates or restores the file first is
                observed rather than clobbered.
            for_write: Whether this session intends to modify the
                database. When ``True``, acquires the cross-process
                write lock before the database is read at all, closing
                the load-then-overwrite race a lock taken only around
                ``save()`` would leave open. Also, once the lock is held,
                best-effort warns (never blocks) if LibreOffice's own
                lock-marker file is present next to the database -- see
                :meth:`_warn_if_libreoffice_lock_marker_present`.
            discard_extra_content: With ``for_write``, the command's
                ``--discard-extra-content``: content a save would delete is
                backed up and warned about instead of refused (see
                :mod:`meshprovision.cli.db_discard`).
            refresh_copy: Whether a successful load refreshes the known-good
                safety copy; false for ``mesh next``, which writes no file.
            lock_timeout: How long to wait for the write lock, in seconds;
                ``None`` for ``MESHPROVISION_LOCK_TIMEOUT``.
            is_quiet: Leave out the warnings about the file's content, for a
                look that another open of the same run follows or came before.

        Returns:
            A :class:`DbSession` bundling the open database and its two
            typed repositories.

        Raises:
            SchemaError: If ``must_exist`` is true and the database file
                does not exist, or if the file loads but is not valid
                ODF content or does not match its schema.
            DbReadError: If the database file exists but could not be
                opened or read (permissions, I/O), its path is a
                directory, or a parent directory cannot be searched.
            DbValidationError: If any cell fails validation on load.
            DuplicateNodeError: If ``Nodes.node_id`` has a duplicate.
            DbIntegrityError: If a derived value disagrees with its
                recomputed value on load, or ``for_write`` is true and
                the file holds content a save would delete (an extra
                sheet, a cell right of a sheet's last column; see
                :meth:`~meshprovision.db.ods.OdsDatabase.refuse_if_save_would_delete_content`).
                Read-only sessions load such a file and only warn.
            DatabaseLockedError: If ``for_write`` is true or
                ``must_exist`` is false, and another process holds the
                write lock past its timeout.
            AtomicWriteError: If the database path cannot be resolved
                (for example a symlink loop, see
                :func:`meshprovision.db.fs_primitives.resolve_path`), or
                ``for_write`` is true or ``must_exist`` is false, and the
                sidecar lock file cannot be created or acquired.
            SettingsError: If ``for_write`` is true or ``must_exist`` is
                false, and ``MESHPROVISION_LOCK_TIMEOUT`` is set to a
                malformed value.

        A load failure that is specifically a content error -- a
        :class:`~meshprovision.errors.DbError` other than
        :class:`~meshprovision.errors.DbReadError` or
        :class:`~meshprovision.errors.AtomicWriteError` (a missing
        sheet, a header mismatch, a bad cell, a duplicate row, or ODF
        content that fails to parse) -- gets its ``hint`` extended with
        a pointer at the known-good safety copy (see
        :func:`meshprovision.db.known_good.refresh_known_good`), when
        one exists and its provenance is verified (see
        :func:`meshprovision.db.known_good.known_good_status`), naming
        the exact ``mesh db restore --known-good`` command to run. An
        unverified copy gets a different hint pointing at it by path
        instead, since ``--known-good`` itself would refuse it. A
        :class:`~meshprovision.errors.DbReadError` (the file could not
        even be opened -- permissions, I/O) or a locking/atomic-write
        failure is left alone -- neither is about bad file content, so
        a known-good copy isn't the relevant remedy.
        """
        from meshprovision.cli import db_discard
        from meshprovision.db import ods_write
        from meshprovision.db.backups import refuse_unwritable_backup_dir
        from meshprovision.db.fs_primitives import refuse_unwritable_dir, resolve_path
        from meshprovision.db.keys import KeyRepository
        from meshprovision.db.known_good import known_good_remediation
        from meshprovision.db.nodes import NodeRepository
        from meshprovision.db.ods import OdsDatabase, database_file_present, database_not_found

        path = self.settings.db_path
        # First, before any lock or load: a symlink loop is then the one
        # error every command reports, on every Python version.
        resolved = resolve_path(path)
        db = OdsDatabase(path)
        if for_write or not must_exist:
            if not must_exist:
                # The lock sidecar lives next to the resolved path (see
                # locking.lock_path_for), which may differ from `path`
                # itself when it is a symlink. On a first run,
                # `create_empty`'s own `atomic_write` would otherwise be
                # what creates this directory, but locking now happens
                # first, so it is created here the same way.
                try:
                    resolved.parent.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise AtomicWriteError(
                        f"Failed to create directory {resolved.parent}: {exc}", path=str(path)
                    ) from exc
            db.lock(timeout=lock_timeout)
            if for_write:
                self._warn_if_libreoffice_lock_marker_present(path)
        try:
            if database_file_present(path):
                db.load(refresh_copy=refresh_copy)
            elif must_exist:
                raise database_not_found(path)
            else:
                ods_write.create_empty(path)
                db.load(force=True)
        except DbError as exc:
            if not isinstance(exc, (DbReadError, AtomicWriteError)):
                # Only enriches the hint: never let it replace `exc`.
                remediation = known_good_remediation(path)
                if remediation is not None:
                    exc.hint = f"{exc.hint}\n{remediation}" if exc.hint else remediation
            db.unlock()
            raise
        except BaseException:
            db.unlock()
            raise

        for warning in () if is_quiet else db.warnings:
            self.warn(warning.message())
        discarded = None
        if for_write:
            # Before the command does anything else (a device write in
            # particular): its save would delete content mesh does not keep,
            # or could not write the database or its backup at all.
            try:
                if not discard_extra_content:
                    db.refuse_if_save_would_delete_content()
                refuse_unwritable_dir(resolved.parent, resolved.name, path=str(path))
                refuse_unwritable_backup_dir(resolved, path=str(path))
                if discard_extra_content:
                    discarded = db_discard.discard_extra_content(db, path)
            except BaseException:
                db.unlock()
                raise
            if discarded is not None:
                self.warn(db_discard.discard_warning(path, discarded))

        return DbSession(
            db=db, nodes=NodeRepository(db), keys=KeyRepository(db), discarded=discarded
        )

    def trusted_cache_dir(self, *, create: bool = True) -> Path:
        """Return the cache directory once it passed the shared trust check.

        Every command that reads a store under it (health histories,
        network data, the region memo) gets the directory from here, so
        none of them trusts a directory another user can write.

        Args:
            create: Whether a missing directory is created (``False`` for
                a caller that only reads, or writes only what it found).

        Returns:
            :attr:`Settings.cache_dir <meshprovision.config.settings.Settings.cache_dir>`.

        Raises:
            SettingsError: If it is owned by another user or others can
                write to it (see
                :func:`~meshprovision.cache.http.check_cache_root`).
        """
        from meshprovision.cache.http import check_cache_root

        cache_dir = self.settings.require_cache_dir()
        check_cache_root(cache_dir, create=create)
        return cache_dir

    def http_client(self, *, require_contact: bool = True, sends: bool = True) -> CachedHTTPClient:
        """Build a :class:`~meshprovision.cache.http.CachedHTTPClient` from settings.

        Args:
            require_contact: Whether a missing ``MESHPROVISION_CONTACT``
                should raise. Set to ``False`` on paths that never query
                lorastats.
            sends: ``False`` when the command will send nothing
                (``--no-fetch``): the contact is then neither required
                nor checked, as it is never sent.

        Returns:
            A new cache-backed HTTP client, configured from
            :attr:`settings` and :attr:`force_refresh`.

        Raises:
            MissingContactError: If ``MESHPROVISION_CONTACT`` is unset
                and ``require_contact`` is ``True`` -- lorastats.pl
                requires identifiable contact information in every
                request's ``User-Agent`` header.
        """
        from meshprovision.cache.http import CachedHTTPClient

        return CachedHTTPClient(
            cache_dir=self.trusted_cache_dir(),
            user_agent=self.settings.user_agent(require_contact=require_contact, sends=sends),
            ttl=self.settings.cache_ttl,
            force_refresh=self.force_refresh,
        )


pass_cli = click.make_pass_decorator(CliContext)
"""Click decorator injecting the shared :class:`CliContext` as a command's first argument."""
