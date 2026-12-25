"""Per-section models of the provisioning template.

One pydantic model per ``config``/``module_config`` section a template may
set (``device``, ``lora``, ``position``, ``power``, ``telemetry``,
``neighbor_info``, ``default_channel``, ``security``), plus the shared
enum-canonicalizing helper their validators use. Split out of
:mod:`meshprovision.config.template` for size; that module imports and
re-exports every model here, so callers keep importing them from there.
:class:`~meshprovision.config.template.TemplateConfig` composes them and
owns every cross-section consistency check.
"""

from __future__ import annotations

import difflib
import reprlib
from collections.abc import Mapping
from typing import Final, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from meshprovision.enums import (
    EnumTable,
    gps_mode_table,
    modem_preset_table,
    packet_signature_policy_table,
    rebroadcast_mode_table,
    region_table,
    role_table,
)
from meshprovision.errors import EnumMappingError, TemplateValidationError
from meshprovision.lora_regions import UNUSABLE_REGIONS, preset_problem

__all__ = [
    "MAX_POSITION_PRECISION",
    "NEIGHBOR_INFO_UPDATE_MIN_SECS",
    "NODE_INFO_BROADCAST_MIN_SECS",
    "ON_BATTERY_SHUTDOWN_MIN_SECS",
    "TZDEF_MAX_BYTES",
    "DefaultChannelSection",
    "DeviceSection",
    "LoraSection",
    "NeighborInfoSection",
    "PositionSection",
    "PowerSection",
    "SecuritySection",
    "TelemetrySection",
    "TemplateModel",
]

_VALUE_REPR: Final[reprlib.Repr] = reprlib.Repr()
"""Quotes a template value in an error with every part of it bounded."""
_VALUE_REPR.maxstring = 60
_VALUE_REPR.maxother = 60


def _short_repr(value: object) -> str:
    """Return ``repr(value)`` cut short, so a huge value cannot flood an error."""
    return _VALUE_REPR.repr(value)


_KEY_MATERIAL_KEYS: Final[frozenset[str]] = frozenset(
    {"private_key", "public_key", "admin_key", "adminKey"}
)

_POSITION_FIXED_KEYS: Final[frozenset[str]] = frozenset(
    {"fixed_latitude", "fixed_longitude", "fixed_altitude"}
)

NODE_INFO_BROADCAST_MIN_SECS: Final[int] = 3600
"""Firmware's ``min_node_info_broadcast_secs``: AdminModule raises a lower value to this."""

TZDEF_MAX_BYTES: Final[int] = 64
"""Longest ``device.tzdef`` the firmware accepts, in UTF-8 bytes.

Its protobuf options give ``*DeviceConfig.tzdef max_size:65`` (nanopb
counts the NUL), generated as ``char tzdef[65]`` in ``config.pb.h``.
A longer string fails to decode on the device, which drops the whole
device config write in the middle of ``mesh provision``."""

NEIGHBOR_INFO_UPDATE_MIN_SECS: Final[int] = 14400
"""Firmware's ``min_neighbor_info_broadcast_secs``: a lower value is reset to its default."""

FREQUENCY_OFFSET_MAX_MHZ: Final[float] = 1.0
"""Largest ``lora.frequency_offset`` magnitude a template may set, in MHz.

The firmware adds the offset to the channel frequency in MHz
(``RadioInterface::applyModemConfig``: ``saveFreq(freq + frequency_offset)``),
so ``2000`` meant as Hz would move the radio 2 GHz out of band. A crystal
correction is a few kHz; 1 MHz is already well outside any band's slot."""

ON_BATTERY_SHUTDOWN_MIN_SECS: Final[int] = 30
"""Firmware's minimum for a non-zero ``on_battery_shutdown_after_secs``; lower is raised."""

MAX_POSITION_PRECISION: Final[int] = 32
"""Most bits a position has (``latitude_i``/``longitude_i``): 32 means exact."""

_REPLACED_ROLE: Final[str] = "ROUTER_CLIENT"
"""The role every 2.7 and 2.8 firmware replaces with CLIENT on write (``AdminModule``).

It also makes a store-and-forward client a server as it does."""

_RELAYING_ROLES: Final[frozenset[str]] = frozenset({"ROUTER", "ROUTER_LATE", "REPEATER"})
"""The roles the firmware never lets relay nothing (``rebroadcast_mode: NONE`` becomes ``ALL``)."""

