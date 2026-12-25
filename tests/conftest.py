"""Shared root conftest for both the unit and e2e test layers.

Two things happen here that MUST happen before anything else:

1. ``time.sleep`` is stubbed at IMPORT TIME, before any ``meshprovision``
   import. Three places in the source capture ``time.sleep`` as a
   *default argument value* at their own import time:
   ``apply.apply_plan(..., sleep=time.sleep)``,
   ``apply_session.ReconnectingSession.sleep`` (a slots-dataclass field default),
   and ``cache.http.CachedHTTPClient.__init__(..., sleep=time.sleep)``.
   A default argument is evaluated once, when the enclosing ``def``/
   dataclass runs -- so monkeypatching ``time.sleep`` from a fixture, at
   test time, is too late for those three call sites; a real
   ``apply_plan`` retry loop would then really sleep for several seconds
   per test. pytest imports ``tests/conftest.py`` before any test module
   or ``tests/*/conftest.py``, so stubbing here, before the first
   ``meshprovision`` import anywhere in the run, is what actually
   prevents that.
2. An autouse fixture also monkeypatches ``time.sleep`` for every test,
   covering the few call sites (``cli/status.py``'s ``--watch`` loop)
   that resolve ``time.sleep`` at *call* time rather than import time. It
   allows :data:`MAX_STUBBED_SLEEPS` calls per test: with nothing really
   sleeping, a retry loop that lost its limit would otherwise spin for
   ever instead of failing its test.

The autouse ``_isolated_cwd_and_env`` fixture additionally chdirs every
test into a fresh ``tmp_path`` and strips every ``MESHPROVISION_*``
environment variable, which is what keeps
``meshprovision.db.ods.OdsDatabase.save()``'s backup (which resolves a
``backups/`` directory next to the database file -- see
``meshprovision.db.backups.backup_dir_for``) and
``meshprovision.config.settings.load_settings()``'s upward ``.env``
search from ever touching this repository's real files, and what keeps a
developer's shell environment from leaking into a test run. It also
stubs ``os.fsync`` to a no-op: every database write flushes its file and
directory to disk (see ``meshprovision.db.fs_primitives.fsync_file``),
which on a real disk would add tens of seconds across the suite; the
tests of that flushing install their own recorder over the stub.

The autouse ``_isolated_logging_state`` fixture undoes the global logging
setup a CLI invocation leaves behind (``configure_logging`` replaces the
root logger's handlers with one on the invocation's own stream, and sets
the root, third-party library and structlog configuration), so no test
inherits a handler on a closed ``CliRunner`` stream or another test's
log levels.
"""

from __future__ import annotations

import time

time.sleep = lambda *_a, **_k: None

import contextlib  # noqa: E402
import errno  # noqa: E402
import io  # noqa: E402
import itertools  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import zipfile  # noqa: E402
from collections.abc import Callable, Iterator, Mapping  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import TYPE_CHECKING, Any, Final  # noqa: E402

import pytest  # noqa: E402
import structlog  # noqa: E402
import yaml  # noqa: E402
from meshtastic.protobuf import admin_pb2, mesh_pb2  # noqa: E402

from meshprovision.cli.logging_setup import _LIBRARY_STAGES  # noqa: E402
from meshprovision.crypto.keys import KeyPair, generate_keypair  # noqa: E402
from meshprovision.db import ods_write  # noqa: E402
from meshprovision.db.ods import OdsDatabase  # noqa: E402

if TYPE_CHECKING:
    from meshtastic.node import Node

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
"""Absolute path to the repository root (the parent of ``tests/``)."""

EXAMPLE_TEMPLATE: Final[Path] = (
    REPO_ROOT / "src" / "meshprovision" / "examples" / "template.example.yaml"
)
"""Path to the shipped, read-only example provisioning template."""

TEST_CONTACT: Final[str] = "d0hanzibi+meshprovision-dev@gmail.com"
"""The project's development contact address, as ``MESHPROVISION_CONTACT``.

Not a reserved example address: mesh refuses those (lorastats.pl bans IP
addresses that send a dummy contact), and if a test ever did reach the
network, the request would carry a contact that reaches the developers."""

MAX_STUBBED_SLEEPS: Final[int] = 1_000_000
"""How often one test may call the stubbed ``time.sleep`` (a few seconds of spinning).

A contended lock polls against the real clock with it, up to some hundred
thousand times a second."""

