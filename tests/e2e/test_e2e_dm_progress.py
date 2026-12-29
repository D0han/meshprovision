"""``mesh dm progress``, and the same estimate after ``ask ota`` and in ``seed-status``.

The clock stands still at ``_NOW``, so the ages in the output are exact. The last part runs
the recipe "Watching a transfer" of the cookbook.
"""

from __future__ import annotations

import base64
import json
import re
import shlex
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest
from meshtastic.protobuf import mesh_pb2

from meshprovision.db.keys import KeyRecord
from meshprovision.db.schema import KeyType, ref_for
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.seeds import SEEDS_FILENAME, write_seeds
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import ExitCode
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import SeedNote
from tests.e2e.conftest import invoke
from tests.e2e.test_e2e_dm_seed import (  # noqa: F401  (fixtures)
    _node,
    nodes,
    run,
    seed_nodes,
    terminal,
)
from tests.e2e.test_e2e_dm_transmit import (
    _GATEWAY_KEY,
    _TARGET_KEY,
    _daemon,
    _packets,
    _reply,
    _settings,
    _short_waits,
)
from tests.hint_lines import next_block, next_commands

if TYPE_CHECKING:
    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

__all__ = ["_short_waits"]

_OLD: Final = "2.8.4.2612010000"
_VERSION: Final = "2.8.4.2612262108"
_NOW: Final = datetime(2026, 12, 29, 14, tzinfo=UTC)
_ASK: Final = "mesh dm ask deadbe0{} ota --gateway <GATEWAY> --dry-run"

Answer = Callable[..., None]


@pytest.fixture
def cache(env: dict[str, str]) -> Path:
    path = Path(env["MESHPROVISION_CACHE_DIR"])
    path.mkdir(mode=0o700, exist_ok=True)
    return path


