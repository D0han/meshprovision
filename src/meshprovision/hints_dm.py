"""What to do next after ``mesh dm``, ``mesh ota`` and ``mesh fleet firmware``.

The counterpart of :mod:`meshprovision.hints` for firmware over LoRa: from a checked
package to a node that runs it. ``install`` is named only when the caller says that mesh
would allow it, and ``--transmit`` only for a node known to answer. Where that is not known
the hint is the ``--dry-run``, which says whether the command would be allowed.

Pure: no I/O and no clock.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from meshprovision.dm.estimate import USUAL_AIRTIME, Estimate, ask_again_text, percent, speed_text
from meshprovision.dm.seed_lines import ActAnswer, SeedState
from meshprovision.hints import GATEWAY, NODE, PACKAGE, Hint, Slot, mesh_line, named
from meshprovision.lora_ota import LoraOta, lora_ota_support

__all__ = [
    "LATER",
    "SOON",
    "FirmwareRow",
    "OtaState",
    "Route",
    "after_directs",
    "after_dm_dry_run",
    "after_firmware",
    "after_import",
    "after_inspect",
    "after_install",
    "after_listen",
    "after_ota",
    "after_probe",
    "after_progress",
    "after_seed",
    "after_seed_result",
    "after_seed_status",
    "after_seed_stop",
    "after_show",
    "after_silence",
    "after_ver",
    "airtime_text",
]

SOON: Final[str] = "Wait 60 s, then"
"""When the next command may go out: the usual case, as mesh keeps that gap to each node."""

LATER: Final[str] = "Within the hour, once the airtime budget allows another command,"
"""The same, when the last hour's commands used the budget up."""

DFU_REPORT: Final[str] = (
    "Flash the package once, unchanged, on the node that is to send it, with a DFU tool; mesh "
    "does not flash. A user reports that the nRF DFU app over Bluetooth works on Seeed solar "
    "nodes. Seeed advises against Bluetooth updates: see docs/troubleshooting.md."
)
"""How a package gets on the first node: what a user reported, no more."""

_RUNNING: Final[tuple[str, ...]] = ("starting", "sending", "sent")
_DAY: Final[int] = 24 * 3600


@dataclass(frozen=True, slots=True)
class Route:
    """How commands reach a node.

    Attributes:
        gateway: The gateway, as typed, or a slot when nobody named one.
        reach: The transport options that connect to it, as given.
    """

    gateway: str = GATEWAY
    reach: tuple[str, ...] = ()

    def sends(self, *words: str) -> str:
        """Return a ``mesh dm`` command line that sends a command.

        Args:
            *words: The subcommand and its arguments.
        """
        return mesh_line("dm", *words, "--gateway", self.gateway, *self.reach, "--transmit")

    def plans(self, *words: str) -> str:
        """Return a ``mesh dm`` command line that only says whether a command is allowed.

        Args:
            *words: The subcommand and its arguments.
        """
        return mesh_line("dm", *words, "--gateway", self.gateway, "--dry-run")


def airtime_text(fields: Mapping[str, object]) -> str:
    """Say what share of the time a running transfer sends, if that is not the usual one.

    Args:
        fields: The parsed fields of an answer about it.

    Returns:
        A sentence, ``""`` for the usual share and where the answer names none.
    """
    share = float(str(fields.get("seed_airtime_percent", USUAL_AIRTIME)))
    if fields.get("seed_state") not in _RUNNING or share == USUAL_AIRTIME:
        return ""
    rest = "more" if share > USUAL_AIRTIME else "less"
    return (
        f"It sends at {share:g} % airtime, not the usual {USUAL_AIRTIME:g} %, so it takes {rest} "
        "of the shared channel."
    )


def after_inspect(nodes: Sequence[str]) -> tuple[Hint, ...]:
    """Return what follows a package that a known admin key signed.

    Args:
        nodes: The active nodes that would accept it and whose recorded build has LoRaOTA.
    """
    known = f" With LoRaOTA on record: {named(nodes)}." if nodes else ""
    route = Route()
    return (
        Hint(DFU_REPORT),
        Hint(
            f"Then confirm what that node runs; its answer updates the database:{known}",
            route.sends("ask", NODE, "ver"),
        ),
        Hint(
            "Then see whether it may send the image to a direct neighbour with the same build:",
            route.plans("seed", NODE, Slot("<TARGET>")),
        ),
    )


