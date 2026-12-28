"""Tests for the device facts read off a connection: hardware id, region table, notifications."""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest
from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import config_pb2, mesh_pb2

from meshprovision.chipsets import CHIPSET_BY_HW_MODEL, Chipset
from meshprovision.db.nodes import NodeRecord
from meshprovision.device_id import (
    NATIVE_HW_MODELS,
    device_id_hex,
    normalize_device_id,
    same_hardware,
    trusted_device_id,
)
from meshprovision.provisioning import detect, fromradio_capture
from meshprovision.provisioning.device_notices import (
    MESSAGE_MAX_CHARS,
    more_notifications_line,
    notification_from_protobuf,
    notifications_json,
)

pytestmark = pytest.mark.unit

_REGION = config_pb2.Config.LoRaConfig.RegionCode
_PRESET = config_pb2.Config.LoRaConfig.ModemPreset
_TYPE = mesh_pb2.ClientNotification


# --- device_id text ------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param(None, "", id="none"),
        pytest.param(b"", "", id="empty"),
        pytest.param(bytes(16), "", id="all-zero-lockdown"),
        pytest.param(bytes(17), "", id="too-long"),
        pytest.param(b"\x01" * 16, "01" * 16, id="sixteen-bytes"),
        pytest.param(b"\x01" * 17, "", id="seventeen-nonzero-bytes"),
        pytest.param(b"\xaa\xbb\xcc\xdd\xee\xff" + bytes(10), "aabbccddeeff" + "00" * 10, id="mac"),
    ],
)
def test_device_id_hex(raw: bytes | None, expected: str) -> None:
    assert device_id_hex(raw) == expected


def test_normalize_device_id_lowercases_and_treats_zero_as_unknown() -> None:
    assert normalize_device_id(" AABB ") == "aabb"
    assert normalize_device_id("0000") == ""
    assert normalize_device_id("") == ""
    for bad in ("abc", "zz", "00" * 17):
        with pytest.raises(ValueError, match="device_id must be") as exc_info:
            normalize_device_id(bad)
        assert bad not in str(exc_info.value)


def test_same_hardware_is_unknown_when_either_side_is() -> None:
    assert same_hardware("", "aa") is None
    assert same_hardware("aa", "") is None
    assert same_hardware("aa", "aa") is True
    assert same_hardware("aa", "bb") is False


def test_a_native_node_s_hardware_id_is_never_trusted() -> None:
    assert trusted_device_id("0c" * 16, "PORTDUINO") == ""
    assert trusted_device_id("0c" * 16, "RAK4631") == "0c" * 16
    assert trusted_device_id("0c" * 16, "") == "0c" * 16


def test_native_hw_models_match_the_chipset_table() -> None:
    native = {name for name, chip in CHIPSET_BY_HW_MODEL.items() if chip is Chipset.NATIVE}
    assert native == NATIVE_HW_MODELS


def test_read_device_id_from_my_info() -> None:
    my_info = mesh_pb2.MyNodeInfo(my_node_num=0xA0CB5CC4, device_id=b"\x01" * 16)

    assert detect.read_device_id(SimpleNamespace(myInfo=my_info)) == "01" * 16  # type: ignore[arg-type]
    assert detect.read_device_id(SimpleNamespace(myInfo=None)) == ""  # type: ignore[arg-type]
    locked = mesh_pb2.MyNodeInfo(my_node_num=1, device_id=bytes(16))
    assert detect.read_device_id(SimpleNamespace(myInfo=locked)) == ""  # type: ignore[arg-type]


def test_read_build_env_from_my_info() -> None:
    my_info = mesh_pb2.MyNodeInfo(my_node_num=0xA0CB5CC4, pio_env="rak4631-tiny-router")

    assert detect.read_build_env(SimpleNamespace(myInfo=my_info)) == "rak4631-tiny-router"  # type: ignore[arg-type]
    for silent in (mesh_pb2.MyNodeInfo(my_node_num=1), SimpleNamespace(), None):
        assert detect.read_build_env(SimpleNamespace(myInfo=silent)) == ""  # type: ignore[arg-type]