@pytest.fixture
def still(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commands under test see ``_NOW``."""
    for module in ("dm_progress", "dm_next", "dm_seed"):
        monkeypatch.setattr(f"meshprovision.cli.{module}.time.time", _NOW.timestamp)


@pytest.fixture
def answer(cache: Path) -> Answer:
    def _add(node: str, hours_ago: float, text: str, command: DmCommand | None = None) -> None:
        then = _NOW - timedelta(hours=hours_ago)
        store = ReplyStore(cache / REPLIES_DIRNAME, clock=lambda: then)
        store.add(NodeId.from_hex(node), command or DmCommand.OTA, [text])

    return _add


def _sends(done: int, state: str = "sending", more: str = "") -> str:
    return (
        f"OTA installed {_VERSION} 277/277 seed\nseed !deadbe02 {state} {done}/277{more}\n"
        "!seed duty 2.0%"
    )


def _receives(done: int, version: str = _VERSION) -> str:
    return f"OTA rx {version} {done}/277\nnode receiving\n!seed duty 2.0%"


def _note(cache: Path, hours_ago: float, **more: Any) -> None:
    at = (_NOW - timedelta(hours=hours_ago)).timestamp()
    note = SeedNote("!deadbe01", "!deadbe02", at, _VERSION, confirmed=True, **more)
    assert write_seeds(cache, (note,))


def _show(runner: CliRunner, env: dict[str, str], node: str = "deadbe01") -> Result:
    result = invoke(runner, ["dm", "progress", node], env)
    assert (result.exit_code, result.stdout) == (ExitCode.OK, ""), result.stderr
    return result


def _json(runner: CliRunner, env: dict[str, str], node: str = "deadbe01") -> dict[str, Any]:
    result = invoke(runner, ["dm", "progress", node, "--json"], env)
    assert result.exit_code == ExitCode.OK, result.stderr
    assert "Next:" not in result.stderr
    document = json.loads(result.stdout)
    assert isinstance(document, dict)
    return document


@pytest.mark.usefixtures("still")
def test_both_ends_of_a_running_transfer(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    _note(cache, 11)
    answer("deadbe01", 10.5, _sends(4))
    answer("deadbe01", 0.5, _sends(104))
    answer("deadbe02", 1, _receives(101))

    sender, receiver = _show(runner, env), _show(runner, env, "deadbe02")

    assert sender.stderr == (
        "!deadbe01, by its last answer to !ota, stored 2026-12-29 13:30:00 UTC, 30 min ago:\n"
        f"  image it holds: {_VERSION}, installed, 277 of 277 parts (100 %)\n"
        "  image it sends to !deadbe02: sending, 104 of 277 parts (37 %)\n"
        "    About 17 h left at the newest answer, 30 min ago, at 10 parts per hour: by 2 answers "
        "over 10 h. Some are 10 h apart: a pause or a new start between them would not show.\n"
        "Transfer !deadbe01 -> !deadbe02, asked for 2026-12-29 03:00:00 UTC; not known to be "
        "over:\n"
        "  sender !deadbe01: 104 of 277 parts (37 %) confirmed, stored 2026-12-29 13:30:00 UTC, "
        "30 min ago\n"
        "  receiver !deadbe02: 101 of 277 parts (36 %) there, stored 2026-12-29 13:00:00 "
        "UTC, 1 h ago\n"
        "    No estimate: a rate needs two answers that count parts, and there is one. Ask again: "
        "`mesh dm ask deadbe02 ota --gateway GW --transmit`.\n"
        "Next:\n"
        "  - deadbe01 has sent 104 of 277 parts (37 %), about 17 h more at 10 parts per hour (from "
        "answers up to 10 h apart). Ask again in about 2 h:\n"
        f"      {_ASK.format(1)}\n"
    )
    assert f"  image it holds: {_VERSION}, rx, 101 of 277 parts (36 %)\n" in receiver.stderr
    assert "sender !deadbe01: 104 of 277" in receiver.stderr
    assert "at 10 parts per hour" in receiver.stderr
    assert next_commands(receiver.stderr) == [_ASK.format(2)]


@pytest.mark.usefixtures("still")
def test_the_json_document_has_the_same_facts_and_a_fixed_shape(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    _note(cache, 5)
    answer("deadbe01", 4, _sends(4, more=" zigzag 12% x3 loud"))
    answer("deadbe01", 0, _sends(44, more=" zigzag 12% x3 loud"))

    estimate = {
        "basis": "rate",
        "samples": 2,
        "parts_per_hour": 10.0,
        "seconds_left": 83880,
        "ask_again_seconds": 9972,
        "span_seconds": 14400,
        "widest_gap_seconds": 14400,
        "still_seconds": 0,
        "new_parts": 40,
        "cut_off_by": None,
    }
    stored = {"stored_at": "2026-12-29T14:00:00+00:00", "age_seconds": 0}
    sends = {
        "target_id": "deadbe02",
        **stored,
        "state": "sending",
        "version": _VERSION,
        "done": 44,
        "total": 277,
        "percent": 15,
        "estimate": estimate,
        "airtime_percent": 12.0,
    }
    nothing = {**estimate, "basis": "not_running", "samples": 1}
    nothing |= {"parts_per_hour": None, "seconds_left": None, "ask_again_seconds": 3600}
    nothing |= {"span_seconds": 0, "widest_gap_seconds": 0, "new_parts": 0}
    assert _json(runner, env) == {
        "node_id": "deadbe01",
        "holds": {
            **stored,
            "state": "installed",
            "version": _VERSION,
            "done": 277,
            "total": 277,
            "percent": 100,
            "estimate": nothing,
        },
        "sends": sends,
        "transfer": {
            "node_id": "deadbe01",
            "target_id": "deadbe02",
            "asked_at": "2026-12-29T09:00:00+00:00",
            "finished_at": None,
            "state": None,
            "sender": sends,
            "receiver": None,
            "receiver_holds_other_image": False,
        },
        "newest_unread": False,
        "unusable": 0,
        "future_dated": 0,
    }


@pytest.mark.usefixtures("still")
def test_another_share_of_airtime_and_an_end_not_heard_are_told(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    _note(cache, 5)
    answer("deadbe01", 1, _sends(44, more=" zigzag 12% x3"))

    result = _show(runner, env)

    assert "It sends at 12 % airtime, not the usual 2 %" in result.stderr
    assert "receiver !deadbe02: nothing stored since then" in result.stderr
    assert next_commands(result.stderr) == [_ASK.format(1), _ASK.format(2)]


def test_without_any_answer_it_says_how_to_get_one(runner: CliRunner, env: dict[str, str]) -> None:
    result, document = _show(runner, env), _json(runner, env)

    assert "No answer of !deadbe01 to !ota is stored." in result.stderr
    assert next_commands(result.stderr) == [_ASK.format(1)]
    assert [document[name] for name in ("holds", "sends", "transfer")] == [None] * 3
    assert not (Path(env["MESHPROVISION_CACHE_DIR"]) / "dm").exists()


@pytest.mark.usefixtures("still")
def test_answers_from_before_the_transfer_do_not_count(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    """It was stopped and started again; the count went on from where it was."""
    answer("deadbe01", 10, _sends(3))
    answer("deadbe01", 9, _sends(14))
    answer("deadbe02", 9, _receives(4))
    _note(cache, 3)
    before, older = _json(runner, env)["transfer"], _estimate(runner, env)
    answer("deadbe01", 2, _sends(44))
    answer("deadbe01", 1, _sends(54))

    after = _json(runner, env)

    assert (before["sender"], before["receiver"]) == (None, None)
    assert older["samples"] == 1  # a rate from before the new start would be of another transfer
    assert after["sends"]["estimate"]["samples"] == 2
    assert after["sends"]["estimate"]["parts_per_hour"] == 10.0


@pytest.mark.usefixtures("still")
def test_a_receiver_with_another_image_is_not_counted_as_progress(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    _note(cache, 5)
    answer("deadbe01", 2, _sends(44))
    answer("deadbe02", 1, _receives(200, _OLD))

    assert f"holds another image, {_OLD}" in _show(runner, env).stderr
    assert _json(runner, env)["transfer"]["receiver_holds_other_image"] is True


@pytest.mark.usefixtures("still")
def test_a_stop_ends_the_row(runner: CliRunner, env: dict[str, str], answer: Answer) -> None:
    answer("deadbe01", 5, _sends(4))
    answer("deadbe01", 4, "OK seed stopped", DmCommand.SEED_STOP)

    stopped = _show(runner, env)
    answer("deadbe01", 1, _sends(44))
    again = _json(runner, env)["sends"]["estimate"]

    assert "image it sends" not in stopped.stderr
    assert next_block(stopped.stderr) == ""
    assert (again["basis"], again["cut_off_by"]) == ("one_sample", "restart")


@pytest.mark.usefixtures("still")
@pytest.mark.parametrize(
    ("state", "command"),
    [
        ("verified", _ASK.format(2)),
        ("failed", "mesh dm seed deadbe01 deadbe02 --gateway <GATEWAY> --dry-run"),
    ],
)
def test_a_result_the_node_wrote_by_itself_is_newer_than_its_last_answer(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer, state: str, command: str
) -> None:
    _note(cache, 9)
    answer("deadbe01", 5, _sends(4))
    answer("deadbe01", 1, f"OTA seed !deadbe02 {state} 277/277", DmCommand.VER)

    result = _show(runner, env)

    assert f"sends to !deadbe02: {state}, 277 of 277 parts (100 %), stored" in result.stderr
    assert "No estimate" not in result.stderr
    assert next_commands(result.stderr)[0] == command


def _estimate(runner: CliRunner, env: dict[str, str], node: str = "deadbe01") -> dict[str, Any]:
    document = _json(runner, env, node)
    found = document["sends" if node == "deadbe01" else "holds"]["estimate"]
    assert isinstance(found, dict)
    return found


@pytest.mark.usefixtures("still")
def test_the_parts_a_receiver_kept_are_no_speed(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    """The sender learns them only while it starts."""
    _note(cache, 5)
    answer("deadbe01", 4, _sends(0, "starting"))
    first = _estimate(runner, env)
    answer("deadbe01", 3, _sends(200))
    jumped = _estimate(runner, env)
    answer("deadbe01", 2, _sends(210))
    after = _estimate(runner, env)

    assert (first["basis"], jumped["basis"]) == ("no_count", "one_sample")
    assert (after["basis"], after["samples"], after["parts_per_hour"]) == ("rate", 2, 10.0)
    assert after["cut_off_by"] is None


@pytest.mark.usefixtures("still")
def test_another_share_of_airtime_starts_both_ends_anew(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    """Only the sender names the share, so its answers have to cut off those of the receiver."""
    slow = " zigzag 0.5% x3 loud"
    _note(cache, 20)
    for hours_ago, done in ((19, 10), (10, 100)):
        answer("deadbe01", hours_ago, _sends(done))
        answer("deadbe02", hours_ago, _receives(done))
    answer("deadbe01", 1, _sends(102, more=slow))
    answer("deadbe02", 0.9, _receives(102))

    sender, receiver = _estimate(runner, env), _estimate(runner, env, "deadbe02")

    assert (sender["basis"], sender["cut_off_by"]) == ("one_sample", "other_airtime")
    assert (receiver["basis"], receiver["cut_off_by"]) == ("one_sample", "other_airtime")
    assert receiver["ask_again_seconds"] == 4 * 3600
    assert "another share of airtime then" in _show(runner, env).stderr


@pytest.mark.usefixtures("still")
def test_a_count_named_while_the_sender_starts_is_no_base(
    runner: CliRunner, env: dict[str, str], answer: Answer
) -> None:
    answer("deadbe01", 2, _sends(5, "starting"))
    answer("deadbe01", 1, _sends(200))

    assert _estimate(runner, env)["basis"] == "one_sample"


@pytest.mark.usefixtures("still")
def test_the_share_alone_starts_the_row_anew(
    runner: CliRunner, env: dict[str, str], answer: Answer
) -> None:
    answer("deadbe01", 9, _sends(5))
    answer("deadbe01", 1, _sends(100, more=" zigzag 0.5% loud"))

    assert _estimate(runner, env)["cut_off_by"] == "other_airtime"


@pytest.mark.usefixtures("still")
def test_a_receiver_first_asked_after_the_change_has_nothing_left_out(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    _note(cache, 20)
    answer("deadbe01", 19, _sends(10))
    answer("deadbe01", 1, _sends(102, more=" zigzag 0.5% loud"))
    answer("deadbe02", 0.9, _receives(102))

    assert _estimate(runner, env, "deadbe02")["cut_off_by"] is None


@pytest.mark.usefixtures("still")
def test_what_the_sender_does_for_another_node_leaves_the_receiver_alone(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    _note(cache, 20)
    for hours_ago, more in ((19, ""), (1, " zigzag 0.5% loud")):
        answer("deadbe01", hours_ago, _sends(50, more=more).replace("deadbe02", "deadbe03"))
    answer("deadbe02", 10.9, _receives(10))
    answer("deadbe02", 0.9, _receives(110))

    document = _json(runner, env, "deadbe02")

    for holding in (document["holds"], document["transfer"]["receiver"]):
        assert holding["estimate"]["basis"] == "rate"
        assert holding["estimate"]["parts_per_hour"] == 10.0


@pytest.mark.usefixtures("still")
def test_the_next_step_after_show_goes_by_no_answer_from_the_future(
    runner: CliRunner, env: dict[str, str], answer: Answer
) -> None:
    answer("deadbe01", 1, _sends(44))
    answer("deadbe01", -48, _sends(200))

    result = invoke(runner, ["dm", "show", "deadbe01"], env)

    assert "sent 44 of 277" in next_block(result.stderr)


@pytest.mark.usefixtures("still")
def test_a_repeat_count_and_a_share_not_named_are_the_usual_ones(
    runner: CliRunner, env: dict[str, str], answer: Answer
) -> None:
    answer("deadbe01", 3, _sends(4))
    answer("deadbe01", 2, _sends(14, more=" zigzag 2% x1 loud"))
    same = _estimate(runner, env)
    answer("deadbe01", 1, _sends(24, more=" zigzag 2% x3 loud"))

    assert (same["basis"], same["samples"]) == ("rate", 2)
    assert _estimate(runner, env)["cut_off_by"] == "other_airtime"


@pytest.mark.usefixtures("still")
def test_answers_dated_in_the_future_do_not_count_and_are_told(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    _note(cache, 5)
    answer("deadbe01", 4, _sends(4))
    answer("deadbe01", 0, _sends(44))
    answer("deadbe01", -48, _sends(200))
    answer("deadbe02", -48, _receives(200))

    shown, document = _show(runner, env), _json(runner, env)
    ended = SeedNote("!deadbe01", "!deadbe02", 1e9, _OLD, finished_at=1.1e9, state="verified")
    noted = SeedNote("!deadbe01", "!deadbe02", _NOW.timestamp() - 5 * 3600, _VERSION)
    assert write_seeds(cache, (ended, noted))
    status = invoke(runner, ["dm", "seed-status"], env)

    assert document["sends"]["done"] == 44
    assert document["transfer"]["receiver"] is None
    assert document["future_dated"] == 2
    for result in (shown, status):
        said = " ".join(result.stderr.split())
        assert said.count("2 stored reply file(s) are dated in the future") == 1
        assert "44 of 277" in said or "10 parts per hour" in said


@pytest.mark.usefixtures("still")
def test_a_clock_a_little_ahead_does_no_harm(
    runner: CliRunner, env: dict[str, str], answer: Answer
) -> None:
    answer("deadbe01", -4 / 60, _sends(44))

    document = _json(runner, env)

    assert (document["sends"]["age_seconds"], document["future_dated"]) == (0, 0)


@pytest.mark.usefixtures("still")
def test_a_result_beside_an_answer_that_names_no_transfer_counts(
    runner: CliRunner, env: dict[str, str], answer: Answer
) -> None:
    text = f"OTA installed {_VERSION} 277/277 seed\n!seed duty 2.0%"
    answer("deadbe01", 1, f"{text}\nOTA seed !deadbe02 verified 277/277")
    assert _json(runner, env)["sends"]["state"] == "verified"
    answer("deadbe01", 0.5, text)
    assert _json(runner, env)["sends"] is None


@pytest.mark.usefixtures("still")
def test_a_result_that_says_sent_is_an_end_too(
    runner: CliRunner, env: dict[str, str], answer: Answer
) -> None:
    """In an answer to ``!ota`` the same word means that the receiver still checks."""
    answer("deadbe01", 1, "OTA seed !deadbe02 sent 270/277", DmCommand.VER)

    assert _json(runner, env)["sends"]["estimate"]["basis"] == "not_running"


def test_a_running_transfer_is_shown_before_a_later_one_that_is_over(
    runner: CliRunner, env: dict[str, str], cache: Path
) -> None:
    running = SeedNote("!deadbe01", "!deadbe02", 1e9, _VERSION)
    over = SeedNote("!deadbe03", "!deadbe01", 1.1e9, _VERSION, finished_at=1.2e9)
    assert write_seeds(cache, (running, over))

    assert _json(runner, env)["transfer"]["target_id"] == "deadbe02"


@pytest.mark.usefixtures("still")
def test_a_finished_transfer_gives_way_to_a_later_one_to_another_node(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    finished = (_NOW - timedelta(hours=5)).timestamp()
    _note(cache, 9, finished_at=finished, state="verified")
    assert _json(runner, env)["transfer"]["state"] == "verified"
    answer("deadbe01", 1, _sends(4).replace("deadbe02", "deadbe03"))

    assert _json(runner, env)["transfer"] is None


def test_a_node_that_was_too_busy_has_no_transfer(
    runner: CliRunner, env: dict[str, str], cache: Path
) -> None:
    _note(cache, 1, state="busy")

    assert _json(runner, env)["transfer"] is None


@pytest.mark.usefixtures("still")
def test_what_cannot_be_read_is_told_and_the_rest_is_shown(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    answer("deadbe01", 2, _sends(4))
    answer("deadbe01", 1, "OTA in words nobody knows")
    (cache / SEEDS_FILENAME).write_text("{")
    (cache / REPLIES_DIRNAME / "deadbe01-20261228T200000Z.json").write_text("{")

    result, document = _show(runner, env), _json(runner, env)

    said = " ".join(result.stderr.split())
    assert "cannot read the newest answer of !deadbe01" in said
    assert "seeds.json) cannot be read" in said
    assert "1 stored reply file(s)" in said
    assert "4 of 277 parts" in said
    assert (document["newest_unread"], document["unusable"]) == (True, 1)


@pytest.mark.usefixtures("still")
def test_the_status_shows_the_same_estimate(
    runner: CliRunner, env: dict[str, str], cache: Path, answer: Answer
) -> None:
    _note(cache, 5)
    answer("deadbe01", 4, _sends(4))
    answer("deadbe01", 0, _sends(44))

    text = invoke(runner, ["dm", "seed-status"], env)
    status = json.loads(invoke(runner, ["dm", "seed-status", "--json"], env).stdout)

    line = "About 23 h left at the newest answer, 1 min ago, at 10 parts per hour: by 2 answers"
    assert line in text.stderr
    assert line in _show(runner, env).stderr
    assert next_commands(text.stderr)[0] == "mesh dm progress deadbe01"
    assert status["seeds"][0]["estimate"] == _json(runner, env)["sends"]["estimate"]


@pytest.mark.parametrize(
    ("before", "after", "left"),
    [
        (_sends(4), _sends(44), "sent 44 of 277 parts (15 %), about 23 h more at 10 parts"),
        (_receives(4), _receives(44), "44 of 277 parts of the image (15 %), about 23 h more"),
    ],
)
def test_the_second_answer_ends_with_the_time_left(
    run: Callable[..., Result],  # noqa: F811
    cache: Path,
    before: str,
    after: str,
    left: str,
) -> None:
    then = datetime.now(tz=UTC) - timedelta(hours=4)
    store = ReplyStore(cache / REPLIES_DIRNAME, clock=lambda: then)
    store.add(NodeId.from_hex("deadbe01"), DmCommand.OTA, [before])

    result = run(_daemon(_reply(after)), command=("ask", "deadbe01", "ota"), typed=None)

    assert left in next_block(result.stderr)
    assert "Ask again in about 3 h:" in next_block(result.stderr)
    assert next_commands(result.stderr) == [
        "mesh dm ask deadbe01 ota --gateway deadbe0a --host 192.0.2.1 --transmit",
        "mesh dm progress deadbe01",
    ]


# --- the warning before a seed ----------------------------------------------------

_REFRESH: Final = "`mesh dm ask deadbe01 directs --gateway deadbe0a --transmit`"


def _directs(cache: Path, neighbor: str, hours_ago: float = 1.0) -> None:
    then = datetime.now(tz=UTC) - timedelta(hours=hours_ago)
    store = ReplyStore(cache / REPLIES_DIRNAME, clock=lambda: then)
    text = f"DIR 1/1 n=1\n!{neighbor} EX -1.0 4m"
    store.add(NodeId.from_hex("deadbe01"), DmCommand.DIRECTS, [text])


@pytest.mark.usefixtures("terminal")
def test_a_receiver_not_listed_is_warned_of_before_the_question_and_may_still_be_sent(
    run: Callable[..., Result],  # noqa: F811
    cache: Path,
) -> None:
    _directs(cache, "deadbe03")
    refusing, sending = _daemon(), _daemon(_reply("NOT DIRECT !deadbe02 (see !directs)"))

    declined = run(refusing, typed="no\n")
    sent = run(sending)

    said = " ".join(declined.stderr.split())
    assert "warning: !deadbe02 is not in the list of direct neighbours of !deadbe01" in said
    assert "stored 1 h ago" in said
    assert _REFRESH in said
    assert said.index(_REFRESH) < said.index("Type EX02")
    assert refusing.received == []
    assert len(_packets(sending)) == 1
    assert next_commands(sent.stderr) == [
        "mesh dm ask deadbe01 directs --gateway deadbe0a --host 192.0.2.1 --transmit"
    ]


@pytest.mark.parametrize(
    ("neighbor", "hours_ago", "warns"),
    [("deadbe03", 1.0, True), ("deadbe03", 25.0, False), ("deadbe02", 1.0, False)],
)
def test_the_dry_run_has_the_same_warning_and_is_allowed(
    run: Callable[..., Result],  # noqa: F811
    cache: Path,
    neighbor: str,
    hours_ago: float,
    warns: bool,
) -> None:
    _directs(cache, neighbor, hours_ago)

    text = run(_daemon(), typed=None, mode="--dry-run")
    document = json.loads(run(_daemon(), "--json", typed=None, mode="--dry-run").stdout)

    assert text.exit_code == ExitCode.OK, text.stderr
    assert (_REFRESH in " ".join(text.stdout.split())) is warns
    assert ("target_not_listed" in [note["code"] for note in document["notes"]]) is warns
    assert document["verdict"] == "allowed"


# --- the recipe -------------------------------------------------------------------

_COOKBOOK: Final = (Path(__file__).resolve().parents[2] / "docs" / "cookbook.md").read_text("utf-8")
_FENCE: Final = re.compile(r"^```(\w*)\n(.*?)^```", re.MULTILINE | re.DOTALL)
_RECIPE: Final = _COOKBOOK.partition("\n### 3. Watching a transfer\n")[2].partition("\n#### ")[0]
_RECEIVER_KEY: Final = bytes(range(2, 34))


def _knows_both() -> list[mesh_pb2.FromRadio]:
    receiver = mesh_pb2.NodeInfo(num=0xDEADBE02)
    receiver.user.id = "!deadbe02"
    receiver.user.public_key = _RECEIVER_KEY
    return [*_settings()(), mesh_pb2.FromRadio(node_info=receiver)]


def _seed_both(seed_db: Callable[..., Path]) -> None:
    keys = {"deadbe0a": _GATEWAY_KEY, "deadbe01": _TARGET_KEY, "deadbe02": _RECEIVER_KEY}
    seed_db(
        nodes=[
            _node("deadbe01", "HILL"),
            _node("deadbe02", "MILL", firmware_version=_OLD),
            _node("deadbe0a", "GW0A", firmware_version="2.8.4", authorized_admin_keys=()),
        ],
        keys=[
            KeyRecord(
                key_ref=ref_for(node_id, KeyType.ADMIN_PUBLIC),
                owner_node_id=node_id,
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=base64.b64encode(key).decode("ascii"),
            )
            for node_id, key in keys.items()
        ],
    )


def test_the_recipe_shows_what_the_commands_print(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The airtime journal is left alone: a step that comes too soon after another fails."""
    _seed_both(seed_db)
    clock = [_NOW]
    monkeypatch.setattr("time.time", lambda: clock[0].timestamp())
    monkeypatch.setitem(ReplyStore.__init__.__kwdefaults__, "clock", lambda: clock[0])
    _note(cache, 0.25)
    steps = iter(
        [
            (0.0, 0xDEADBE01, _TARGET_KEY, _sends(3)),
            (5.0, 0xDEADBE01, _TARGET_KEY, _sends(48)),
            (5.01, 0xDEADBE02, _RECEIVER_KEY, _receives(49)),
        ]
    )
    printed: set[str] = set()

    for language, block in _FENCE.findall(_RECIPE):
        if language == "text":
            shown = {line.rstrip() for line in block.splitlines()} - {"..."}
            assert shown <= printed, sorted(shown - printed)
            continue
        [line] = block.splitlines()
        if " ask " in line:
            hours, sender, key, text = next(steps)
            clock[0] = _NOW + timedelta(hours=hours)
            text = text.replace(_VERSION, "2.8.4.2612281054")  # the one the cookbook installs
            answer = _reply(text, sender=sender, key=key)
            _daemon(answer, settings=_knows_both).install(monkeypatch)
        result = invoke(runner, shlex.split(line)[1:], env)
        assert result.exit_code == ExitCode.OK, result.stderr
        printed = {said.rstrip() for said in result.stderr.splitlines()}
        assert result.stdout == ""

    assert next(steps, None) is None
