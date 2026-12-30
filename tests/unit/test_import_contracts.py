"""The documented import contracts: each "imports nothing from X" module docstring, enforced.

Several modules promise in their docstring what they never import -- ``errors.py``
is a leaf, the ``plan`` modules never import :mod:`meshprovision.crypto`, the CLI's
shared layers never import a command module, and so on. Nothing checked those
promises; this module does, by parsing each module's source.

Contracts are about a module's *own* import statements, not what it reaches
transitively: ``provisioning/plan.py`` imports ``detect.py``, which loads
``crypto.redact``, and that is fine -- what ``plan.py`` promises is that it never
imports :mod:`meshprovision.crypto` itself. Unless a row says otherwise, every
import statement counts wherever it appears -- module level, inside a function,
or under ``if TYPE_CHECKING:`` -- since the docstrings make no exception for any
of them. ``db/`` has its own layering guard in ``test_db_import_layering.py``.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Final

import pytest

import meshprovision

pytestmark = pytest.mark.unit

PACKAGE: Final[Path] = Path(meshprovision.__file__).resolve().parent
"""The installed ``meshprovision`` package directory (independent of the cwd)."""

_PURE_PLAN_FORBIDDEN: Final[tuple[str, ...]] = (
    "meshtastic",
    "httpx",
    "pathlib",
    "odf",
    "meshprovision.crypto",
)
"""``provisioning/plan.py``'s purity contract, shared by the modules split out of it."""

CLI_COMMAND_MODULES: Final[frozenset[str]] = frozenset(
    {
        "admin",
        "adopt",
        "db_cmd",
        "db_learned",
        "db_list",
        "db_renumber",
        "db_scan",
        "dm",
        "dm_ask",
        "dm_install",
        "dm_listen",
        "dm_progress",
        "dm_record",
        "dm_seed",
        "fleet",
        "fleet_firmware",
        "health",
        "init_cmd",
        "main",
        "network",
        "ota",
        "peers",
        "probe",
        "provision",
        "remote",
        "status",
        "template_cmd",
        "todo",
    }
)
"""``cli/`` modules that define (or, for ``main``, assemble) ``mesh`` commands."""

CLI_HELPER_MODULES: Final[frozenset[str]] = frozenset(
    {
        "__init__",
        "adopt_backup",
        "command_text",
        "common",
        "db_discard",
        "db_renumber_list",
        "dm_differs",
        "dm_inputs",
        "dm_install_log",
        "dm_lora_ota",
        "dm_next",
        "dm_options",
        "dm_seed_confirm",
        "dm_seed_log",
        "dm_transmit",
        "fleet_options",
        "fleet_views",
        "gateway_link",
        "help_format",
        "known_nodes",
        "learning",
        "logging_setup",
        "mesh_keycheck",
        "next_steps",
        "node_names",
        "node_words",
        "peers_sync",
        "plan_output",
        "probe_asked",
        "probe_options",
        "probe_output",
        "probe_record",
        "probe_report",
        "probe_run",
        "probe_select",
        "probe_transmit",
        "progress",
        "provision_apply",
        "provision_fleet",
        "provision_keys",
        "recording",
        "remote_facts",
        "renumber_follow",
        "setup",
        "signals",
        "streams",
        "todo_facts",
        "todo_probe",
        "transport",
    }
)
"""``cli/`` modules shared by, or split out of, the command modules; never a command."""

_CLI_COMMANDS: Final[tuple[str, ...]] = tuple(
    sorted(f"meshprovision.cli.{name}" for name in CLI_COMMAND_MODULES)
)

_WAYS_OUT: Final[tuple[str, ...]] = (
    "bleak",
    "httpx",
    "meshprovision.cli.dm_transmit",
    "meshprovision.cli.gateway_link",
    "meshprovision.cli.probe_transmit",
    "meshprovision.cli.transport",
    "meshtastic",
    "serial",
    "socket",
    "subprocess",
)
"""What the modules that only word the hints must not reach a radio, network or process with."""