_UNSET_REGION: Final[str] = "UNSET"


def _canonicalize_enum_field(value: object, *, table: EnumTable, field: str) -> object:
    """Canonicalize a template enum field against its protobuf table.

    Shared by the ``role``/``rebroadcast_mode``/``region``/``modem_preset``/
    ``gps_mode`` validators: ``None`` passes through unchanged (these
    fields are all optional except ``role``/``region``, which have string
    defaults and are never ``None``). Any other value is resolved to its
    canonical protobuf enum name via :meth:`EnumTable.to_name`, so a
    lowercase or typo'd value either becomes the exact stored form
    ``apply_field`` and ``values_equal`` expect, or is rejected here
    instead of surfacing mid-``mesh provision``.

    Args:
        value: The raw field value, before pydantic's own type coercion.
        table: The :class:`EnumTable` to validate ``value`` against.
        field: Dotted ``"<section>.<field>"`` name, for the error.

    Returns:
        ``None``, or the canonical protobuf enum name.

    Raises:
        TemplateValidationError: If ``value`` is not ``None`` and does not
            resolve to a known name in ``table``.
    """
    if value is None:
        return None
    if not isinstance(value, int | str):
        raise TemplateValidationError(
            f"{field} must be a string or integer, got {_short_repr(value)}.",
            field=field,
        )
    try:
        return table.to_name(value)
    except EnumMappingError as exc:
        valid = [name for name in table.names() if name != "UNSET"]
        raise TemplateValidationError(
            f"{field} {_short_repr(value)} is not a known {table.name}. "
            f"Valid values: {', '.join(valid)}.",
            field=field,
            hint=_enum_hint(value, valid, field=field),
        ) from exc


_POLAND_REGION_ALIASES: Final[frozenset[str]] = frozenset({"PL", "POLAND", "POLSKA"})
"""What a Polish operator may write for ``lora.region``; the region code is ``EU_868``."""


def _enum_hint(value: int | str, valid: list[str], *, field: str) -> str | None:
    """Suggest the value meant: ``EU_868`` for Poland, else the closest valid names."""
    text = str(value).strip().upper()
    if field == "lora.region" and text in _POLAND_REGION_ALIASES:
        return (
            "Poland uses EU_868: there is no PL region code (see 'Region: EU_868, not PL' "
            "in the configuration docs, configuration.md#region-eu_868-not-pl)."
        )
    close = difflib.get_close_matches(text, valid, n=3)
    return f"Did you mean {' or '.join(close)}?" if close else None


class TemplateModel(BaseModel):
    """Base of the template and its sections: a number field refuses a boolean.

    YAML reads ``on``, ``yes`` and ``true`` as a boolean and pydantic turns
    that into 1, so ``tx_power: on`` would set the radio to 1 dBm.
    """

    @field_validator("*", mode="before")
    @classmethod
    def _refuse_bool_for_a_number(cls, value: object, info: ValidationInfo) -> object:
        """Refuse a boolean given for an ``int`` or ``float`` field.

        Args:
            value: The raw field value.
            info: Names the field being validated.

        Returns:
            ``value`` unchanged.

        Raises:
            ValueError: If ``value`` is a boolean and the field a number.
        """
        if not isinstance(value, bool) or info.field_name is None:
            return value
        annotation = cls.model_fields[info.field_name].annotation
        accepted = get_args(annotation) or (annotation,)
        if int in accepted or float in accepted:
            raise ValueError(
                "Input should be a number, not true or false "
                "(YAML reads on, off, yes and no as true or false)"
            )
        return value