#: ``COLUMNS`` for CLI test runs. Rich hard-wraps stderr at this width (a path
#: longer than it is split mid-word), so it must exceed any message embedding a
#: pytest ``tmp_path``, whose length varies with ``--basetemp``.
WIDE_TERMINAL_COLUMNS: Final[str] = "100000"

BASE64_KEY_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{43}=(?![A-Za-z0-9+/=])"
)
"""Matches a bare 44-char base64 blob ending in one ``=`` (an encoded 32-byte key).

The one pattern every secret-leak assertion shares, so a leak check can
never be weakened in one test module while the others stay strict.
"""

SIX_DIGIT_RE: Final[re.Pattern[str]] = re.compile(r"(?<![\da-fA-F])\d{6}(?![\da-fA-F])")
"""Matches a bare 6-digit run (a BLE PIN candidate).

Excludes a digit run adjacent to a hex letter (not just another digit),
so an 8-char ``sha256:`` fingerprint digest -- non-secret, deliberately
printed -- is never mistaken for a PIN just because 6 of its 8
hex characters happen to be ASCII digits.
"""

LORASTATS_NODES_PAGE: Final[str] = """<!DOCTYPE html>
<html lang="pl"><head><title>Nodes</title>
<link rel="alternate" href="/Nodes/Linked">
<script>document.write('<a href="/Nodes/Scripted">x</a>');</script>
</head><body>
<nav>
  <a href="/Nodes">Warszawa</a>
  <a href="/Nodes/Warszawa/Client">Client</a> <a href="/Nodes/Warszawa/Router">Router</a>
  <a href="/Nodes/ShortFast">Krak&oacute;w, Katowice</a> <a href="/Nodes/ShortFast/RouterLate">R</a>
  <a href="/Nodes/Zach%C3%B3d">Wroc&#322;aw</a> <a href="/Nodes/Zach%C3%B3d/Tracker">T</a>
  <a href="/Nodes/Zacho%CC%81d">NFD spelling of the same region</a>
  <a href="/Nodes/Gda%C5%84sk">Gda&#324;sk</a> <a href="/Nodes/Rzesz%C3%B3w">Rzesz&oacute;w</a>
  <A HREF="/Nodes/Szczecin">Szczecin</A> <a href="/Nodes/Lublin">Lublin</a>
  <a href="https://lorastats.pl/Nodes/Bydgoszcz">Bydgoszcz</a>
  <a href="/Nodes/Wsch%C3%B3d">Bia&#322;a Podlaska</a> <a href="/Nodes/Kielce">Kielce</a>
  <a href="/Nodes/Kielce/ClientMute">duplicate</a>
</nav>
<ul class="poi">
  <a href="/Nodes?poi=Krak%C3%B3w">Krak&oacute;w</a> <a href="/Nodes/Lublin?poi=Pu%C5%82awy">x</a>
</ul>
<footer>
  <a href="/Regions">Regions</a> <a href="/API">API</a> <a name="top">no href</a>
  <a href="/Nodes/Client">a role page is no region</a> <a href="/Nodes/Zach%C3%B3d/Unknown">x</a>
  <a href="/Nodes/../../etc/passwd">x</a> <a href="/Nodes/..">x</a> <a href="/Nodes/a%2Fb">x</a>
  <a href="/Nodes/%FF%FE">x</a> <a href="/Nodes/%00">x</a> <a href="/Nodes/Gda%C5%84sk#top">x</a>
  <!-- pragma: allowlist nextline secret -->
  <a href="/Nodes/RegionNameThatIsFarTooLongToBeOneBecauseItGoesOnAndOnPastSixtyFourChars">x</a>
  <a href="https://example.com/Nodes/Elsewhere">x</a> <a href="http://lorastats.pl/Nodes/Plain">x</a>
  <a href="javascript:alert(1)">x</a> <a href="mailto:x@example.invalid">x</a>
  <a href="/nodes/lowercase">x</a> <a href="Nodes/Relative">x</a>
  <p>PAGE-TEXT-NEVER-LOGGED</p>
</footer>
</body></html>
"""
"""A stand-in for lorastats.pl's server-rendered ``/Nodes`` page, modelled on its
regional navigation (region links, role links, ``?poi=`` locality links) plus
junk and hostile links that must all be ignored."""