def test_read_bootloader_version_from_metadata() -> None:
    metadata = mesh_pb2.DeviceMetadata(bootloader_version=0x020603)

    assert detect.read_bootloader_version(SimpleNamespace(metadata=metadata)) == "2.6.3"  # type: ignore[arg-type]
    for silent in (mesh_pb2.DeviceMetadata(), SimpleNamespace(), None):
        assert detect.read_bootloader_version(SimpleNamespace(metadata=silent)) == ""  # type: ignore[arg-type]


# --- region table ----------------------------------------------------------------


def _preset_map() -> mesh_pb2.LoRaRegionPresetMap:
    preset_map = mesh_pb2.LoRaRegionPresetMap()
    std = preset_map.groups.add(default_preset=_PRESET.LONG_FAST)
    std.presets.extend([_PRESET.LONG_FAST, _PRESET.MEDIUM_FAST])
    ham = preset_map.groups.add(default_preset=_PRESET.TINY_FAST, licensed_only=True)
    ham.presets.extend([_PRESET.TINY_FAST, _PRESET.TINY_SLOW])
    preset_map.region_groups.add(region=_REGION.US, group_index=0)
    preset_map.region_groups.add(region=_REGION.ITU1_2M, group_index=1)
    preset_map.region_groups.add(region=99, group_index=0)
    preset_map.region_groups.add(region=_REGION.JP, group_index=7)
    return preset_map


def test_read_region_presets_normalizes_the_captured_map() -> None:
    iface = SimpleNamespace(**{fromradio_capture.REGION_PRESETS_ATTR: _preset_map()})

    table = detect.read_region_presets(iface)  # type: ignore[arg-type]

    assert table is not None
    assert table["US"].presets == ("LONG_FAST", "MEDIUM_FAST")
    assert table["US"].default_preset == "LONG_FAST"
    assert table["ITU1_2M"].licensed_only is True
    assert table["99"].presets == ("LONG_FAST", "MEDIUM_FAST")
    assert "JP" not in table  # group index past the groups


def test_no_or_empty_map_reads_as_none() -> None:
    assert detect.read_region_presets(SimpleNamespace()) is None  # type: ignore[arg-type]
    empty_map = mesh_pb2.LoRaRegionPresetMap()
    empty = SimpleNamespace(**{fromradio_capture.REGION_PRESETS_ATTR: empty_map})
    assert detect.read_region_presets(empty) is None  # type: ignore[arg-type]


# --- capture hook ----------------------------------------------------------------


def test_the_wrapped_library_method_is_still_there_and_not_overridden() -> None:
    """Pins the hook point in the pinned library; a pin bump that moves it fails here."""
    from meshtastic.serial_interface import SerialInterface
    from meshtastic.stream_interface import StreamInterface
    from meshtastic.tcp_interface import TCPInterface

    original = inspect.unwrap(MeshInterface._handleFromRadio)
    assert list(inspect.signature(original).parameters) == ["self", "fromRadioBytes"]
    for subclass in (StreamInterface, SerialInterface, TCPInterface):
        assert "_handleFromRadio" not in vars(subclass)


@pytest.fixture
def restore_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(MeshInterface, "_handleFromRadio", MeshInterface._handleFromRadio)


def _frame(**fields: object) -> bytes:
    return mesh_pb2.FromRadio(**fields).SerializeToString()  # type: ignore[arg-type]


