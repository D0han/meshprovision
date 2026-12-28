"""``mesh ota`` group -- ``inspect``.

LoRaOTA updates a node's firmware over LoRa, from a package that an admin
key has signed. ``inspect`` reads such a package from a file, checks it and
says which recorded admin key signed it, and so which nodes would accept it.

It reads the file and the database, and changes neither. It connects to no
device and no website, it flashes nothing, and it never asks for or reads a
private key: checking a signature needs only the public ones. The package
itself is handled in :mod:`meshprovision.ota_package`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import click

from meshprovision.cli.common import CONTEXT_SETTINGS, echo_json, handle_cli_errors, pass_cli
from meshprovision.cli.help_format import MeshGroup
from meshprovision.crypto.redact import fingerprint
from meshprovision.crypto.weakkeys import canonical_public_u
from meshprovision.errors import ExitCode
from meshprovision.ota_package import MANIFEST_SIZE, find_signer, load_package

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from meshprovision.cli.common import CliContext
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.ota_package import OtaPackage

__all__ = ["ota", "ota_inspect"]


@click.group(name="ota", cls=MeshGroup, context_settings=CONTEXT_SETTINGS)
def ota() -> None:
    """Check packages for firmware updates over LoRa (LoRaOTA)."""


@dataclass(frozen=True, slots=True)
class _Signer:
    """Who signed a package, as far as the database tells.

    Attributes:
        digest: The key's fingerprint, or ``None`` when no recorded public
            key made the signature.
        refs: The ``Keys`` sheet references of that key. Empty when only
            nodes' ``unregistered_admin_keys`` cells hold it.
        nodes: The active nodes that list the key as an admin key.
    """

    digest: str | None
    refs: tuple[str, ...]
    nodes: tuple[NodeRecord, ...]


def _admin_keys(record: NodeRecord, public_keys: Mapping[str, bytes]) -> frozenset[bytes]:
    """Return the admin public keys a node's row lists, registered or not."""
    listed = (public_keys[ref] for ref in record.authorized_admin_keys if ref in public_keys)
    return frozenset(
        canonical_public_u(key) for key in (*listed, *record.unregistered_admin_key_materials())
    )


def _identify(
    package: OtaPackage, public_keys: Mapping[str, bytes], active: Sequence[NodeRecord]
) -> _Signer:
    """Look for a package's signer among the recorded public keys."""
    listed = [(record, _admin_keys(record, public_keys)) for record in active]
    unregistered = (key for _, keys in listed for key in keys)
    signer = find_signer(package, (*public_keys.values(), *unregistered))
    if signer is None:
        return _Signer(digest=None, refs=(), nodes=())
    return _Signer(
        digest=fingerprint(signer),
        refs=tuple(ref for ref, key in public_keys.items() if canonical_public_u(key) == signer),
        nodes=tuple(record for record, keys in listed if signer in keys),
    )


@ota.command(name="inspect")
@click.argument("file", type=click.Path(path_type=Path))
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)
@pass_cli
@handle_cli_errors
def ota_inspect(ctx: CliContext, *, file: Path, json_output: bool) -> None:
    """Check a LoRaOTA seed package, and which of your admin keys signed it.

    FILE is the ...-ota-seed.zip that the nightly site's seed-ota button
    saved. A node accepts an update over LoRa only when one of its own
    admin keys signed it, so check before you spend a day of airtime.

    Offline and read-only: it flashes nothing, contacts no node and no
    website, and needs no private key. It cannot tell whether the firmware
    inside is the one you want, or safe.

    Exits 0 when a public key in the Keys sheet signed the package, 6 when
    none did, and 2 when FILE is no such package or is damaged.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        file: The package.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        OtaPackageError: If the file is no readable, undamaged package
            (exit code 2).
        SystemExit: With exit code 6 when no key in the Keys sheet signed it.
    """
    package = load_package(file)
    with ctx.open_database() as db:
        public_keys = db.keys.public_key_map()
        active = [record for record in db.nodes.all() if not record.is_archived]
    signer = _identify(package, public_keys, active)
    if json_output:
        echo_json(_report_json(file, package, signer))
    else:
        _print_report(ctx, file, package, signer, active_count=len(active))
        ctx.require_report_written()
    if not signer.refs:
        raise SystemExit(int(ExitCode.CRYPTO))


def _report_json(file: Path, package: OtaPackage, signer: _Signer) -> dict[str, object]:
    """Render the report for ``--json``."""
    return {
        "file": file.name,
        "sha256": package.sha256,
        "members": list(package.members),
        "image_size": package.image_size,
        "checksums_ok": True,
        "manifest_sha256": package.manifest_sha256,
        "signed_by_known_key": bool(signer.refs),
        "signer_refs": list(signer.refs),
        "signer_fingerprint": signer.digest,
        "nodes": [
            {"node_id": record.node_id, "short_name": record.short_name} for record in signer.nodes
        ],
    }


def _print_report(
    ctx: CliContext, file: Path, package: OtaPackage, signer: _Signer, *, active_count: int
) -> None:
    """Print the report for a person."""
    ctx.info(f"File: {file.name}")
    ctx.info(f"SHA-256: {package.sha256}")
    ctx.info(f"Files inside: {', '.join(package.members)}")
    ctx.info(f"Firmware image: {package.image_size} bytes")
    ctx.info("Checksums: all match (ZIP, firmware CRC16, signed manifest CRC32)")
    ctx.info(f"Manifest: {MANIFEST_SIZE} bytes, not interpreted, SHA-256 {package.manifest_sha256}")
    if signer.digest is None:
        ctx.info("Signed by: none of your admin keys")
        ctx.warn("None of the admin keys recorded in the database signed this package.")
        return
    name = ", ".join(signer.refs) or "a key that is not in the Keys sheet"
    ctx.info(f"Signed by: {name} ({signer.digest})")
    listed = ", ".join(f"{node.node_id} {node.short_name}".rstrip() for node in signer.nodes)
    ctx.info(
        f"Nodes that list this key: {listed or 'none'} "
        f"({len(signer.nodes)} of {active_count} active)"
    )
    if not signer.refs:
        ctx.warn(
            "The nodes above would accept this package, but its signer's key is not in your "
            "Keys sheet. Make sure you know whose it is."
        )
    elif not signer.nodes:
        ctx.warn("No active node is recorded with this key as an admin key, so none would accept.")
