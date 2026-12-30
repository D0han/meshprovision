"""``mesh db scan``: compare the database with the node list of a connected device.

A device keeps a record of every node it heard. The library asks for it when it connects, as for
the device's settings, so everything is there once connected; nothing is requested after that.
Our nodes among them are compared with their rows by the rules of :mod:`meshprovision.learn`, and
:mod:`meshprovision.cli.learning` writes what may be written, once the connection is closed.

**It sends no mesh packet and writes nothing to the device**, for the reasons given in
:mod:`meshprovision.cli.dm_listen`. Checked in ``tests/unit/test_receive_only_db_scan.py`` and,
with every sending method raising, in ``tests/e2e/test_e2e_db_scan.py``.
Registered in :mod:`meshprovision.cli.db_cmd`.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import click
from rich import box
from rich.table import Table

from meshprovision.cli.common import CONTEXT_SETTINGS, echo_json, handle_cli_errors, pass_cli
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.learning import Learned, SourceLearner, changes_json
from meshprovision.cli.next_steps import command_again, print_next
from meshprovision.cli.recording import LABELS, print_changes, row_name
from meshprovision.cli.signals import terminate_as_interrupt
from meshprovision.cli.transport import (
    TransportOptions,
    connected_with_progress,
    resolve_backend,
    transport_options,
)
from meshprovision.dm.estimate import span_text
from meshprovision.hints import after_scan, named
from meshprovision.learn.decide import KEY_COLUMN
from meshprovision.learn.heard import (
    HeardNode,
    KeyElsewhere,
    KeyState,
    heard_observation,
    key_state,
    keys_elsewhere,
)
from meshprovision.nodeid import NodeId, key_derived_id
from meshprovision.provisioning.connection import Transport
from meshprovision.provisioning.heard_nodes import read_heard_nodes, read_own_id
from meshprovision.status.timefmt import isoformat_z
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext, DbSession
    from meshprovision.db.nodes import NodeRecord

__all__ = ["db_scan"]

_KEY_TEXT: Final[Mapping[KeyState, str]] = {
    KeyState.SAME: "same",
    KeyState.OTHER: "OTHER",
    KeyState.NOT_HEARD: "not heard",
    KeyState.NOT_RECORDED: "not recorded",
}


@dataclass(frozen=True, slots=True)
class _Book:
    """What of the database counts here.

    Attributes:
        rows: The active nodes.
        keys: The recorded public key of each that has one, by hex digits.
    """

    rows: Mapping[NodeId, NodeRecord]
    keys: Mapping[str, bytes]

    def key_of(self, node: NodeId) -> bytes:
        """Return a node's recorded key, ``b""`` without one."""
        return self.keys.get(node.hex, b"")


@dataclass(frozen=True, slots=True)
class _Scan:
    """What a device had in its list, next to the database.

    Attributes:
        gateway: The device.
        total: How many nodes its list has, itself included.
        ours: The records of our active nodes, the device first, then the last heard first.
        elsewhere: Our keys under other ids.
        book: The database.
        now: When the list was read.
    """

    gateway: NodeId
    total: int
    ours: tuple[HeardNode, ...]
    elsewhere: tuple[KeyElsewhere, ...]
    book: _Book
    now: datetime

    @property
    def not_heard(self) -> tuple[NodeId, ...]:
        """Our active nodes that are not in the list."""
        there = {found.node for found in self.ours}
        return tuple(node for node in self.book.rows if node not in there)

    def state_of(self, found: HeardNode) -> KeyState:
        """Compare a record's key with the recorded one."""
        return key_state(found, self.book.key_of(found.node))


def _read_book(db: DbSession) -> _Book:
    rows = {row.node: row for row in db.nodes.all() if not row.is_archived}
    public_keys = db.keys.public_key_map()
    keys = {
        row.node_id: public_keys[row.public_key_ref]
        for row in rows.values()
        if row.public_key_ref in public_keys
    }
    return _Book(rows, keys)


def _compare(gateway: NodeId, heard: Sequence[HeardNode], book: _Book, now: datetime) -> _Scan:
    ours = [found for found in heard if found.node in book.rows]
    never = datetime.fromtimestamp(0, tz=UTC)
    ours.sort(key=lambda found: found.last_heard or never, reverse=True)
    ours.sort(key=lambda found: found.node != gateway)
    return _Scan(gateway, len(heard), tuple(ours), keys_elsewhere(heard, book.keys), book, now)


def _learn(learner: SourceLearner, scan: _Scan, *, look_only: bool) -> Learned:
    """Judge what the list says of our nodes, and write what may be written."""
    book = scan.book
    facts = {
        found.node: observation
        for found in scan.ours
        if (
            observation := heard_observation(
                found,
                book.rows[found.node],
                book.key_of(found.node),
                gateway=scan.gateway,
                now=scan.now,
            )
        )
        is not None
    }
    return learner.learn_facts(facts, book.rows, now=scan.now.timestamp(), look_only=look_only)