LORASTATS_NODES_PAGE_REGIONS: Final[tuple[str, ...]] = (
    "Warszawa",
    "ShortFast",
    "Zachód",
    "Gdańsk",
    "Rzeszów",
    "Szczecin",
    "Lublin",
    "Bydgoszcz",
    "Wschód",
    "Kielce",
)
"""The regions :data:`LORASTATS_NODES_PAGE` names, in first-seen order."""


@pytest.fixture(autouse=True)
def _isolated_cwd_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate every test's working directory, environment, ``time.sleep`` and ``os.fsync``.

    ``HOME`` and ``XDG_CACHE_HOME`` point into ``tmp_path`` too, so a code
    path that falls back to the platform cache or home directory never
    touches the developer's own.

    Args:
        tmp_path: Pytest's per-test temporary directory.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    for name in list(os.environ):
        if name.startswith("MESHPROVISION_"):
            monkeypatch.delenv(name, raising=False)
    sleeps = itertools.count(1)

    def _bounded_sleep(*_a: object, **_k: object) -> None:
        if next(sleeps) > MAX_STUBBED_SLEEPS:
            pytest.fail(f"slept over {MAX_STUBBED_SLEEPS} times: a loop that never gives up?")

    monkeypatch.setattr(time, "sleep", _bounded_sleep)
    monkeypatch.setattr(os, "fsync", lambda *_a, **_k: None)


def _is_pytest_handler(handler: logging.Handler) -> bool:
    """Tell whether ``handler`` is one of pytest's own log-capture handlers.

    Args:
        handler: A handler attached to the root logger.

    Returns:
        ``True`` for a handler defined in a ``_pytest`` module.
    """
    return type(handler).__module__.startswith("_pytest.")


@contextlib.contextmanager
def preserved_logging_state() -> Iterator[None]:
    """Undo every piece of global logging state ``configure_logging`` changes.

    That is: the root logger's handlers and level, the third-party
    library loggers' levels (:data:`_LIBRARY_STAGES`), and the structlog
    configuration. Pytest's own capture handlers are left to pytest,
    which adds and removes them per test phase, so ``caplog`` and log
    reporting keep working.

    Yields:
        ``None``, once, with the guarded block running in between.
    """
    root = logging.getLogger()
    saved_handlers = [h for h in root.handlers if not _is_pytest_handler(h)]
    saved_root_level = root.level
    library_names = [name for stage in _LIBRARY_STAGES for name in stage]
    saved_library_levels = {name: logging.getLogger(name).level for name in library_names}
    was_configured = structlog.is_configured()
    saved_structlog = structlog.get_config()
    try:
        yield
    finally:
        for handler in list(root.handlers):
            if not _is_pytest_handler(handler) and handler not in saved_handlers:
                root.removeHandler(handler)
        for handler in saved_handlers:
            if handler not in root.handlers:
                root.addHandler(handler)
        root.setLevel(saved_root_level)
        for name, level in saved_library_levels.items():
            logging.getLogger(name).setLevel(level)
        if was_configured:
            structlog.configure(**saved_structlog)
        else:
            structlog.reset_defaults()


@pytest.fixture(autouse=True)
def _isolated_logging_state() -> Iterator[None]:
    """Keep a CLI invocation's logging setup from leaking into later tests.

    Yields:
        ``None``, once, with the test running in between.
    """
    with preserved_logging_state():
        yield


@pytest.fixture
def repo_root() -> Path:
    """Return the repository root.

    Returns:
        :data:`REPO_ROOT`.
    """
    return REPO_ROOT


@pytest.fixture
def cli_env(tmp_path: Path) -> dict[str, str]:
    """Build a fresh CLI environment mapping for ``CliRunner.invoke(..., env=...)``.

    Args:
        tmp_path: Pytest's per-test temporary directory.

    Returns:
        A new, mutable ``dict`` a caller may freely add to.
    """
    return {
        "MESHPROVISION_CONTACT": TEST_CONTACT,
        "MESHPROVISION_CACHE_DIR": str(tmp_path / "cache"),
        "MESHPROVISION_LOG_LEVEL": "WARNING",
        "COLUMNS": WIDE_TERMINAL_COLUMNS,
        "NO_COLOR": "1",
    }