def after_dm_dry_run(
    command: str, *, types_name_of: str, has_reach: bool, warning: str = ""
) -> tuple[Hint, ...]:
    """Return what follows an allowed dry run of a command.

    Args:
        command: The same command line with ``--transmit`` for ``--dry-run``.
        types_name_of: The node whose short name has to be typed first, ``""`` for none.
        has_reach: Whether an option says how to reach the gateway.
        warning: What the plan warned of, a sentence, to be read before the command.
    """
    asks = (
        f"It first asks you to type the short name of {types_name_of}, at a terminal"
        if types_name_of
        else "It is sent at once, without a question"
    )
    usb = "" if has_reach else "; add --host ADDRESS if the gateway is not on USB"
    send = "Send it over the radio."
    if warning:
        send = f"{warning[0].upper()}{warning[1:]} If you want that, send it over the radio."
    return (Hint(f"{send} {asks}{usb}:", command),)


def after_ver(
    node: str,
    route: Route,
    *,
    stated: Mapping[str, str],
    recorded: Mapping[str, str],
    lora_ota: bool,
    image_waits: bool,
    when: str = SOON,
) -> tuple[Hint, ...]:
    """Return what follows an answer to ``!ver``.

    Args:
        node: The node, as typed.
        route: How it was asked.
        stated: The firmware facts the answer states.
        recorded: What the database has for each of them now.
        lora_ota: Whether the build on record has LoRaOTA.
        image_waits: Whether the answer names an image that is not installed yet.
        when: When the next command may go out.
    """
    differs = [name for name, value in stated.items() if recorded.get(name, "") != value]
    record = Hint(
        f"The database has another {named(differs)} for {node}. Write what it answered there, "
        "without the radio:",
        mesh_line("dm", "record", node),
    )
    why = (
        "says that it holds an image it does not run" if image_waits else "takes updates over LoRa"
    )
    ota = Hint(
        f"{node} {why}. {when} ask what it holds:",
        route.sends("ask", node, "ota"),
    )
    return (*((record,) if differs else ()), *((ota,) if lora_ota else ()))


@dataclass(frozen=True, slots=True)
class OtaState:
    """What an answer to ``!ota`` says, and what mesh knows besides.

    Attributes:
        fields: The parsed fields of the answer.
        can_install: Whether mesh would allow an install by the stored answer, apart from
            the wait after the last command.
        sending: What its answers say of the speed at which it sends an image.
        receiving: The same, of the image it receives.
        age: How long ago it was stored, in seconds.
        target_is_gateway: Whether the node it sends to is the gateway.
        receiver_installed: Whether that node was seen to run the image already, or was asked
            to install it.
    """

    fields: Mapping[str, object]
    can_install: bool = False
    sending: Estimate | None = None
    receiving: Estimate | None = None
    age: float = 0.0
    target_is_gateway: bool = False
    receiver_installed: bool = False

    def number(self, name: str) -> int:
        """Return a count in the answer, 0 when it is not there."""
        return int(str(self.fields.get(name, 0)))


def _install_hint(node: str, route: Route, state: OtaState, when: str) -> Hint:
    holds = f"{node} holds all of {state.fields.get('ota_version', 'the image')}"
    if isinstance(route.gateway, Slot):
        return Hint(
            f"{holds}. Installing it reboots the node. See first whether that is allowed:",
            route.plans("install", node),
        )
    return Hint(
        f"{holds}. {when} install it. It reboots and is gone for about a minute. mesh first asks "
        "you to type its short name:",
        route.sends("install", node),
    )


def _receiver_hint(route: Route, state: OtaState) -> Hint:
    target = str(state.fields.get("seed_target", ""))
    # A gateway cannot ask itself, so another one has to.
    other = Route() if state.target_is_gateway else route
    return Hint(
        f"!{target} has the whole image. Before it can be installed there, it has to say so "
        "itself. See whether you may ask it, and install it after that:",
        other.plans("ask", target, "ota"),
    )


