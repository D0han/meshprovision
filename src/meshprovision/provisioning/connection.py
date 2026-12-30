"""Transport selection and connection for Meshtastic devices.

This module is split into three layers that never blur together:

1. **Discovery** (:mod:`meshprovision.provisioning.discovery`) does I/O
   and makes no decisions -- it just reports what it found.
2. **Selection** (:func:`select_backend`, below) makes every decision and
   does no I/O -- it turns operator flags plus an already-computed
   :class:`DiscoveryResult` into exactly one :class:`ConnectionBackend`.
   This is what makes it unit-testable with hand-built
   :class:`DiscoveryResult` objects and zero mocking of ``pyserial``,
   ``bleak``, or ``meshtastic``.
3. **Connection** (each backend's ``connect()``) opens the device and
   makes no decisions.

:func:`select_backend` never calls a discovery function itself -- callers
(the CLI) run discovery and BLE scanning explicitly, then pass the result
in. That separation is an invariant the unit tests assert.
"""

from __future__ import annotations

import dataclasses
import errno
import functools
import logging
import re
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Protocol, TypeAlias

from meshprovision.errors import (
    AmbiguousDeviceError,
    ConnectionBackendError,
    ConnectionFailedError,
    DeviceNotFoundError,
    NonInteractiveError,
    UnsupportedTransportError,
)
from meshprovision.provisioning import discovery, fromradio_capture

if TYPE_CHECKING:
    from meshtastic.mesh_interface import MeshInterface

__all__ = [
    "DEFAULT_CLOSE_TIMEOUT",
    "DEFAULT_CONNECT_TIMEOUT",
    "TRANSPORTS",
    "BLEBackend",
    "ConnectionBackend",
    "ConnectionRequest",
    "DiscoveryResult",
    "SerialBackend",
    "TCPBackend",
    "Transport",
    "close_interface",
    "device_io_errors",
    "select_backend",
]

_logger = logging.getLogger(__name__)

_MAC_ADDRESS: Final = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
"""A colon-separated 48-bit MAC address, as ``--ble-address`` takes one."""


def _explicit_ble_backend(address: str, timeout: int) -> BLEBackend:
    """Build the backend for an explicit ``--ble-address``.

    The meshtastic library matches the value against each scanned
    peripheral's name and address exactly, and bleak reports MACs in
    upper case, so a lower-case MAC never matched. A MAC-shaped value is
    upper-cased; anything else (an advertised name, a macOS
    CoreBluetooth UUID) is passed through untouched, since names are
    case-sensitive.

    Args:
        address: The operator's ``--ble-address`` value.
        timeout: Connect timeout, in seconds.

    Returns:
        The BLE backend.
    """
    stripped = address.strip()
    if _MAC_ADDRESS.fullmatch(stripped):
        address = stripped.upper()
    return BLEBackend(address, timeout=timeout)


@functools.cache
def device_io_errors() -> tuple[type[Exception], ...]:
    """Library exception types a device read or write can raise besides ``OSError`` & co.

    This is the single shared source of truth for "these are the device
    I/O exception types" -- used both by :meth:`BLEBackend.connect` and by
    every device write/read-back site in
    :mod:`meshprovision.provisioning.apply` and
    :mod:`meshprovision.provisioning.device_write`, so the two lists cannot
    drift apart again the way they did before (BLE write failures used to
    escape every handler because the write sites' catch tuple never learned about
    :class:`~meshtastic.ble_interface.BLEInterface.BLEError`).

    The ``bleak``/``meshtastic.ble_interface`` import is lazy and cached:
    it happens at most once per process, on the first call, so a
    serial/TCP-only run never pays for it.

    Returns:
        A tuple of exception types, always including
        :class:`~meshtastic.mesh_interface.MeshInterface.MeshInterfaceError`,
        plus ``BLEInterface.BLEError`` and ``bleak.exc.BleakError`` when
        the optional BLE dependencies are importable.
    """
    from meshtastic.mesh_interface import MeshInterface

    errors: list[type[Exception]] = [MeshInterface.MeshInterfaceError]
    try:
        from bleak.exc import BleakError
        from meshtastic.ble_interface import BLEInterface
    except ImportError:
        return tuple(errors)
    return (*errors, BLEInterface.BLEError, BleakError)


