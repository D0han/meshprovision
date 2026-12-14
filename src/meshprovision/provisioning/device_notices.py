"""Client notifications a device sent during a run, normalized for reporting.

Firmware sends a ``ClientNotification`` when it refuses or changes part
of a write (for example ``LORA_REGION_REQUIRES_LICENSE``,
``LOW_ENTROPY_KEY_RESTORE_REJECTED``, ``MANAGED_MODE_REQUIRES_ADMIN_KEY``,
``ROUTER_REBROADCAST_NONE_REJECTED``, ``PUBLIC_CHANNEL_POSITION_PRECISION_REDUCED``,
``LICENSED_IDENTITY_WILL_CHANGE``). Every notification carries its
``type`` from firmware 2.8.3 (51ac6ea7b); older firmware sends none, which
reads as ``UNSET`` (no type) here, and a type this build's protobufs do
not name is kept as its number. Captured by
:mod:`~meshprovision.provisioning.fromradio_capture`; the payload
variants (key-verification numbers, the duplicated or low-entropy key)
are never read, and the text is scrubbed of anything key-shaped and of
terminal controls before it is kept.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from meshprovision.crypto.redact import scrub_text
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "MESSAGE_MAX_CHARS",
    "DeviceNotification",
    "more_notifications_line",
    "notification_from_protobuf",
    "notifications_json",
]

MESSAGE_MAX_CHARS: Final[int] = 200
"""Longest message text kept (the firmware's own buffer is 400 bytes)."""


@dataclass(frozen=True, slots=True)
class DeviceNotification:
    """One client notification, without key material.

    Attributes:
        type_number: The raw ``ClientNotification.type`` (0 when unset,
            as on firmware before 2.8.3).
        type: Its enum name, the number as text when this build's
            protobufs do not name it, or ``None`` when unset.
        level: The ``LogRecord.Level`` name (``"ERROR"``, ``"WARNING"``,
            ...), or the number as text when unknown.
        message: The firmware's text, scrubbed and cut to
            :data:`MESSAGE_MAX_CHARS`.
    """

    type_number: int
    type: str | None
    level: str
    message: str

    def line(self) -> str:
        """Render one operator-facing line.

        Returns:
            For example ``"LORA_REGION_REQUIRES_LICENSE (ERROR): Region
            ITU1_2M requires licensed mode"``.
        """
        label = self.type if self.type is not None else "untyped"
        return f"{label} ({self.level}): {self.message}"

    def to_json_dict(self) -> dict[str, object]:
        """Render as a JSON-safe dict (keys ``type``, ``type_number``, ``level``, ``message``).

        Returns:
            The dict.
        """
        return {
            "type": self.type,
            "type_number": self.type_number,
            "level": self.level,
            "message": self.message,
        }


def _enum_label(message: Any, field: str) -> str | None:
    """Name an enum field's value, the number as text when unknown, ``None`` when 0."""
    number = int(getattr(message, field, 0))
    if number == 0:
        return None
    descriptor = message.DESCRIPTOR.fields_by_name.get(field)
    value = descriptor.enum_type.values_by_number.get(number) if descriptor is not None else None
    return value.name if value is not None else str(number)


def _clean(text: str) -> str:
    """Scrub key-shaped text and terminal controls, then cut to :data:`MESSAGE_MAX_CHARS`."""
    cleaned = terminal_safe(scrub_text(text))
    if len(cleaned) <= MESSAGE_MAX_CHARS:
        return cleaned
    return cleaned[: MESSAGE_MAX_CHARS - 1] + "…"


def notification_from_protobuf(message: Any) -> DeviceNotification:
    """Normalize one ``mesh_pb2.ClientNotification``.

    Args:
        message: The protobuf message.

    Returns:
        The notification. A field the message lacks (older protobufs)
        reads as unset.
    """
    has_type = "type" in message.DESCRIPTOR.fields_by_name
    return DeviceNotification(
        type_number=int(message.type) if has_type else 0,
        type=_enum_label(message, "type") if has_type else None,
        level=_enum_label(message, "level") or "UNSET",
        message=_clean(str(message.message)),
    )


def notifications_json(notifications: Sequence[DeviceNotification]) -> list[dict[str, object]]:
    """Render a run's notifications for ``--json`` (key ``device_notifications``).

    Args:
        notifications: The notifications, in arrival order.

    Returns:
        One dict per notification.
    """
    return [notification.to_json_dict() for notification in notifications]


def more_notifications_line(dropped: int) -> str:
    """Say how many notifications a full log did not keep.

    Args:
        dropped: How many (see
            :attr:`~meshprovision.provisioning.fromradio_capture.NotificationLog.dropped`).

    Returns:
        For example ``"... and 12 more device notification(s), not kept"``.
    """
    return f"... and {dropped} more device notification(s), not kept"