def _progress_hint(node: str) -> Hint:
    return Hint(
        "Both ends of the transfer and the time left, without the radio:",
        mesh_line("dm", "progress", node),
    )


def after_ota(
    node: str,
    route: Route,
    state: OtaState,
    recorded_version: str = "",
    when: str = SOON,
    *,
    names_progress: bool = True,
    is_left_out: bool = False,
) -> tuple[Hint, ...]:
    """Return what follows an answer to ``!ota``: nothing when there is nothing to do.

    Args:
        node: The node, as typed.
        route: How it was asked.
        state: What it says.
        recorded_version: The node's version in the database.
        when: When the next command may go out.
        names_progress: Whether to name ``mesh dm progress`` while a transfer runs.
        is_left_out: Whether ``mesh dm record`` would write it, as recording was turned off.
    """
    progress = [_progress_hint(node)] if names_progress else []
    again = route.plans if isinstance(route.gateway, Slot) else route.sends
    hints = []
    done, total = state.number("ota_done"), state.number("ota_total")
    is_old = state.age > _DAY
    old = f" when it last answered, {state.age / _DAY:.0f} days ago" if is_old else ""
    if state.can_install:
        hints.append(_install_hint(node, route, state, when))
    elif state.fields.get("ota_state") in ("ready", "rx") and done < total:
        hints.append(
            Hint(
                f"{node} {'had' if old else 'has'} {done} of {total} parts of the image "
                f"({percent(done, total)} %){old or speed_text(state.receiving)}. "
                f"{ask_again_text(state.receiving, state.age)}:",
                again("ask", node, "ota"),
            )
        )
        hints += progress
    elif state.fields.get("ota_state") == "verify":
        hints.append(
            Hint(
                f"{node} {'was checking' if old else 'is checking'} the image it received{old}. "
                "Ask again in some minutes:",
                again("ask", node, "ota"),
            )
        )
    elif state.fields.get("ota_state") == "failed":
        hints.append(
            Hint(
                f"The image {node} received did not pass its check. See whether a neighbour that "
                "holds one may send it again:",
                route.plans("seed", NODE, node),
            )
        )
    sending = state.fields.get("seed_state")
    if sending in _RUNNING:
        sent, parts = state.number("seed_done"), state.number("seed_total")
        said = "" if old else airtime_text(state.fields)
        share = f"{said} " if said else ""
        hints.append(
            Hint(
                f"{node} {'had' if old else 'has'} sent {sent} of {parts} parts "
                f"({percent(sent, parts)} %){old or speed_text(state.sending)}. "
                f"{share}{ask_again_text(state.sending, state.age)}:",
                again("ask", node, "ota"),
            )
        )
        hints += progress
    elif sending == SeedState.VERIFIED and not state.receiver_installed:
        hints.append(_receiver_hint(route, state))
    elif sending in _ENDS:
        target = str(state.fields.get("seed_target", ""))
        hints.append(_retry_hint(node, target, route, SeedState(str(sending))))
    installed = str(state.fields.get("ota_version", ""))
    is_installed = state.fields.get("ota_state") == "installed"
    if is_installed and installed != recorded_version and not isinstance(route.gateway, Slot):
        differs = (
            f"{node} says that it installed {installed}; the database has "
            f"{recorded_version or 'no version'}."
        )
        hints.append(
            Hint(
                f"{differs} Write what it answered there, without the radio:",
                mesh_line("dm", "record", node),
            )
            if is_left_out
            else Hint(
                f"{differs} {when} ask what it runs, which updates the database:",
                route.sends("ask", node, "ver"),
            )
        )
    return tuple(hints[:3])


def after_directs(node: str) -> tuple[Hint, ...]:
    """Return what follows the list of a node's direct neighbours.

    Args:
        node: The node, as typed.
    """
    return (Hint("Read it again later, without the radio:", mesh_line("dm", "show", node)),)