class DeviceSection(TemplateModel):
    """``config.device`` fields applied at provisioning time.

    Field names and types are drawn from the installed
    ``meshtastic.protobuf.config_pb2.Config.DeviceConfig`` message.

    Attributes:
        role: Device role name, validated and canonicalized against
            :func:`meshprovision.enums.role_table`.
        rebroadcast_mode: Rebroadcast mode name, validated and
            canonicalized against
            :func:`meshprovision.enums.rebroadcast_mode_table`.
        node_info_broadcast_secs: Node-info broadcast interval, seconds; at
            least 3600 (the firmware raises anything lower, so it could
            never be verified).
        button_gpio: GPIO pin number for the user button, when overridden.
        buzzer_gpio: GPIO pin number for the buzzer, when overridden.
        double_tap_as_button_press: Whether an accelerometer double-tap
            counts as a button press.
        disable_triple_click: Whether the triple-click gesture is disabled.
        led_heartbeat_disabled: Whether the heartbeat LED is disabled.
        tzdef: POSIX timezone definition string.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str = "CLIENT"
    rebroadcast_mode: str | None = None
    node_info_broadcast_secs: int | None = Field(default=None, ge=NODE_INFO_BROADCAST_MIN_SECS)
    button_gpio: int | None = Field(default=None, ge=0)
    buzzer_gpio: int | None = Field(default=None, ge=0)
    double_tap_as_button_press: bool | None = None
    disable_triple_click: bool | None = None
    led_heartbeat_disabled: bool | None = None
    tzdef: str | None = None

    @field_validator("role", mode="before")
    @classmethod
    def _canonicalize_role(cls, value: object) -> object:
        """Canonicalize ``role`` against :func:`~meshprovision.enums.role_table`.

        Args:
            value: The raw field value.

        Returns:
            The canonical protobuf enum name.

        Raises:
            TemplateValidationError: If the role is one the firmware
                replaces on write (``ROUTER_CLIENT``), which could never be
                verified.
        """
        role = _canonicalize_enum_field(value, table=role_table(), field="device.role")
        if role == _REPLACED_ROLE:
            raise TemplateValidationError(
                f"device.role {role} is deprecated: the firmware stores CLIENT in its place, "
                "and turns store_forward.is_server on when store and forward is enabled.",
                field="device.role",
                hint="Use CLIENT, or ROUTER for a node that relays for others.",
            )
        return role

    @field_validator("rebroadcast_mode", mode="before")
    @classmethod
    def _canonicalize_rebroadcast_mode(cls, value: object) -> object:
        """Canonicalize ``rebroadcast_mode`` against its enum table.

        Args:
            value: The raw field value.

        Returns:
            ``None``, or the canonical protobuf enum name.
        """
        return _canonicalize_enum_field(
            value, table=rebroadcast_mode_table(), field="device.rebroadcast_mode"
        )

    @field_validator("tzdef", mode="after")
    @classmethod
    def _check_tzdef_length(cls, value: str | None) -> str | None:
        """Refuse a ``tzdef`` longer than :data:`TZDEF_MAX_BYTES` UTF-8 bytes.

        Args:
            value: The parsed field value.

        Returns:
            The value, unchanged.

        Raises:
            TemplateValidationError: If it is longer than the firmware
                field holds.
        """
        if value is not None:
            size = len(value.encode("utf-8"))
            if size > TZDEF_MAX_BYTES:
                raise TemplateValidationError(
                    f"device.tzdef is {size} bytes; the firmware holds at most "
                    f"{TZDEF_MAX_BYTES} (UTF-8).",
                    field="device.tzdef",
                    hint="Use a shorter POSIX TZ string, such as CET-1CEST,M3.5.0,M10.5.0/3.",
                )
        return value

    @model_validator(mode="after")
    def _reject_silent_router(self) -> DeviceSection:
        """Refuse ``rebroadcast_mode: NONE`` for a relaying role.

        The firmware stores ``ALL`` in its place (``AdminModule`` set_config
        device: for ``ROUTER`` at 2.7.2 through 2.8.3, ``ROUTER_LATE`` from
        2.7.20, ``REPEATER`` on every firmware that still keeps that role,
        up to 2.7.10), so the write could never be verified.

        Returns:
            This section, unchanged.

        Raises:
            TemplateValidationError: If ``role`` is ``ROUTER``,
                ``ROUTER_LATE`` or ``REPEATER`` and ``rebroadcast_mode`` is
                ``NONE``.
        """
        if self.rebroadcast_mode == "NONE" and self.role in _RELAYING_ROLES:
            raise TemplateValidationError(
                f"device.rebroadcast_mode NONE is not allowed with role {self.role}: the "
                "firmware relays ALL for it.",
                field="device.rebroadcast_mode",
                hint="Leave rebroadcast_mode out, or pick another mode or role.",
            )
        return self


class LoraSection(TemplateModel):
    """``config.lora`` fields applied at provisioning time.

    Field names and types are drawn from the installed
    ``meshtastic.protobuf.config_pb2.Config.LoRaConfig`` message.

    Attributes:
        region: LoRa region name, validated and canonicalized against
            :func:`meshprovision.enums.region_table`. Defaults to
            ``"EU_868"`` -- the Meshtastic ``RegionCode`` covering Poland;
            there is no ``"PL"`` region code in the protobuf.
        use_preset: Whether ``modem_preset`` governs the radio parameters
            (as opposed to manual bandwidth/spread-factor/coding-rate).
        modem_preset: Modem preset name, when ``use_preset`` is true.
            Validated and canonicalized against
            :func:`meshprovision.enums.modem_preset_table`.
        hop_limit: Maximum mesh hop count, 0-7.
        tx_enabled: Whether the radio is allowed to transmit.
        tx_power: Transmit power override, in dBm, when set.
        channel_num: LoRa channel number override, when set.
        frequency_offset: Frequency offset, in MHz (added to the channel
            frequency), when set; at most :data:`FREQUENCY_OFFSET_MAX_MHZ` either way.
        override_duty_cycle: Whether the regional duty-cycle limit is
            overridden.
        sx126x_rx_boosted_gain: Whether SX126x boosted RX gain is enabled.
        ignore_mqtt: Whether MQTT-originated packets are ignored on this
            radio.
        config_ok_to_mqtt: Whether the operator has consented to this
            node's traffic being relayed to MQTT.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    region: str = "EU_868"
    use_preset: bool = True
    modem_preset: str | None = "LONG_FAST"
    hop_limit: int = Field(default=3, ge=0, le=7)
    tx_enabled: bool = True
    tx_power: int | None = Field(default=None, ge=0, le=36)
    channel_num: int | None = Field(default=None, ge=0)
    frequency_offset: float | None = None
    override_duty_cycle: bool = False
    sx126x_rx_boosted_gain: bool | None = None
    ignore_mqtt: bool | None = None
    config_ok_to_mqtt: bool | None = None

    @field_validator("frequency_offset")
    @classmethod
    def _bound_frequency_offset(cls, value: float | None) -> float | None:
        """Refuse an offset that is surely not MHz (see :data:`FREQUENCY_OFFSET_MAX_MHZ`).

        Args:
            value: The validated field value.

        Returns:
            ``value`` unchanged.

        Raises:
            ValueError: If ``value`` is NaN or its magnitude exceeds the bound.
        """
        if value is not None and not -FREQUENCY_OFFSET_MAX_MHZ <= value <= FREQUENCY_OFFSET_MAX_MHZ:
            raise ValueError(
                f"Input should be an offset in MHz between -{FREQUENCY_OFFSET_MAX_MHZ:g} and "
                f"{FREQUENCY_OFFSET_MAX_MHZ:g} (the firmware adds it to the frequency in MHz; "
                "2 kHz is 0.002)"
            )
        return value

    @field_validator("region", mode="before")
    @classmethod
    def _canonicalize_region(cls, value: object) -> object:
        """Canonicalize ``region`` against :func:`~meshprovision.enums.region_table`.

        Args:
            value: The raw field value.

        Returns:
            The canonical protobuf enum name.

        Raises:
            TemplateValidationError: If the region is ``UNSET``, or one no
                firmware has a frequency plan for
                (:data:`~meshprovision.lora_regions.UNUSABLE_REGIONS`).
        """
        region = _canonicalize_enum_field(value, table=region_table(), field="lora.region")
        if region == _UNSET_REGION:
            raise TemplateValidationError(
                "lora.region UNSET switches the radio's transmitter off (the firmware sets "
                "tx_enabled false when a region is unset).",
                field="lora.region",
                hint="Set the node's region, for example EU_868.",
            )
        reason = UNUSABLE_REGIONS.get(str(region))
        if reason is not None:
            raise TemplateValidationError(
                f"lora.region {region} {reason}.",
                field="lora.region",
                hint="Set the node's region, for example EU_868.",
            )
        return region

    @field_validator("modem_preset", mode="before")
    @classmethod
    def _canonicalize_modem_preset(cls, value: object) -> object:
        """Canonicalize ``modem_preset`` against its enum table.

        Args:
            value: The raw field value.

        Returns:
            ``None``, or the canonical protobuf enum name.
        """
        return _canonicalize_enum_field(
            value, table=modem_preset_table(), field="lora.modem_preset"
        )

    @model_validator(mode="after")
    def _reject_preset_the_region_does_not_run(self) -> LoraSection:
        """Refuse a ``modem_preset`` the firmware would not run in ``region``.

        The node would run another preset, or switch region, while the
        template asks for this one, so the write could never be verified
        (see :func:`~meshprovision.lora_regions.preset_problem`). Without
        ``use_preset`` the firmware ignores the preset.

        Returns:
            This section, unchanged.

        Raises:
            TemplateValidationError: If ``use_preset`` is true and the
                preset is one ``region`` does not run.
        """
        if not self.use_preset or self.modem_preset is None:
            return self
        problem = preset_problem(self.region, self.modem_preset)
        if problem is not None:
            raise TemplateValidationError(
                f"lora.modem_preset {self.modem_preset} {problem}.",
                field="lora.modem_preset",
                hint=f"Pick a preset that region {self.region} runs.",
            )
        return self


