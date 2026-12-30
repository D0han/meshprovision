"""The options of ``mesh probe``, and how it reaches the gateway when they do not say.

``MESHPROVISION_GATEWAY`` names the gateway, and one of ``MESHPROVISION_GATEWAY_HOST``, ``_PORT``
and ``_BLE_ADDRESS`` how to connect to it. An option on the command line comes first; another
gateway than that of the settings is not reached with their address.
"""

from __future__ import annotations

import functools
from collections import Counter
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final

import click

from meshprovision.cli.common import node_id_callback, node_ids_callback
from meshprovision.cli.dm_options import json_option, yes_option
from meshprovision.cli.fleet_views import fleet_filter_option
from meshprovision.cli.next_steps import reach_options, typed_node
from meshprovision.cli.transport import TransportOptions, transport_options
from meshprovision.errors import SettingsError
from meshprovision.hints_dm import Route
from meshprovision.nodeid import NodeId
from meshprovision.provisioning.connection import Transport
from meshprovision.remote.probe_plan import ProbeKind

if TYPE_CHECKING:
    from collections.abc import Callable

    from meshprovision.cli.common import CliContext
    from meshprovision.config.settings import Settings

__all__ = ["MAX_NODES", "ProbeOptions", "Reach", "probe_options", "resolve_reach"]

MAX_NODES: Final[int] = 5
"""How many nodes one probe asks without ``--max-nodes``. [policy: at the slowest preset mesh has
a model of, four nodes take an hour's share of airtime]"""

_MAX_WAIT_SECONDS: Final[int] = 600


@dataclass(frozen=True, slots=True)
class ProbeOptions:
    """What was typed.

    Attributes:
        nodes: The nodes to ask, each once, in the order typed.
        repeated: Those of them that were typed more than once, and how often.
        fleets: The fleets to ask, from ``--fleet``.
        gateway: The node whose radio asks, ``None`` for that of the settings.
        dry_run: Whether ``--dry-run`` was given.
        transmit: Whether to send the requests.
        kinds: What to ask for besides the version.
        version: Whether to ask ``!ver``; ``None`` to go by the recorded build.
        is_forced: Whether to ask for node info that will probably not be answered.
        max_nodes: How many nodes may be asked.
        wait: The longest wait for each answer in seconds.
        record: Whether to write the answers.
        json_output: Whether to emit JSON.
        transport: How to reach the gateway, as typed.
    """

    nodes: tuple[NodeId, ...]
    repeated: tuple[tuple[NodeId, int], ...]
    fleets: tuple[str, ...]
    gateway: NodeId | None
    dry_run: bool
    transmit: bool
    kinds: tuple[ProbeKind, ...]
    version: bool | None
    is_forced: bool
    max_nodes: int
    wait: int | None
    record: bool
    json_output: bool
    transport: TransportOptions

    @property
    def is_single(self) -> bool:
        """Whether one node was named: its report and document are those of one node."""
        return len(self.nodes) == 1 and not self.fleets

    @property
    def may_drop_version(self) -> bool:
        """Whether ``--ver`` is for those of the nodes that can answer it, not for each."""
        return not self.is_single


@dataclass(frozen=True, slots=True)
class Reach:
    """The gateway, and how to connect to it.

    Attributes:
        gateway: The node whose radio asks.
        transport: How to reach it.
        words: The same as options, for a hint; empty when nothing says how.
    """

    gateway: NodeId
    transport: TransportOptions
    words: tuple[str, ...]

    @property
    def route(self) -> Route:
        """The gateway as typed, for the hints."""
        return Route(typed_node(self.gateway), self.words)


_OPTIONS: Final = (
    click.argument("nodes", metavar="[NODE]...", nargs=-1, callback=node_ids_callback),
    fleet_filter_option(help_text="Ask the nodes of this fleet instead. Repeatable."),
    click.option(
        "--max-nodes",
        type=click.IntRange(min=1),
        default=MAX_NODES,
        show_default=True,
        metavar="N",
        help="Refuse to ask more nodes than this at once.",
    ),
    click.option(
        "--gateway",
        callback=node_id_callback,
        metavar="NODE",
        help=(
            "The database node whose radio asks. --transmit connects to it, and refuses another "
            "one. Default: MESHPROVISION_GATEWAY."
        ),
    ),
    click.option(
        "--dry-run",
        is_flag=True,
        default=False,
        help="Show what would be sent and what it costs, and send nothing. This is the default.",
    ),
    click.option(
        "--transmit",
        is_flag=True,
        default=False,
        help="Send the requests over the radio, each once, and wait for the answers.",
    ),
    click.option("--no-position", is_flag=True, default=False, help="Do not ask for the position."),
    click.option(
        "--no-telemetry", is_flag=True, default=False, help="Do not ask for battery and load."
    ),
    click.option("--trace", is_flag=True, default=False, help="Ask for the route to NODE too."),
    click.option(
        "--ver/--no-ver",
        "version",
        default=None,
        help=(
            "Whether to ask !ver too, for the firmware version. By default only a node whose "
            "recorded build has LoRaOTA is asked. A rule against !ver refuses the probe of one "
            "NODE with --ver. With several, or without --ver, !ver is left out for that node and "
            "the rest is asked."
        ),
    ),
    click.option(
        "--force-node-info",
        is_flag=True,
        default=False,
        help=(
            "Ask for node info also when NODE got such a request from this gateway in the last "
            "12 hours. It will probably not answer, and with firmware up to 2.8.3 it then stays "
            "silent for 12 hours more."
        ),
    ),
    click.option(
        "--wait",
        type=click.IntRange(1, _MAX_WAIT_SECONDS),
        default=None,
        metavar="SECONDS",
        help="Wait this long for each answer at most, instead of the estimate's longest deadline.",
    ),
    click.option(
        "--record/--no-record",
        "record",
        default=True,
        help=(
            "Whether the answers go to NODE's database row. They do by default, also with "
            "MESHPROVISION_NO_AUTO_RECORD=1, as you ask for them here; --no-record only shows "
            "them."
        ),
    ),
    yes_option,
    json_option,
    transport_options,
)