def after_silence(
    route: Route, retry: str, *, never_left: bool, acknowledged: bool, when: str = SOON
) -> tuple[Hint, ...]:
    """Return what follows a question nobody answered.

    Args:
        route: How it was asked.
        retry: The same command line.
        never_left: Whether the gateway says that it did not send it.
        acknowledged: Whether the node confirmed that it got it.
        when: When the next command may go out.
    """
    if never_left:
        return (Hint(f"The gateway did not send it. {when} try again:", retry),)
    causes = (
        "it does not count this gateway as an admin, or its answer was lost"
        if acknowledged
        else "it is off, out of range or busy, or its answer was lost"
    )
    return (
        Hint(
            f"Usual causes: {causes}. An answer that still comes is stored while you listen:",
            mesh_line("dm", "listen", "--gateway", route.gateway, *route.reach),
        ),
        Hint(f"{when} try once more:", retry),
    )


def after_probe(
    node: str,
    route: Route,
    retry: str,
    *,
    has_other_key: bool,
    has_key_doubt: bool,
    has_answer: bool,
    has_recorded: bool,
    has_version: bool,
    lora_ota: bool,
    when: str = SOON,
) -> tuple[Hint, ...]:
    """Return what follows ``mesh probe`` once its requests went out.

    Args:
        node: The node, as typed.
        route: How it was asked.
        retry: The same command line.
        has_other_key: Whether an answer came with another key than the recorded one.
        has_key_doubt: Whether the database has no key of the node, and what its node info names
            is another node's, or another one than the gateway has.
        has_answer: Whether the node answered anything.
        has_recorded: Whether the database was changed.
        has_version: Whether its answer to ``!ver``, which is stored, still differs from the
            database.
        lora_ota: Whether the build on record has LoRaOTA.
        when: When the next command may go out.
    """
    if has_key_doubt:  # `mesh network keys` compares with recorded keys, and there is none
        return (Hint("To record its key, connect to the node itself and run:", mesh_line("adopt")),)
    if has_other_key:
        return (
            Hint("See who else was heard with a key of yours:", mesh_line("network", "keys")),
            Hint(
                "If you gave it a new key, connect to the node itself and run:", mesh_line("adopt")
            ),
        )
    if not has_answer:
        return (
            Hint("See whether anybody else hears it:", mesh_line("status")),
            Hint(f"{when} try once more:", retry),
        )
    hints = []
    if has_recorded:
        hints.append(Hint("See what mesh changed, and when:", mesh_line("db", "learned")))
    if has_version:
        hints.append(
            Hint(
                f"Write the firmware {node} stated to the database, without the radio:",
                mesh_line("dm", "record", node),
            )
        )
    if lora_ota:
        hints.append(
            Hint(
                f"{node} takes updates over LoRa. {when} ask what it holds:",
                route.sends("ask", node, "ota"),
            )
        )
    return tuple(hints)


def after_seed(
    node: str,
    target: str,
    route: Route,
    *,
    answer: ActAnswer | None,
    target_is_gateway: bool,
    when: str = SOON,
) -> tuple[Hint, ...]:
    """Return what follows a ``!seed`` that went out.

    Args:
        node: The node that sends the image, as typed.
        target: The node that receives it, as typed.
        route: How the command was sent.
        answer: What the node answered, ``None`` for nothing.
        target_is_gateway: Whether the receiving node is the gateway.
        when: When the next command may go out.
    """
    status = Hint("See what mesh noted, without the radio:", mesh_line("dm", "seed-status"))
    stop = Hint("To end it before it is done:", route.sends("seed-stop", node))
    if answer in (ActAnswer.NOT_DIRECT, ActAnswer.BAD_ID):
        why = (
            f"{target} must be a direct neighbour of {node}, which does not count it as one"
            if answer is ActAnswer.NOT_DIRECT
            else f"{node} does not take the id of {target}"
        )
        text = f"{why}. {when} ask {node} which nodes it hears directly:"
        return (Hint(text, route.sends("ask", node, "directs")),)
    if answer is ActAnswer.NO_IMAGE:
        text = f"{node} holds no image that it can send on. {when} ask what it holds:"
        return (Hint(text, route.sends("ask", node, "ota")),)
    if answer is ActAnswer.NOT_SUPPORTED:
        text = f"{node} has no LoRa updates, or they are not running. {when} ask what it runs:"
        return (Hint(text, route.sends("ask", node, "ver")),)
    if answer is ActAnswer.BUSY:
        text = f"{node} sends, receives or installs another image. {when} ask it which:"
        end = Hint("If it sends one you no longer want, end that:", route.sends("seed-stop", node))
        return (Hint(text, route.sends("ask", node, "ota")), status, end)
    if answer is ActAnswer.ALREADY:
        text = (
            f"The transfer to {target} was running already. In an hour or more, ask how far it is:"
        )
        return (Hint(text, route.sends("ask", node, "ota")), status, stop)
    if answer is not ActAnswer.OK:
        ask = Hint(f"{when} ask {node} whether it sends:", route.sends("ask", node, "ota"))
        return (ask, status)
    receiver = Hint(
        f"In some hours, see whether you may ask {target} how much it has:",
        route.plans("ask", target, "ota"),
    )
    return (status, *(() if target_is_gateway else (receiver,)), stop)


