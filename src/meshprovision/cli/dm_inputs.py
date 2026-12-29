"""Puts together what an admin command is planned from, for :func:`plan_dm`.

Shared by the commands of ``mesh dm`` that send one and by ``mesh next``, which names no
command that they would refuse: both hand the same facts to the same rules. Reads the cache
directory and changes nothing. Names no transport and no send API
(``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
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
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.seeds import active_seeds
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.remote.dm_plan import DmInputs

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from meshprovision.config.template_sections import LoraSection
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.nodeid import NodeId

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
        now: The time, in Unix seconds.
    """
    node, record, target = asking.node, asking.record, asking.seed_target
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
        seed=(
            None
            if target is None
            else seed_facts(
                target,
                asking.receiver,
                active_seeds(cache_dir),
                last_directs(cache_dir, node, now=now),
            )
        ),
        install=(install_facts(cache_dir, node) if asking.command is DmCommand.INSTALL else None),
    )
