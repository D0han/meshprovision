"""Tests for meshprovision.provisioning.discovery.

Covers both the pure parts (TCP target parsing, hostname validation, serial
port enumeration) and the BLE scan path, which is exercised by monkeypatching
``bleak.BleakScanner.discover`` at its call site.
"""

from __future__ import annotations

import builtins
from dataclasses import dataclass
from typing import Any

import bleak
import pytest
from bleak.exc import BleakError

from meshprovision.errors import ConnectionBackendError, UnsupportedTransportError
from meshprovision.provisioning import discovery
from meshprovision.provisioning.discovery import (
    BleDeviceInfo,
    SerialPortInfo,
    TcpTarget,
    discover_ble_devices,
    discover_serial_ports,
    is_valid_hostname,
    parse_tcp_target,
    validate_tcp_host,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# parse_tcp_target.
# ---------------------------------------------------------------------------


def test_parse_tcp_target_bare_host() -> None:
    target = parse_tcp_target("host")
    assert target.host == "host"
    assert target.port == discovery.DEFAULT_TCP_PORT


def test_parse_tcp_target_host_and_port() -> None:
    target = parse_tcp_target("host:1234")
    assert target.host == "host"
    assert target.port == 1234


def test_parse_tcp_target_ipv4() -> None:
    target = parse_tcp_target("192.168.1.50")
    assert target.host == "192.168.1.50"


def test_parse_tcp_target_bracketed_ipv6_with_port() -> None:
    target = parse_tcp_target("[::1]:4403")
    assert target.host == "::1"
    assert target.port == 4403


def test_parse_tcp_target_bare_ipv6() -> None:
    target = parse_tcp_target("::1")
    assert target.host == "::1"
    assert target.port == discovery.DEFAULT_TCP_PORT


@pytest.mark.parametrize("value", ["host:notaport", "host:99999", "host:0"])
def test_parse_tcp_target_invalid_port_raises(value: str) -> None:
    with pytest.raises(ConnectionBackendError):
        parse_tcp_target(value)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("h:\u00b2", "Invalid TCP port"),
        ("[::1]junk:5", "unexpected trailing text"),
    ],
    ids=["superscript-digit-port", "text-after-bracket"],
)
def test_parse_tcp_target_rejects_a_non_ascii_port_and_trailing_text(
    value: str, message: str
) -> None:
    """Round 75 T9: "²".isdigit() is true, and int() of it raises a bare ValueError."""
    with pytest.raises(ConnectionBackendError, match=message):
        parse_tcp_target(value)


def test_parse_tcp_target_empty_host_raises() -> None:
    with pytest.raises(ConnectionBackendError):
        parse_tcp_target("")


def test_parse_tcp_target_invalid_hostname_raises() -> None:
    with pytest.raises(ConnectionBackendError):
        parse_tcp_target("not a valid host!!")


# ---------------------------------------------------------------------------
# is_valid_hostname / validate_tcp_host.
# ---------------------------------------------------------------------------


def test_is_valid_hostname_valid_labels() -> None:
    assert is_valid_hostname("example.com") is True
    assert is_valid_hostname("a-b.c") is True


def test_is_valid_hostname_64_char_label_invalid() -> None:
    label = "a" * 64
    assert is_valid_hostname(label) is False


def test_is_valid_hostname_63_char_label_valid() -> None:
    label = "a" * 63
    assert is_valid_hostname(label) is True


def test_is_valid_hostname_254_char_name_invalid() -> None:
    name = ".".join(["a" * 50] * 5)
    assert len(name) > 253
    assert is_valid_hostname(name) is False


def test_is_valid_hostname_trailing_dot() -> None:
    assert is_valid_hostname("example.com.") is True


@pytest.mark.parametrize(
    "value",
    [
        "a\n.b",
        "host\n.example",
        "ab\n",
        "1.2.3.256",
        "123",
        "1.2.3",
        "127.1",
        "1.2.3.4.",
        "host.42",
    ],
    ids=[
        "newline-in-first-label",
        "newline-before-dot",
        "trailing-newline",
        "ipv4-octet-out-of-range",
        "all-digits",
        "three-octets",
        "ipv4-shorthand",
        "ipv4-trailing-dot",
        "numeric-tld",
    ],
)
def test_is_valid_hostname_rejects_newlines_and_numeric_names(value: str) -> None:
    """Each label must match in full, and the last label (the TLD) cannot be all digits."""
    assert is_valid_hostname(value) is False


@pytest.mark.parametrize(
    "value", ["a.b", "host-1.example.", "localhost", "1host.example", "10.example", "node.1a"]
)
def test_is_valid_hostname_accepts_digits_outside_the_last_label(value: str) -> None:
    assert is_valid_hostname(value) is True