class PositionSection(TemplateModel):
    """``config.position`` fields applied at provisioning time.

    Field names and types are drawn from the installed
    ``meshtastic.protobuf.config_pb2.Config.PositionConfig`` message.

    ``fixed_latitude``/``fixed_longitude``/``fixed_altitude`` are not
    accepted here: meshprovision never applies them (they are not
    ``PositionConfig`` fields, and would need the device's separate
    fixed-position API), so a template that sets any of the three is
    rejected outright rather than silently doing nothing. Set them with
    the ``meshtastic`` CLI's own ``--setlat``/``--setlon``/``--setalt``
    instead.

    Attributes:
        position_broadcast_secs: Position broadcast interval, seconds.
        position_broadcast_smart_enabled: Whether smart (distance/time
            gated) position broadcasting is enabled.
        fixed_position: Whether this node's position is fixed rather than
            GPS-tracked. ``None`` (omitted) leaves the device's own
            setting alone, so a position fixed with ``--setlat`` stays
            fixed across ``mesh provision`` runs.
        gps_update_interval: GPS fix update interval, seconds.
        position_flags: Bitmask of which position fields to include in
            broadcasts.
        broadcast_smart_minimum_distance: Minimum movement, meters, before
            a smart broadcast fires.
        broadcast_smart_minimum_interval_secs: Minimum time between smart
            broadcasts, seconds.
        gps_mode: GPS mode name (enabled/disabled/not-present), validated
            and canonicalized against
            :func:`meshprovision.enums.gps_mode_table`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    position_broadcast_secs: int | None = Field(default=None, ge=0)
    position_broadcast_smart_enabled: bool | None = None
    fixed_position: bool | None = None
    gps_update_interval: int | None = Field(default=None, ge=0)
    position_flags: int | None = Field(default=None, ge=0)
    broadcast_smart_minimum_distance: int | None = Field(default=None, ge=0)
    broadcast_smart_minimum_interval_secs: int | None = Field(default=None, ge=0)
    gps_mode: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_fixed_position_fields(cls, data: object) -> object:
        """Refuse a template that sets the unapplied fixed-position fields.

        Args:
            data: The raw input to this section, before field validation.

        Returns:
            ``data`` unchanged, when it contains none of the three keys.

        Raises:
            TemplateValidationError: If ``data`` is a mapping containing
                ``fixed_latitude``, ``fixed_longitude``, or
                ``fixed_altitude``.
        """
        if isinstance(data, Mapping):
            for key in _POSITION_FIXED_KEYS:
                if key in data:
                    raise TemplateValidationError(
                        f"position.{key} is not applied by meshprovision.",
                        field="position.fixed_latitude",
                        hint=(
                            "not applied by meshprovision; set with `meshtastic "
                            "--setlat/--setlon/--setalt` and remove from the template"
                        ),
                    )
        return data

    @field_validator("gps_mode", mode="before")
    @classmethod
    def _canonicalize_gps_mode(cls, value: object) -> object:
        """Canonicalize ``gps_mode`` against its enum table.

        Args:
            value: The raw field value.

        Returns:
            ``None``, or the canonical protobuf enum name.
        """
        return _canonicalize_enum_field(value, table=gps_mode_table(), field="position.gps_mode")


class PowerSection(TemplateModel):
    """``config.power`` fields applied at provisioning time.

    Field names and types are drawn from the installed
    ``meshtastic.protobuf.config_pb2.Config.PowerConfig`` message.

    Attributes:
        is_power_saving: Whether the device sleeps aggressively between
            radio activity.
        on_battery_shutdown_after_secs: Seconds on battery power before
            automatic shutdown; 0 (disabled) or at least 30 (the firmware
            raises 1-29 to 30, so it could never be verified).
        adc_multiplier_override: Battery-voltage ADC multiplier override.
        wait_bluetooth_secs: Seconds to keep Bluetooth active after boot.
        sds_secs: Super-deep-sleep duration, seconds.
        ls_secs: Light-sleep duration, seconds.
        min_wake_secs: Minimum time to stay awake after a wake event,
            seconds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_power_saving: bool | None = None
    on_battery_shutdown_after_secs: int | None = Field(default=None, ge=0)
    adc_multiplier_override: float | None = None
    wait_bluetooth_secs: int | None = Field(default=None, ge=0)
    sds_secs: int | None = Field(default=None, ge=0)
    ls_secs: int | None = Field(default=None, ge=0)
    min_wake_secs: int | None = Field(default=None, ge=0)

    @field_validator("on_battery_shutdown_after_secs")
    @classmethod
    def _reject_sub_minimum_shutdown(cls, value: int | None) -> int | None:
        """Refuse a non-zero shutdown delay the firmware would raise.

        Args:
            value: The validated field value.

        Returns:
            ``value`` unchanged.

        Raises:
            ValueError: If ``value`` is between 1 and 29.
        """
        if value is not None and 0 < value < ON_BATTERY_SHUTDOWN_MIN_SECS:
            raise ValueError(
                f"Input should be 0 (disabled) or at least {ON_BATTERY_SHUTDOWN_MIN_SECS}"
            )
        return value


