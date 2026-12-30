"""What ``mesh probe`` asks a node, what counts as its answer, and what the answer says.

- :mod:`~meshprovision.probe.messages` builds the requests and reads the answers;
- :mod:`~meshprovision.probe.collect` decides which received packets are answers;
- :mod:`~meshprovision.probe.compare` puts what was answered next to the database row;
- :mod:`~meshprovision.probe.silence` says what it may mean that nothing came back.

Nothing here connects, sends or writes; the rules for sending are in
:mod:`meshprovision.remote.probe_plan`, and the sending is in
:mod:`meshprovision.cli.probe_transmit`.
"""

from __future__ import annotations

__all__: list[str] = []