if sys.platform == "win32":
    _SERIAL_CONNECT_PLATFORM_ERRORS: Final[tuple[type[Exception], ...]] = ()
else:
    import termios

    _SERIAL_CONNECT_PLATFORM_ERRORS: Final[tuple[type[Exception], ...]] = (termios.error,)
"""Platform exception types :meth:`SerialBackend.connect` catches besides ``OSError`` & co.

meshtastic's ``SerialInterface.connect`` clears ``HUPCL`` with
``termios.tcgetattr``/``tcsetattr`` on every platform but Windows (the
same ``sys.platform`` test as here) before pyserial opens the port.
``termios.error`` is not an ``OSError``, so a ``--port`` naming something
that is not a terminal device (``/dev/null``, a regular file) or a device
unplugged at that moment would otherwise escape as a raw traceback.
"""

_SERIAL_DEFAULT_HINT: Final[str] = (
    "Check the cable, that the device is not already open in another "
    "program, and that your user is in the 'dialout' group."
)
_SERIAL_NOT_A_TTY_HINT: Final[str] = (
    "The port is not a serial device. Pass the device's serial port, for "
    "example /dev/ttyUSB0 or /dev/ttyACM0 (Linux) or /dev/cu.usbserial-* (macOS)."
)


_BLE_CONNECT_BASE_EXCEPTIONS: Final[tuple[type[BaseException], ...]] = (
    OSError,
    ValueError,
    RuntimeError,
)
"""Non-library exception types :meth:`BLEBackend.connect` catches.

Kept as its own homogeneous, unbounded tuple (rather than named inline in
the ``except`` clause) so it star-unpacks cleanly alongside
:func:`device_io_errors` -- mypy does not accept a tuple literal that
mixes bare exception names with a starred unpack of a runtime-computed
tuple.
"""


class Transport(StrEnum):
    """The three supported connection transports."""

    SERIAL = "serial"
    BLE = "ble"
    TCP = "tcp"


TRANSPORTS: Final[tuple[Transport, ...]] = (Transport.SERIAL, Transport.BLE, Transport.TCP)
"""Every supported transport, in the order `--interface` documents them."""

DEFAULT_CONNECT_TIMEOUT: Final[int] = 300
"""Default connect timeout, in seconds -- matches meshtastic's own default."""

Chooser: TypeAlias = Callable[[Sequence[str], str], int]
"""An interactive chooser: given candidate summaries and a prompt, returns
the chosen index. Supplied by the CLI layer; never called when
:attr:`ConnectionRequest.non_interactive` is set."""


class ConnectionBackend(Protocol):
    """Structural protocol satisfied by every connection backend.

    Deliberately a ``Protocol`` with no shared base class: this is what
    lets e2e tests inject a fake device by handing over any object that
    satisfies this shape, with no inheritance required.
    """

    @property
    def transport(self) -> Transport:
        """The transport this backend connects over."""
        ...

    @property
    def target(self) -> str:
        """Operator-facing identifier of the device: port, address, or host:port."""
        ...

    def describe(self) -> str:
        """Return a one-line, operator-facing description of this backend.

        Returns:
            For example ``"serial /dev/ttyUSB0"``.
        """
        ...

    def connect(self) -> MeshInterface:
        """Open the device and return a live ``MeshInterface``.

        Returns:
            The connected interface.

        Raises:
            ConnectionFailedError: If the connection attempt fails.
        """
        ...