def _document(scan: _Scan, learned: Learned, *, dry_run: bool) -> dict[str, object]:
    """Render everything for ``--json``."""
    return {
        "generated_at": isoformat_z(scan.now),
        "gateway_id": scan.gateway.hex,
        "dry_run": dry_run,
        "listed": scan.total,
        "nodes": [
            {
                "node_id": found.node.hex,
                "name": scan.book.rows[found.node].long_name,
                "is_gateway": found.node == scan.gateway,
                "heard_at": None if found.last_heard is None else isoformat_z(found.last_heard),
                "hops": found.hops,
                "snr": found.snr,
                "battery_percent": found.battery,
                "key": scan.state_of(found).value,
            }
            for found in scan.ours
        ],
        "not_listed": [node.hex for node in scan.not_heard],
        "keys_elsewhere": [
            {
                "node_id": found.node.hex,
                "key_of": found.owner,
                "is_derived_id": found.is_derived,
            }
            for found in scan.elsewhere
        ],
        "would_record": changes_json(learned.would_record),
        **learned.to_json_dict(),
    }


def _print_table(ctx: CliContext, scan: _Scan, learned: Learned) -> None:
    """Print our nodes in the list, with what differs from the database."""
    differs: dict[str, list[str]] = {}
    for node, change in learned.differences():
        if change.column != KEY_COLUMN:
            differs.setdefault(node, []).append(f"{LABELS[change.column]} {change.after}")
    table = Table(box=box.SIMPLE_HEAVY, header_style="bold")
    table.add_column("Node", no_wrap=True)
    for title in ("Name", "Heard", "Hops", "SNR", "Key", "Heard differently"):
        table.add_column(title)
    for found in scan.ours:
        is_own = found.node == scan.gateway
        table.add_row(
            found.node.hex,
            row_name(scan.book.rows[found.node]),
            "connected" if is_own else _age(found, scan.now),
            "-" if found.hops is None else str(found.hops),
            "-" if found.snr is None else f"{found.snr:g}",
            _KEY_TEXT[scan.state_of(found)],
            terminal_safe(", ".join(differs.get(found.node.hex, ()))) or "-",
        )
    ctx.err.print(table, markup=False, highlight=False)


def _age(found: HeardNode, now: datetime) -> str:
    if found.last_heard is None:
        return "unknown"
    seconds = (now - found.last_heard).total_seconds()
    return f"{span_text(seconds)} ago" if seconds >= 0 else "in the future"


def _print_keys(ctx: CliContext, scan: _Scan) -> None:
    """Warn of every key that is not where the database has it, as ``mesh network keys`` does."""
    for found in scan.ours:
        if scan.state_of(found) is not KeyState.OTHER:
            continue
        name = f"{row_name(scan.book.rows[found.node])} ({found.node.hex})"
        listed = "is listed with"
        if found.node == scan.gateway:
            listed = "is the connected device and has"
        if key_derived_id(scan.book.key_of(found.node)) == found.node:
            why = "Its id derives from the database key, so this is another device using its id."
        elif found.node == scan.gateway:
            why = (
                "It got a new key since, or it is another device with this id. If it is yours, "
                "run `mesh adopt` on it."
            )
        else:
            why = (
                "The database is out of date, the node was re-flashed and the device still has "
                "its old key, or another device uses its id. To tell, connect to the node "
                "itself and run `mesh adopt`."
            )
        ctx.warn(
            f"{name} {listed} a key that is not its database key, so nothing else of it "
            f"was compared. {why}"
        )
    for other in scan.elsewhere:
        owner = row_name(scan.book.rows[NodeId.from_hex(other.owner)])
        start = f"{owner} ({other.owner})'s database key is listed for {other.node.display}"
        if other.is_derived:
            ctx.warn(
                f"{start}, the id derived from it: if it moved to firmware 2.8, run "
                f"`mesh db renumber {other.owner}`; otherwise it is a clone."
            )
        else:
            ctx.warn(
                f"{start}: a clone, or a device restored from the same backup. Their direct "
                "messages can be read by each other (CVE-2025-52464)."
            )


def _print(ctx: CliContext, scan: _Scan, learned: Learned) -> None:
    """Print the report for a person."""
    count = len(scan.ours)
    ctx.info(
        f"{scan.gateway.hex} has {scan.total} node(s) in its list, itself included; "
        f"{count} of them in the database{':' if count else '.'}"
    )
    if count:
        _print_table(ctx, scan, learned)
    if scan.not_heard:
        ctx.info(f"Not in its list: {named([node.hex for node in scan.not_heard])}.")
    if count:
        ctx.info(
            "A node list has no firmware versions; only the connected device says what it runs."
        )