def probe_options(func: Callable[[ProbeOptions], None]) -> Callable[..., None]:
    """Give a command the options of ``mesh probe``, as one :class:`ProbeOptions`.

    Args:
        func: The command, which gets the shared context by itself.

    Returns:
        The function for click, which takes each option by its name.
    """

    @functools.wraps(func)
    def run(**given: Any) -> None:
        func(_typed(given))

    command: Callable[..., None] = run
    for option in reversed(_OPTIONS):
        command = option(command)
    return command


def _typed(given: dict[str, Any]) -> ProbeOptions:
    left_out = {
        ProbeKind.POSITION: given["no_position"],
        ProbeKind.TELEMETRY: given["no_telemetry"],
        ProbeKind.TRACE: not given["trace"],
        ProbeKind.VERSION: True,  # decided by the plan
    }
    interface = given["interface"]
    typed: Counter[NodeId] = Counter(given["nodes"])
    return ProbeOptions(
        nodes=tuple(typed),
        repeated=tuple(pair for pair in typed.items() if pair[1] > 1),
        fleets=given["fleets"],
        gateway=given["gateway"],
        dry_run=given["dry_run"],
        transmit=given["transmit"],
        kinds=tuple(kind for kind in ProbeKind if not left_out.get(kind, False)),
        version=given["version"],
        is_forced=given["force_node_info"],
        max_nodes=given["max_nodes"],
        wait=given["wait"],
        record=given["record"],
        json_output=given["json_output"],
        transport=TransportOptions(
            interface=Transport(interface) if interface is not None else None,
            port=given["port"],
            ble_address=given["ble_address"],
            ble_scan=given["ble_scan"],
            host=given["host"],
            timeout=given["timeout"],
            ble_scan_timeout=given["ble_scan_timeout"],
        ),
    )


def resolve_reach(ctx: CliContext, options: ProbeOptions) -> Reach:
    """Say which gateway asks and how to connect to it, from the options and the settings.

    Args:
        ctx: The shared CLI context.
        options: What was typed.

    Raises:
        SettingsError: If no gateway is named, or the settings give two ways to reach it.
    """
    set_one = None if ctx.settings.gateway is None else NodeId.from_hex(ctx.settings.gateway)
    gateway = options.gateway or set_one
    if gateway is None:
        raise SettingsError(
            "Say whose radio asks: --gateway NODE.",
            hint="With MESHPROVISION_GATEWAY in your .env file you need not type it.",
        )
    typed = options.transport
    is_typed = typed.ble_scan or any((typed.interface, typed.port, typed.ble_address, typed.host))
    if is_typed or gateway != set_one:
        return Reach(gateway, typed, reach_options())
    found = _set_address(ctx.settings)
    transport = replace(typed, **found)
    words = tuple(w for name, value in found.items() for w in (_FLAGS[name], value))
    return Reach(gateway, transport, (*words, *reach_options()))


_FLAGS: Final = {"host": "--host", "port": "--port", "ble_address": "--ble-address"}


def _set_address(settings: Settings) -> dict[str, Any]:
    """Return the one address the settings give for the gateway, by the option's name.

    Raises:
        SettingsError: If they give two.
    """
    by_name = {
        "host": settings.gateway_host,
        "port": settings.gateway_port,
        "ble_address": settings.gateway_ble_address,
    }
    found = {name: value for name, value in by_name.items() if value}
    if len(found) > 1:
        names = " and ".join(f"MESHPROVISION_GATEWAY_{name.upper()}" for name in found)
        raise SettingsError(
            f"{names} are both set; the gateway is reached in one way only.",
            hint="Keep one of them, or give --host, --port or --ble-address.",
        )
    return found
