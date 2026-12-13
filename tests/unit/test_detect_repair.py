"""Tests for meshprovision.provisioning.detect and meshprovision.provisioning.repair."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest
from meshtastic.protobuf import localonly_pb2, mesh_pb2

from meshprovision.crypto.redact import SecretBytes
from meshprovision.db.nodes import NodeRecord
from meshprovision.errors import DetectionError, NodeIdError, PlanConflictError
from meshprovision.nodeid import NodeId
from meshprovision.provisioning import detect, repair
from tests.unit.conftest import make_security

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# classify decision table.
# ---------------------------------------------------------------------------


def test_classify_in_database(make_live) -> None:
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(template, short_name="CUST", long_name="Custom Name")
    record = NodeRecord(node_id="deadbe01")
    detection = detect.classify(live, db_entry=record)
    assert detection.state is detect.NodeState.PROVISIONED
    assert "in_database" in detection.reasons
    assert "factory_defaults_restored" not in detection.reasons


def test_classify_in_database_factory_defaults_restored_and_no_admin_keys(make_live) -> None:
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(
        template, short_name="be01", long_name="Meshtastic be01", security=make_security(empty=True)
    )
    record = NodeRecord(node_id="deadbe01")
    detection = detect.classify(live, db_entry=record)
    assert detection.state is detect.NodeState.PROVISIONED
    assert set(detection.reasons) == {"in_database", "factory_defaults_restored", "no_admin_keys"}


def test_classify_factory(factory_live) -> None:
    detection = detect.classify(factory_live, db_entry=None)
    assert detection.state is detect.NodeState.FACTORY
    assert set(detection.reasons) == {
        "not_in_database",
        "factory_default_names",
        "no_admin_keys",
    }


def test_classify_locked_node_with_factory_names_and_no_admin_keys_is_foreign(make_live) -> None:
    """Regression test: a factory-fresh device can never report is_managed=True.

    A node not in our database, with factory-default names and no
    readable admin keys (a partial/failed key rotation, for example) but
    security.is_managed=True must never be classified FACTORY -- it is
    locked by an admin key we don't have, and mesh provision's normal
    unauthenticated writeConfig path will not work against it.
    """
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(
        template,
        short_name="be01",
        long_name="Meshtastic be01",
        security=make_security(is_managed=True),
    )
    detection = detect.classify(live, db_entry=None)
    assert detection.state is detect.NodeState.FOREIGN
    assert set(detection.reasons) == {"not_in_database", "is_managed"}


def test_classify_foreign_custom_names(make_live) -> None:
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(
        template, short_name="CUST", long_name="Custom", security=make_security(empty=True)
    )
    detection = detect.classify(live, db_entry=None)
    assert detection.state is detect.NodeState.FOREIGN
    assert set(detection.reasons) == {"not_in_database", "custom_names"}


def test_classify_foreign_admin_keys_present_with_factory_names(make_live, keypair_factory) -> None:
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(
        template,
        short_name="be01",
        long_name="Meshtastic be01",
        security=make_security(admin_keys=(keypair_factory().public,)),
    )
    detection = detect.classify(live, db_entry=None)
    assert detection.state is detect.NodeState.FOREIGN
    assert set(detection.reasons) == {"not_in_database", "admin_keys_present"}


@pytest.mark.parametrize(
    ("short_name", "long_name"),
    [("be01", "Bob's Base"), ("BOB", "Meshtastic be01")],
    ids=["custom-long-name", "custom-short-name"],
)
def test_one_custom_name_makes_an_unknown_node_foreign(
    make_live, short_name: str, long_name: str
) -> None:
    """Factory needs both names factory-default; either one custom is enough to be foreign."""
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(
        template,
        short_name=short_name,
        long_name=long_name,
        security=make_security(empty=True),
    )
    detection = detect.classify(live, db_entry=None)
    assert detection.state is detect.NodeState.FOREIGN
    assert set(detection.reasons) == {"not_in_database", "custom_names"}


def test_detection_summary_text(factory_live) -> None:
    detection = detect.classify(factory_live, db_entry=None)
    summary = detection.summary()
    assert "FACTORY" in summary
    assert factory_live.node_id.display in summary


# ---------------------------------------------------------------------------
# is_factory_short_name / is_factory_long_name.
# ---------------------------------------------------------------------------


def test_is_factory_short_name() -> None:
    node_id = NodeId.from_hex("deadbe01")
    assert detect.is_factory_short_name("", node_id) is True
    assert detect.is_factory_short_name("BE01", node_id) is True
    assert detect.is_factory_short_name("be01", node_id) is True
    assert detect.is_factory_short_name("ABCD", node_id) is True
    assert detect.is_factory_short_name("Custom", node_id) is False


def test_is_factory_long_name() -> None:
    node_id = NodeId.from_hex("deadbe01")
    assert detect.is_factory_long_name("", node_id) is True
    assert detect.is_factory_long_name("Meshtastic be01", node_id) is True
    assert detect.is_factory_long_name("Meshtastic ABCD", node_id) is True
    assert detect.is_factory_long_name("Custom Name", node_id) is False


@pytest.mark.parametrize(
    "long_name",
    ["Meshtastic Bob", "Meshtastic be01x", "Meshtastic "],
    ids=["custom-remainder", "five-character-remainder", "prefix-only"],
)
def test_a_meshtastic_prefix_alone_is_not_a_factory_long_name(long_name: str) -> None:
    assert detect.is_factory_long_name(long_name, NodeId.from_hex("deadbe01")) is False


# ---------------------------------------------------------------------------
# live_config_from_protobufs.
# ---------------------------------------------------------------------------


def test_live_config_from_protobufs_normalizes_enums_and_excludes_repeated_bytes() -> None:
    from google.protobuf.message import Message

    local_config = localonly_pb2.LocalConfig()
    local_config.device.role = 2  # ROUTER
    local_config.lora.region = 3  # EU_868
    pub = bytes(range(32))
    priv = bytes(range(64, 96))
    local_config.security.public_key = pub
    local_config.security.private_key = priv
    local_config.security.admin_key.append(bytes(range(1, 33)))

    module_config = localonly_pb2.LocalModuleConfig()
    module_config.mqtt.enabled = True

    live = detect.live_config_from_protobufs(
        local_config, module_config, node_id=NodeId.from_hex("deadbe01")
    )
    assert live.value("device", "role") == "ROUTER"
    assert live.value("lora", "region") == "EU_868"

    assert "security" not in live.sections
    assert "ipv4_config" not in live.sections["network"]

    for section_values in (*live.sections.values(), *live.module_sections.values()):
        for value in section_values.values():
            assert not isinstance(value, (bytes, bytearray, Message))

    assert priv.hex() not in repr(live)
    assert repr(priv) not in repr(live)

    assert live.module_enabled["telemetry"] is None
    assert live.module_enabled["mqtt"] is True

    assert live.security.public_key == pub
    assert live.security.private_key is not None
    assert live.security.private_key.reveal() == priv
    assert live.security.admin_keys == (bytes(range(1, 33)),)


def test_empty_admin_key_slots_are_ignored() -> None:
    """A device reports unused admin slots as empty entries; they are not keys."""
    local_config = localonly_pb2.LocalConfig()
    local_config.security.admin_key.extend([b"", bytes(range(1, 33)), b""])

    live = detect.live_config_from_protobufs(
        local_config, localonly_pb2.LocalModuleConfig(), node_id=NodeId.from_hex("deadbe01")
    )

    assert live.security.admin_keys == (bytes(range(1, 33)),)


def test_a_factory_device_with_only_empty_admin_slots_is_factory() -> None:
    local_config = localonly_pb2.LocalConfig()
    local_config.security.admin_key.extend([b"", b"", b""])
    live = detect.live_config_from_protobufs(
        local_config,
        localonly_pb2.LocalModuleConfig(),
        node_id=NodeId.from_hex("deadbe01"),
        short_name="be01",
        long_name="Meshtastic be01",
    )

    detection = detect.classify(live, db_entry=None)

    assert detection.state is detect.NodeState.FACTORY
    assert "admin_keys_present" not in detection.reasons


def test_message_fields_skips_bytes_and_repeated_fields() -> None:
    local_config = localonly_pb2.LocalConfig()
    local_config.security.public_key = bytes(range(32))
    local_config.security.private_key = bytes(range(64, 96))
    local_config.security.admin_key.append(bytes(range(1, 33)))
    local_config.security.is_managed = True

    fields = detect._message_fields(local_config.security)

    assert "private_key" not in fields
    assert "public_key" not in fields
    assert "admin_key" not in fields
    assert fields["is_managed"] is True


def test_live_config_from_protobufs_converts_packet_signature_policy_enum() -> None:
    local_config = localonly_pb2.LocalConfig()
    local_config.security.packet_signature_policy = 2  # PACKET_SIGNATURE_POLICY_STRICT
    module_config = localonly_pb2.LocalModuleConfig()

    live = detect.live_config_from_protobufs(
        local_config, module_config, node_id=NodeId.from_hex("deadbe01")
    )

    assert live.security.packet_signature_policy == "PACKET_SIGNATURE_POLICY_STRICT"


def test_live_config_from_protobufs_empty_security_keys_become_none() -> None:
    local_config = localonly_pb2.LocalConfig()
    module_config = localonly_pb2.LocalModuleConfig()
    live = detect.live_config_from_protobufs(
        local_config, module_config, node_id=NodeId.from_hex("deadbe01")
    )
    assert live.security.public_key is None
    assert live.security.has_public_key is False


def test_live_security_repr_never_leaks_raw_bytes() -> None:
    local_config = localonly_pb2.LocalConfig()
    local_config.security.public_key = bytes(range(32))
    local_config.security.admin_key.append(bytes(range(1, 33)))
    module_config = localonly_pb2.LocalModuleConfig()
    live = detect.live_config_from_protobufs(
        local_config, module_config, node_id=NodeId.from_hex("deadbe01")
    )
    text = repr(live.security)
    assert "sha256:" in text
    assert bytes(range(32)).hex() not in text


def test_live_config_repr_redacts_secret_fields() -> None:
    local_config = localonly_pb2.LocalConfig()
    local_config.network.wifi_psk = "hunter2secret"
    local_config.bluetooth.fixed_pin = 654321
    module_config = localonly_pb2.LocalModuleConfig()
    module_config.mqtt.password = "mqttpw123"  # noqa: S105 -- fixture value, not a real credential  # pragma: allowlist secret

    live = detect.live_config_from_protobufs(
        local_config, module_config, node_id=NodeId.from_hex("deadbe01")
    )
    text = repr(live)

    assert "hunter2secret" not in text
    assert "654321" not in text
    assert "mqttpw123" not in text
    assert "<redacted>" in text

    assert live.value("bluetooth", "fixed_pin") == 654321
    assert live.value("network", "wifi_psk") == "hunter2secret"
    assert live.value("mqtt", "password") == "mqttpw123"


def test_secret_fields_name_real_protobuf_fields() -> None:
    local_config = localonly_pb2.LocalConfig()
    module_config = localonly_pb2.LocalModuleConfig()

    config_field_names = {
        (section, field.name)
        for section in detect.CONFIG_SECTIONS
        for field in getattr(local_config, section).DESCRIPTOR.fields
    }
    module_field_names = {
        (section, field.name)
        for section in detect.MODULE_SECTIONS
        for field in getattr(module_config, section).DESCRIPTOR.fields
    }
    all_field_names = config_field_names | module_field_names

    for pair in detect.SECRET_FIELDS:
        assert pair in all_field_names, f"{pair} does not name a real protobuf field"


def test_live_config_kind_of_unknown_raises() -> None:
    from meshprovision.provisioning.detect import LiveConfig

    live = LiveConfig(node_id=NodeId.from_hex("deadbe01"))
    with pytest.raises(PlanConflictError):
        live.kind_of("not_a_real_section")
    assert live.kind_of("device") == "config"
    assert live.kind_of("mqtt") == "module_config"
    assert live.kind_of("default_channel") == detect.SectionKind.CHANNEL


def test_live_config_from_protobufs_default_channel_passthrough() -> None:
    from types import MappingProxyType

    local_config = localonly_pb2.LocalConfig()
    module_config = localonly_pb2.LocalModuleConfig()
    live = detect.live_config_from_protobufs(
        local_config,
        module_config,
        node_id=NodeId.from_hex("deadbe01"),
        default_channel=MappingProxyType({"position_precision": 12, "is_muted": True}),
    )
    assert dict(live.default_channel) == {"position_precision": 12, "is_muted": True}


# ---------------------------------------------------------------------------
# read_live_config with a minimal fake interface.
# ---------------------------------------------------------------------------


class _FakeNode:
    def __init__(self) -> None:
        self.localConfig = localonly_pb2.LocalConfig()
        self.moduleConfig = localonly_pb2.LocalModuleConfig()
        self.channels: list[object] = []

    def getChannelByChannelIndex(  # noqa: N802 -- real method name
        self,
        channelIndex: int,  # noqa: N803 -- real method name
    ) -> object | None:
        if 0 <= channelIndex < len(self.channels):
            return self.channels[channelIndex]
        return None


class _FakeIface:
    def __init__(self, *, my_info: bool = True, num: int = 0xDEADBE01) -> None:
        self.myInfo = SimpleNamespace(my_node_num=num) if my_info else None
        self.metadata = SimpleNamespace(hw_model="RAK4631", firmware_version="2.7.11")
        self.localNode = _FakeNode()
        self._user = {"shortName": "MT00", "longName": "Meshtastic MT00", "hwModel": "RAK4631"}
        self._info_fallback: dict[str, int] | None = None

    def getMyUser(self) -> dict[str, str]:  # noqa: N802 -- real MeshInterface method name
        return dict(self._user)

    def getMyNodeInfo(self) -> dict[str, int] | None:  # noqa: N802 -- real MeshInterface method name
        return self._info_fallback


def test_read_live_config_with_my_info() -> None:
    iface = _FakeIface()
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert live.node_id == NodeId.from_hex("deadbe01")
    assert live.short_name == "MT00"
    assert live.hw_model == "RAK4631"


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        pytest.param({"has_xeddsa": True}, True, id="signs"),
        pytest.param({"has_xeddsa": False}, False, id="build-without-xeddsa"),
        pytest.param({}, None, id="not-reported"),
    ],
)
def test_read_live_config_has_xeddsa_from_the_metadata(
    metadata: dict[str, bool], expected: bool | None
) -> None:
    iface = _FakeIface()
    iface.metadata = SimpleNamespace(hw_model="RAK4631", firmware_version="2.8.3", **metadata)

    live = detect.read_live_config(iface)  # type: ignore[arg-type]

    assert live.has_xeddsa is expected


def test_read_live_config_has_xeddsa_from_a_real_metadata_message() -> None:
    iface = _FakeIface()
    iface.metadata = mesh_pb2.DeviceMetadata(firmware_version="2.8.3", has_xeddsa=True)

    live = detect.read_live_config(iface)  # type: ignore[arg-type]

    assert live.has_xeddsa is True


def test_read_live_config_is_unmessagable_present_true() -> None:
    iface = _FakeIface()
    iface._user["isUnmessagable"] = True
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert live.is_unmessagable is True


def test_read_live_config_is_unmessagable_present_false() -> None:
    iface = _FakeIface()
    iface._user["isUnmessagable"] = False
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert live.is_unmessagable is False


def test_read_live_config_is_unmessagable_absent_is_none() -> None:
    iface = _FakeIface()
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert live.is_unmessagable is None


def test_read_live_config_is_licensed_present_true() -> None:
    iface = _FakeIface()
    iface._user["isLicensed"] = True
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert live.is_licensed is True


def test_read_live_config_is_licensed_absent_defaults_false() -> None:
    iface = _FakeIface()
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert live.is_licensed is False


def test_read_live_config_hw_model_unrecognized_preserves_raw_value() -> None:
    """An hw_model the enum table doesn't recognize must still be captured raw.

    Regression test: hw_model_raw exists specifically so a later
    unrecognized-vs-absent distinction (build_adoption_report's warning)
    is possible at all -- it must survive resolution failure, not just
    the successful case already covered by test_read_live_config_with_my_info.
    """
    iface = _FakeIface()
    iface._user["hwModel"] = "FUTURE_BOARD_9000"
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert live.hw_model == ""
    assert live.hw_model_raw == "FUTURE_BOARD_9000"


def test_read_live_config_hw_model_absent_leaves_raw_value_none() -> None:
    """A device reporting no hw_model at all must leave hw_model_raw None.

    Distinct from the unrecognized case above: None means "nothing to
    warn about," not "recognized as a known name."
    """
    iface = _FakeIface()
    iface._user["hwModel"] = ""
    iface.metadata.hw_model = None
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert live.hw_model == ""
    assert live.hw_model_raw is None


def test_read_live_config_falls_back_to_metadata_hw_model_when_user_absent() -> None:
    """No hwModel from getMyUser(), but iface.metadata.hw_model is set: must resolve from it.

    Regression guard distinct from the "absent" test above: that one
    only exercises the sub-path where metadata.hw_model is *also* None
    (hw_model_raw stays None). This exercises the actual "fall back to
    device metadata" behavior the else-branch exists for -- gutting the
    metadata->enum resolution entirely would still pass the "absent"
    test, since neither test alone pins down the successful-fallback
    case.
    """
    iface = _FakeIface()
    iface._user["hwModel"] = ""
    # iface.metadata.hw_model defaults to "RAK4631" in _FakeIface.__init__.
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert live.hw_model == "RAK4631"
    assert live.hw_model_raw == "RAK4631"


def test_read_live_config_falls_back_to_get_my_node_info() -> None:
    iface = _FakeIface(my_info=False)
    iface._info_fallback = {"num": 0xDEADBE01}
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert live.node_id == NodeId.from_hex("deadbe01")


def test_read_live_config_detection_error_when_nothing_reported() -> None:
    iface = _FakeIface(my_info=False)
    iface._info_fallback = None
    with pytest.raises(DetectionError):
        detect.read_live_config(iface)  # type: ignore[arg-type]


def test_read_live_config_default_channel_absent_is_empty() -> None:
    iface = _FakeIface()
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert dict(live.default_channel) == {}


def test_read_live_config_default_channel_primary_is_read() -> None:
    from meshtastic.protobuf import channel_pb2

    iface = _FakeIface()
    channel = channel_pb2.Channel()
    channel.index = 0
    channel.role = channel_pb2.Channel.Role.PRIMARY
    channel.settings.module_settings.position_precision = 14
    channel.settings.module_settings.is_muted = True
    iface.localNode.channels = [channel]
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert dict(live.default_channel) == {"position_precision": 14, "is_muted": True}


def test_read_live_config_default_channel_disabled_is_empty() -> None:
    from meshtastic.protobuf import channel_pb2

    iface = _FakeIface()
    channel = channel_pb2.Channel()
    channel.index = 0
    channel.role = channel_pb2.Channel.Role.DISABLED
    channel.settings.module_settings.position_precision = 14
    iface.localNode.channels = [channel]
    live = detect.read_live_config(iface)  # type: ignore[arg-type]
    assert dict(live.default_channel) == {}


def test_read_live_config_summarizes_every_channel_without_its_key() -> None:
    from meshtastic.protobuf import channel_pb2

    iface = _FakeIface()
    primary = channel_pb2.Channel(index=0, role=channel_pb2.Channel.Role.PRIMARY)
    primary.settings.psk = b"\x01"
    primary.settings.module_settings.position_precision = 13
    secondary = channel_pb2.Channel(index=1, role=channel_pb2.Channel.Role.SECONDARY)
    secondary.settings.name = "ours"
    secondary.settings.psk = bytes(range(32))
    iface.localNode.channels = [primary, secondary, channel_pb2.Channel(index=2)]

    live = detect.read_live_config(iface)  # type: ignore[arg-type]

    assert live.channels == (
        detect.LiveChannel(
            index=0, name="", default_key=True, position_precision=13, public_key=True
        ),
        detect.LiveChannel(index=1, name="ours", default_key=False, position_precision=0),
        detect.LiveChannel(index=2),
    )


def test_a_longer_key_that_starts_with_the_default_byte_is_not_the_default_key() -> None:
    from meshtastic.protobuf import channel_pb2

    iface = _FakeIface()
    primary = channel_pb2.Channel(index=0, role=channel_pb2.Channel.Role.PRIMARY)
    primary.settings.psk = b"\x01" + bytes(15)
    iface.localNode.channels = [primary]

    live = detect.read_live_config(iface)  # type: ignore[arg-type]

    assert live.channels[0].default_key is False


_DEFAULT_PSK = bytes.fromhex("d4f1bb3a20290759f0bcffabcf4e6901")


@pytest.mark.parametrize(
    ("primary_psk", "secondary_psk", "expected"),
    [
        pytest.param(b"", b"", (True, True), id="no-encryption-inherited"),
        pytest.param(bytes(range(16)), b"", (False, False), id="private-inherited"),
        pytest.param(bytes(range(16)), b"\x02", (False, True), id="short-alias"),
        pytest.param(
            bytes(range(16)), _DEFAULT_PSK[:-1] + b"\x07", (False, True), id="default-family"
        ),
        pytest.param(bytes(range(32)), bytes(range(1, 33)), (False, False), id="aes256"),
    ],
)
def test_read_live_config_tells_which_channels_anyone_can_decrypt(
    primary_psk: bytes, secondary_psk: bytes, expected: tuple[bool, bool]
) -> None:
    from meshtastic.protobuf import channel_pb2

    iface = _FakeIface()
    primary = channel_pb2.Channel(index=0, role=channel_pb2.Channel.Role.PRIMARY)
    primary.settings.psk = primary_psk
    secondary = channel_pb2.Channel(index=1, role=channel_pb2.Channel.Role.SECONDARY)
    secondary.settings.psk = secondary_psk
    iface.localNode.channels = [primary, secondary]

    live = detect.read_live_config(iface)  # type: ignore[arg-type]

    assert tuple(c.public_key for c in live.channels) == expected


# ---------------------------------------------------------------------------
# read_node_id -- parity with read_live_config(...).node_id (E3).
# ---------------------------------------------------------------------------


def test_read_node_id_matches_read_live_config_via_my_info() -> None:
    iface = _FakeIface()
    assert detect.read_node_id(iface) == detect.read_live_config(iface).node_id  # type: ignore[arg-type]
    assert detect.read_node_id(iface) == NodeId.from_hex("deadbe01")  # type: ignore[arg-type]


def test_read_node_id_matches_read_live_config_via_get_my_node_info() -> None:
    iface = _FakeIface(my_info=False)
    iface._info_fallback = {"num": 0xCAFE0002}
    assert detect.read_node_id(iface) == detect.read_live_config(iface).node_id  # type: ignore[arg-type]
    assert detect.read_node_id(iface) == NodeId.from_hex("cafe0002")  # type: ignore[arg-type]


def test_read_node_id_detection_error_when_nothing_reported() -> None:
    iface = _FakeIface(my_info=False)
    iface._info_fallback = None
    with pytest.raises(DetectionError):
        detect.read_node_id(iface)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "via_my_info",
    [
        pytest.param(True, id="my-info-out-of-range"),
        pytest.param(False, id="node-info-unparseable"),
    ],
)
def test_read_node_id_maps_an_invalid_device_node_id_to_a_detection_error(
    via_my_info: bool,
) -> None:
    """A device-reported node number that is not a node id is a detection failure, not a crash.

    ``NodeIdError`` is not a ``ValueError``, so it used to escape this
    function's own wrapper -- exit code 1 instead of 5, and an uncaught
    error out of ``apply_plan``'s reconnect identity check.
    """
    iface = _FakeIface(my_info=via_my_info, num=2**32)
    iface._info_fallback = {"num": "not-a-node"}  # type: ignore[dict-item]

    with pytest.raises(DetectionError, match="Failed to read the device's node id") as excinfo:
        detect.read_node_id(iface)  # type: ignore[arg-type]

    assert isinstance(excinfo.value.__cause__, NodeIdError)


# ---------------------------------------------------------------------------
# repair.diff_record.
# ---------------------------------------------------------------------------


def test_diff_record_empty_recorded_value_is_never_drift(make_live) -> None:
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(template, short_name="CUSTOM", long_name="Custom Name")
    record = NodeRecord(node_id="deadbe01")  # blank short/long/hw/fw/role/region defaults
    drifts = repair.diff_record(live, record)
    names = {(d.kind, d.field) for d in drifts}
    assert (repair.DriftKind.NAME, "short_name") not in names
    assert (repair.DriftKind.NAME, "long_name") not in names
    assert (repair.DriftKind.HARDWARE, "hw_model") not in names


@pytest.mark.parametrize(
    ("live_kwargs", "record_kwargs"),
    [
        pytest.param(
            {"long_name": "Custom Long Name"}, {"long_name": "Custom Long Name"}, id="long_name"
        ),
        pytest.param({"hw_model": "RAK4631"}, {"hw_model": "RAK4631"}, id="hw_model"),
        pytest.param(
            {"firmware_version": "2.7.12"}, {"firmware_version": "2.7.12"}, id="firmware_version"
        ),
        pytest.param(
            {"section_overrides": {"device": {"role": "ROUTER"}}}, {"role": "ROUTER"}, id="role"
        ),
    ],
)
def test_diff_record_recorded_value_equal_to_live_is_never_drift(
    make_live, live_kwargs, record_kwargs
) -> None:
    """An already-correct node must report no drift at all.

    Distinct from the empty-recorded case above: here the ODS *does*
    carry a value for the field and it matches the device exactly. A
    regression at one of these call sites would make `mesh provision`
    report drift on every run against a node that is already correct --
    false-positive noise on a trust-relevant feature. One case per field
    so a single regressed call site is named, not just detected.
    """
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(template, **live_kwargs)
    record = NodeRecord(node_id="deadbe01", **record_kwargs)

    assert repair.diff_record(live, record) == ()


def test_whitespace_only_name_difference_is_not_drift(make_live) -> None:
    """The database strips surrounding whitespace, so a padded live name matches its row."""
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(template, short_name="AB ", long_name=" Gateway Hill")
    record = NodeRecord(node_id="deadbe01", short_name="AB", long_name="Gateway Hill")

    assert repair.diff_record(live, record) == ()


def test_diff_record_name_hardware_firmware_role_region_drift(make_live) -> None:
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(
        template,
        short_name="NEW1",
        long_name="New Name",
        hw_model="TBEAM",
        firmware_version="2.7.12",
    )
    record = NodeRecord(
        node_id="deadbe01",
        short_name="OLD1",
        long_name="Old Name",
        hw_model="RAK4631",
        firmware_version="2.7.11",
        role="ROUTER",
        region="US",
    )
    drifts = repair.diff_record(live, record)
    by_field = {d.field: d for d in drifts}
    assert by_field["short_name"].recorded == "OLD1"
    assert by_field["short_name"].observed == "NEW1"
    assert by_field["long_name"].recorded == "Old Name"
    assert by_field["hw_model"].recorded == "RAK4631"
    assert by_field["firmware_version"].recorded == "2.7.11"
    assert by_field["role"].recorded == "ROUTER"
    assert by_field["role"].observed == "CLIENT"
    assert by_field["region"].recorded == "US"
    assert by_field["region"].observed == "EU_868"

    fields_order = [d.field for d in drifts]
    assert fields_order.index("short_name") < fields_order.index("long_name")
    assert fields_order.index("hw_model") < fields_order.index("firmware_version")
    assert fields_order.index("firmware_version") < fields_order.index("role")
    assert fields_order.index("role") < fields_order.index("region")


def test_diff_record_admin_key_rendering_with_unknown_key(make_live, keypair_factory) -> None:
    from meshprovision.config.template import load_template_text
    from meshprovision.crypto import redact

    template = load_template_text("version: 1\n")
    kp1 = keypair_factory()
    kp2 = keypair_factory()
    live = make_live(
        template,
        security=make_security(admin_keys=(kp1.public, kp2.public)),
    )
    record = NodeRecord(node_id="deadbe01", authorized_admin_keys=("ADMIN1_pub",))
    public_keys = {"ADMIN1_pub": kp1.public}
    drifts = repair.diff_record(live, record, public_keys=public_keys)
    admin_drift = next(d for d in drifts if d.kind is repair.DriftKind.ADMIN_KEYS)
    assert admin_drift.recorded == "ADMIN1_pub"
    assert f"<unknown:{redact.fingerprint(kp2.public)}>" in admin_drift.observed


def test_diff_record_aliased_admin_key_is_not_drift(make_live, keypair_factory) -> None:
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    kp = keypair_factory()
    live = make_live(template, security=make_security(admin_keys=(kp.public,)))
    record = NodeRecord(node_id="deadbe01", authorized_admin_keys=("ADMIN1_pub",))
    for public_keys in (
        {"deadbe01_pub": kp.public, "ADMIN1_pub": kp.public},
        {"ADMIN1_pub": kp.public, "deadbe01_pub": kp.public},
    ):
        drifts = repair.diff_record(live, record, public_keys=public_keys)
        assert not any(d.kind is repair.DriftKind.ADMIN_KEYS for d in drifts), public_keys


def test_diff_record_two_recorded_aliases_of_one_live_key_are_not_drift(
    make_live, keypair_factory
) -> None:
    """admin_nodes naming one key under two refs records both, but writes it once."""
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    kp = keypair_factory()
    live = make_live(template, security=make_security(admin_keys=(kp.public,)))
    record = NodeRecord(node_id="deadbe01", authorized_admin_keys=("a0cb5cc4_pub", "laptop_pub"))
    public_keys = {"a0cb5cc4_pub": kp.public, "laptop_pub": kp.public}

    drifts = repair.diff_record(live, record, public_keys=public_keys)

    assert not any(d.kind is repair.DriftKind.ADMIN_KEYS for d in drifts)


def test_diff_record_non_preferred_alias_ref_is_not_drift(make_live, keypair_factory) -> None:
    """Regression test for Round 35's weakkey-drift review, Finding 1.

    A key legitimately filed under two refs must not drift just because
    the *recorded* ref happens to lose _preferred_ref's preference
    ordering to the *other* alias -- record.authorized_admin_keys is
    written from whichever ref the template names, with no relationship
    to that ordering. test_diff_record_aliased_admin_key_is_not_drift
    (above) only ever records the preferred ref (ADMIN1_pub); this
    records the non-preferred one (deadbe01_pub, node-id-shaped) while
    the same key is also registered under a human-labeled ref that
    _preferred_ref would rank first.
    """
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    kp = keypair_factory()
    live = make_live(template, security=make_security(admin_keys=(kp.public,)))
    record = NodeRecord(node_id="deadbe01", authorized_admin_keys=("deadbe01_pub",))
    public_keys = {"deadbe01_pub": kp.public, "ADMIN1_pub": kp.public}

    drifts = repair.diff_record(live, record, public_keys=public_keys)

    assert not any(d.kind is repair.DriftKind.ADMIN_KEYS for d in drifts)


def test_diff_record_genuinely_different_admin_key_is_still_drift(
    make_live, keypair_factory
) -> None:
    """The material-based comparison must not become blind to a real difference."""
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live_kp = keypair_factory()
    recorded_kp = keypair_factory()
    live = make_live(template, security=make_security(admin_keys=(live_kp.public,)))
    record = NodeRecord(node_id="deadbe01", authorized_admin_keys=("ADMIN1_pub",))
    public_keys = {"deadbe01_pub": live_kp.public, "ADMIN1_pub": recorded_kp.public}

    drifts = repair.diff_record(live, record, public_keys=public_keys)

    assert any(d.kind is repair.DriftKind.ADMIN_KEYS for d in drifts)


def test_diff_record_dangling_admin_key_ref_is_still_drift(make_live, keypair_factory) -> None:
    """An unresolvable recorded ref must never be silently dropped from comparison."""
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(template, security=make_security(empty=True))
    record = NodeRecord(node_id="deadbe01", authorized_admin_keys=("GHOST_pub",))

    drifts = repair.diff_record(live, record, public_keys={})

    assert any(d.kind is repair.DriftKind.ADMIN_KEYS for d in drifts)


def test_diff_record_unmappable_hw_model_is_not_drift(make_live) -> None:
    """Regression test for Round 35's weakkey-drift review, Finding 2.

    live.hw_model == "" paired with hw_model_raw is not an observation --
    the device reported a model this build's enum table doesn't
    recognize -- and must not be compared against a real recorded value.
    """
    import dataclasses

    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(template, security=make_security(empty=True), hw_model="RAK4631")
    live = dataclasses.replace(live, hw_model="", hw_model_raw="FUTURE_BOARD_9000")
    record = NodeRecord(node_id="deadbe01", hw_model="RAK4631")

    drifts = repair.diff_record(live, record, public_keys={})

    assert not any(d.kind is repair.DriftKind.HARDWARE for d in drifts)


@pytest.mark.parametrize(
    ("hw_model", "hw_model_raw", "drifts"),
    [("", "FUTURE_BOARD_99", False), ("", None, True), ("TBEAM", None, True)],
    ids=["unrecognized-model-is-not-evidence", "blank-model-is-drift", "different-model-is-drift"],
)
def test_diff_record_hardware_drift_ignores_only_an_unrecognized_live_model(
    make_live, hw_model: str, hw_model_raw: str | None, drifts: bool
) -> None:
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(template, hw_model=hw_model, hw_model_raw=hw_model_raw)
    record = NodeRecord(node_id="deadbe01", hw_model="RAK4631")

    kinds = {(d.kind, d.field) for d in repair.diff_record(live, record)}

    assert ((repair.DriftKind.HARDWARE, "hw_model") in kinds) is drifts


def test_diff_record_with_no_recorded_admin_keys_reports_no_admin_key_drift(
    make_live, make_admin_key
) -> None:
    """An empty authorized_admin_keys cell is no claim about the device, like every other blank."""
    from meshprovision.config.template import load_template_text

    template = load_template_text("version: 1\n")
    live = make_live(
        template, security=make_security(admin_keys=(make_admin_key("ADMIN1").public,))
    )
    record = NodeRecord(node_id="deadbe01")

    kinds = {d.kind for d in repair.diff_record(live, record)}

    assert repair.DriftKind.ADMIN_KEYS not in kinds


def test_drift_describe() -> None:
    drift = repair.Drift(
        kind=repair.DriftKind.RADIO, field="role", recorded="CLIENT", observed="ROUTER"
    )
    assert drift.describe() == "radio.role: recorded=CLIENT, observed=ROUTER"


def test_repair_module_exposes_only_the_drift_api() -> None:
    assert set(repair.__all__) == {"Drift", "DriftKind", "diff_record"}
    for removed in ("build_repair_plan", "repair_node", "RepairReport", "reconcile_record"):
        assert not hasattr(repair, removed)


@pytest.mark.parametrize(
    ("public", "private", "real"),
    [
        (None, None, False),
        (bytes(32), bytes(32), False),
        (b"\x01" * 31, b"\x01" * 31, False),
        (b"\x01" * 32, b"\x02" * 32, True),
    ],
    ids=["none", "all_zero", "short", "real"],
)
def test_real_key_accessors_filter_like_has_key(
    public: bytes | None, private: bytes | None, real: bool
) -> None:
    """``real_*_key`` is the key exactly when ``has_*_key`` holds."""
    base = make_security(empty=True)
    security = dataclasses.replace(
        base,
        public_key=public,
        private_key=SecretBytes(private) if private is not None else None,
    )
    assert security.real_public_key == (public if real else None)
    assert security.real_private_key == (security.private_key if real else None)