def after_seed_stop(
    node: str, route: Route, *, confirmed: bool, when: str = SOON
) -> tuple[Hint, ...]:
    """Return what follows a ``!seed stop`` that went out.

    Args:
        node: The node, as typed.
        route: How the command was sent.
        confirmed: Whether it answered that it sends nothing any more.
        when: When the next command may go out.
    """
    status = Hint("See whether mesh still counts a transfer:", mesh_line("dm", "seed-status"))
    ask = Hint(f"{when} ask {node} whether it still sends:", route.sends("ask", node, "ota"))
    return (status,) if confirmed else (ask, status)


_ENDS: Final[Mapping[SeedState, str]] = {
    SeedState.FAILED: "failed",
    SeedState.ABORTED: "was broken off",
    SeedState.TIMEOUT: "timed out",
    SeedState.REFUSED: "was refused",
    SeedState.NO_IMAGE: "ended because the sending node holds no image that it can send on",
    SeedState.STOPPED: "was stopped",
    SeedState.BUSY: "did not start because a node was busy with another image",
}
"""What the states mean in which a transfer ended without the image being there."""


def _retry_hint(node: str, target: str, route: Route, state: SeedState) -> Hint:
    return Hint(
        f"The transfer to !{target} {_ENDS[state]}. See whether you may start it again:",
        route.plans("seed", node, target),
    )


def after_seed_result(
    node: str,
    target: str,
    route: Route,
    state: SeedState,
    *,
    target_is_gateway: bool = False,
    receiver_installed: bool = False,
) -> tuple[Hint, ...]:
    """Return what follows the result a node wrote by itself when a transfer ended.

    Args:
        node: The node that sent the image, as typed or its hex digits.
        target: The hex digits of the node that was to receive it.
        route: How the sending node is reached.
        state: The state the transfer ended in.
        target_is_gateway: Whether the receiving node is the gateway.
        receiver_installed: Whether that node was seen to run the image already, or was asked
            to install it.
    """
    if state is SeedState.VERIFIED:
        if receiver_installed:
            return ()
        fields = OtaState({"seed_target": target}, target_is_gateway=target_is_gateway)
        return (
            _receiver_hint(route, fields),
            Hint(
                f"A verified image does not run yet. Once it is installed, ask !{target} for ver "
                "to refresh its recorded version:",
                (Route() if target_is_gateway else route).plans("ask", target, "ver"),
            ),
        )
    ask = Hint(f"Or see whether you may ask {node} for more:", route.plans("ask", node, "ota"))
    if state in _ENDS:
        return (_retry_hint(node, target, route, state), ask)
    other = Route() if target_is_gateway else route
    text = (
        f"{node} sent all it had to, but !{target} did not confirm the whole image. See whether "
        "you may ask it what it holds:"
    )
    return (Hint(text, other.plans("ask", target, "ota")), ask)


