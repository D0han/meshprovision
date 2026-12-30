"""``mesh next`` says nothing that what is stored contradicts, and loses no item.

Mostly old notes beside newer facts: a node updated in another way since, an answer of the
other end, a file that another version of mesh wrote.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest

from meshprovision.db.schema import ManagementMode
from meshprovision.dm.airtime import JOURNAL_FILENAME
from meshprovision.dm.installs import INSTALLS_FILENAME, write_installs
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.seeds import SEEDS_FILENAME
from meshprovision.errors import ExitCode
from meshprovision.learn.agreed import Agreed, remember_agreed
from meshprovision.learn.journal import database_name
from meshprovision.remote.plan_types import InstallNote
from tests.e2e.conftest import invoke
from tests.e2e.test_e2e_dm_seed import _node
from tests.e2e.test_e2e_todo import (
    _NEW,
    _NOW,
    _OLD,
    _VIA,
    Answer,
    Fleet,
    Show,
    _ago,
    _heard,
    _no_socket,
    _note,
    _probed,
    _ready,
    _sends,
    _still,
    answer,
    cache,
    fleet,
    page,
)

if TYPE_CHECKING:
    from click.testing import CliRunner

__all__ = ["_no_socket", "_probed", "_still", "answer", "cache", "fleet", "page"]

pytestmark = pytest.mark.e2e

_NEWEST: Final = "2.8.4.2612281054"
_VER_TEXT: Final = (
    (Path(__file__).parents[1] / "unit" / "dm_replies" / "ver-1.json")
    .read_text(encoding="utf-8")
    .replace("2612262108", "2612281054")
)
_VER_NEWEST: Final[list[str]] = json.loads(_VER_TEXT)["parts"]


def _seeds(page: Any) -> list[str]:
    return [command for command in page.commands if command and " dm seed " in command]


# An old note, or an old image, against what runs now


@pytest.mark.parametrize("state", ["failed", "verified", "sent"])
@pytest.mark.parametrize("now_runs", [_NEW, _NEWEST])
def test_an_ended_transfer_is_dropped_once_the_receiver_runs_that_or_newer(
    page: Show, fleet: Fleet, cache: Path, state: str, now_runs: str
) -> None:
    fleet(second={"firmware_version": now_runs})
    _note(cache, 90, finished_at=_ago(80), state=state)

    shown = page()

    assert "transfer" not in shown.kinds
    assert f"mesh dm seed deadbe01 deadbe02 {_VIA}" not in shown.commands


def test_a_retry_goes_by_what_the_sender_runs_now(page: Show, fleet: Fleet, cache: Path) -> None:
    """The note is of a newer version than the sender has by now, which is what it would send."""
    fleet(first={"firmware_version": _OLD}, second={"firmware_version": "2.8.4.2612150000"})
    _note(cache, 90, finished_at=_ago(80), state="failed")

    # The other way round it would be an update.
    assert _seeds(page()) == [f"mesh dm seed deadbe02 deadbe01 {_VIA}"]


def test_a_retry_is_named_while_the_receiver_is_older(
    page: Show, fleet: Fleet, cache: Path
) -> None:
    fleet()
    _note(cache, 90, finished_at=_ago(80), state="failed")

    shown = page()

    assert shown.kinds == ["transfer"]
    assert _seeds(shown) == [f"mesh dm seed deadbe01 deadbe02 {_VIA}"]


def test_a_retry_is_not_named_when_a_version_is_unknown(
    page: Show, fleet: Fleet, cache: Path
) -> None:
    fleet(second={"firmware_version": ""})
    _note(cache, 90, finished_at=_ago(80), state="failed")

    shown = page()

    assert shown.commands == ["mesh dm progress deadbe01"]
    assert "ended: failed" in shown.text


@pytest.mark.parametrize("ended", [True, False])
def test_what_a_node_said_it_runs_counts_before_an_older_row(
    page: Show, fleet: Fleet, cache: Path, answer: Answer, ended: bool
) -> None:
    fleet()
    answer("deadbe02", 100, *_VER_NEWEST, command=DmCommand.VER)
    if ended:
        _note(cache, 90, finished_at=_ago(80), state="failed")

    # The other way round it would be an update.
    assert _seeds(page()) == [f"mesh dm seed deadbe02 deadbe01 {_VIA}"]


def test_a_row_written_after_the_answer_counts_more(
    page: Show, fleet: Fleet, answer: Answer
) -> None:
    fleet(second={"last_updated_ts": _NOW - timedelta(hours=1)})
    answer("deadbe02", 100, *_VER_NEWEST, command=DmCommand.VER)

    assert _seeds(page()) == [f"mesh dm seed deadbe01 deadbe02 {_VIA}"]


def test_two_nodes_with_one_version_on_record_are_not_told_to_send(
    page: Show, fleet: Fleet, answer: Answer
) -> None:
    """One said that it runs a newer version, but its row does not have that yet."""
    fleet(second={"firmware_version": _NEW})
    answer("deadbe01", 1, *_VER_NEWEST, command=DmCommand.VER)

    assert page().commands == ["mesh dm record deadbe01"]


@pytest.mark.parametrize("failed_before", [False, True])
@pytest.mark.parametrize(("version", "is_named"), [(_OLD, False), (_NEW, True)])
def test_a_sender_that_holds_nothing_newer_is_not_named(
    page: Show,
    fleet: Fleet,
    cache: Path,
    answer: Answer,
    failed_before: bool,
    version: str,
    is_named: bool,
) -> None:
    """It runs a newer version than the receiver, but `mesh dm seed` would warn of its image."""
    fleet()
    if failed_before:
        _note(cache, 90, finished_at=_ago(80), state="failed")
    answer("deadbe01", 5, f"OTA ready {version} 277/277 seed")

    named = [f"mesh dm seed deadbe01 deadbe02 {_VIA}"]
    assert _seeds(page()) == (named if is_named else [])


def test_an_older_installed_image_does_not_make_a_node_run_less(
    page: Show, fleet: Fleet, answer: Answer
) -> None:
    fleet(second={"firmware_version": _NEWEST, "last_updated_ts": _NOW - timedelta(days=2)})
    answer("deadbe02", 1, f"OTA installed {_OLD} 277/277 seed")

    shown = page()

    # Neither is told to send: one would send a downgrade, the other holds the older image.
    assert _seeds(shown) == []
    assert f"deadbe01 runs {_NEW}, and deadbe02 has the same build and runs {_NEWEST}" in shown.text


def test_a_node_that_may_run_the_image_by_now_is_asked_and_sent_nothing(
    page: Show, fleet: Fleet, answer: Answer
) -> None:
    fleet(second={"last_updated_ts": _NOW - timedelta(hours=2)})
    answer("deadbe02", 1, f"OTA installed {_NEW} 277/277 seed")

    shown = page()

    assert _seeds(shown) == []
    assert "mesh dm ask deadbe02 ver --gateway deadbe0a --dry-run" in shown.commands
    assert f"holds {_NEW} as installed" in shown.text


def test_an_image_that_ver_settled_is_not_asked_about_again(
    page: Show, fleet: Fleet, answer: Answer
) -> None:
    fleet(second={"last_updated_ts": _NOW - timedelta(hours=9)})
    image = f"OTA installed {_NEW} 277/277 seed"
    ver = f"FW {_OLD} @b91ac37 rak4631-tiny-router"
    answer("deadbe02", 3, f"{ver}\n{image}", command=DmCommand.VER)
    before = page()
    answer("deadbe02", 1, image)

    shown = page()

    assert _seeds(before) == _seeds(shown) == [f"mesh dm seed deadbe01 deadbe02 {_VIA}"]
    assert "as installed" not in shown.text


@pytest.mark.parametrize(
    ("version", "hours", "is_settled"),
    [
        (_OLD, 0.5, True),
        (_OLD, 1, False),  # no later than the answer
        (_OLD, 1.5, False),
        (_OLD, None, False),  # nobody knows from when
        (_NEW, 0.5, False),  # not what the database has
    ],
)
def test_a_website_that_confirms_the_recorded_version_later_ends_the_question(
    page: Show,
    fleet: Fleet,
    answer: Answer,
    cache: Path,
    version: str,
    hours: float | None,
    is_settled: bool,
) -> None:
    database = fleet(second={"last_updated_ts": _NOW - timedelta(hours=9)})
    answer("deadbe02", 1, f"OTA installed {_NEW} 277/277 seed")
    said = Agreed(version, None if hours is None else _NOW - timedelta(hours=hours))
    found = {("deadbe02", "firmware_version"): said}
    assert remember_agreed(cache, database_name(database), found)

    shown = page()

    assert _seeds(shown) == ([f"mesh dm seed deadbe01 deadbe02 {_VIA}"] if is_settled else [])
    assert ("as installed" in shown.text) is not is_settled


@pytest.mark.parametrize("is_in_doubt", [False, True])
def test_a_failed_transfer_is_not_offered_to_a_node_that_may_run_something_newer(
    page: Show, fleet: Fleet, answer: Answer, cache: Path, is_in_doubt: bool
) -> None:
    fleet(second={"last_updated_ts": _NOW - timedelta(hours=20)})
    if is_in_doubt:
        answer("deadbe02", 15, "OTA installed 2.8.4.2612262200 277/277 seed")
    _note(cache, 12, finished_at=_ago(10), state="failed")

    shown = page()

    asks = "mesh dm ask deadbe02 ver --gateway deadbe0a --dry-run"
    assert _seeds(shown) == ([] if is_in_doubt else [f"mesh dm seed deadbe01 deadbe02 {_VIA}"])
    assert (asks in shown.commands) is is_in_doubt


@pytest.mark.parametrize("why", ["hub", "transfer"])
def test_a_node_is_not_asked_about_its_image_without_reason(
    page: Show, fleet: Fleet, answer: Answer, cache: Path, why: str
) -> None:
    """The images of a hub are not its own, and a node that receives one is busy."""
    build = {"build_env": "rak4631-ota-hub"} if why == "hub" else {}
    fleet(second={"last_updated_ts": _NOW - timedelta(hours=2), **build})
    answer("deadbe02", 1, f"OTA installed {_NEW} 277/277 seed")
    if why == "transfer":
        _note(cache, 0.5)

    shown = page()

    assert "as installed" not in shown.text
    assert not any(command and "deadbe02 ver" in command for command in shown.commands)


@pytest.mark.parametrize(
    ("hours", "row_hours", "command"),
    [
        (90 * 24, 1, "mesh dm ask deadbe01 ota --gateway deadbe0a --dry-run"),
        (30, 40, "mesh dm ask deadbe01 ota --gateway deadbe0a --dry-run"),
        (5, 1, "mesh dm ask deadbe01 ota --gateway deadbe0a --dry-run"),
        (5, 40, "mesh fleet firmware"),
    ],
)
def test_a_node_behind_is_told_also_when_the_sender_holds_no_update(
    page: Show, fleet: Fleet, answer: Answer, hours: float, row_hours: float, command: str
) -> None:
    fleet(first={"last_updated_ts": _NOW - timedelta(hours=row_hours)})
    answer("deadbe01", hours, f"OTA installed {_OLD} 277/277 seed")

    shown = page()

    assert shown.commands == [command]
    assert f"deadbe02 runs {_OLD}" in shown.text
    assert f"holds {_OLD}" in shown.text
    assert "Nothing to do" not in shown.text


def test_the_image_held_is_named_when_it_is_not_what_the_sender_runs(
    page: Show, fleet: Fleet, answer: Answer
) -> None:
    fleet(first={"firmware_version": _NEWEST, "last_updated_ts": _NOW - timedelta(hours=1)})
    answer("deadbe01", 5, f"OTA installed {_NEW} 277/277 seed")

    shown = page()

    assert len(_seeds(shown)) == 1
    assert f"runs {_NEWEST} and holds the image {_NEW}" in shown.text


@pytest.mark.parametrize(("days", "is_old"), [(0.5, False), (3, True)])
def test_nothing_to_do_by_old_facts_is_said_as_such(
    page: Show, fleet: Fleet, days: float, is_old: bool
) -> None:
    database = fleet(second={"firmware_version": _NEW})
    then = _ago(days * 24)
    os.utime(database, (then, then))

    shown = page()

    assert shown.items == []
    old = "Nothing to do by what is stored here, but the newest of that is 3 days old."
    assert (old in shown.text) is is_old
    assert ("\nNothing to do.\n" in shown.text) is not is_old


@pytest.mark.parametrize("hours", [0.5, 5])
def test_an_older_image_than_what_runs_is_not_to_be_installed(
    page: Show, fleet: Fleet, answer: Answer, hours: float
) -> None:
    fleet(first={"firmware_version": _NEWEST}, second={"firmware_version": _NEWEST})
    answer("deadbe02", hours, _ready())

    assert page().items == []


@pytest.mark.parametrize("state", ["stopped"])
def test_a_transfer_somebody_stopped_is_not_offered_again(
    page: Show, fleet: Fleet, cache: Path, state: str
) -> None:
    fleet()
    _note(cache, 9, finished_at=_ago(1), state=state)

    assert "transfer" not in page().kinds


# Both ends of a running transfer


def test_the_receiver_tells_how_far_it_is_when_the_sender_did_not(
    page: Show, fleet: Fleet, cache: Path, answer: Answer
) -> None:
    fleet()
    _note(cache, 11)
    answer("deadbe02", 1, f"OTA rx {_NEW} 150/277")
    due = page()
    answer("deadbe02", 0.2, f"OTA rx {_NEW} 160/277")
    waits = page()

    assert "nothing is stored" not in due.text
    assert "deadbe02 said 1 h ago that it has 150 of 277 parts (54 %)" in due.text
    assert due.commands == [f"mesh dm ask deadbe01 ota {_VIA}"]
    assert "160 of 277 parts (57 %)" in waits.text
    assert waits.commands == ["mesh dm progress deadbe01"]


def test_a_receiver_with_the_whole_image_is_said_to_have_it(
    page: Show, fleet: Fleet, cache: Path, answer: Answer
) -> None:
    fleet()
    _note(cache, 11)
    answer("deadbe02", 0.5, _ready())

    shown = page()

    assert "deadbe02 said 30 min ago that it has the whole image" in shown.items[0]["text"]
    assert shown.commands == [
        f"mesh dm ask deadbe01 ota {_VIA}",
        f"mesh dm install deadbe02 {_VIA}",
    ]


def test_an_answer_about_something_else_is_not_denied(
    page: Show, fleet: Fleet, cache: Path, answer: Answer
) -> None:
    fleet()
    _note(cache, 11)
    answer("deadbe01", 2, *_VER_NEWEST, command=DmCommand.VER)
    answer("deadbe02", 1, f"OTA rx {_OLD} 150/277")

    text = page().items[0]["text"]

    assert "no answer stored since tells of that transfer" in text
    assert "150" not in text


# What the node said to !install


@pytest.mark.parametrize(
    ("said", "told", "command"),
    [
        ("OK installing, rebooting in a few seconds", "answered that it installs it", "ver"),
        ("ALREADY installed (running this image)", "answered that it runs it already", "ver"),
        (
            "NOT READY (image incomplete or unverified, see !ota)",
            "answered that the image is not ready",
            "ota",
        ),
        ("BUSY (transfer or seed running, see !ota)", "no answer stored since says", "ver"),
    ],
)
@pytest.mark.parametrize("asked", [DmCommand.INSTALL, None])
def test_the_answer_to_an_install_is_not_denied(
    page: Show,
    fleet: Fleet,
    cache: Path,
    answer: Answer,
    said: str,
    told: str,
    command: str,
    asked: DmCommand | None,
) -> None:
    fleet()
    answer("deadbe02", 0.6, _ready())
    assert write_installs(cache, (InstallNote("!deadbe02", _ago(0.5)),))
    answer("deadbe02", 0.499, said, command=asked)

    [item] = [item for item in page().items if item["kind"] == "install"]

    assert told in item["text"]
    assert item["command"] == f"mesh dm ask deadbe02 {command} {_VIA}"


def test_an_observed_node_is_not_told_to_install(
    page: Show, fleet: Fleet, cache: Path, answer: Answer
) -> None:
    fleet(second={"management": ManagementMode.OBSERVED, "watch": "quiet"})
    answer("deadbe02", 0.5, _ready())
    ready = page()
    _note(cache, 9, finished_at=_ago(1), state="verified")

    assert "install" not in ready.kinds
    assert "transfer" not in page().kinds


# Files of another shape


def _write_note(cache: Path, **more: Any) -> None:
    entry = {
        "node_id": "deadbe01",
        "target_id": "deadbe02",
        "asked_at": _ago(9),
        "version": _NEW,
        "confirmed": True,
        "finished_at": _ago(1),
        **more,
    }
    path = cache / SEEDS_FILENAME
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "seeds": [entry]}), encoding="utf-8")


@pytest.mark.parametrize("state", ["weird", "sending", "idle", "starting"])
def test_a_state_mesh_cannot_place_is_quoted_and_nothing_is_sent_again(
    page: Show, fleet: Fleet, cache: Path, state: str
) -> None:
    fleet()
    _write_note(cache, state=state)

    shown = page()

    assert shown.commands == ["mesh dm progress deadbe01"]
    assert f"ended: {state}" in shown.text


def test_an_unknown_state_of_a_transfer_that_is_not_over_is_harmless(
    page: Show, fleet: Fleet, cache: Path
) -> None:
    fleet()
    _write_note(cache, state="weird", finished_at=None)

    assert page().commands == [f"mesh dm ask deadbe01 ota {_VIA}"]


def test_unreadable_notes_of_installs_and_airtime_name_their_file(
    page: Show, fleet: Fleet, cache: Path
) -> None:
    fleet()
    for name in (INSTALLS_FILENAME, JOURNAL_FILENAME):
        path = cache / name
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_text("{", encoding="utf-8")

    items = page().items

    assert [item["kind"] for item in items[:2]] == ["setup", "install"]
    assert JOURNAL_FILENAME in items[0]["text"]
    assert INSTALLS_FILENAME in items[1]["text"]


# Nothing is lost


def test_a_broken_template_does_not_hide_broken_fleets(
    env: dict[str, str], page: Show, fleet: Fleet
) -> None:
    fleet()
    template = Path(env["MESHPROVISION_TEMPLATE_PATH"])
    template.write_text("lora: [", encoding="utf-8")
    (template.parent / "fleets.yaml").write_text("fleets: [", encoding="utf-8")

    shown = page()

    assert shown.commands == ["mesh template validate", "mesh template validate"]
    assert [item["text"].split(" does")[0] for item in shown.items] == [
        "The template",
        "fleets.yaml",
    ]


def test_broken_fleets_are_told_when_the_fleet_asked_for_is_only_there(
    env: dict[str, str], page: Show, fleet: Fleet
) -> None:
    fleet()
    template = Path(env["MESHPROVISION_TEMPLATE_PATH"])
    (template.parent / "fleets.yaml").write_text("fleets: [", encoding="utf-8")

    shown = page("--fleet", "hills")

    assert shown.code == ExitCode.CONFIG
    assert shown.document["partial"] is True
    assert "fleets.yaml does not load" in shown.text


def test_a_late_critical_node_that_may_not_be_asked_leads_to_what_is_stored(
    page: Show, fleet: Fleet, cache: Path
) -> None:
    fleet(
        second={"watch": "critical", "firmware_version": _NEW, "authorized_admin_keys": ()},
    )
    _heard(cache, heard=72, asked=0.5)

    [item] = [item for item in page().items if item["kind"] == "critical"]

    assert item["blocked_by"]
    assert item["command"] == "mesh health deadbe02 --no-fetch"


def test_the_rest_is_shown_with_the_options_of_this_run(
    runner: CliRunner, env: dict[str, str], fleet: Fleet, answer: Answer, seed_db: Fleet
) -> None:
    nodes = [
        _node(f"deadbe{n:02x}", f"E{n}", firmware_version=_OLD, fleet="town") for n in range(1, 10)
    ]
    database = str(seed_db(nodes=nodes))
    for node in nodes:
        answer(node.node_id, 5, _ready())

    shown = invoke(runner, ["--db-path", database, "next", "--fleet", "town"], env).stderr

    assert f"more (`mesh --db-path {database} next --fleet town --all`)" in shown


def test_a_running_transfer_with_both_ends_goes_by_the_sender(
    page: Show, fleet: Fleet, cache: Path, answer: Answer
) -> None:
    fleet()
    _note(cache, 11)
    answer("deadbe01", 0.5, _sends(104))
    answer("deadbe02", 0.4, f"OTA rx {_NEW} 105/277")

    assert "with 104 of 277 parts" in page().text


def test_an_observed_receiver_with_the_image_is_left_to_its_owner(
    page: Show, fleet: Fleet, cache: Path
) -> None:
    fleet(second={"management": ManagementMode.OBSERVED, "watch": "quiet"})
    _note(cache, 9, finished_at=_ago(1), state="verified")

    assert "transfer" not in page().kinds