@dataclass(frozen=True, slots=True)
class SerialBackend:
    """Connects to a device over a serial (USB) port.

    Attributes:
        port: The OS device path, for example ``"/dev/ttyUSB0"``.
        timeout: Connect timeout, in seconds.
    """

    port: str
    timeout: int = DEFAULT_CONNECT_TIMEOUT

    @property
    def transport(self) -> Transport:
        """Always ``"serial"``."""
        return Transport.SERIAL

    @property
    def target(self) -> str:
        """Alias of :attr:`port`."""
        return self.port

    def describe(self) -> str:
        """Return a one-line description of this backend.

        Returns:
            For example ``"serial /dev/ttyUSB0"``.
        """
        return f"serial {self.port}"

    def connect(self) -> MeshInterface:
        """Open a serial connection.

        Returns:
            The connected interface.

        Raises:
            ConnectionFailedError: If the connection attempt fails.
        """
        from meshtastic.mesh_interface import MeshInterface
        from meshtastic.serial_interface import SerialInterface

        fromradio_capture.install()
        _logger.debug("Connecting over serial to %s (timeout=%ss).", self.port, self.timeout)
        try:
            iface = SerialInterface(devPath=self.port, timeout=self.timeout)
        except (
            OSError,
            ValueError,
            RuntimeError,
            MeshInterface.MeshInterfaceError,
            *_SERIAL_CONNECT_PLATFORM_ERRORS,
        ) as exc:
            not_a_tty = exc.args[:1] == (errno.ENOTTY,)
            raise ConnectionFailedError(
                f"Failed to connect over serial to {self.port}: {exc}",
                transport="serial",
                target=self.port,
                hint=_SERIAL_NOT_A_TTY_HINT if not_a_tty else _SERIAL_DEFAULT_HINT,
            ) from exc
        _logger.debug("Connected over serial to %s.", self.port)
        return iface


@dataclass(frozen=True, slots=True)
class BLEBackend:
    """Connects to a device over BLE.

    Attributes:
        address: The BLE address (platform-dependent form).
        timeout: Connect timeout, in seconds.
    """

    address: str
    timeout: int = DEFAULT_CONNECT_TIMEOUT

    @property
    def transport(self) -> Transport:
        """Always ``"ble"``."""
        return Transport.BLE

    @property
    def target(self) -> str:
        """Alias of :attr:`address`."""
        return self.address

    def describe(self) -> str:
        """Return a one-line description of this backend.

        Returns:
            For example ``"ble AA:BB:CC:DD:EE:FF"``.
        """
        return f"ble {self.address}"

    def pinned_to(self, iface: object) -> BLEBackend:
        """Return this backend aimed at the peripheral ``iface`` is connected to.

        ``--ble-address`` also matches a device's advertised name, and
        firmware builds that name from the short name, so after provision
        renames a node a reconnect by the old name finds nothing. The
        meshtastic library connects through
        ``BLEInterface.client.bleak_client``, whose ``address`` is the
        scanned device's own address (a MAC, or a CoreBluetooth UUID on
        macOS), which ``find_device`` matches exactly on a reconnect.

        Args:
            iface: The interface :meth:`connect` returned.

        Returns:
            A copy with :attr:`address` set to that address, or this
            backend unchanged when the interface does not expose one.
        """
        client = getattr(iface, "client", None)
        address = getattr(getattr(client, "bleak_client", None), "address", None)
        if not isinstance(address, str) or not address or address == self.address:
            return self
        _logger.debug("BLE %s resolved to %s; reconnecting by that address.", self.address, address)
        return dataclasses.replace(self, address=address)

    def connect(self) -> MeshInterface:
        """Open a BLE connection.

        Returns:
            The connected interface.

        Raises:
            UnsupportedTransportError: If BLE support is unavailable.
            ConnectionFailedError: If the connection attempt fails.
        """
        discovery.require_ble()
        try:
            from meshtastic.ble_interface import BLEInterface
        except ImportError as exc:
            raise UnsupportedTransportError(
                "BLE support is not available.",
                transport="ble",
                hint=discovery.BLE_UNAVAILABLE_HINT,
            ) from exc

        fromradio_capture.install()
        _logger.debug("Connecting over BLE to %s (timeout=%ss).", self.address, self.timeout)
        # Built in two steps so a failed __init__ still leaves this frame
        # the half-open object to close (see _close_half_open_ble).
        iface = BLEInterface.__new__(BLEInterface)
        try:
            try:
                iface.__init__(address=self.address, timeout=self.timeout)
            except Exception:
                _close_half_open_ble(iface)
                raise
        except (*_BLE_CONNECT_BASE_EXCEPTIONS, *device_io_errors()) as exc:
            raise ConnectionFailedError(
                f"Failed to connect over BLE to {self.address}: {exc}",
                transport="ble",
                target=self.address,
                hint=(
                    "Ensure the device is powered on, in range, and not already "
                    "connected from another program."
                ),
            ) from exc
        _logger.debug("Connected over BLE to %s.", self.address)
        return iface