class TelemetrySection(TemplateModel):
    """``ModuleConfig.telemetry`` fields applied at provisioning time.

    Field names and types are drawn from the installed
    ``meshtastic.protobuf.module_config_pb2.ModuleConfig.TelemetryConfig``
    message.

    Attributes:
        device_telemetry_enabled: Whether device-metrics telemetry is
            collected at all.
        device_update_interval: Device-metrics telemetry interval,
            seconds.
        environment_measurement_enabled: Whether an environment sensor is
            read and reported.
        environment_update_interval: Environment telemetry interval,
            seconds.
        environment_screen_enabled: Whether environment readings appear
            on the device screen.
        environment_display_fahrenheit: Whether the screen shows
            temperature in Fahrenheit rather than Celsius.
        air_quality_enabled: Whether an air-quality sensor is read and
            reported.
        air_quality_interval: Air-quality telemetry interval, seconds.
        air_quality_screen_enabled: Whether air-quality readings appear
            on the device screen.
        power_measurement_enabled: Whether a power/INA sensor is read and
            reported.
        power_update_interval: Power telemetry interval, seconds.
        power_screen_enabled: Whether power readings appear on the device
            screen.
        health_measurement_enabled: Whether a health sensor is read and
            reported.
        health_update_interval: Health telemetry interval, seconds.
        health_screen_enabled: Whether health readings appear on the
            device screen.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    device_telemetry_enabled: bool | None = None
    device_update_interval: int | None = Field(default=None, ge=0)
    environment_measurement_enabled: bool | None = None
    environment_update_interval: int | None = Field(default=None, ge=0)
    environment_screen_enabled: bool | None = None
    environment_display_fahrenheit: bool | None = None
    air_quality_enabled: bool | None = None
    air_quality_interval: int | None = Field(default=None, ge=0)
    air_quality_screen_enabled: bool | None = None
    power_measurement_enabled: bool | None = None
    power_update_interval: int | None = Field(default=None, ge=0)
    power_screen_enabled: bool | None = None
    health_measurement_enabled: bool | None = None
    health_update_interval: int | None = Field(default=None, ge=0)
    health_screen_enabled: bool | None = None


class NeighborInfoSection(TemplateModel):
    """``ModuleConfig.neighbor_info`` fields applied at provisioning time.

    Attributes:
        enabled: Whether the neighbor-info module is active. Supersedes
            listing ``"neighbor_info"`` in ``enabled_options``/
            ``disabled_options`` -- see ``TemplateConfig``'s consistency check.
        update_interval: Neighbor-info broadcast interval, seconds; at
            least 14400 (the firmware resets anything lower to its 21600
            default).
        transmit_over_lora: Whether neighbor info is transmitted over LoRa.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool | None = None
    update_interval: int | None = Field(default=None, ge=NEIGHBOR_INFO_UPDATE_MIN_SECS)
    transmit_over_lora: bool | None = None


