"""The non-fatal finding type shared by the plan modules.

Its own module so that :mod:`meshprovision.provisioning.plan` and
:mod:`meshprovision.provisioning.plan_admin_keys` can both construct one
without importing each other -- ``plan.py`` imports ``plan_admin_keys``,
so the reverse edge would be a cycle. Deliberately dependency-free: this
module imports nothing but :mod:`dataclasses` and :mod:`enum`.

Re-exported from :mod:`meshprovision.provisioning.plan`, which remains
the documented import site for it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = ["PlanWarning", "PlanWarningCode"]


class PlanWarningCode(StrEnum):
    """Machine-readable :attr:`PlanWarning.code` values.

    A closed, enumerated vocabulary -- the same StrEnum-over-bare-str
    precedent applied elsewhere in this project (:class:`~meshprovision
    .db.verify.DbProblemKind`, :class:`~meshprovision.crypto.weakkeys
    .WeakKeyCheck`, :class:`~meshprovision.provisioning.plan_render
    .PlanLineKind`). ``PlanWarning.code`` was the one holdout still using
    a bare ``str`` with the allowed values merely listed in prose --
    which is exactly how one real code (``live_admin_key_revoked``) went
    undocumented for a time despite being constructed in production.
    """

    NAME_TRUNCATION_RISK = "name_truncation_risk"
    REGION_CHANGE_REBOOTS = "region_change_reboots"
    UNKNOWN_MODULE = "unknown_module"
    MODULE_HAS_NO_ENABLED_FIELD = "module_has_no_enabled_field"
    DEVICE_KEY_DIFFERS_FROM_DB = "device_key_differs_from_db"
    LOCKDOWN_NOT_AUTHORIZED = "lockdown_not_authorized"
    FOREIGN_NODE = "foreign_node"
    NAME_MATCHES_ACTIVE_ROW = "name_matches_active_row"
    RESOLVED_ADMIN_KEY_FORCED = "resolved_admin_key_forced"
    RESOLVED_ADMIN_KEY_REJECTED = "resolved_admin_key_rejected"
    LIVE_ADMIN_KEY_REVOKED = "live_admin_key_revoked"
    LIVE_ADMIN_KEY_REJECTED = "live_admin_key_rejected"
    DUPLICATE_ADMIN_KEY_REF = "duplicate_admin_key_ref"
    PENDING_KEY_RECOVERED = "pending_key_recovered"
    DEFAULT_CHANNEL_REBOOT_UNKNOWN = "default_channel_reboot_unknown"
    FIELD_UNSUPPORTED_BY_FIRMWARE = "field_unsupported_by_firmware"
    PRIMARY_CHANNEL_UNAVAILABLE = "primary_channel_unavailable"
    NODE_ID_CHANGES = "node_id_changes"
    INTERVAL_RAISED_AT_BOOT = "interval_raised_at_boot"
    SERIAL_API_DISABLED = "serial_api_disabled"
    REGION_CHANGE_SETS_IGNORE_MQTT = "region_change_sets_ignore_mqtt"
    ROLE_DEFAULTS_REWRITE = "role_defaults_rewrite"
    POSITION_PRECISION_CAPPED = "position_precision_capped"
    KNOWN_ONLY_IGNORES_CLIENT = "known_only_ignores_client"
    TX_POWER_LIMITED_BY_REGION = "tx_power_limited_by_region"
    PEERS_KEEP_OLD_KEY = "peers_keep_old_key"
    CHANNEL_NUM_WRAPS = "channel_num_wraps"
    PRIMARY_NAME_MOVES_SLOT = "primary_name_moves_slot"
    BLE_PIN_UNUSABLE = "ble_pin_unusable"
    STALE_CHANNEL_NUM = "stale_channel_num"
    DEVICE_ID_CHANGED = "device_id_changed"
    REGION_TABLE_MISMATCH = "region_table_mismatch"
    MESH_KEY_ELSEWHERE = "mesh_key_elsewhere"


@dataclass(frozen=True, slots=True)
class PlanWarning:
    """A non-fatal finding surfaced while building a :class:`ChangePlan`.

    Attributes:
        code: Machine-readable code, see :class:`PlanWarningCode`.
        message: Human-readable description of the finding.
        section: Name of the associated config/module-config section,
            when known.
        field: Name of the associated field, when known.
    """

    code: PlanWarningCode
    message: str
    section: str | None = None
    field: str | None = None

    def to_json_dict(self) -> dict[str, object]:
        """Render this warning as a JSON-safe dict.

        Returns:
            A mapping covering every field.
        """
        return {
            "code": self.code,
            "message": self.message,
            "section": self.section,
            "field": self.field,
        }