@dataclass(frozen=True, slots=True)
class TCPBackend:
    """Connects to a device over TCP.

    Attributes:
        host: The target host: a hostname, IPv4 literal, or bare IPv6
            literal.
        port: The target TCP port.
        timeout: Connect timeout, in seconds.
    """

    host: str
    port: int = discovery.DEFAULT_TCP_PORT
    timeout: int = DEFAULT_CONNECT_TIMEOUT

    @property
    def transport(self) -> Transport:
        """Always ``"tcp"``."""
        return Transport.TCP

    @property
    def target(self) -> str:
        """``"host:port"`` (bracketed for an IPv6 host)."""
        return str(discovery.TcpTarget(self.host, self.port))

    def describe(self) -> str:
        """Return a one-line description of this backend.

        Returns:
            For example ``"tcp 192.168.1.50:4403"``.
        """
        return f"tcp {self.target}"

    def connect(self) -> MeshInterface:
        """Open a TCP connection.

        Returns:
            The connected interface.

        Raises:
            ConnectionFailedError: If the connection attempt fails.
        """
        from meshtastic.mesh_interface import MeshInterface
        from meshtastic.tcp_interface import TCPInterface

        fromradio_capture.install()
        _logger.debug("Connecting over TCP to %s (timeout=%ss).", self.target, self.timeout)
        try:
            iface = TCPInterface(hostname=self.host, portNumber=self.port, timeout=self.timeout)
        except (OSError, ValueError, RuntimeError, MeshInterface.MeshInterfaceError) as exc:
            raise ConnectionFailedError(
                f"Failed to connect over TCP to {self.target}: {exc}",
                transport="tcp",
                target=self.target,
                hint="Check the host is reachable and the Meshtastic API port is open.",
            ) from exc
        _logger.debug("Connected over TCP to %s.", self.target)
        return iface


@dataclass(frozen=True, slots=True)
class ConnectionRequest:
    """Operator-supplied connection intent, before any device is resolved.

    Attributes:
        interface: Forces a transport when set. Forcing turns every
            ambiguity into a hard error rather than a prompt, which is
            what makes ``mesh provision --interface tcp --host ...``
            cron-safe.
        port: An explicit serial port path.
        ble_address: An explicit BLE address.
        ble_scan: Whether the CLI should run a BLE scan before calling
            :func:`select_backend`. Consumed by the CLI layer only --
            :func:`select_backend` itself never scans.
        host: An explicit TCP host (optionally ``host:port``).
        non_interactive: When ``True``, an ambiguous auto-selection that
            would otherwise prompt raises :class:`NonInteractiveError`
            instead. The CLI defaults this to ``True`` when stdin is not
            a TTY.
        timeout: Connect timeout, in seconds, passed through to whichever
            backend is selected.
    """

    interface: Transport | None = None
    port: str | None = None
    ble_address: str | None = None
    ble_scan: bool = False
    host: str | None = None
    non_interactive: bool = True
    timeout: int = DEFAULT_CONNECT_TIMEOUT


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    """Immutable snapshot of what discovery found, for :func:`select_backend`.

    Attributes:
        serial_ports: Serial ports found by
            :func:`meshprovision.provisioning.discovery.discover_serial_ports`.
        ble_devices: BLE devices found by
            :func:`meshprovision.provisioning.discovery.discover_ble_devices`,
            or an empty tuple if no scan was run.
    """

    serial_ports: tuple[discovery.SerialPortInfo, ...] = ()
    ble_devices: tuple[discovery.BleDeviceInfo, ...] = ()