def _merge_one_level(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Merge ``overrides`` into ``base``, one level deep for nested dicts.

    Args:
        base: The base mapping (mutated and returned).
        overrides: Keys/values to apply on top of ``base``.

    Returns:
        ``base``, with ``overrides`` applied.
    """
    for key, value in overrides.items():
        existing = base.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            existing.update(value)
        else:
            base[key] = value
    return base


@pytest.fixture
def write_template(tmp_path: Path) -> Callable[..., Path]:
    """Return a factory that writes a customized copy of the example template.

    Args:
        tmp_path: Pytest's per-test temporary directory.

    Returns:
        A callable ``write_template(*, path=None, **overrides) -> Path``.
    """

    def _write(*, path: Path | None = None, **overrides: Any) -> Path:
        """Write a template YAML file, merged one level deep over the example.

        Args:
            path: Where to write the file. Defaults to
                ``tmp_path / "template.yaml"``.
            **overrides: Top-level fields to replace or merge.

        Returns:
            The path the template was written to.
        """
        data = yaml.safe_load(EXAMPLE_TEMPLATE.read_text(encoding="utf-8"))
        data = _merge_one_level(dict(data), overrides)
        target = path if path is not None else tmp_path / "template.yaml"
        target.write_text(yaml.safe_dump(data), encoding="utf-8")
        return target

    return _write


@pytest.fixture
def empty_ods(tmp_path: Path) -> Path:
    """Write a brand-new, empty ODS database and return its path.

    Args:
        tmp_path: Pytest's per-test temporary directory.

    Returns:
        Path to the created ``nodes_db.ods`` file.
    """
    path = tmp_path / "nodes_db.ods"
    ods_write.create_empty(path)
    return path


def new_database(path: Path) -> OdsDatabase:
    """Write a brand-new, empty ODS database and open a loaded session over it.

    Args:
        path: Path to create the ``.ods`` file at.

    Returns:
        The loaded :class:`~meshprovision.db.ods.OdsDatabase`.
    """
    ods_write.create_empty(path)
    db = OdsDatabase(path)
    db.load(force=True)
    return db


def rezip_ods(data: bytes, changes: Mapping[str, bytes | None]) -> bytes:
    """Rebuild an ``.ods`` zip with some members replaced or dropped.

    Simulates damage done to a database file outside meshprovision, built
    from the real writer's output at test time so no damaged binary (or
    the key material in it) is ever committed.

    Args:
        data: The original file's bytes.
        changes: Member name -> its new bytes, or ``None`` to drop it.
            Every other member is copied unchanged, in its original order.

    Returns:
        The rebuilt file's bytes.
    """
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            if info.filename not in changes:
                target.writestr(info, source.read(info.filename))
            elif (replacement := changes[info.filename]) is not None:
                target.writestr(info, replacement)
    return out.getvalue()


@pytest.fixture
def keypair() -> KeyPair:
    """Generate one fresh X25519 keypair.

    Returns:
        A new :class:`~meshprovision.crypto.keys.KeyPair`.
    """
    return generate_keypair()


@pytest.fixture
def keypair_factory() -> Callable[[], KeyPair]:
    """Return a factory that generates a fresh X25519 keypair on each call.

    Returns:
        A callable taking no arguments and returning a new
        :class:`~meshprovision.crypto.keys.KeyPair` each time.
    """
    return generate_keypair


_DEVICE_IO_ERRORS: Final[tuple[str, ...]] = (
    "runtime",
    "oserror",
    "system_exit",
    "mesh_interface",
    "ble",
    "bleak",
    "serial",
)
"""Every device I/O exception id :func:`device_io_error` is parametrized over.