_READ_ONLY_CLI_FORBIDDEN: Final[tuple[str, ...]] = (
    "meshprovision.db",
    "meshprovision.provisioning",
)
"""``mesh status`` (read-only, everything through ``status.report.run_status``) and
``mesh template validate`` (database-free, device-free) import no database or
provisioning module at all; ``test_readonly_*_boundary.py`` bans the names."""

_PURE_HEALTH_FORBIDDEN: Final[tuple[str, ...]] = (
    "httpx",
    "pathlib",
    "meshprovision.cache",
    "meshprovision.db",
    "meshprovision.cli",
)
"""The pure ``health`` and ``network`` modules read no file and no network, and know no CLI."""

_REMOTE_CLI_FORBIDDEN: Final[tuple[str, ...]] = (
    "meshtastic",
    "serial",
    "bleak",
    "pubsub",
    "socket",
    "httpx",
    "subprocess",
    "meshprovision.provisioning",
    "meshprovision.cache",
    "meshprovision.datasources",
    "meshprovision.network",
    "meshprovision.status",
    "meshprovision.crypto",
    "meshprovision.health.refresh",
    "meshprovision.health.report",
    "meshprovision.cli.transport",
    "meshprovision.cli.progress",
    "meshprovision.cli.provision_apply",
    "meshprovision.cli.provision_keys",
    "meshprovision.cli.adopt_backup",
    "meshprovision.cli.peers_sync",
    "meshprovision.db.atomic_writer",
    "meshprovision.db.backups",
    "meshprovision.db.fs_primitives",
    "meshprovision.db.known_good",
    "meshprovision.db.locking",
    "meshprovision.db.ods",
    "meshprovision.db.ods_write",
    "meshprovision.db.pending_keys",
    "meshprovision.db.renumber",
)
"""``mesh remote`` sends nothing and writes nothing: no transport, connection, HTTP,
provisioning or database-write module, by its own imports (what ``cli.common`` or the
template loader load transitively is not covered; the e2e tests check at run time that no
device connection and no socket is opened)."""

_TODO_FACTS_FORBIDDEN: Final[tuple[str, ...]] = (
    *(name for name in _REMOTE_CLI_FORBIDDEN if name != "meshprovision.status"),
    "meshprovision.status.render",
    "meshprovision.status.report",
    "meshprovision.status.timefmt",
    "meshprovision.status.trend",
    "meshprovision.status.watch",
)
"""``mesh next`` shares the age rules of ``mesh status``, which are pure, and nothing that asks."""

_OTA_CLI_FORBIDDEN: Final[tuple[str, ...]] = (
    "meshtastic",
    "serial",
    "bleak",
    "socket",
    "httpx",
    "subprocess",
    "meshprovision.provisioning",
    "meshprovision.cache",
    "meshprovision.datasources",
    "meshprovision.cli.transport",
)
"""``mesh ota`` reads files and the database: it contacts no node and no website."""