class DefaultChannelSection(TemplateModel):
    """The primary (index-0) channel's ``ModuleSettings`` fields.

    Scoped to channel index 0 only -- meshprovision has no secondary-channel
    provisioning story. Deliberately not part of config/module-config: a
    device's channels live in a separate protobuf container
    (``iface.localNode.channels``), written through a different admin
    message (``AdminMessage.set_channel`` via ``Node.writeChannel``), never
    ``writeConfig``.

    Attributes:
        position_precision: Position precision shared in this channel's
            broadcasts, in bits, 0-32 (0 disables position sharing on this
            channel, 32 shares it exactly).
        is_muted: Whether this channel's notifications are silenced (the
            node's alerts and screen wake on firmware 2.7+, client apps
            only on 2.6). What the node receives or relays is unchanged.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    position_precision: int | None = Field(default=None, ge=0, le=MAX_POSITION_PRECISION)
    is_muted: bool | None = None


class SecuritySection(TemplateModel):
    """``config.security`` fields applied at provisioning time.

    Field names and types are drawn from the installed
    ``meshtastic.protobuf.config_pb2.Config.SecurityConfig`` message.
    Deliberately excludes ``private_key``/``public_key``/``admin_key``:
    key material never appears in a template file (enforced by
    :meth:`_reject_key_material`). Also omits a ``bluetooth_logging_enabled``
    field some secondary documentation mentions -- no such field exists
    in the installed protobuf, so it was dropped rather than guessed.

    Attributes:
        is_managed: Whether this node is locked into admin-managed mode.
            Requires 1-3 ``admin_nodes`` (enforced below) and, at
            provisioning time, an explicit ``--allow-lockdown`` plus a
            clean weak-key audit.
        admin_channel_enabled: Whether the legacy admin channel is
            active. Must stay ``False`` -- meshprovision never uses it.
        serial_enabled: Whether the serial console/API is enabled.
        debug_log_api_enabled: Whether verbose debug logging is exposed
            over the API.
        packet_signature_policy: Firmware 2.8's XEdDSA packet-signing
            policy name, validated and canonicalized against
            :func:`meshprovision.enums.packet_signature_policy_table`.
            ``None`` means leave the device's current value untouched.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_managed: bool = False
    admin_channel_enabled: bool = False
    serial_enabled: bool | None = None
    debug_log_api_enabled: bool | None = None
    packet_signature_policy: str | None = None

    @field_validator("packet_signature_policy", mode="before")
    @classmethod
    def _canonicalize_packet_signature_policy(cls, value: object) -> object:
        """Canonicalize ``packet_signature_policy`` against its enum table.

        Args:
            value: The raw field value.

        Returns:
            ``None``, or the canonical protobuf enum name.
        """
        return _canonicalize_enum_field(
            value,
            table=packet_signature_policy_table(),
            field="security.packet_signature_policy",
        )

    @model_validator(mode="before")
    @classmethod
    def _reject_key_material(cls, data: object) -> object:
        """Refuse a template that embeds raw key material.

        Args:
            data: The raw input to this section, before field validation.

        Returns:
            ``data`` unchanged, when it contains no key-material keys.

        Raises:
            TemplateValidationError: If ``data`` is a mapping containing
                ``private_key``, ``public_key``, ``admin_key``, or
                ``adminKey``.
        """
        if isinstance(data, Mapping):
            for key in _KEY_MATERIAL_KEYS:
                if key in data:
                    raise TemplateValidationError(
                        "Key material must never appear in the template.",
                        field=f"security.{key}",
                        hint=(
                            "Admin keys are derived from `admin_nodes` and resolved "
                            "from the Keys sheet; per-node keys are generated by "
                            "`mesh provision`."
                        ),
                    )
        return data