def test_a_raising_capture_never_stops_the_library_handling_the_frame(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """check2 #4: a bug in the notification normaliser must not cost the frame."""
    from meshprovision.provisioning import device_notices

    handled: list[bytes] = []

    def _library(self: object, fromRadioBytes: bytes) -> None:  # noqa: N803 - library's name
        handled.append(fromRadioBytes)

    def _boom(_message: object) -> object:
        raise RuntimeError("normaliser bug")

    monkeypatch.setattr(MeshInterface, "_handleFromRadio", _library)
    monkeypatch.setattr(device_notices, "notification_from_protobuf", _boom)
    fromradio_capture.install()
    frame = _frame(clientNotification=mesh_pb2.ClientNotification(message="x"))

    with fromradio_capture.collect_notifications() as log:
        MeshInterface._handleFromRadio(object(), frame)

    assert handled == [frame]
    assert log.notifications == ()
    assert "FromRadio capture failed" in caplog.text


@pytest.mark.usefixtures("restore_handler")
def test_install_is_idempotent_and_captures_through_the_library_handler() -> None:
    fromradio_capture.install()
    wrapped = MeshInterface._handleFromRadio
    fromradio_capture.install()
    assert MeshInterface._handleFromRadio is wrapped

    iface = MeshInterface(noProto=True)
    try:
        with fromradio_capture.collect_notifications() as log:
            iface._handleFromRadio(_frame(region_presets=_preset_map()))
            iface._handleFromRadio(
                _frame(
                    clientNotification=mesh_pb2.ClientNotification(
                        level=mesh_pb2.LogRecord.Level.ERROR,
                        message="Region ITU1_2M requires licensed mode",
                        type=_TYPE.LORA_REGION_REQUIRES_LICENSE,
                    )
                )
            )
            # Unreadable: left to the library, which raises on it itself.
            fromradio_capture._capture(iface, b"\xff\xff\xff")
    finally:
        iface.close()

    table = detect.read_region_presets(iface)
    assert table is not None and "US" in table
    assert [n.type for n in log.notifications] == ["LORA_REGION_REQUIRES_LICENSE"]


@pytest.mark.usefixtures("restore_handler")
def test_a_notification_outside_any_log_is_not_kept_and_logs_are_independent() -> None:
    fromradio_capture.install()
    iface = SimpleNamespace()
    notice = _frame(clientNotification=mesh_pb2.ClientNotification(message="x"))
    fromradio_capture._capture(iface, notice)
    with fromradio_capture.collect_notifications() as outer:
        with fromradio_capture.collect_notifications() as inner:
            fromradio_capture._capture(iface, notice)
        fromradio_capture._capture(iface, notice)
    assert len(inner.notifications) == 1
    assert len(outer.notifications) == 2


def test_collect_notifications_installs_the_capture_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R81 T10: without install() a fresh process collected nothing, silently."""
    handled: list[bytes] = []

    def _library(self: object, fromRadioBytes: bytes) -> None:  # noqa: N803 - library's name
        handled.append(fromRadioBytes)

    monkeypatch.setattr(MeshInterface, "_handleFromRadio", _library)
    frame = _frame(clientNotification=mesh_pb2.ClientNotification(message="x"))

    with fromradio_capture.collect_notifications() as log:
        MeshInterface._handleFromRadio(object(), frame)

    assert handled == [frame]
    assert [n.message for n in log.notifications] == ["x"]


@pytest.mark.usefixtures("restore_handler")
def test_a_log_keeps_the_first_hundred_and_counts_the_rest() -> None:
    """R81 N1: a rogue peer flooding notifications grew the log without bound."""
    notice = _frame(clientNotification=mesh_pb2.ClientNotification(message="flood"))
    cap = fromradio_capture.MAX_NOTIFICATIONS

    with fromradio_capture.collect_notifications() as log:
        for _ in range(cap + 7):
            fromradio_capture._capture(SimpleNamespace(), notice)

    assert cap == 100
    assert len(log.notifications) == cap
    assert log.dropped == 7
    assert more_notifications_line(7) == "... and 7 more device notification(s), not kept"


# --- notifications ---------------------------------------------------------------


def test_an_untyped_notification_from_older_firmware() -> None:
    notification = notification_from_protobuf(
        mesh_pb2.ClientNotification(level=mesh_pb2.LogRecord.Level.WARNING, message="hello")
    )

    assert notification.type is None
    assert notification.type_number == 0
    assert notification.line() == "untyped (WARNING): hello"


def test_an_unknown_type_is_shown_by_number() -> None:
    message = mesh_pb2.ClientNotification(message="new")
    message.type = 4321  # open enum: an unknown number round-trips

    notification = notification_from_protobuf(message)

    assert notification.type == "4321"
    assert notification.type_number == 4321
    assert notification.level == "UNSET"


def test_key_material_and_controls_never_reach_the_message() -> None:
    key = "A" * 43 + "="
    hex_key = "ab" * 32
    message = mesh_pb2.ClientNotification(
        message=f"key {key} or {hex_key}\x1b[31m" + "x" * 500,
        type=_TYPE.LOW_ENTROPY_KEY_RESTORE_REJECTED,
    )

    notification = notification_from_protobuf(message)
    document = notifications_json([notification])

    assert key not in notification.message
    assert hex_key not in notification.message
    assert "\x1b" not in notification.message
    assert len(notification.message) == MESSAGE_MAX_CHARS
    assert document == [
        {
            "type": "LOW_ENTROPY_KEY_RESTORE_REJECTED",
            "type_number": int(_TYPE.LOW_ENTROPY_KEY_RESTORE_REJECTED),
            "level": "UNSET",
            "message": notification.message,
        }
    ]


# --- R82 T8, T9, T12, T13: the edges the mutants found unpinned ----------------


def test_same_hardware_compares_every_byte() -> None:
    """T8: ids differing only in the last byte are other hardware."""
    assert same_hardware("0a" * 15 + "0b", "0a" * 16) is False


@pytest.mark.parametrize("hw_model", ["PORTDUINO", " portduino ", "Portduino", "\tPORTDUINO\n"])
def test_a_native_hw_model_is_recognised_in_any_case_and_padding(hw_model: str) -> None:
    """T9."""
    assert trusted_device_id("0c" * 16, hw_model) == ""


def test_a_region_pointing_just_past_the_groups_is_left_out() -> None:
    """T12: index == number of groups is out of range too."""
    preset_map = _preset_map()
    preset_map.region_groups.add(region=_REGION.KR, group_index=len(preset_map.groups))
    iface = SimpleNamespace(**{fromradio_capture.REGION_PRESETS_ATTR: preset_map})

    table = detect.read_region_presets(iface)  # type: ignore[arg-type]

    assert table is not None
    assert "KR" not in table


def test_a_map_whose_every_region_points_past_the_groups_reads_as_none() -> None:
    """T12: nothing usable is no map, not an empty one."""
    preset_map = mesh_pb2.LoRaRegionPresetMap()
    preset_map.groups.add(default_preset=_PRESET.LONG_FAST)
    preset_map.region_groups.add(region=_REGION.US, group_index=1)
    iface = SimpleNamespace(**{fromradio_capture.REGION_PRESETS_ATTR: preset_map})

    assert detect.read_region_presets(iface) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("length", "expected"),
    [(200, "x" * 200), (201, "x" * 199 + "…")],
    ids=["exactly-200-kept", "201-cut"],
)
def test_a_message_is_cut_only_past_two_hundred_characters(length: int, expected: str) -> None:
    """T13."""
    assert MESSAGE_MAX_CHARS == 200
    notification = notification_from_protobuf(mesh_pb2.ClientNotification(message="x" * length))

    assert notification.message == expected


def test_a_node_record_normalises_its_device_id_and_refuses_one_that_is_not_hex() -> None:
    """R82 T11."""
    assert NodeRecord(node_id="deadbe01", device_id=" AB ").device_id == "ab"
    with pytest.raises(ValueError, match="device_id must be"):
        NodeRecord(node_id="deadbe01", device_id="ZZ")