def after_install(
    node: str, route: Route, *, answer: ActAnswer | None, when: str = SOON
) -> tuple[Hint, ...]:
    """Return what follows an ``!install`` that may have reached the node.

    Args:
        node: The node, as typed.
        route: How the command was sent.
        answer: What it answered, ``None`` for nothing.
        when: When the next command may go out.
    """
    if answer in (ActAnswer.NOT_READY, ActAnswer.BUSY):
        why = (
            f"The image {node} holds is incomplete or not verified"
            if answer is ActAnswer.NOT_READY
            else f"{node} is busy with a transfer or an install"
        )
        return (Hint(f"{why}. {when} ask what it holds:", route.sends("ask", node, "ota")),)
    if answer is ActAnswer.NOT_SUPPORTED:
        text = f"{node} cannot install an image by itself. {when} ask what it runs:"
        return (Hint(text, route.sends("ask", node, "ver")),)
    if answer is ActAnswer.ALREADY_INSTALLED:
        text = f"{node} runs that image already: nothing to install. {when} ask what it runs:"
        return (Hint(text, route.sends("ask", node, "ver")),)
    text = (
        f"Give {node} about a minute to install and reboot, then ask what it runs:"
        if answer is ActAnswer.OK
        else f"Whether {node} installs the image is not known. In about a minute, ask what it runs:"
    )
    return (Hint(text, route.sends("ask", node, "ver")),)


def after_seed_status(
    active: Sequence[tuple[str, str]], finished: Sequence[str], busy: Sequence[str] = ()
) -> tuple[Hint, ...]:
    """Return what follows the transfers noted.

    Args:
        active: The sending and receiving node of each that is not known to be over.
        finished: The receiving node of each that is.
        busy: The nodes that were too busy to start one, until they say that nothing runs.
    """
    route = Route()
    hints = [_progress_hint(node) for node, _ in active[:1]]
    hints += [
        Hint(f"Ask how far {node} is with {target}:", route.plans("ask", node, "ota"))
        for node, target in (() if busy or finished else active[:1])  # at most three in all
    ]
    hints += [Hint("To end it:", route.plans("seed-stop", node)) for node, _ in active[:1]]
    hints += [
        Hint(f"Ask {node} whether a transfer still runs:", route.plans("ask", node, "ota"))
        for node in busy[:1]
    ]
    hints += [
        Hint(
            f"{target} got the whole image. If it is not installed yet, see whether you may ask "
            "it:",
            route.plans("ask", target, "ota"),
        )
        for target in finished[:1]
    ]
    return tuple(hints[:3])


def after_progress(
    node: str,
    state: OtaState | None,
    *,
    unheard: str = "",
    result: tuple[Hint, ...] = (),
) -> tuple[Hint, ...]:
    """Return what follows the progress of a node's transfers.

    Args:
        node: The node, as typed.
        state: What its newest answer to ``!ota`` says, ``None`` without one.
        unheard: The other end of a running transfer when it said nothing of it yet.
        result: What follows the result of a transfer, if that is the newest there is.
    """
    route = Route()
    if result:
        own = result
    elif state is None:
        own = (
            Hint(f"See whether you may ask {node} how far it is:", route.plans("ask", node, "ota")),
        )
    else:
        own = after_ota(node, route, state, names_progress=False)
    other = (
        Hint(f"See whether you may ask {unheard} for its side:", route.plans("ask", unheard, "ota"))
        for _ in range(bool(unheard))
    )
    return (*own, *other)[:3]


def after_import(
    node: str,
    *,
    is_left_out: bool,
    state: OtaState | None,
    has_pages: bool = False,
    result: tuple[Hint, ...] = (),
) -> tuple[Hint, ...]:
    """Return what follows a pasted answer that was stored.

    Args:
        node: The node, as typed.
        is_left_out: Whether it states what the node runs, and recording was turned off.
        state: What an answer to ``!ota`` says, else ``None``.
        has_pages: Whether it is a list of neighbours.
        result: What follows the result of a transfer in it, if there is one.
    """
    if result:
        return result
    if is_left_out:
        return (
            Hint(
                f"If {node} has a row in the database, write the firmware it states there:",
                mesh_line("dm", "record", node),
            ),
        )
    if state is not None:
        return after_ota(node, Route(), state)
    return after_directs(node) if has_pages else ()