@pytest.mark.parametrize("value", ["1.2.3.256", "1.2.3.256:4403", "123", "[1.2.3.256]"])
def test_parse_tcp_target_rejects_a_mistyped_ipv4_address(value: str) -> None:
    with pytest.raises(ConnectionBackendError, match="not a valid hostname or IP address"):
        parse_tcp_target(value)


def test_validate_tcp_host_bracketed_ipv6() -> None:
    assert validate_tcp_host("[::1]") == "::1"


def test_validate_tcp_host_invalid_raises() -> None:
    with pytest.raises(ConnectionBackendError):
        validate_tcp_host("not a host!!")


# ---------------------------------------------------------------------------
# Value objects.
# ---------------------------------------------------------------------------


def test_serial_port_info_properties() -> None:
    info = SerialPortInfo(device="/dev/ttyUSB0", description="CP2102", vid=0x10C4, pid=0xEA60)
    assert info.vid_pid == "10c4:ea60"
    assert info.vendor == "Silicon Labs CP210x"
    assert info.is_likely_meshtastic is True
    assert "/dev/ttyUSB0" in info.summary()
    assert "10c4:ea60" in info.summary()

    unknown = SerialPortInfo(device="/dev/ttyUSB1", vid=0xFFFF, pid=0x0001)
    assert unknown.vendor is None
    assert unknown.is_likely_meshtastic is False

    no_vid = SerialPortInfo(device="/dev/ttyUSB2")
    assert no_vid.vid_pid is None
    assert no_vid.summary() == "/dev/ttyUSB2"


def test_ble_device_info_summary() -> None:
    info = BleDeviceInfo(address="AA:BB:CC:DD:EE:FF", name="Meshtastic_1234", rssi=-63)
    summary = info.summary()
    assert "AA:BB:CC:DD:EE:FF" in summary
    assert "Meshtastic_1234" in summary
    assert "-63" in summary

    unknown = BleDeviceInfo(address="11:22:33:44:55:66")
    assert "(unknown)" in unknown.summary()


def test_tcp_target_str() -> None:
    assert str(TcpTarget("192.168.1.50", 4403)) == "192.168.1.50:4403"
    assert str(TcpTarget("::1", 4403)) == "[::1]:4403"


# ---------------------------------------------------------------------------
# discover_serial_ports, with pyserial.tools.list_ports.comports monkeypatched.
# ---------------------------------------------------------------------------


@dataclass
class _FakeListPortInfo:
    device: str
    description: str | None = "n/a"
    vid: int | None = None
    pid: int | None = None
    manufacturer: str | None = None
    product: str | None = None
    serial_number: str | None = None


def test_discover_serial_ports_excludes_debug_probes_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    excluded_vid = next(iter(discovery.EXCLUDED_VIDS))
    fake_ports = [
        _FakeListPortInfo(device="/dev/ttyACM0", vid=excluded_vid, pid=1),
        _FakeListPortInfo(device="/dev/ttyUSB0", vid=0x239A, pid=2),
    ]
    monkeypatch.setattr(discovery.list_ports, "comports", lambda: fake_ports)

    result = discover_serial_ports()
    devices = {info.device for info in result}
    assert "/dev/ttyACM0" not in devices
    assert "/dev/ttyUSB0" in devices


def test_discover_serial_ports_none_vid_never_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_ports = [_FakeListPortInfo(device="/dev/ttyS0", vid=None, pid=None)]
    monkeypatch.setattr(discovery.list_ports, "comports", lambda: fake_ports)

    result = discover_serial_ports()
    assert any(info.device == "/dev/ttyS0" for info in result)