_EMPTY_DISCOVERY: Final[DiscoveryResult] = DiscoveryResult()
"""Shared empty :class:`DiscoveryResult`, used as ``select_backend``'s default."""


def _count_explicit_targets(request: ConnectionRequest) -> tuple[str, ...]:
    """Return the names of every explicit target flag set on ``request``.

    Args:
        request: The connection request to inspect.

    Returns:
        A tuple of flag names (``"port"``, ``"ble_address"``, ``"host"``)
        among those that are not ``None``, in that order.
    """
    return tuple(
        name
        for name, value in (
            ("port", request.port),
            ("ble_address", request.ble_address),
            ("host", request.host),
        )
        if value is not None
    )


def _refuse_blank_targets(request: ConnectionRequest) -> None:
    """Refuse an explicit ``--port`` or ``--ble-address`` that is blank.

    An unset shell variable expands to ``""``, and the meshtastic
    library treats an empty BLE address as "any peripheral": it would
    connect to whichever single node is in range and, with ``--yes``,
    write to it. A blank serial path cannot name a device either.
    (``--host`` is refused by :func:`discovery.parse_tcp_target`.)

    Args:
        request: The connection request to check.

    Raises:
        ConnectionBackendError: If ``port`` or ``ble_address`` is set
            but empty or whitespace only.
    """
    for flag, transport, value in (
        ("--port", "serial", request.port),
        ("--ble-address", "ble", request.ble_address),
    ):
        if value is not None and not value.strip():
            raise ConnectionBackendError(
                f"{flag} is empty.",
                transport=transport,
                hint=f"Pass a value to {flag}, or leave the flag out to discover devices.",
            )


def _select_forced_serial(
    request: ConnectionRequest, discovery_result: DiscoveryResult
) -> ConnectionBackend:
    """Resolve a backend when ``--interface serial`` was forced.

    Args:
        request: The connection request.
        discovery_result: Previously-run discovery results.

    Returns:
        A :class:`SerialBackend`.

    Raises:
        DeviceNotFoundError: If no serial port was requested and none was
            found.
        AmbiguousDeviceError: If no serial port was requested and more
            than one was found.
    """
    if request.port is not None:
        return SerialBackend(request.port, timeout=request.timeout)
    ports = discovery_result.serial_ports
    if len(ports) == 0:
        raise DeviceNotFoundError(
            "No serial device found.", transport="serial", hint="Pass --port explicitly."
        )
    if len(ports) == 1:
        return SerialBackend(ports[0].device, timeout=request.timeout)
    raise AmbiguousDeviceError(
        "Multiple serial ports found; pass --port to choose.",
        transport="serial",
        candidates=tuple(port.device for port in ports),
        hint="Pass --port to choose.",
    )


def _select_forced_ble(
    request: ConnectionRequest, discovery_result: DiscoveryResult
) -> ConnectionBackend:
    """Resolve a backend when ``--interface ble`` was forced.

    Args:
        request: The connection request.
        discovery_result: Previously-run discovery results.

    Returns:
        A :class:`BLEBackend`.

    Raises:
        DeviceNotFoundError: If no BLE address was requested and none was
            found.
        AmbiguousDeviceError: If no BLE address was requested and more
            than one was found.
    """
    if request.ble_address is not None:
        return _explicit_ble_backend(request.ble_address, request.timeout)
    devices = discovery_result.ble_devices
    if len(devices) == 0:
        raise DeviceNotFoundError(
            "No BLE device found.", transport="ble", hint="Pass --ble-address explicitly."
        )
    if len(devices) == 1:
        return BLEBackend(devices[0].address, timeout=request.timeout)
    raise AmbiguousDeviceError(
        "Multiple BLE devices found; pass --ble-address to choose.",
        transport="ble",
        candidates=tuple(device.address for device in devices),
        hint="Pass --ble-address to choose.",
    )


