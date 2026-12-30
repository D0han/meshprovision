"""Tests for meshprovision.provisioning.connection.close_interface.

Not "pure" like test_connection_select.py -- this exercises the daemon
thread + join(timeout=) machinery that bounds a hung ``iface.close()``
(see :data:`meshprovision.provisioning.connection.DEFAULT_CLOSE_TIMEOUT`
for why it exists: a confirmed reentrancy bug in meshtastic 2.7.11's
``BLEInterface``).
"""

from __future__ import annotations

import logging
import threading
import time

import pytest
from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import mesh_pb2

from meshprovision.provisioning import connection, fromradio_capture
from meshprovision.provisioning.connection import close_interface

pytestmark = pytest.mark.unit


class _ImmediateIface:
    """A fake interface whose close() returns right away."""

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _HangingIface:
    """A fake interface whose close() never returns within the test.

    Blocks on a never-set :class:`threading.Event` rather than
    ``time.sleep`` -- the root ``tests/conftest.py`` monkeypatches
    ``time.sleep`` to a no-op for every test (to keep the suite fast), which
    would make a ``time.sleep``-based fake return instantly instead of
    hanging. ``Event.wait()`` is unaffected and genuinely blocks, standing
    in for the real bug's ``write_gatt_char`` coroutine that never
    resolves at all.
    """

    def __init__(self) -> None:
        self.started = threading.Event()
        self._never = threading.Event()

    def close(self) -> None:
        self.started.set()
        self._never.wait()


class _RaisingIface:
    """A fake interface whose close() raises one of the swallowed errors."""

    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def close(self) -> None:
        raise self._exc


def test_close_interface_returns_promptly_for_a_fast_close() -> None:
    iface = _ImmediateIface()
    started = time.monotonic()

    close_interface(iface, timeout=1.0)  # type: ignore[arg-type]

    assert iface.closed is True
    assert time.monotonic() - started < 1.0


def test_close_interface_does_not_block_past_its_timeout(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A close() that hangs forever must not block the caller past `timeout`."""
    iface = _HangingIface()
    timeout = 0.1
    started = time.monotonic()

    with caplog.at_level(logging.WARNING, logger="meshprovision.provisioning.connection"):
        close_interface(iface, timeout=timeout)  # type: ignore[arg-type]

    elapsed = time.monotonic() - started
    # Generous bound: this must return close to `timeout`, not anywhere
    # near the fake's 5s hang.
    assert elapsed < 2.0
    assert iface.started.is_set()
    assert any("did not complete" in record.message for record in caplog.records)


@pytest.mark.parametrize("exc", [OSError("boom"), AttributeError("boom"), RuntimeError("boom")])
def test_close_interface_swallows_the_documented_exceptions(
    exc: BaseException, caplog: pytest.LogCaptureFixture
) -> None:
    """Matches close_interface's pre-existing contract: never re-raise these."""
    iface = _RaisingIface(exc)

    with caplog.at_level(logging.DEBUG, logger="meshprovision.provisioning.connection"):
        close_interface(iface, timeout=1.0)  # type: ignore[arg-type]

    assert any("Failed to close MeshInterface cleanly" in r.message for r in caplog.records)


class _BleakError(Exception):
    """Stands in for ``bleak.exc.BleakError``: no OSError, AttributeError or RuntimeError."""


@pytest.mark.parametrize("exc", [_BleakError("boom"), ValueError("boom")])
def test_close_interface_swallows_any_other_exception_on_its_thread(
    exc: Exception, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A BLE stack's own close() error printed a thread traceback after a run that worked."""
    escaped: list[threading.ExceptHookArgs] = []
    monkeypatch.setattr(threading, "excepthook", escaped.append)

    with caplog.at_level(logging.DEBUG, logger="meshprovision.provisioning.connection"):
        close_interface(_RaisingIface(exc), timeout=1.0)  # type: ignore[arg-type]

    assert escaped == []
    assert any("Failed to close MeshInterface cleanly" in r.message for r in caplog.records)


class _Greeting:
    """A library interface whose first heartbeat takes until the test lets it end."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, error: Exception | None = None) -> None:
        fromradio_capture.install()
        self.iface = MeshInterface(noProto=True)
        self.is_greeting = threading.Event()
        self.may_end = threading.Event()
        self.events: list[str] = []
        self.raised: list[Exception] = []

        def _heartbeat(_: MeshInterface) -> None:
            self.is_greeting.set()
            self.may_end.wait(5)
            self.events.append("greeted")
            if error is not None:
                raise error

        monkeypatch.setattr(MeshInterface, "sendHeartbeat", _heartbeat)
        monkeypatch.setattr(MeshInterface, "close", lambda _: self.events.append("closed"))
        self.reader = threading.Thread(target=self._read, daemon=True)

    def begin(self) -> None:
        """Let the device answer the config request, up to where the library greets it."""
        info = mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=0xDEADBE0A))
        self.iface._handleFromRadio(info.SerializeToString())

    def _read(self) -> None:
        self.iface.configId = 7
        self.iface._localChannels = []
        try:
            self.iface._handleFromRadio(
                mesh_pb2.FromRadio(config_complete_id=7).SerializeToString()
            )
        except Exception as exc:
            self.raised.append(exc)

    def end(self) -> None:
        """Let the greeting end, and stop the timer of the next one."""
        self.may_end.set()
        self.reader.join(5)
        if self.iface.heartbeatTimer is not None:
            self.iface.heartbeatTimer.cancel()


@pytest.mark.parametrize("error", [None, OSError("gone")])
def test_the_library_ends_its_greeting_before_the_interface_is_closed(
    monkeypatch: pytest.MonkeyPatch, error: Exception | None
) -> None:
    monkeypatch.setattr(connection, "HANDSHAKE_TIMEOUT", 5.0)
    device = _Greeting(monkeypatch, error)
    device.begin()
    device.reader.start()
    assert device.is_greeting.wait(5)
    threading.Timer(0.1, device.may_end.set).start()

    start = time.monotonic()
    close_interface(device.iface)
    took = time.monotonic() - start
    device.end()

    assert took < 2.0

    assert device.events == ["greeted", "closed"]
    assert device.raised == ([] if error is None else [error])  # as without the wait


def test_a_greeting_that_does_not_end_does_not_keep_it_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connection, "HANDSHAKE_TIMEOUT", 0.05)
    device = _Greeting(monkeypatch)
    device.begin()
    device.reader.start()
    assert device.is_greeting.wait(5)

    close_interface(device.iface)
    events = list(device.events)
    device.end()

    assert events == ["closed"]


def test_an_interface_that_never_got_connected_is_closed_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connection, "HANDSHAKE_TIMEOUT", 5.0)
    device = _Greeting(monkeypatch)
    device.begin()

    start = time.monotonic()
    close_interface(device.iface)

    assert device.events == ["closed"]
    assert time.monotonic() - start < 2.0