def test_discover_serial_ports_sorts_likely_first_then_alphabetical(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_ports = [
        _FakeListPortInfo(device="/dev/ttyZZZ", vid=None),
        _FakeListPortInfo(device="/dev/ttyAAA", vid=0x239A),
        _FakeListPortInfo(device="/dev/ttyBBB", vid=0x303A),
    ]
    monkeypatch.setattr(discovery.list_ports, "comports", lambda: fake_ports)

    result = discover_serial_ports()
    assert [info.device for info in result] == ["/dev/ttyAAA", "/dev/ttyBBB", "/dev/ttyZZZ"]


def test_discover_serial_ports_oserror_raises_connection_backend_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise() -> None:
        raise OSError("boom")

    monkeypatch.setattr(discovery.list_ports, "comports", _raise)
    with pytest.raises(ConnectionBackendError):
        discover_serial_ports()


# ---------------------------------------------------------------------------
# discover_ble_devices, with bleak.BleakScanner.discover monkeypatched.
# ---------------------------------------------------------------------------


@dataclass
class _FakeBleDevice:
    address: str
    name: str | None = None


@dataclass
class _FakeAdv:
    rssi: int | None = None
    local_name: str | None = None
    service_uuids: tuple[str, ...] = (discovery.MESHTASTIC_BLE_SERVICE_UUID,)


def _fake_discover_returning(
    devices: list[tuple[_FakeBleDevice, _FakeAdv]],
    captured: dict[str, Any] | None = None,
) -> Any:
    async def _fake_discover(*, timeout: float, **kwargs: Any) -> dict[str, Any]:
        if captured is not None:
            captured["timeout"] = timeout
            captured.update(kwargs)
        return {device.address: (device, adv) for device, adv in devices}

    return _fake_discover


def test_discover_ble_devices_sorts_by_strongest_signal_then_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    devices = [
        (_FakeBleDevice("BB:BB:BB:BB:BB:BB"), _FakeAdv(rssi=-40)),
        (_FakeBleDevice("11:11:11:11:11:11"), _FakeAdv(rssi=-90)),
        (_FakeBleDevice("AA:AA:AA:AA:AA:AA"), _FakeAdv(rssi=-40)),
    ]
    monkeypatch.setattr(bleak.BleakScanner, "discover", _fake_discover_returning(devices))

    result = discover_ble_devices()

    assert [d.address for d in result] == [
        "AA:AA:AA:AA:AA:AA",
        "BB:BB:BB:BB:BB:BB",
        "11:11:11:11:11:11",
    ]


def test_discover_ble_devices_sorts_unknown_rssi_last(monkeypatch: pytest.MonkeyPatch) -> None:
    devices = [
        (_FakeBleDevice("AA:AA:AA:AA:AA:AA"), _FakeAdv(rssi=None)),
        (_FakeBleDevice("BB:BB:BB:BB:BB:BB"), _FakeAdv(rssi=-120)),
    ]
    monkeypatch.setattr(bleak.BleakScanner, "discover", _fake_discover_returning(devices))

    result = discover_ble_devices()

    assert [d.address for d in result] == ["BB:BB:BB:BB:BB:BB", "AA:AA:AA:AA:AA:AA"]


def test_discover_ble_devices_passes_the_timeout_through(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(bleak.BleakScanner, "discover", _fake_discover_returning([], captured))

    discover_ble_devices(timeout=2.5)
    assert captured["timeout"] == 2.5

    captured.clear()
    discover_ble_devices()
    assert captured["timeout"] == discovery.DEFAULT_BLE_SCAN_TIMEOUT


@pytest.mark.parametrize(
    "exc",
    [TimeoutError("t"), OSError("no adapter"), RuntimeError("loop"), BleakError("nope")],
)
def test_discover_ble_devices_wraps_scan_failures_as_connection_backend_error(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    async def _fake_discover(*, timeout: float, **kwargs: Any) -> dict[str, Any]:
        raise exc

    monkeypatch.setattr(bleak.BleakScanner, "discover", _fake_discover)

    with pytest.raises(ConnectionBackendError) as excinfo:
        discover_ble_devices()
    assert excinfo.value.transport == "ble"


def test_discover_ble_devices_filters_by_service_uuid_case_insensitively(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    matching = _FakeBleDevice("AA:AA:AA:AA:AA:AA")
    other = _FakeBleDevice("BB:BB:BB:BB:BB:BB")
    devices = [
        (matching, _FakeAdv(service_uuids=(discovery.MESHTASTIC_BLE_SERVICE_UUID.upper(),))),
        (other, _FakeAdv(service_uuids=("12345678-0000-0000-0000-000000000000",))),
    ]
    monkeypatch.setattr(bleak.BleakScanner, "discover", _fake_discover_returning(devices))

    result = discover_ble_devices()

    assert [d.address for d in result] == ["AA:AA:AA:AA:AA:AA"]


def test_discover_ble_devices_raises_unsupported_transport_when_bleak_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_import = builtins.__import__

    def _fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "bleak":
            raise ImportError("simulated missing bleak")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fake_import)

    with pytest.raises(UnsupportedTransportError) as excinfo:
        discover_ble_devices()
    assert excinfo.value.transport == "ble"
    assert excinfo.value.hint == discovery.BLE_UNAVAILABLE_HINT


def test_the_ble_hint_names_the_package_not_the_no_op_extra() -> None:
    # The [ble] extra installs nothing meshtastic does not already pull in.
    assert "pip install bleak" in discovery.BLE_UNAVAILABLE_HINT
    assert "[ble]" not in discovery.BLE_UNAVAILABLE_HINT
