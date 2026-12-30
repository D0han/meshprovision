"""Capture the ``FromRadio`` messages the meshtastic library drops or defers.

Firmware 2.8 sends ``FromRadio.region_presets`` (its own region -> modem
preset map, ``PhoneAPI`` ``STATE_SEND_REGION_PRESETS``, every 2.8 tag to
develop 1620563) once per config handshake, and a
``FromRadio.clientNotification`` whenever it refuses or changes something
a client asked for (typed from 2.8.3, ``ClientNotification.type``). The
pinned library (meshtastic/python c02cc55) has no handler for
``region_presets`` (``MeshInterface._handleFromRadio`` logs "Unexpected
FromRadio payload") and publishes ``clientNotification`` on pubsub from
its publishing thread, later than the reader thread that received it, so
a run can end before it is delivered.

:func:`install` therefore wraps ``MeshInterface._handleFromRadio`` once,
class-wide: every interface (serial, BLE, TCP) passes each frame through
:func:`_capture` in the reader thread before the library's own handling,
which is left untouched (a frame that does not parse is the library's to
report) and always runs: :func:`_capture_safely` logs and drops anything
the capture raises. The region map lands on the interface as
:data:`REGION_PRESETS_ATTR`, read by
:func:`~meshprovision.provisioning.detect.read_live_config`; each
notification goes to every open :func:`collect_notifications` log. The
same goes for the received mesh packets, which the library also publishes
late: ``mesh dm listen`` takes them from :func:`collect_packets`. A packet
without a sender is kept from the library, which would do nothing with it
but ``print`` it whole, its text included, on STDOUT.
``tests/unit/test_device_facts.py`` pins the wrapped method's name
and signature in the pinned library.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Final, cast

if TYPE_CHECKING:
    from meshtastic.protobuf import mesh_pb2

    from meshprovision.provisioning.device_notices import DeviceNotification

__all__ = [
    "MAX_NOTIFICATIONS",
    "MAX_PACKETS",
    "REGION_PRESETS_ATTR",
    "NotificationLog",
    "PacketLog",
    "collect_notifications",
    "collect_packets",
    "install",
    "wait_for_handshake",
]

_logger = logging.getLogger(__name__)

REGION_PRESETS_ATTR: Final[str] = "_meshprovision_region_presets"
"""The interface attribute holding the last ``LoRaRegionPresetMap`` the device sent."""

MAX_NOTIFICATIONS: Final[int] = 100
"""Most notifications one :class:`NotificationLog` keeps; later ones are only counted.

A real device sends a handful per run. The cap stops a rogue TCP peer
sending ``clientNotification`` frames for the whole connection from growing
the log, and the lines printed from it, without bound."""

MAX_PACKETS: Final[int] = 5000
"""Most packets one :class:`PacketLog` holds until they are taken; more are only counted.

