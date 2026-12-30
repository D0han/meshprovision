"""What is asked of each node by ``mesh probe --transmit``, and what has happened so far.

:mod:`meshprovision.cli.probe_transmit` fills it in, and the reports read it, also when an
interrupt ends the run. Names no transport.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from meshprovision.cli.dm_seed_log import note_finish
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import CacheError
from meshprovision.probe.collect import Collector, ProbeResult

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext
    from meshprovision.dm.ask import Peer
    from meshprovision.dm.store import StoredReply
    from meshprovision.remote.dm_plan import DmInputs
    from meshprovision.remote.plan_types import Finding
    from meshprovision.remote.probe_plan import ProbeKind, ProbePlan

__all__ = ["INTERRUPTED", "IN_DOUBT", "ProbeRequest", "ProbeRun", "ProbeSession"]

IN_DOUBT: Final[str] = "the connection failed while it was handed over; it may have been sent"
"""Why the outcome of a request is not known."""
INTERRUPTED: Final[str] = "mesh was interrupted"
"""Why a request did not go out, or a node was not asked, after Ctrl-C."""


@dataclass(frozen=True, slots=True)
class ProbeRequest:
    """A probe that no offline rule refuses.

    Attributes:
        inputs: What it was planned from, the facts for ``!ver``.
        kinds: What to ask for besides the version.
        version: Whether to ask ``!ver``; ``None`` for a recorded build with LoRaOTA only.
        gateway: The gateway and its recorded key.
        target: The node to ask and its recorded key, empty when none is recorded.
        wait: How long to wait for each answer at most, ``None`` for the model's deadline.
        no_node_info: Why node info is left out, ``None`` when it is not.
        may_drop_version: Whether a forbidden ``!ver`` is left out instead of refusing the probe.
    """

    inputs: DmInputs
    kinds: tuple[ProbeKind, ...]
    version: bool | None
    gateway: Peer
    target: Peer
    wait: float | None
    no_node_info: Finding | None = None
    may_drop_version: bool = False


@dataclass(slots=True)
class ProbeRun:
    """What has happened so far, also when an interrupt ends the run.

    Attributes:
        request: What was to be asked.
        plan: The plan as the gateway is set, once connected.
        is_charged: Whether the journal has the charge, or may have it.
        collector: What came, once the first request is about to go out.
        sent: How many requests were handed over.
        is_sending: Whether one more is being handed over, or may have been when that failed.
        unsent: Why each of the others was not.
        stored: The answer to ``!ver``, once it is stored.
        failure: Why it could not be stored.
        gateway_key: The key the gateway held for the node before the first request, empty
            for none; one other than the recorded one refuses the probe.
        node_info_at: When its node info was asked for, in Unix seconds.
        heard_ago: How many seconds before it was asked the gateway had heard it by radio,
            ``None`` when it does not say.
        is_link_lost: Whether the connection was lost or made again while it was asked.
    """

    request: ProbeRequest
    plan: ProbePlan | None = None
    is_charged: bool = False
    collector: Collector | None = None
    sent: int = 0
    is_sending: bool = False
    unsent: dict[ProbeKind, str] = field(default_factory=dict)
    stored: StoredReply | None = None
    failure: CacheError | None = None
    gateway_key: bytes = field(default=b"", repr=False)
    node_info_at: float | None = None
    heard_ago: float | None = None
    is_link_lost: bool = False

    @property
    def result(self) -> ProbeResult | None:
        """What the probe found out, ``None`` while it was not allowed to begin."""
        if self.collector is None:
            return None
        return ProbeResult(
            node=self.request.target.node,
            gateway=self.request.gateway.node,
            replies=self.collector.replies(self.unsent),
            ignored=self.collector.ignored_counts(),
            other_key=self.collector.other_key,
        )

    def name_unsent(self, why: str) -> None:
        """Say of each request that did not go out why, once the probe ended early."""
        waiting = [kind for kind, reason in self.unsent.items() if not reason]
        for place, kind in enumerate(waiting):
            is_in_doubt = self.is_sending and place == 0
            self.unsent[kind] = IN_DOUBT if is_in_doubt else why

    def store_version(self, ctx: CliContext, cache_dir: Path) -> None:
        """Store what has come of the answer to ``!ver``, unless that was done or tried."""
        texts = [] if self.collector is None else self.collector.texts()
        if not texts or self.stored or self.failure:
            return
        try:
            store = ReplyStore(cache_dir / REPLIES_DIRNAME)
            self.stored = store.add(self.request.target.node, DmCommand.VER, texts)
        except CacheError as exc:
            self.failure = exc
        else:
            note_finish(ctx, cache_dir, self.stored)


@dataclass(slots=True)
class ProbeSession:
    """The probes of one connection, also when something ends them early.

    Attributes:
        runs: One for each node, in the order they are asked.
        current: The one that is being asked, ``None`` between two of them.
        refusals: What the connected gateway says against asking all of them together.
        stopped: Why the ones after the last asked were not reached.
    """

    runs: tuple[ProbeRun, ...]
    current: ProbeRun | None = None
    refusals: tuple[Finding, ...] = ()
    stopped: str = ""

    @property
    def is_single(self) -> bool:
        """Whether there is only one node."""
        return len(self.runs) == 1

    @property
    def has_sent(self) -> bool:
        """Whether anything was handed over to the gateway."""
        return any(run.sent for run in self.runs)

    def store_versions(self, ctx: CliContext, cache_dir: Path) -> None:
        """Store what has come of the answers to ``!ver`` and is not stored yet."""
        for run in self.runs:
            run.store_version(ctx, cache_dir)