def after_show(
    node: str,
    *,
    has_replies: bool,
    state: OtaState | None,
    unread_id: str = "",
    result: tuple[Hint, ...] = (),
) -> tuple[Hint, ...]:
    """Return what follows the stored answers of a node.

    Args:
        node: The node, as typed.
        has_replies: Whether there is any.
        state: What its newest answer to ``!ota`` says, when it has one.
        unread_id: The id of the newest answer when mesh does not know its format, else ``""``.
        result: What follows the result of a transfer, if the newest answer is one.
    """
    if result:
        return result
    route = Route()
    if not has_replies:
        return (
            Hint("See whether you may ask it for one:", route.plans("ask", node, "ver")),
            Hint(
                "Or store an answer you got in the phone app:",
                mesh_line("dm", "import", node, "ver", Slot("<FILE>")),
            ),
        )
    if unread_id:
        return (
            Hint(
                "mesh does not know the format of the newest one. Write a copy without ids and "
                "known names, to report it:",
                mesh_line("dm", "fixture", unread_id, "--out", Slot("<FILE>")),
            ),
        )
    return () if state is None else after_ota(node, route, state)


def after_listen(
    nodes: Sequence[str],
    *,
    ignored: int,
    retry: str,
    verbose: str,
    result: tuple[Hint, ...] = (),
) -> tuple[Hint, ...]:
    """Return what follows listening.

    Args:
        nodes: The nodes whose answers were stored, in order, each once.
        ignored: How many packets were left alone.
        retry: The same command line.
        verbose: The same with ``-v``, which names why each packet was left alone.
        result: What follows the result of a transfer that was stored, if there is one.
    """
    if nodes:
        read = (
            Hint(f"Read what {node} answered:", mesh_line("dm", "show", node)) for node in nodes
        )
        return (*result, *read)[:3]
    wait = (
        "Nothing came in. Only a private message from a node in the database to this gateway "
        "counts, sent while mesh listens. Send the command from the phone app meanwhile, and "
        "listen again:"
    )
    if ignored:
        return (Hint(f"{wait[:-1]}, this time with the reason for each ignored packet:", verbose),)
    return (Hint(wait, retry),)


@dataclass(frozen=True, slots=True)
class FirmwareRow:
    """One active node, for :func:`after_firmware`.

    Attributes:
        node: Its id.
        build_env: Its recorded build, or ``""``.
        version: Its recorded version.
        behind: Whether it runs an older build of the fork than the latest one.
        managed: Whether mesh manages it, so that it may be told to send.
    """

    node: str
    build_env: str
    version: str
    behind: bool | None
    managed: bool


def after_firmware(rows: Sequence[FirmwareRow], *, seed_active: bool) -> tuple[Hint, ...]:
    """Return what follows the firmware report: how the nodes behind catch up.

    Args:
        rows: The nodes of the report.
        seed_active: Whether a transfer is noted as running, or that is unknown.
    """
    behind = [row for row in rows if row.behind]
    unknown = [row for row in behind if lora_ota_support(row.build_env) is None]
    able = [row for row in behind if lora_ota_support(row.build_env) is LoraOta.NODE]
    hints: list[Hint] = []
    pair = next(
        (
            (source, target)
            for target in able
            for source in rows
            if source.managed
            and source.behind is False
            and source.build_env.strip() == target.build_env.strip()
        ),
        None,
    )
    if able and seed_active:
        hints.append(
            Hint(
                "A transfer may be running, and mesh allows one. See:",
                mesh_line("dm", "seed-status"),
            )
        )
    elif pair is not None:
        source, target = pair
        hints.append(
            Hint(
                f"{target.node} is behind, and {source.node} has the same build and runs "
                f"{source.version}. If they are direct neighbours, see whether it may send its "
                "image:",
                Route().plans("seed", source.node, target.node),
            )
        )
    elif able:
        hints.append(
            Hint(
                f"{named([row.node for row in able])} can be updated over LoRa, but no managed "
                "node with the same build is up to date. Check a signed package to start from:",
                mesh_line("ota", "inspect", PACKAGE),
            )
        )
    if unknown:
        hints.append(
            Hint(
                f"No build is recorded for {named([row.node for row in unknown])}, so whether it "
                "takes updates over LoRa is unknown. Record it from an answer to !ver that you "
                "got in the phone app:",
                mesh_line("dm", "import", unknown[0].node, "ver", Slot("<FILE>")),
            )
        )
    return tuple(hints)