def _select_forced_tcp(request: ConnectionRequest) -> ConnectionBackend:
    """Resolve a backend when ``--interface tcp`` was forced.

    Args:
        request: The connection request.

    Returns:
        A :class:`TCPBackend`.

    Raises:
        DeviceNotFoundError: If ``--host`` was not given.
    """
    if request.host is None:
        raise DeviceNotFoundError("No TCP host specified.", transport="tcp", hint="Pass --host.")
    target = discovery.parse_tcp_target(request.host)
    return TCPBackend(target.host, port=target.port, timeout=request.timeout)


def _select_forced(
    request: ConnectionRequest, discovery_result: DiscoveryResult
) -> ConnectionBackend:
    """Resolve a backend when ``request.interface`` forces a transport.

    Args:
        request: The connection request. ``request.interface`` must not
            be ``None``.
        discovery_result: Previously-run discovery results.

    Returns:
        The resolved backend.

    Raises:
        UnsupportedTransportError: If ``request.interface`` is not one of
            :data:`TRANSPORTS`.
    """
    if request.interface == "serial":
        return _select_forced_serial(request, discovery_result)
    if request.interface == "ble":
        return _select_forced_ble(request, discovery_result)
    if request.interface == "tcp":
        return _select_forced_tcp(request)
    raise UnsupportedTransportError(
        f"Unsupported transport: {request.interface!r}", transport=str(request.interface)
    )


def _select_auto(
    request: ConnectionRequest,
    discovery_result: DiscoveryResult,
    chooser: Chooser | None,
) -> ConnectionBackend:
    """Resolve a backend with no explicit flags: serial first, then BLE.

    Args:
        request: The connection request.
        discovery_result: Previously-run discovery results.
        chooser: Interactive chooser, or ``None`` when unavailable.

    Returns:
        The resolved backend.

    Raises:
        NonInteractiveError: If more than one candidate was found and no
            interactive chooser is usable.
        AmbiguousDeviceError: If a chooser returned an out-of-range index.
        DeviceNotFoundError: If no serial or BLE device was found at all.
    """
    ports = discovery_result.serial_ports
    if len(ports) == 1:
        return SerialBackend(ports[0].device, timeout=request.timeout)
    if len(ports) > 1:
        return _choose_one(
            [port.summary() for port in ports],
            request,
            chooser,
            transport=Transport.SERIAL,
            build=lambda index: SerialBackend(ports[index].device, timeout=request.timeout),
        )

    devices = discovery_result.ble_devices
    if len(devices) == 1:
        return BLEBackend(devices[0].address, timeout=request.timeout)
    if len(devices) > 1:
        return _choose_one(
            [device.summary() for device in devices],
            request,
            chooser,
            transport=Transport.BLE,
            build=lambda index: BLEBackend(devices[index].address, timeout=request.timeout),
        )

    raise DeviceNotFoundError(
        "No serial or BLE device found.",
        hint=(
            "Plug the node in (see docs/troubleshooting.md#usb-serial), or pass "
            "--port /dev/ttyUSB0, --ble-scan, or --host <ip> for TCP."
        ),
    )


