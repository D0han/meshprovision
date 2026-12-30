"""Puts together what an admin command is planned from, for :func:`plan_dm`.

Shared by the commands of ``mesh dm`` that send one and by ``mesh next``, which names no
command that they would refuse: both hand the same facts to the same rules. Reads the cache
directory and changes nothing. Names no transport and no send API
(``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from meshprovision.cli.remote_facts import (
    air_util_tx,
    destination_facts,
    gateway_facts,
    seed_facts,
)
from meshprovision.dm.airtime import read_journal
from meshprovision.dm.directs import last_directs
from meshprovision.dm.installs import install_facts
from meshprovision.dm.known_versions import held_version, running_version
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.seeds import active_seeds
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore, until
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.learn.journal import cell_date
from meshprovision.lora_ota import LoraOta
from meshprovision.remote.dm_plan import DmInputs

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

    from meshprovision.config.template_sections import LoraSection
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.dm.store import StoredReply
    from meshprovision.learn.journal import Entry
    from meshprovision.nodeid import NodeId
    from meshprovision.remote.plan_types import InstallFacts, KnownVersion, SeedFacts

    _Reader = Callable[[Sequence[StoredReply], str, datetime | None], KnownVersion]

__all__ = ["Asking", "command_inputs"]


@dataclass(frozen=True, slots=True)
class Asking:
    """A command, and the nodes it names.

    Attributes:
        command: The command.
        node: The node it goes to.
        record: That node's row, ``None`` without one.
        seed_target: For ``seed``, the node that is to receive the image.
        receiver: That node's row, ``None`` without one.
    """

    command: DmCommand
    node: NodeId
    record: NodeRecord | None
    seed_target: NodeId | None = None
    receiver: NodeRecord | None = None


def command_inputs(
    cache_dir: Path,
    lora: LoraSection,
    asking: Asking,
    *,
    gateway: NodeId,
    gateway_record: NodeRecord | None,
    public_keys: Mapping[str, bytes],
    learned: Sequence[Entry],
    now: float,
) -> DmInputs:
    """Read what the plan of one command goes by. Nothing is created or changed.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        lora: The template's ``lora`` section.
        asking: The command and its nodes.
        gateway: The node whose radio would send it.
        gateway_record: That node's row, ``None`` without one.
        public_keys: The public keys of the Keys sheet, by ref.
        learned: The journal of what mesh recorded in this database by itself.
        now: The time, in Unix seconds.
    """
    node, record = asking.node, asking.record
    reading = air_util_tx(HistoryStore(cache_dir / HISTORY_DIRNAME).load(node), now=now)
    return DmInputs(
        destination=destination_facts(node, record, public_keys, reading),
        gateway=gateway_facts(gateway, gateway_record, public_keys),
        region=lora.region,
        preset=lora.modem_preset if lora.use_preset else None,
        hop_limit=lora.hop_limit,
        override_duty_cycle=lora.override_duty_cycle,
        command=asking.command,
        build_env="" if record is None else record.build_env,
        journal=read_journal(cache_dir),
        now=now,
        seed=_seed(cache_dir, asking, learned, now),
        install=_install(cache_dir, asking, learned, now),
    )


def _seed(
    cache_dir: Path, asking: Asking, learned: Sequence[Entry], now: float
) -> SeedFacts | None:
    target = asking.seed_target
    if target is None:
        return None
    return seed_facts(
        target,
        asking.receiver,
        active_seeds(cache_dir),
        last_directs(cache_dir, asking.node, now=now),
        holds=_version(held_version, cache_dir, asking.node, asking.record, learned, now),
        runs=_runs(cache_dir, target, asking.receiver, learned, now),
    )


def _install(
    cache_dir: Path, asking: Asking, learned: Sequence[Entry], now: float
) -> InstallFacts | None:
    if asking.command is not DmCommand.INSTALL:
        return None
    runs = _runs(cache_dir, asking.node, asking.record, learned, now)
    return dataclasses.replace(install_facts(cache_dir, asking.node), runs=runs)


def _runs(
    cache_dir: Path,
    node: NodeId,
    record: NodeRecord | None,
    learned: Sequence[Entry],
    now: float,
) -> KnownVersion:
    """Read what a node runs; the images of a hub say nothing of that."""
    is_hub = record is not None and record.lora_ota is LoraOta.HUB
    read = partial(running_version, is_hub=is_hub)
    return _version(read, cache_dir, node, record, learned, now)


def _version(
    read: _Reader,
    cache_dir: Path,
    node: NodeId,
    record: NodeRecord | None,
    learned: Sequence[Entry],
    now: float,
) -> KnownVersion:
    """Read a version of a node from its row and its stored replies."""
    replies = until(ReplyStore(cache_dir / REPLIES_DIRNAME).of_node(node).replies, now)
    if record is None:
        return read(replies, "", None)
    at = cell_date(learned, record.node_id, "firmware_version", record.last_updated_ts)
    return read(replies, record.firmware_version, at)