Firmware 2.8 replays positions and telemetry of the nodes it knows after
the config handshake, so a connect can bring a thousand at once."""

_HANDSHAKE_ATTR: Final[str] = "_meshprovision_handshake"
"""The interface attribute holding the event of :func:`wait_for_handshake`."""

_WRAPPED_MARKER: Final[str] = "_meshprovision_capture"

_lock = threading.Lock()
_open_logs: list[NotificationLog] = []
_open_packet_logs: list[PacketLog] = []


class NotificationLog:
    """The client notifications received while one :func:`collect_notifications` is open.

    Thread-safe: the reader threads of every interface append, the caller
    reads :attr:`notifications` once the device conversation is over. Keeps
    the first :data:`MAX_NOTIFICATIONS`; :attr:`dropped` counts the rest.
    """

    def __init__(self) -> None:
        """Start an empty log."""
        self._items: list[DeviceNotification] = []
        self._dropped = 0
        self._lock = threading.Lock()

    def add(self, notification: DeviceNotification) -> None:
        """Record one notification, or only count it once the log is full.

        Args:
            notification: The normalized notification.
        """
        with self._lock:
            if len(self._items) >= MAX_NOTIFICATIONS:
                self._dropped += 1
            else:
                self._items.append(notification)

    @property
    def notifications(self) -> tuple[DeviceNotification, ...]:
        """Every notification recorded so far, in arrival order."""
        with self._lock:
            return tuple(self._items)

    @property
    def dropped(self) -> int:
        """How many notifications arrived after the log was full, and were not kept."""
        with self._lock:
            return self._dropped


@contextmanager
def collect_notifications() -> Iterator[NotificationLog]:
    """Record every client notification any interface receives meanwhile.

    Installs the capture (see :func:`install`) when it is not yet.

    Yields:
        The log, still readable after the block ends.
    """
    install()
    log = NotificationLog()
    with _lock:
        _open_logs.append(log)
    try:
        yield log
    finally:
        with _lock:
            _open_logs.remove(log)


class PacketLog:
    """The mesh packets received while one :func:`collect_packets` is open.

    Thread-safe: the reader threads add, the caller takes.
    """

    def __init__(self) -> None:
        """Start an empty log."""
        self._queue: queue.Queue[mesh_pb2.MeshPacket] = queue.Queue(maxsize=MAX_PACKETS)
        self._dropped = 0
        self._handshakes = 0

    def add(self, packet: mesh_pb2.MeshPacket) -> None:
        """Add one packet, or only count it while the log is full.

        Args:
            packet: The packet; the log keeps it.
        """
        try:
            self._queue.put_nowait(packet)
        except queue.Full:
            self._dropped += 1

    def take(self, *, timeout: float) -> mesh_pb2.MeshPacket | None:
        """Take the oldest packet, waiting for one if there is none.

        Args:
            timeout: The most seconds to wait; ``0`` does not wait.

        Returns:
            The packet, ``None`` when none came.
        """
        try:
            return self._queue.get(block=timeout > 0, timeout=timeout)
        except queue.Empty:
            return None

    @property
    def waiting(self) -> int:
        """How many packets are there to take."""
        return self._queue.qsize()

    @property
    def dropped(self) -> int:
        """How many packets arrived while the log was full, and were not kept."""
        return self._dropped

    def add_handshake(self) -> None:
        """Count one config handshake."""
        self._handshakes += 1

    @property
    def handshakes(self) -> int:
        """How many config handshakes a device began to answer.

        The library makes a lost TCP connection again by itself and tells
        nobody, so more of them after connecting is the only trace of that.
        """
        return self._handshakes


@contextmanager
def collect_packets() -> Iterator[PacketLog]:
    """Record every mesh packet any interface receives meanwhile.

    Open it before connecting: a device delivers what it had queued as soon
    as the handshake is done. Installs the capture (see :func:`install`)
    when it is not yet.

    Yields:
        The log.
    """
    install()
    log = PacketLog()
    with _lock:
        _open_packet_logs.append(log)
    try:
        yield log
    finally:
        with _lock:
            _open_packet_logs.remove(log)


def install() -> None:
    """Wrap ``MeshInterface._handleFromRadio`` once (idempotent)."""
    from meshtastic.mesh_interface import MeshInterface

    with _lock:
        original = MeshInterface._handleFromRadio
        if getattr(original, _WRAPPED_MARKER, False):
            return

        def _handle_from_radio(self: Any, fromRadioBytes: Any) -> Any:  # noqa: N803 - library's name
            if _capture_safely(self, fromRadioBytes):
                return None
            try:
                return original(self, fromRadioBytes)
            finally:
                _note_handled(self)

        setattr(_handle_from_radio, _WRAPPED_MARKER, True)
        MeshInterface._handleFromRadio = _handle_from_radio


def _note_handled(iface: Any) -> None:
    """Tell :func:`wait_for_handshake` once the library is done with the end of the handshake."""
    done = getattr(iface, _HANDSHAKE_ATTR, None)
    if isinstance(done, threading.Event) and iface.isConnected.is_set():
        done.set()


def wait_for_handshake(iface: object, *, timeout: float) -> bool:
    """Wait until the reader thread has done what the library does once connected.

    The library says that it is connected, which lets the caller go on, and only then sends its
    first heartbeat, from the reader thread. Closing in between makes that write fail and the
    library log a traceback. An interface that never got connected is not waited for.

    Args:
        iface: The interface, about to be closed.
        timeout: The most seconds to wait.

    Returns:
        Whether there is nothing left to wait for.
    """
    done = getattr(iface, _HANDSHAKE_ATTR, None)
    if not isinstance(done, threading.Event) or not cast("Any", iface).isConnected.is_set():
        return True
    return done.wait(timeout)


def _capture_safely(iface: Any, frame: Any) -> bool:
    """Run :func:`_capture`, never letting it stop the library's own handling of the frame.

    Anything it raises (a bug in the normalization, a protobuf surprise) is
    logged and dropped: losing one notification or region map is better than
    the reader thread losing the frame, or the connection.

    Args:
        iface: The interface that received the frame.
        frame: The frame's bytes.

    Returns:
        Whether to keep the frame from the library (see :func:`_capture`).
    """
    try:
        return _capture(iface, frame)
    except Exception:
        _logger.warning("FromRadio capture failed on one frame; the library still handles it.")
        _logger.debug("FromRadio capture failure", exc_info=True)
        return False


def _capture(iface: Any, frame: Any) -> bool:
    """Keep the region map, notifications and packets out of one raw ``FromRadio`` frame.

    Never raises for a frame it cannot read: the library parses the same
    bytes next and reports a malformed frame itself.

    Args:
        iface: The interface that received the frame.
        frame: The frame's bytes.

    Returns:
        Whether to keep the frame from the library: a packet without a sender.
    """
    from google.protobuf.message import DecodeError
    from meshtastic.protobuf import mesh_pb2

    from meshprovision.provisioning.device_notices import notification_from_protobuf

    message = mesh_pb2.FromRadio()
    try:
        message.ParseFromString(bytes(frame))
    except (DecodeError, TypeError, ValueError) as exc:
        _logger.debug("FromRadio capture skipped an unreadable frame: %s", type(exc).__name__)
        return False
    variant = message.WhichOneof("payload_variant")
    if variant == "region_presets":
        preset_map = mesh_pb2.LoRaRegionPresetMap()
        preset_map.CopyFrom(message.region_presets)
        setattr(iface, REGION_PRESETS_ATTR, preset_map)
    elif variant == "clientNotification":
        notification = notification_from_protobuf(message.clientNotification)
        _logger.debug("Device notification: %s", notification.line())
        with _lock:
            logs = tuple(_open_logs)
        for log in logs:
            log.add(notification)
    elif variant == "packet":
        with _lock:
            packet_logs = tuple(_open_packet_logs)
        for packet_log in packet_logs:
            packet_log.add(message.packet)
        return not getattr(message.packet, "from")
    elif variant == "my_info":
        setattr(iface, _HANDSHAKE_ATTR, threading.Event())
        with _lock:
            packet_logs = tuple(_open_packet_logs)
        for packet_log in packet_logs:
            packet_log.add_handshake()
    return False