def _choose_one(
    summaries: list[str],
    request: ConnectionRequest,
    chooser: Chooser | None,
    *,
    transport: Transport,
    build: Callable[[int], ConnectionBackend],
) -> ConnectionBackend:
    """Prompt for (or refuse to prompt for) one choice among several candidates.

    Args:
        summaries: One-line summary per candidate, in display order.
        request: The connection request (consulted for
            ``non_interactive``).
        chooser: Interactive chooser, or ``None`` when unavailable.
        transport: The transport these candidates belong to, for error
            reporting.
        build: Builds the backend from a chosen index.

    Returns:
        The backend built from the chosen index.

    Raises:
        NonInteractiveError: If ``request.non_interactive`` is set, or no
            ``chooser`` is available.
        AmbiguousDeviceError: If ``chooser`` returned an out-of-range
            index.
    """
    prompt = f"Select a {transport} device"
    if request.non_interactive or chooser is None:
        raise NonInteractiveError(
            f"Multiple {transport} candidates found; a selection is required.",
            prompt=prompt,
            hint=(
                f"Found: {', '.join(summaries)}. Pass --"
                f"{'port' if transport == 'serial' else 'ble-address'} with one of them, or "
                "run without --non-interactive on a TTY."
            ),
        )
    index = chooser(summaries, prompt)
    if not (0 <= index < len(summaries)):
        raise AmbiguousDeviceError(
            f"Chooser returned out-of-range index {index}.",
            transport=transport,
            candidates=tuple(summaries),
        )
    _logger.debug("Chose %s candidate %d of %d.", transport, index, len(summaries))
    return build(index)


def select_backend(
    request: ConnectionRequest,
    discovery_result: DiscoveryResult = _EMPTY_DISCOVERY,
    *,
    chooser: Chooser | None = None,
) -> ConnectionBackend:
    """Choose exactly one :class:`ConnectionBackend`, with no I/O.

    Pure decision function: it never calls a discovery function itself,
    consuming only whatever ``discovery_result`` already holds. Selection
    priority:

    0. A blank ``port`` or ``ble_address`` is refused, and more than
       one of ``port``/``ble_address``/``host`` set is always an error,
       regardless of ``interface``.
    1. ``request.interface`` set: it forces the transport and turns
       every ambiguity into a hard error rather than a prompt.
    2. No ``interface``, but an explicit target flag is set: honoured in
       priority order ``port`` > ``ble_address`` > ``host``.
    3. Auto mode: serial first (one port auto-uses it; zero falls
       through to BLE, then to TCP-only failure; more than one prompts,
       or errors when non-interactive).

    Args:
        request: The operator's connection intent.
        discovery_result: Previously-run discovery results. Defaults to
            an empty result (as if no discovery had been run).
        chooser: Interactive chooser used only in auto mode when more
            than one candidate is found and ``request.non_interactive``
            is ``False``.

    Returns:
        The single resolved :class:`ConnectionBackend`.

    Raises:
        AmbiguousDeviceError: If multiple target flags are set, or if
            multiple candidates are found and cannot be disambiguated.
        DeviceNotFoundError: If a forced transport (or auto mode) finds
            no candidate device.
        NonInteractiveError: If disambiguation would require a prompt but
            none is available.
        UnsupportedTransportError: If ``request.interface`` names a
            transport outside :data:`TRANSPORTS`.
        ConnectionBackendError: If ``port`` or ``ble_address`` is blank.
    """
    _logger.debug(
        "Selecting a backend: interface=%s explicit=%s serial_ports=%d ble_devices=%d",
        request.interface,
        _count_explicit_targets(request),
        len(discovery_result.serial_ports),
        len(discovery_result.ble_devices),
    )
    _refuse_blank_targets(request)
    explicit = _count_explicit_targets(request)
    if len(explicit) > 1:
        raise AmbiguousDeviceError(
            "Pass only one of --port, --ble-address, --host.", candidates=explicit
        )

    if request.interface is not None:
        return _select_forced(request, discovery_result)

    if request.port is not None:
        return SerialBackend(request.port, timeout=request.timeout)
    if request.ble_address is not None:
        return _explicit_ble_backend(request.ble_address, request.timeout)
    if request.host is not None:
        target = discovery.parse_tcp_target(request.host)
        return TCPBackend(target.host, port=target.port, timeout=request.timeout)

    return _select_auto(request, discovery_result, chooser)