FORBIDDEN_IMPORTS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("errors.py", ("meshprovision",)),
    ("provisioning/plan.py", _PURE_PLAN_FORBIDDEN),
    ("provisioning/plan_types.py", _PURE_PLAN_FORBIDDEN),
    ("provisioning/plan_diff.py", _PURE_PLAN_FORBIDDEN),
    ("provisioning/plan_admin_keys.py", _PURE_PLAN_FORBIDDEN),
    ("provisioning/plan_security.py", _PURE_PLAN_FORBIDDEN),
    ("provisioning/plan_firmware.py", _PURE_PLAN_FORBIDDEN),
    ("provisioning/plan_firmware_refusals.py", _PURE_PLAN_FORBIDDEN),
    ("provisioning/plan_lora.py", _PURE_PLAN_FORBIDDEN),
    ("provisioning/plan_bluetooth.py", _PURE_PLAN_FORBIDDEN),
    ("provisioning/plan_device.py", _PURE_PLAN_FORBIDDEN),
    ("device_id.py", ("meshprovision",)),
    ("firmware.py", ("meshprovision",)),
    ("fleet.py", ("meshprovision",)),
    ("fleet_firmware.py", ("meshprovision.cli", "meshprovision.config")),
    ("lora_ota.py", ("meshprovision",)),
    ("lora_radio.py", ("meshprovision",)),
    (
        "ota_package.py",
        ("meshtastic", "httpx", "meshprovision.cli", "meshprovision.db", "meshprovision.config"),
    ),
    ("cli/ota.py", _OTA_CLI_FORBIDDEN),
    ("cli/dm.py", _REMOTE_CLI_FORBIDDEN),
    (
        "dm/airtime.py",
        ("meshtastic", "httpx", "meshprovision.cli", "meshprovision.db", "meshprovision.config"),
    ),
    (
        "dm/installs.py",
        ("meshtastic", "httpx", "meshprovision.cli", "meshprovision.db", "meshprovision.config"),
    ),
    *(
        (
            f"dm/{name}.py",
            (
                "meshtastic",
                "httpx",
                "meshprovision.cli",
                "meshprovision.db",
                "meshprovision.config",
            ),
        )
        for name in ("directs", "progress")
    ),
    ("cli/dm_progress.py", _REMOTE_CLI_FORBIDDEN),
    ("cli/dm_record.py", (*_WAYS_OUT, "meshprovision.provisioning", "meshprovision.cli.dm")),
    ("cli/dm_differs.py", (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.provisioning")),
    ("cli/dm_lora_ota.py", (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.provisioning")),
    ("cli/recording.py", (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.provisioning")),
    ("cli/learning.py", (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.provisioning")),
    (
        "cli/db_learned.py",
        (
            *_CLI_COMMANDS,
            *(name for name in _REMOTE_CLI_FORBIDDEN if name != "meshprovision.status"),
        ),
    ),
    ("learn/looked.py", ("meshtastic", "httpx", "meshprovision.cli", "meshprovision.config")),
    ("learn/agreed.py", ("meshtastic", "httpx", "meshprovision.cli", "meshprovision.config")),
    ("learn/journal.py", ("meshtastic", "httpx", "meshprovision.cli", "meshprovision.config")),
    (
        "cli/probe_output.py",
        (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.provisioning", "meshprovision.db"),
    ),
    ("cli/probe_asked.py", (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.db")),
    ("cli/probe_report.py", (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.provisioning")),
    ("cli/probe_run.py", (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.provisioning")),
    ("cli/probe_select.py", (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.provisioning")),
    ("cli/probe_record.py", (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.provisioning")),
    *(
        (f"probe/{name}.py", ("httpx", "meshprovision.cli", "meshprovision.db"))
        for name in ("collect", "compare", "messages", "record", "silence")
    ),
    ("cli/dm_inputs.py", (*_CLI_COMMANDS, *_REMOTE_CLI_FORBIDDEN)),
    ("cli/todo.py", _REMOTE_CLI_FORBIDDEN),
    ("cli/todo_facts.py", (*_CLI_COMMANDS, *_TODO_FACTS_FORBIDDEN)),
    ("cli/todo_probe.py", (*_CLI_COMMANDS, *_TODO_FACTS_FORBIDDEN)),
    (
        "dm/seeds.py",
        ("meshtastic", "httpx", "meshprovision.cli", "meshprovision.db", "meshprovision.config"),
    ),
    (
        "dm/store.py",
        ("meshtastic", "httpx", "meshprovision.cli", "meshprovision.db", "meshprovision.config"),
    ),
    ("provisioning/discovery.py", ("meshtastic", "meshprovision.provisioning.connection")),
    ("config/settings.py", ("meshprovision.config.template",)),
    ("config/fleets.py", ("meshprovision.db", "meshprovision.provisioning", "meshprovision.cli")),
    ("cli/help_format.py", ("meshprovision",)),
    ("battery.py", ("meshprovision",)),
    ("cli/command_text.py", ("meshprovision",)),
    ("cli/signals.py", ("meshprovision",)),
    ("cli/streams.py", ("meshprovision",)),
    ("cli/logging_setup.py", ("meshprovision.cli",)),
    ("cli/adopt_backup.py", _CLI_COMMANDS),
    ("cli/common.py", _CLI_COMMANDS),
    ("cli/db_discard.py", _CLI_COMMANDS),
    ("cli/db_renumber_list.py", _CLI_COMMANDS),
    ("cli/fleet_options.py", _CLI_COMMANDS),
    ("cli/fleet_views.py", (*_CLI_COMMANDS, *_READ_ONLY_CLI_FORBIDDEN)),
    ("cli/mesh_keycheck.py", _CLI_COMMANDS),
    (
        "cli/dm_next.py",
        (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.provisioning"),
    ),
    ("cli/next_steps.py", (*_CLI_COMMANDS, *_WAYS_OUT, "meshprovision.db")),
    ("cli/peers_sync.py", _CLI_COMMANDS),
    ("cli/plan_output.py", _CLI_COMMANDS),
    ("cli/provision_apply.py", _CLI_COMMANDS),
    ("cli/provision_fleet.py", _CLI_COMMANDS),
    ("cli/provision_keys.py", _CLI_COMMANDS),
    ("cli/renumber_follow.py", _CLI_COMMANDS),
    ("cli/health.py", _READ_ONLY_CLI_FORBIDDEN),
    ("cli/network.py", _READ_ONLY_CLI_FORBIDDEN),
    ("cli/remote.py", _REMOTE_CLI_FORBIDDEN),
    ("cli/remote_facts.py", (*_CLI_COMMANDS, *_REMOTE_CLI_FORBIDDEN)),
    ("cli/status.py", _READ_ONLY_CLI_FORBIDDEN),
    ("cli/template_cmd.py", _READ_ONLY_CLI_FORBIDDEN),
    (
        "status/merge.py",
        (
            "meshtastic",
            "httpx",
            "pathlib",
            "meshprovision.db.nodes",
            "meshprovision.db.ods",
            "meshprovision.cache",
        ),
    ),
    ("status/watch.py", _PURE_HEALTH_FORBIDDEN),
    ("db/fleet_select.py", ("meshprovision.cli", "meshprovision.config")),
    ("db/fleets.py", ("meshprovision.cli",)),
    ("db/verify.py", ("meshprovision.cli",)),
    ("db/verify_fleets.py", ("meshprovision.cli",)),
    ("health/drift.py", _PURE_HEALTH_FORBIDDEN),
    ("health/history.py", _PURE_HEALTH_FORBIDDEN),
    ("health/importance.py", _PURE_HEALTH_FORBIDDEN),
    ("health/metrics.py", _PURE_HEALTH_FORBIDDEN),
    ("health/packets.py", _PURE_HEALTH_FORBIDDEN),
    ("health/rules.py", _PURE_HEALTH_FORBIDDEN),
    ("network/buckets.py", _PURE_HEALTH_FORBIDDEN),
    ("network/freshness.py", _PURE_HEALTH_FORBIDDEN),
    ("network/graph.py", _PURE_HEALTH_FORBIDDEN),
    ("network/hourjson.py", _PURE_HEALTH_FORBIDDEN),
    ("network/impact.py", _PURE_HEALTH_FORBIDDEN),
    ("network/keycheck.py", _PURE_HEALTH_FORBIDDEN),
    ("network/keys.py", _PURE_HEALTH_FORBIDDEN),
    ("network/rawpackets.py", _PURE_HEALTH_FORBIDDEN),
    ("network/relays.py", _PURE_HEALTH_FORBIDDEN),
    ("network/render_keycheck.py", _PURE_HEALTH_FORBIDDEN),
    ("network/resolve.py", _PURE_HEALTH_FORBIDDEN),
    ("provisioning/node_fleet.py", ("meshtastic", "meshprovision.cli")),
    (
        "provisioning/persist.py",
        (
            "meshtastic",
            "meshprovision.provisioning.connection",
            "meshprovision.provisioning.detect",
            "meshprovision.cli",
        ),
    ),
)
"""``(module path under the package, forbidden import prefixes)``, from each docstring."""

STDLIB_ONLY: Final[tuple[str, ...]] = (
    "firmware.py",
    "hints.py",
    "provisioning/plan_warnings.py",
    "lora_regions.py",
    "remote/__init__.py",
    "remote/refused.py",
    "termsafe.py",
    "status/cadence.py",
    "status/timefmt.py",
)
"""Modules documented as importing nothing but the standard library."""

STDLIB_PLUS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("name_pattern.py", ("meshprovision.errors",)),
    (
        "hints_dm.py",
        (
            "meshprovision.dm.estimate",
            "meshprovision.dm.seed_lines",
            "meshprovision.hints",
            "meshprovision.lora_ota",
        ),
    ),
    (
        "todo.py",
        (
            "meshprovision.dm.estimate",
            "meshprovision.dm.seed_lines",
            "meshprovision.hints",
            "meshprovision.hints_dm",
        ),
    ),
    ("crypto/redact.py", ("meshprovision.termsafe",)),
    (
        "crypto/xeddsa.py",
        ("cryptography", "meshprovision.crypto.keys", "meshprovision.crypto.weakkeys"),
    ),
    ("config/env_trust.py", ("meshprovision.errors",)),
    ("dm/estimate.py", ()),
    ("dm/seed_lines.py", ()),
    ("dm/parse.py", ("meshprovision.dm.seed_lines", "meshprovision.firmware")),
    ("dm/answers.py", ("meshprovision.dm.parse", "meshprovision.dm.seed_lines")),
    ("dm/listen.py", ("meshprovision.nodeid",)),
    ("dm/versions.py", ("meshprovision.firmware",)),
    (
        "dm/autorecord.py",
        (
            "meshprovision.dm.known_versions",
            "meshprovision.dm.parse",
            "meshprovision.dm.store",
            "meshprovision.learn.decide",
            "meshprovision.lora_ota",
        ),
    ),
    ("learn/decide.py", ("meshprovision.dm.versions",)),
    ("learn/heard.py", ("meshprovision.learn.decide", "meshprovision.nodeid")),
    (
        "learn/sources.py",
        (
            "meshprovision.datasources.base",
            "meshprovision.datasources.models",
            "meshprovision.enums",
            "meshprovision.learn.decide",
        ),
    ),
    (
        "dm/known_versions.py",
        (
            "meshprovision.dm.parse",
            "meshprovision.dm.store",
            "meshprovision.dm.versions",
            "meshprovision.firmware",
            "meshprovision.learn.decide",
            "meshprovision.remote.plan_types",
            "datetime",
        ),
    ),
    (
        "dm/ask.py",
        (
            "meshprovision.dm.listen",
            "meshprovision.dm.parse",
            "meshprovision.nodeid",
            "meshprovision.remote.plan_types",
        ),
    ),
    (
        "dm/anonymise.py",
        ("meshprovision.dm.parse", "meshprovision.dm.seed_lines", "meshprovision.nodeid"),
    ),
    ("remote/budget.py", ("meshprovision.lora_regions",)),
    (
        "remote/diff.py",
        ("meshprovision.provisioning.plan_diff", "meshprovision.provisioning.plan_types"),
    ),
    (
        "remote/airtime_share.py",
        (
            "meshprovision.remote.budget",
            "meshprovision.remote.ledger",
            "meshprovision.remote.plan_types",
        ),
    ),
    (
        "remote/dm_plan.py",
        (
            "meshprovision.dm.parse",
            "meshprovision.firmware",
            "meshprovision.lora_ota",
            "meshprovision.remote.airtime_share",
            "meshprovision.remote.budget",
            "meshprovision.remote.dm_install",
            "meshprovision.remote.dm_versions",
            "meshprovision.remote.dm_seed",
            "meshprovision.remote.firmware",
            "meshprovision.remote.ledger",
            "meshprovision.remote.plan",
            "meshprovision.remote.plan_types",
        ),
    ),
    (
        "remote/dm_render.py",
        (
            "meshprovision.remote.budget",
            "meshprovision.remote.dm_plan",
            "meshprovision.remote.plan",
            "meshprovision.remote.plan_types",
            "meshprovision.remote.render",
            "meshprovision.termsafe",
        ),
    ),
    (
        "remote/probe_plan.py",
        (
            "meshprovision.dm.parse",
            "meshprovision.lora_ota",
            "meshprovision.remote.airtime_share",
            "meshprovision.remote.budget",
            "meshprovision.remote.dm_plan",
            "meshprovision.remote.ledger",
            "meshprovision.remote.plan",
            "meshprovision.remote.plan_types",
        ),
    ),
    (
        "remote/probe_group.py",
        (
            "meshprovision.remote.dm_render",
            "meshprovision.remote.plan_types",
            "meshprovision.remote.probe_plan",
            "meshprovision.remote.probe_render",
            "meshprovision.remote.render",
            "meshprovision.termsafe",
        ),
    ),
    (
        "remote/probe_render.py",
        (
            "meshprovision.remote.dm_render",
            "meshprovision.remote.plan_types",
            "meshprovision.remote.probe_plan",
            "meshprovision.remote.render",
            "meshprovision.termsafe",
        ),
    ),
    (
        "remote/dm_install.py",
        ("meshprovision.remote.dm_versions", "meshprovision.remote.plan_types"),
    ),
    ("remote/dm_versions.py", ("meshprovision.dm.versions", "meshprovision.remote.plan_types")),
    (
        "remote/dm_seed.py",
        (
            "meshprovision.lora_ota",
            "meshprovision.remote.budget",
            "meshprovision.remote.dm_versions",
            "meshprovision.remote.plan_types",
        ),
    ),
    ("remote/firmware.py", ("meshprovision.firmware",)),
    ("remote/ledger.py", ("meshprovision.lora_regions", "meshprovision.remote.budget")),
    (
        "remote/plan.py",
        (
            "meshprovision.enums",
            "meshprovision.lora_regions",
            "meshprovision.remote.budget",
            "meshprovision.remote.firmware",
            "meshprovision.remote.ledger",
            "meshprovision.remote.plan_types",
            "meshprovision.remote.refused",
        ),
    ),
    (
        "remote/render.py",
        (
            "meshprovision.remote.ledger",
            "meshprovision.remote.plan",
            "meshprovision.remote.plan_types",
        ),
    ),
    ("remote/plan_types.py", ("meshprovision.remote.budget", "meshprovision.remote.ledger")),
    ("provisioning/backup_models.py", ("meshprovision.crypto.redact", "meshprovision.nodeid")),
    (
        "provisioning/detect_types.py",
        (
            "meshprovision.crypto.redact",
            "meshprovision.enums",
            "meshprovision.errors",
            "meshprovision.nodeid",
        ),
    ),
)
"""``(module, allowed meshprovision prefixes)`` for leaves documented as importing
only the standard library plus those modules."""

NO_IMPORT_TIME_IMPORTS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("enums.py", ("google.protobuf", "meshtastic")),
)
"""``(module, prefixes)`` that may be imported lazily, inside a function, but never
while the module itself is being imported."""


def _imported_names(node: ast.Import | ast.ImportFrom, path: Path) -> list[str]:
    """Return every dotted name one import statement imports.

    ``from a.b import c`` yields both ``a.b`` and ``a.b.c``, so a forbidden prefix
    matches ``from meshprovision import crypto`` as well as ``import
    meshprovision.crypto``.

    Args:
        node: The import statement.
        path: The module it appears in, for the failure message.

    Returns:
        The imported module (and, for ``from`` imports, ``module.name``) names.
    """
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    assert node.level == 0, f"{path}:{node.lineno}: relative import"
    module = node.module or ""
    return [module, *(f"{module}.{alias.name}" for alias in node.names)]


def _imports(path: Path, *, import_time_only: bool = False) -> list[tuple[int, str]]:
    """Collect ``(line, dotted name)`` for every import statement in a module.

    Args:
        path: The module to parse.
        import_time_only: Skip anything inside a function or lambda body, which
            only runs when called, not while the module is being imported.

    Returns:
        Every imported name, with the line of its statement.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str]] = []
    pending: list[ast.AST] = [tree]
    while pending:
        node = pending.pop()
        if import_time_only and isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
        ):
            continue
        if isinstance(node, ast.Import | ast.ImportFrom):
            found.extend((node.lineno, name) for name in _imported_names(node, path))
        pending.extend(ast.iter_child_nodes(node))
    return sorted(found)


def _matches(name: str, prefixes: tuple[str, ...]) -> bool:
    return any(name == prefix or name.startswith(prefix + ".") for prefix in prefixes)


@pytest.mark.parametrize(
    ("relpath", "forbidden"), FORBIDDEN_IMPORTS, ids=[row[0] for row in FORBIDDEN_IMPORTS]
)
def test_module_never_imports_what_its_docstring_rules_out(
    relpath: str, forbidden: tuple[str, ...]
) -> None:
    offending = [
        f"{relpath}:{line}: {name}"
        for line, name in _imports(PACKAGE / relpath)
        if _matches(name, forbidden)
    ]
    assert offending == []


@pytest.mark.parametrize("relpath", STDLIB_ONLY)
def test_module_imports_only_the_standard_library(relpath: str) -> None:
    offending = [
        f"{relpath}:{line}: {name}"
        for line, name in _imports(PACKAGE / relpath)
        if name.split(".", 1)[0] not in sys.stdlib_module_names
    ]
    assert offending == []


@pytest.mark.parametrize(("relpath", "allowed"), STDLIB_PLUS, ids=[row[0] for row in STDLIB_PLUS])
def test_module_imports_only_the_standard_library_plus_its_documented_leaves(
    relpath: str, allowed: tuple[str, ...]
) -> None:
    offending = [
        f"{relpath}:{line}: {name}"
        for line, name in _imports(PACKAGE / relpath)
        if name.split(".", 1)[0] not in sys.stdlib_module_names and not _matches(name, allowed)
    ]
    assert offending == []


@pytest.mark.parametrize(
    ("relpath", "forbidden"),
    NO_IMPORT_TIME_IMPORTS,
    ids=[row[0] for row in NO_IMPORT_TIME_IMPORTS],
)
def test_module_defers_these_imports_until_first_use(
    relpath: str, forbidden: tuple[str, ...]
) -> None:
    offending = [
        f"{relpath}:{line}: {name}"
        for line, name in _imports(PACKAGE / relpath, import_time_only=True)
        if _matches(name, forbidden)
    ]
    assert offending == []


def test_every_cli_module_is_classified_as_a_command_or_a_helper() -> None:
    """A new ``cli/`` module must be placed deliberately, so ``cli/common.py``'s row stays right."""
    found = {path.stem for path in (PACKAGE / "cli").glob("*.py")}
    assert CLI_COMMAND_MODULES.isdisjoint(CLI_HELPER_MODULES)
    assert found == CLI_COMMAND_MODULES | CLI_HELPER_MODULES


def test_build_plan_is_called_only_by_mesh_provisions_pipeline() -> None:
    """``build_plan`` needs a complete local read: never a backup, partial or remote config.

    Its key decisions assume every security field was read off the device
    (a remote or backup view hides the private key), so a new caller must
    be a deliberate choice that updates this test.
    """
    callers = sorted(
        path.relative_to(PACKAGE).as_posix()
        for path in PACKAGE.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == "build_plan")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "build_plan")
        )
    )
    assert callers == ["cli/provision.py"]
