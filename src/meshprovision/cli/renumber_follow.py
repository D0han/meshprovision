"""Move what lives outside the database to a renumbered node's new id, after the save.

``mesh db renumber`` and ``mesh provision`` (after a firmware 2.8 renumber
the database followed) both move, in the cache directory, the node's
lorastats region memo entry
(:meth:`~meshprovision.datasources.region_memo.RegionMemo.move`) and its
``mesh health`` history (:meth:`~meshprovision.health.store.HistoryStore.move`),
so the region need not be searched again and the metrics, uptime and
1d/7d/30d counts survive the new id. Without a cache directory there is
nothing to move; one that fails the shared trust check
(:meth:`~meshprovision.cli.common.CliContext.trusted_cache_dir`) is not
touched, with a warning. Never fails the command: a moved history is
said, one that cannot be moved, or that the new id already has, is a
warning.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME, RegionMemo
from meshprovision.errors import SettingsError
from meshprovision.health.store import HISTORY_DIRNAME, HistoryMove, HistoryStore

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.nodeid import NodeId

__all__ = ["Followed", "follow_renumber"]


@dataclass(frozen=True, slots=True)
class Followed:
    """What :func:`follow_renumber` moved.

    Attributes:
        region: The region now remembered for the new id, ``None`` when
            the old id had none (or there is no cache directory).
        history: What happened to the health history, ``None`` without a
            cache directory.
    """

    region: str | None = None
    history: HistoryMove | None = None


def follow_renumber(ctx: CliContext, old: NodeId, new: NodeId) -> Followed:
    """Move ``old``'s region memo entry and health history to ``new``, saying what went wrong.

    Args:
        ctx: The shared CLI context (its settings' cache directory, its warnings).
        old: The id the node had.
        new: The id it has now.

    Returns:
        What was moved.
    """
    if ctx.settings.cache_dir is None:
        return Followed()
    try:
        # A missing cache directory holds nothing to move: left missing.
        cache_dir = ctx.trusted_cache_dir(create=False)
    except SettingsError as exc:
        ctx.warn(
            f"The health history and region memo entry of {old.display} were not moved "
            f"to {new.display}: {exc.message}"
        )
        return Followed()
    region = RegionMemo(cache_dir / REGION_MEMO_FILENAME).move(old, new)
    store = HistoryStore(cache_dir / HISTORY_DIRNAME)
    history = store.move(old, new)
    if history is HistoryMove.MOVED:
        ctx.info(f"Health history moved to {new.display}.")
    elif history is HistoryMove.KEPT:
        ctx.warn(
            f"{new.display} already has a health history, so it is kept. "
            f"{old.display}'s is left at {store.path_for(old)} for reference only: it cannot "
            "be attached to the new id later, because the database no longer has "
            f"{old.display} to renumber."
        )
    elif history is HistoryMove.FAILED:
        ctx.warn(
            f"The health history of {old.display} could not be moved to {new.display}, "
            f"whose own starts empty. {old.display}'s stays at {store.path_for(old)} for "
            "reference only: renaming the file does not attach it to the new id, and the "
            f"database no longer has {old.display} to renumber again."
        )
    return Followed(region=region, history=history)