DEFAULT_CLOSE_TIMEOUT: Final[float] = 3.0
"""How long :func:`close_interface` waits for ``iface.close()`` before
abandoning it.

Exists because of a confirmed reentrancy bug in meshtastic 2.7.11's
``BLEInterface``: its ``disconnected_callback`` (``ble_interface.py``,
``BLEInterface.connect``) calls ``self.close()`` again whenever ``bleak``
observes a disconnect -- including the disconnect ``close()`` itself just
caused via ``client.disconnect()``. That second ``close()`` re-sends a
``ToRadio{disconnect: true}`` write with no timeout of its own
(``BLEClient.async_await(coro, timeout=None)``), which hangs forever once
the client is already torn down. Not fixable on our side of that boundary
-- this bounds our own exposure to it instead, so a command that already
obtained its real result (e.g. ``mesh adopt``'s ``read_live_config``) is
never held hostage by a stuck disconnect.
"""


HANDSHAKE_TIMEOUT: Final[float] = 1.0
"""How long :func:`close_interface` waits for the library's first heartbeat to be sent.

See :func:`~meshprovision.provisioning.fromradio_capture.wait_for_handshake`."""


def _close_ignoring_errors(iface: MeshInterface) -> None:
    """Call ``iface.close()``, swallowing whatever it raises.

    Any exception, not only an ``OSError``: a BLE stack's ``BleakError``
    or a serial port's ``termios.error`` would otherwise end the thread
    with a traceback on stderr after a run that worked.

    Args:
        iface: The interface to close.
    """
    try:
        iface.close()
    except Exception:  # a close-time error never surfaces, whatever the transport
        _logger.debug("Failed to close MeshInterface cleanly.", exc_info=True)


def _close_half_open_ble(iface: MeshInterface) -> None:
    """Close a ``BLEInterface`` whose ``__init__`` raised after the link came up.

    meshtastic's ``BLEInterface`` closes itself only when connecting fails.
    A config handshake that times out (``waitForConfig``), or any later
    step, raises with the link up and its receive thread running, and the
    caller never gets the object to close: the device stays connected and
    refuses the next attempt. Its ``close()`` also needs ``_exit_handler``,
    which ``__init__`` sets last; the client's ``disconnect`` stands in
    (never registered, so ``atexit.unregister`` does nothing with it).

    Args:
        iface: The partly initialized interface.
    """
    client = getattr(iface, "client", None)
    if client is None and not getattr(iface, "_want_receive", False):
        return
    if client is not None and not hasattr(iface, "_exit_handler"):
        iface._exit_handler = client.disconnect
    close_interface(iface)


def close_interface(iface: MeshInterface, *, timeout: float = DEFAULT_CLOSE_TIMEOUT) -> None:
    """Close a ``MeshInterface``, never masking a caller's real error -- and never hanging.

    Intended for use in a ``finally`` block: a close-time problem never
    hides whatever exception was already
    propagating, since the actual close runs on a daemon thread and any
    exception it raises is logged at DEBUG rather than re-raised (see
    :func:`_close_ignoring_errors`).

    Beyond that existing guarantee, this also never *blocks* longer than
    ``timeout``: ``iface.close()`` runs on a daemon thread, and if it has
    not finished within ``timeout`` seconds, a warning is logged and this
    function returns anyway, abandoning that thread -- harmless, since it
    is a daemon and therefore never blocks process exit. See
    :data:`DEFAULT_CLOSE_TIMEOUT` for why this exists.

    Args:
        iface: The interface to close.
        timeout: Seconds to wait for the close before abandoning it. Up to
            :data:`HANDSHAKE_TIMEOUT` seconds may go before that.
    """
    if not fromradio_capture.wait_for_handshake(iface, timeout=HANDSHAKE_TIMEOUT):
        _logger.debug("The library is still busy with the config handshake; closing anyway.")
    thread = threading.Thread(target=_close_ignoring_errors, args=(iface,), daemon=True)
    thread.start()
    thread.join(timeout=timeout)
    if thread.is_alive():
        _logger.warning(
            "iface.close() did not complete within %ss; abandoning it "
            "(see meshprovision.provisioning.connection.DEFAULT_CLOSE_TIMEOUT).",
            timeout,
        )