One list drives both the connect-time and write-time parametrizations
(``test_connection_select.py`` and ``test_apply.py``), so adding a type
here covers connect *and* write in one place -- the drift guard for the
bug this fixture regression-tests (a BLE write failure used to escape
every handler because ``device_write.DEVICE_EXCEPTIONS`` never learned about
``BLEInterface.BLEError``).
"""


@pytest.fixture(params=_DEVICE_IO_ERRORS)
def device_io_error(request: pytest.FixtureRequest) -> Callable[[], BaseException]:
    """Return a factory for one exception type a real device read/write can raise.

    Args:
        request: Pytest's fixture request, carrying the parametrized id.

    Returns:
        A zero-argument callable that builds a fresh instance of the
        exception type named by ``request.param``.
    """
    exc_id: str = request.param

    def _runtime() -> BaseException:
        return RuntimeError("simulated device write failure")

    def _oserror() -> BaseException:
        return OSError(errno.EIO, "simulated device I/O failure")

    def _system_exit() -> BaseException:
        return SystemExit(1)

    def _mesh_interface() -> BaseException:
        from meshtastic.mesh_interface import MeshInterface

        return MeshInterface.MeshInterfaceError("simulated mesh interface failure")

    def _ble() -> BaseException:
        from meshtastic.ble_interface import BLEInterface

        return BLEInterface.BLEError("Error writing BLE", "write")

    def _bleak() -> BaseException:
        from bleak.exc import BleakError

        return BleakError("simulated bleak failure")

    def _serial() -> BaseException:
        import serial

        return serial.SerialException("simulated serial failure")

    factories: dict[str, Callable[[], BaseException]] = {
        "runtime": _runtime,
        "oserror": _oserror,
        "system_exit": _system_exit,
        "mesh_interface": _mesh_interface,
        "ble": _ble,
        "bleak": _bleak,
        "serial": _serial,
    }
    return factories[exc_id]


def _offline_admin_node() -> tuple[Node, list[admin_pb2.AdminMessage]]:
    """Build a real pinned-library ``Node`` with no device behind it.

    ``_sendAdmin`` is replaced by a recorder, so an admin message is built
    but never sent.

    Returns:
        The node, and the list every admin message it "sends" lands in.
    """
    from types import SimpleNamespace

    from meshtastic.node import Node

    iface = SimpleNamespace(localNode=None)
    node = Node(iface, 1, noProto=True)
    iface.localNode = node
    sent: list[admin_pb2.AdminMessage] = []
    node._sendAdmin = lambda message, **_kw: sent.append(message)  # type: ignore[method-assign]
    return node, sent


def real_write_config_or_exit(section: str) -> None:
    """Run the pinned meshtastic library's own ``Node.writeConfig(section)``, sending nothing.

    The real method is a hard-coded ``if``/``elif`` on the section name and
    calls ``meshtastic.util.our_exit`` (prints to stdout, then raises
    ``SystemExit(1)``) for any name it does not know. Every fake
    ``writeConfig`` calls this first, so a fake rejects exactly the
    sections the real library rejects -- checked against the library
    itself, never against
    :data:`~meshprovision.provisioning.detect.CONFIG_SECTIONS`/
    :data:`~meshprovision.provisioning.detect.MODULE_SECTIONS`, the lists
    ``tests/unit/test_writable_sections_contract.py`` pins. The node has no
    device behind it (see :func:`_offline_admin_node`).

    Args:
        section: The config or module-config section name being written.

    Raises:
        SystemExit: Exactly when the real library exits for ``section``.
    """
    node, sent = _offline_admin_node()
    node.writeConfig(section)
    assert len(sent) == 1, f"Node.writeConfig({section!r}) sent {len(sent)} admin messages"


def real_set_owner_or_exit(
    long_name: str | None,
    short_name: str | None,
    is_licensed: bool,
    is_unmessagable: bool | None,
) -> mesh_pb2.User:
    """Run the pinned meshtastic library's own ``Node.setOwner``, sending nothing.

    The real method normalizes the names before sending them: it strips
    both, calls ``meshtastic.util.our_exit`` (prints to stdout, then
    raises ``SystemExit(1)``) on a blank one, and cuts ``short_name`` to 4
    characters with a ``print()`` to stdout. Every fake ``setOwner``
    calls this first, so a fake stores, prints and rejects exactly what
    the real library does. The node has no device behind it (see
    :func:`_offline_admin_node`).

    Args:
        long_name: The new long name, or ``None``.
        short_name: The new short name, or ``None``.
        is_licensed: The owner's licensed status.
        is_unmessagable: The owner's unmessagable flag, or ``None``.

    Returns:
        The ``set_owner`` user the real library would have sent.

    Raises:
        SystemExit: Exactly when the real library exits for these names.
    """
    node, sent = _offline_admin_node()
    node.ensureSessionKey = lambda: None  # type: ignore[method-assign]  # no device to ask
    node.setOwner(
        long_name=long_name,
        short_name=short_name,
        is_licensed=is_licensed,
        is_unmessagable=is_unmessagable,
    )
    assert len(sent) == 1, f"Node.setOwner sent {len(sent)} admin messages"
    return sent[0].set_owner