def _print_would(ctx: CliContext, learned: Learned) -> None:
    for judged in learned.would_record:
        after = judged.row.with_updates(**{c.column: c.after for c in judged.changes})
        print_changes(ctx, "would record", judged.row, after, judged.changes, facts=judged.facts)


def _report(
    ctx: CliContext,
    scan: _Scan,
    learner: SourceLearner,
    learned: Learned,
    *,
    dry_run: bool,
    json_output: bool,
) -> None:
    """Say everything: the table or the document, the warnings, what was written, and hints."""
    if json_output:
        echo_json(_document(scan, learned, dry_run=dry_run))
    else:
        _print(ctx, scan, learned)
    _print_keys(ctx, scan)
    _print_would(ctx, learned)
    learner.say(learned, json_output=True)  # the table has the differences
    if not json_output:
        ctx.require_report_written()
    has_other_key = any(scan.state_of(found) is KeyState.OTHER for found in scan.ours)
    print_next(
        ctx,
        after_scan(
            has_recorded=learned.has_recorded,
            has_noted=bool(learned.differs) and not (dry_run or not learner.is_on),
            has_other_key=has_other_key or bool(scan.elsewhere),
            again=command_again() if learner.is_on and learned.would_record else "",
        ),
        json_output=json_output,
    )


@click.command(
    name="scan",
    cls=MeshCommand,
    epilog=examples(
        "mesh db scan --port /dev/ttyUSB0",
        "mesh db scan --host 192.0.2.10 --dry-run",
    ),
    context_settings=CONTEXT_SETTINGS,
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Compare and show only; write neither the database nor the journal.",
)
@click.option(
    "--record/--no-record",
    "record",
    default=None,
    help=(
        "Whether what may be recorded goes to the nodes' database rows. It does by default; "
        "MESHPROVISION_NO_AUTO_RECORD=1 turns that off, and then nothing is written, as with "
        "--dry-run."
    ),
)
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of a table."
)
@transport_options
@pass_cli
@handle_cli_errors
def db_scan(
    ctx: CliContext,
    *,
    dry_run: bool,
    record: bool | None,
    json_output: bool,
    port: str | None,
    ble_address: str | None,
    ble_scan: bool,
    host: str | None,
    interface: str | None,
    timeout: int,
    ble_scan_timeout: float,
) -> None:
    """Compare the database with the nodes a connected device has heard; sends nothing.

    Connects to a device, such as your gateway, and reads the node list it keeps:
    names, role, hardware model, key, and when it last heard each node. Nothing
    is sent over the radio and nothing is written to the device.

    Of the device itself a newer firmware version, build, bootloader version and hardware
    model go to its database row; of the other nodes only a hardware model where
    none is recorded, as a node list has no firmware versions. Other names, another
    role or model, and another key are shown and never written.

    Connecting over TCP may disconnect another program from the device.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        dry_run: Whether to write nothing, from ``--dry-run``.
        record: Whether to record, from ``--record``/``--no-record``; ``None`` to go by
            the setting.
        json_output: Whether to emit JSON, from ``--json``.
        port: Serial port, from ``--port``.
        ble_address: BLE address, from ``--ble-address``.
        ble_scan: Whether to scan for BLE devices, from ``--ble-scan``.
        host: TCP host, from ``--host``.
        interface: The transport to force, from ``--interface``.
        timeout: Connect timeout in seconds, from ``--timeout``.
        ble_scan_timeout: BLE scan duration, from ``--ble-scan-timeout``.

    Raises:
        DbError: If the database cannot be read (exit code 4).
        ConnectionFailedError: If the device cannot be reached (exit code 5).
        DetectionError: If it does not say which node it is (exit code 5).
    """
    with ctx.open_database() as db:
        book = _read_book(db)
    backend = resolve_backend(
        ctx,
        TransportOptions(
            interface=Transport(interface) if interface is not None else None,
            port=port,
            ble_address=ble_address,
            ble_scan=ble_scan,
            host=host,
            timeout=timeout,
            ble_scan_timeout=ble_scan_timeout,
        ),
    )
    with terminate_as_interrupt(), connected_with_progress(ctx, backend) as iface:
        gateway = read_own_id(iface)
        heard = read_heard_nodes(iface, gateway)
    scan = _compare(gateway, heard, book, datetime.fromtimestamp(time.time(), tz=UTC))
    learner = SourceLearner(ctx, record)
    learned = _learn(learner, scan, look_only=dry_run or not learner.is_on)
    _report(ctx, scan, learner, learned, dry_run=dry_run, json_output=json_output)
