"""What each situation's hints say, and that every command they name can be run."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import click
import pytest

from meshprovision import hints, hints_dm, hints_probe
from meshprovision.dm.estimate import Basis, Estimate
from meshprovision.dm.seed_lines import ENDED_STATES, ActAnswer, SeedState
from meshprovision.hints import Hint, Slot, StaleNode, mesh_line
from meshprovision.hints_dm import FirmwareRow, OtaState, Route
from tests.hint_lines import require_runnable

pytestmark = pytest.mark.unit

_VERSION = "2.8.4.2612281054"
_OLD = "2.8.4.2612262108"
_ROUTE = Route("deadbe0a", ("--host", "192.0.2.1"))
_VIA = "--gateway deadbe0a --host 192.0.2.1 --transmit"
_DRY = "--gateway '<X>' --dry-run".replace("'<X>'", "<GATEWAY>")
_FACTS = {"firmware_version": _VERSION, "build_env": "rak4631-tiny-router"}


def _ota(state: str, done: int = 277, **more: Any) -> dict[str, object]:
    return {"ota_state": state, "ota_version": _VERSION, "ota_done": done, "ota_total": 277, **more}


def _seed(state: str, done: int) -> dict[str, object]:
    return {
        "seed_target": "deadbe02",
        "seed_state": state,
        "seed_done": done,
        "seed_total": 277,
    }


def _row(
    node: str, *, behind: bool | None, build: str = "a-tiny-router", **more: Any
) -> FirmwareRow:
    version = _OLD if behind else _VERSION
    return FirmwareRow(node, build, version, behind, **{"managed": True, **more})


def _ver(**more: Any) -> tuple[Hint, ...]:
    given: dict[str, Any] = {
        "stated": _FACTS,
        "recorded": _FACTS,
        "lora_ota": True,
        "image_waits": False,
    }
    return hints_dm.after_ver("deadbe01", _ROUTE, **{**given, **more})


def _probed(**more: Any) -> tuple[Hint, ...]:
    given = {
        "has_other_key": False,
        "has_key_doubt": False,
        "has_answer": True,
        "has_recorded": False,
        "has_version": False,
        "lora_ota": False,
    }
    return hints_probe.after_probe("deadbe01", _ROUTE, _PROBE, **{**given, **more})


def _seeded(answer: ActAnswer) -> tuple[Hint, ...]:
    return hints_dm.after_seed(
        "deadbe01", "deadbe02", _ROUTE, answer=answer, target_is_gateway=False
    )


def _ended(state: SeedState, **more: bool) -> tuple[Hint, ...]:
    return hints_dm.after_seed_result("deadbe01", "deadbe02", _ROUTE, state, **more)


_SEED = "mesh dm seed deadbe03 deadbe01 --gateway <GATEWAY> --dry-run"
_STATUS = "mesh dm seed-status"
_PROBE = "mesh probe deadbe01 --gateway deadbe0a --transmit"
_PROGRESS = "mesh dm progress deadbe01"

_CASES: dict[str, tuple[Callable[[], tuple[Hint, ...]], list[str]]] = {
    "setup": (hints.after_setup, ["mesh template validate", "mesh db verify"]),
    "template, no database": (
        lambda: hints.after_template(["A1"], has_database=False),
        ["mesh init"],
    ),
    "template with admins": (
        lambda: hints.after_template(["A1"], has_database=True),
        ["mesh db verify"],
    ),
    "template without admins": (
        lambda: hints.after_template([], has_database=True),
        ["mesh db verify", "mesh provision --dry-run"],
    ),
    "db, admins without a key": (
        lambda: hints.after_db_verify(["A 1", "A2"], has_nodes=True),
        ["mesh admin bootstrap --ref 'A 1' --dry-run"],
    ),
    "db, empty": (
        lambda: hints.after_db_verify([], has_nodes=False),
        ["mesh provision --dry-run"],
    ),
    "db with nodes": (
        lambda: hints.after_db_verify([], has_nodes=True),
        ["mesh provision --dry-run", "mesh status"],
    ),
    "provisioned": (
        lambda: hints.after_provision("deadbe01", reach=(), peers_sent=True, fleets=()),
        ["mesh db verify"],
    ),
    "provisioned, no peers, no fleet": (
        lambda: hints.after_provision(
            "deadbe01", reach=("--host", "192.0.2.1"), peers_sent=False, fleets=("town", "hills")
        ),
        [
            "mesh db verify",
            "mesh peers --host 192.0.2.1",
            "mesh fleet set deadbe01 --fleet <FLEET>",
        ],
    ),
    "adopted": (
        lambda: hints.after_adopt("deadbe01", in_fleet=False, fleets=("town",)),
        ["mesh fleet set deadbe01 --fleet town", "mesh status --node deadbe01"],
    ),
    "adopted, in a fleet": (
        lambda: hints.after_adopt("deadbe01", in_fleet=True, fleets=("town",)),
        ["mesh status --node deadbe01"],
    ),
    "fleet add": (
        lambda: hints.after_fleet_add("!deadbe01"),
        ["mesh status --node '!deadbe01'"],
    ),
    "fleet set": (
        lambda: hints.after_fleet_set("town"),
        ["mesh status --fleet town", "mesh fleet firmware --fleet town"],
    ),
    "watch set": (lambda: hints.after_fleet_set(None), ["mesh fleet list"]),
    "fleets, loose nodes": (
        lambda: hints.after_fleet_list(loose_nodes=2, has_fleets=True),
        ["mesh fleet set <NODE> --fleet <FLEET>", "mesh fleet firmware"],
    ),
    "fleets, nothing in them": (
        lambda: hints.after_fleet_list(loose_nodes=0, has_fleets=False),
        [],
    ),
    "stale, answers commands": (
        lambda: hints.after_stale([StaleNode("deadbe01", True)], from_status=True),
        [f"mesh dm ask deadbe01 ver {_DRY}"],
    ),
    "stale in status": (
        lambda: hints.after_stale([StaleNode("deadbe01", False)], from_status=True),
        ["mesh health deadbe01"],
    ),
    "stale in health": (
        lambda: hints.after_stale([StaleNode("deadbe01", False)], from_status=False),
        ["mesh fleet set deadbe01 --watch quiet"],
    ),
    "at most two stale": (
        lambda: hints.after_stale(
            [StaleNode(f"deadbe0{n}", False) for n in range(1, 5)], from_status=True
        ),
        ["mesh health deadbe01", "mesh health deadbe02"],
    ),
    "inspected": (
        lambda: hints_dm.after_inspect(["deadbe01"]),
        [
            "",
            "mesh dm ask <NODE> ver --gateway <GATEWAY> --transmit",
            "mesh dm seed <NODE> <TARGET> --gateway <GATEWAY> --dry-run",
        ],
    ),
    "ver, all known": (_ver, [f"mesh dm ask deadbe01 ota {_VIA}"]),
    "ver, another version": (
        lambda: _ver(recorded={**_FACTS, "firmware_version": _OLD}, lora_ota=False),
        ["mesh dm record deadbe01"],
    ),
    "probe, answered": (_probed, []),
    "probe, recorded": (lambda: _probed(has_recorded=True), ["mesh db learned"]),
    "probe, another version": (
        lambda: _probed(has_version=True, lora_ota=True),
        ["mesh dm record deadbe01", f"mesh dm ask deadbe01 ota {_VIA}"],
    ),
    "probe, no answer": (
        lambda: _probed(has_answer=False, lora_ota=True),
        ["mesh status", _PROBE],
    ),
    "probe, a key in doubt": (
        lambda: _probed(has_key_doubt=True, has_version=True, lora_ota=True),
        ["mesh adopt"],
    ),
    "probe, another key": (
        lambda: _probed(has_other_key=True, has_version=True, lora_ota=True),
        ["mesh network keys", "mesh adopt"],
    ),
    "ver, no LoRaOTA": (lambda: _ver(lora_ota=False), []),
    "ota, ready": (
        lambda: hints_dm.after_ota("deadbe01", _ROUTE, OtaState(_ota("ready"), can_install=True)),
        [f"mesh dm install deadbe01 {_VIA}"],
    ),
    "ota, ready, no gateway known": (
        lambda: hints_dm.after_ota("deadbe01", Route(), OtaState(_ota("ready"), can_install=True)),
        [f"mesh dm install deadbe01 {_DRY}"],
    ),
    "ota, ready, but mesh would refuse": (
        lambda: hints_dm.after_ota("deadbe01", _ROUTE, OtaState(_ota("ready"))),
        [],
    ),
    "ota, still receiving": (
        lambda: hints_dm.after_ota("deadbe01", _ROUTE, OtaState(_ota("ready", 12))),
        [f"mesh dm ask deadbe01 ota {_VIA}", _PROGRESS],
    ),
    "ota, sending": (
        lambda: hints_dm.after_ota(
            "deadbe01", _ROUTE, OtaState(_ota("installed", **_seed("sending", 100))), _VERSION
        ),
        [f"mesh dm ask deadbe01 ota {_VIA}", _PROGRESS],
    ),
    "ota, verified": (
        lambda: hints_dm.after_ota(
            "deadbe01", _ROUTE, OtaState(_ota("installed", **_seed("verified", 277))), _VERSION
        ),
        ["mesh dm ask deadbe02 ota --gateway deadbe0a --dry-run"],
    ),
    "ota, verified on the gateway": (
        lambda: hints_dm.after_ota(
            "deadbe01",
            _ROUTE,
            OtaState(_ota("installed", **_seed("verified", 277)), target_is_gateway=True),
            _VERSION,
        ),
        [f"mesh dm ask deadbe02 ota {_DRY}"],
    ),
    "ota, installed and recorded": (
        lambda: hints_dm.after_ota("deadbe01", _ROUTE, OtaState(_ota("installed")), _VERSION),
        [],
    ),
    "ota, installed, not recorded": (
        lambda: hints_dm.after_ota("deadbe01", _ROUTE, OtaState(_ota("installed")), _OLD),
        [f"mesh dm ask deadbe01 ver {_VIA}"],
    ),
    "directs": (lambda: hints_dm.after_directs("deadbe01"), ["mesh dm show deadbe01"]),
    "seed": (
        lambda: hints_dm.after_seed(
            "deadbe01", "deadbe02", _ROUTE, answer=ActAnswer.OK, target_is_gateway=False
        ),
        [
            _STATUS,
            "mesh dm ask deadbe02 ota --gateway deadbe0a --dry-run",
            f"mesh dm seed-stop deadbe01 {_VIA}",
        ],
    ),
    "seed to the gateway": (
        lambda: hints_dm.after_seed(
            "deadbe01", "deadbe0a", _ROUTE, answer=ActAnswer.OK, target_is_gateway=True
        ),
        [_STATUS, f"mesh dm seed-stop deadbe01 {_VIA}"],
    ),
    "seed, no OK": (
        lambda: hints_dm.after_seed(
            "deadbe01", "deadbe02", _ROUTE, answer=None, target_is_gateway=False
        ),
        [f"mesh dm ask deadbe01 ota {_VIA}", _STATUS],
    ),
    "seed, already running": (
        lambda: _seeded(ActAnswer.ALREADY),
        [f"mesh dm ask deadbe01 ota {_VIA}", _STATUS, f"mesh dm seed-stop deadbe01 {_VIA}"],
    ),
    "seed, busy": (
        lambda: _seeded(ActAnswer.BUSY),
        [f"mesh dm ask deadbe01 ota {_VIA}", _STATUS, f"mesh dm seed-stop deadbe01 {_VIA}"],
    ),
    "seed, no image": (
        lambda: _seeded(ActAnswer.NO_IMAGE),
        [f"mesh dm ask deadbe01 ota {_VIA}"],
    ),
    "seed, not direct": (
        lambda: _seeded(ActAnswer.NOT_DIRECT),
        [f"mesh dm ask deadbe01 directs {_VIA}"],
    ),
    "seed, bad id": (
        lambda: _seeded(ActAnswer.BAD_ID),
        [f"mesh dm ask deadbe01 directs {_VIA}"],
    ),
    "seed, unknown answer": (
        lambda: _seeded(ActAnswer.UNKNOWN),
        [f"mesh dm ask deadbe01 ota {_VIA}", _STATUS],
    ),
    "result, verified": (
        lambda: _ended(SeedState.VERIFIED),
        [
            "mesh dm ask deadbe02 ota --gateway deadbe0a --dry-run",
            "mesh dm ask deadbe02 ver --gateway deadbe0a --dry-run",
        ],
    ),
    "result, verified on the gateway": (
        lambda: _ended(SeedState.VERIFIED, target_is_gateway=True),
        [f"mesh dm ask deadbe02 ota {_DRY}", f"mesh dm ask deadbe02 ver {_DRY}"],
    ),
    "result, verified and installed there": (
        lambda: _ended(SeedState.VERIFIED, receiver_installed=True),
        [],
    ),
    "result, sent but not confirmed": (
        lambda: _ended(SeedState.SENT),
        [
            "mesh dm ask deadbe02 ota --gateway deadbe0a --dry-run",
            "mesh dm ask deadbe01 ota --gateway deadbe0a --dry-run",
        ],
    ),
    **{
        f"result, {state}": (
            lambda state=state: _ended(state),  # type: ignore[misc]
            [
                "mesh dm seed deadbe01 deadbe02 --gateway deadbe0a --dry-run",
                "mesh dm ask deadbe01 ota --gateway deadbe0a --dry-run",
            ],
        )
        for state in ENDED_STATES - {SeedState.VERIFIED}
    },
    "ota, receiving": (
        lambda: hints_dm.after_ota("deadbe01", _ROUTE, OtaState(_ota("rx", 12))),
        [f"mesh dm ask deadbe01 ota {_VIA}", _PROGRESS],
    ),
    "ota, checking": (
        lambda: hints_dm.after_ota("deadbe01", _ROUTE, OtaState(_ota("verify"))),
        [f"mesh dm ask deadbe01 ota {_VIA}"],
    ),
    "ota, image failed": (
        lambda: hints_dm.after_ota("deadbe01", _ROUTE, OtaState(_ota("failed"))),
        ["mesh dm seed <NODE> deadbe01 --gateway deadbe0a --dry-run"],
    ),
    "ota, no image": (
        lambda: hints_dm.after_ota("deadbe01", _ROUTE, OtaState({"ota_state": "none"})),
        [],
    ),
    "ota, its transfer failed": (
        lambda: hints_dm.after_ota(
            "deadbe01", _ROUTE, OtaState(_ota("installed", **_seed("failed", 5))), _VERSION
        ),
        ["mesh dm seed deadbe01 deadbe02 --gateway deadbe0a --dry-run"],
    ),
    "install, already there": (
        lambda: hints_dm.after_install("deadbe01", _ROUTE, answer=ActAnswer.ALREADY_INSTALLED),
        [f"mesh dm ask deadbe01 ver {_VIA}"],
    ),
    "install, not ready": (
        lambda: hints_dm.after_install("deadbe01", _ROUTE, answer=ActAnswer.NOT_READY),
        [f"mesh dm ask deadbe01 ota {_VIA}"],
    ),
    "install, busy": (
        lambda: hints_dm.after_install("deadbe01", _ROUTE, answer=ActAnswer.BUSY),
        [f"mesh dm ask deadbe01 ota {_VIA}"],
    ),
    "seed-stop": (
        lambda: hints_dm.after_seed_stop("deadbe01", _ROUTE, confirmed=True),
        [_STATUS],
    ),
    "seed-stop, no OK": (
        lambda: hints_dm.after_seed_stop("deadbe01", _ROUTE, confirmed=False),
        [f"mesh dm ask deadbe01 ota {_VIA}", _STATUS],
    ),
    "ota, verified and installed there": (
        lambda: hints_dm.after_ota(
            "deadbe01",
            _ROUTE,
            OtaState(_ota("installed", **_seed("verified", 277)), receiver_installed=True),
            _VERSION,
        ),
        [],
    ),
    "install": (
        lambda: hints_dm.after_install("deadbe01", _ROUTE, answer=ActAnswer.OK),
        [f"mesh dm ask deadbe01 ver {_VIA}"],
    ),
    "seed-status, running": (
        lambda: hints_dm.after_seed_status([("deadbe01", "deadbe02")], []),
        [
            _PROGRESS,
            f"mesh dm ask deadbe01 ota {_DRY}",
            f"mesh dm seed-stop deadbe01 {_DRY}",
        ],
    ),
    "progress, nothing stored": (
        lambda: hints_dm.after_progress("deadbe01", None),
        [f"mesh dm ask deadbe01 ota {_DRY}"],
    ),
    "progress, sending, the other end not heard": (
        lambda: hints_dm.after_progress(
            "deadbe01", OtaState(_ota("installed", **_seed("sending", 9))), unheard="deadbe02"
        ),
        [
            f"mesh dm ask deadbe01 ota {_DRY}",
            f"mesh dm ask deadbe02 ota {_DRY}",
        ],
    ),
    "progress, over": (
        lambda: hints_dm.after_progress("deadbe01", None, result=_ended(SeedState.VERIFIED)),
        [
            "mesh dm ask deadbe02 ota --gateway deadbe0a --dry-run",
            "mesh dm ask deadbe02 ver --gateway deadbe0a --dry-run",
        ],
    ),
    "seed-status, over": (
        lambda: hints_dm.after_seed_status([], ["deadbe02"]),
        [f"mesh dm ask deadbe02 ota {_DRY}"],
    ),
    "seed-status, one running and one over": (
        lambda: hints_dm.after_seed_status([("deadbe01", "deadbe02")], ["deadbe03"]),
        [
            _PROGRESS,
            f"mesh dm seed-stop deadbe01 {_DRY}",
            f"mesh dm ask deadbe03 ota {_DRY}",
        ],
    ),
    "seed-status, one running and one busy": (
        lambda: hints_dm.after_seed_status([("deadbe01", "deadbe02")], [], ["deadbe03"]),
        [
            _PROGRESS,
            f"mesh dm seed-stop deadbe01 {_DRY}",
            f"mesh dm ask deadbe03 ota {_DRY}",
        ],
    ),
    "seed-status, none": (lambda: hints_dm.after_seed_status([], []), []),
    "nothing stored": (
        lambda: hints_dm.after_show("deadbe01", has_replies=False, state=None),
        [f"mesh dm ask deadbe01 ver {_DRY}", "mesh dm import deadbe01 ver <FILE>"],
    ),
    "a reply mesh cannot read": (
        lambda: hints_dm.after_show("deadbe01", has_replies=True, state=None, unread_id="x-1"),
        ["mesh dm fixture x-1 --out <FILE>"],
    ),
    "imported list": (
        lambda: hints_dm.after_import("deadbe01", is_left_out=False, state=None, has_pages=True),
        ["mesh dm show deadbe01"],
    ),
    "listened": (
        lambda: hints_dm.after_listen(["deadbe01", "deadbe02"], ignored=1, retry="", verbose=""),
        ["mesh dm show deadbe01", "mesh dm show deadbe02"],
    ),
    "firmware, one can send": (
        lambda: hints_dm.after_firmware(
            [_row("deadbe01", behind=True), _row("deadbe03", behind=False)], seed_active=False
        ),
        [_SEED],
    ),
    "firmware, a transfer runs": (
        lambda: hints_dm.after_firmware(
            [_row("deadbe01", behind=True), _row("deadbe03", behind=False)], seed_active=True
        ),
        [_STATUS],
    ),
    "firmware, the other build": (
        lambda: hints_dm.after_firmware(
            [_row("deadbe01", behind=True), _row("deadbe03", behind=False, build="b-tiny-router")],
            seed_active=False,
        ),
        ["mesh ota inspect <PACKAGE.zip>"],
    ),
    "firmware, sender not managed": (
        lambda: hints_dm.after_firmware(
            [_row("deadbe01", behind=True), _row("deadbe03", behind=False, managed=False)],
            seed_active=False,
        ),
        ["mesh ota inspect <PACKAGE.zip>"],
    ),
    "firmware, no build recorded": (
        lambda: hints_dm.after_firmware(
            [_row("deadbe01", behind=True, build="")], seed_active=False
        ),
        ["mesh dm import deadbe01 ver <FILE>"],
    ),
    "firmware, no LoRaOTA": (
        lambda: hints_dm.after_firmware(
            [_row("deadbe01", behind=True, build="rak4631")], seed_active=False
        ),
        [],
    ),
    "firmware, all current": (
        lambda: hints_dm.after_firmware([_row("deadbe01", behind=False)], seed_active=False),
        [],
    ),
}


@pytest.mark.parametrize(("build", "commands"), _CASES.values(), ids=_CASES)
def test_each_situation_names_these_commands(
    build: Callable[[], tuple[Hint, ...]], commands: list[str]
) -> None:
    found = build()

    assert [hint.command for hint in found] == commands
    assert len(found) <= 3
    for hint in found:
        assert hint.text
        assert "\n" not in hint.text
        if hint.command:
            require_runnable(hint.command)


def test_the_checker_refuses_a_command_that_does_not_exist() -> None:
    for line in (
        "mesh dm nope",
        "mesh dm show",
        "mesh status --nope",
        "mesh fleet set X --fleet a",
    ):
        with pytest.raises(click.UsageError):
            require_runnable(line)


def test_a_word_is_quoted_for_a_shell_and_a_slot_is_not() -> None:
    assert mesh_line("a b", "!deadbe01", "$(id)", Slot("<X>"), "<X>") == (
        "mesh 'a b' '!deadbe01' '$(id)' <X> '<X>'"
    )


def test_a_dry_run_says_what_the_real_run_asks() -> None:
    def _text(**given: Any) -> str:
        options = {"types_name_of": "", "has_reach": True, **given}
        [hint] = hints_dm.after_dm_dry_run("mesh x", **options)
        assert hint.command == "mesh x"
        return hint.text

    assert "without a question" in _text()
    assert "type the short name of !deadbe02" in _text(types_name_of="!deadbe02")
    assert "--host" in _text(has_reach=False)
    assert "--host" not in _text()
    warned = _text(warning="this is a downgrade: X.", types_name_of="!deadbe02")
    assert warned.startswith("This is a downgrade: X. If you want that, send it over the radio. ")
    assert "type the short name of !deadbe02" in warned


def test_silence_names_the_causes_and_the_retry() -> None:
    lost = hints_dm.after_silence(_ROUTE, "mesh again", never_left=False, acknowledged=False)
    heard = hints_dm.after_silence(_ROUTE, "mesh again", never_left=False, acknowledged=True)
    unsent = hints_dm.after_silence(_ROUTE, "mesh again", never_left=True, acknowledged=False)

    assert [hint.command for hint in lost] == [
        "mesh dm listen --gateway deadbe0a --host 192.0.2.1",
        "mesh again",
    ]
    assert "out of range" in lost[0].text
    assert "60 s" in lost[1].text
    assert "admin" in heard[0].text
    assert "out of range" not in heard[0].text
    assert [hint.command for hint in unsent] == ["mesh again"]


def test_the_bluetooth_way_is_a_users_report_and_no_promise() -> None:
    text = hints_dm.after_inspect([])[0].text

    for part in (
        "A user reports",
        "Seeed advises against",
        "docs/troubleshooting.md",
        "does not flash",
    ):
        assert part in text


def test_listening_in_vain_says_why_and_repeats_the_command() -> None:
    quiet = hints_dm.after_listen([], ignored=0, retry="mesh r", verbose="mesh v")
    noisy = hints_dm.after_listen([], ignored=3, retry="mesh r", verbose="mesh v")

    assert [hint.command for hint in (*quiet, *noisy)] == ["mesh r", "mesh v"]
    assert "reason for each ignored packet" in noisy[0].text


def test_a_long_list_of_names_is_cut_short() -> None:
    assert hints.named(["a", "b"]) == "a, b"
    assert hints.named(list("abcdefg")) == "a, b, c, d, e and 2 more"


def test_an_install_nobody_confirmed_is_not_told_as_one() -> None:
    [sure] = hints_dm.after_install("deadbe01", _ROUTE, answer=ActAnswer.OK)
    [unsure] = hints_dm.after_install("deadbe01", _ROUTE, answer=None)

    assert "to install and reboot" in sure.text
    assert "not known" in unsure.text
    assert "reboot" not in unsure.text
    assert sure.command == unsure.command


_RATE = Estimate(
    Basis.RATE, samples=2, per_hour=10.0, seconds_left=17.7 * 3600, ask_again_seconds=7200.0
)


def test_an_old_answer_is_told_with_its_age_and_no_time_left() -> None:
    def _text(state: str, age: float) -> str:
        fields = _ota(state, 100, **(_seed("sending", 100) if state == "installed" else {}))
        known = OtaState(fields, sending=_RATE, receiving=_RATE, age=age)
        return hints_dm.after_ota("deadbe01", _ROUTE, known, _VERSION)[0].text

    assert "(36 %), about 18 h more at 10 parts per hour. Ask again in about 2 h" in _text(
        "installed", 0.0
    )
    assert "18 h more" in _text("ready", 0.0)
    assert "18 h more" in _text("installed", 86400.0)
    assert "Ask again:" in _text("installed", 7200.0)
    for state in ("installed", "ready"):
        assert "days ago" not in _text(state, 0.0)
        assert "3 days ago" in _text(state, 3 * 86400.0)
        assert " more at " not in _text(state, 3 * 86400.0)


def test_without_a_rate_the_hint_claims_none_and_names_an_hour() -> None:
    [ask, _] = hints_dm.after_ota("deadbe01", _ROUTE, OtaState(_ota("rx", 12)))

    assert "12 of 277 parts of the image (4 %). Ask again in about 1 h:" in ask.text


def test_a_left_out_answer_is_recorded_without_storing_it_again() -> None:
    [hint] = hints_dm.after_import("deadbe01", is_left_out=True, state=None)

    assert hint.command == "mesh dm record deadbe01"


def test_a_node_that_does_not_count_the_receiver_as_a_neighbour_is_told_as_such() -> None:
    [hint] = _seeded(ActAnswer.NOT_DIRECT)

    assert "deadbe02 must be a direct neighbour of deadbe01" in hint.text


def test_nothing_is_said_to_be_left_to_do_after_an_image_that_already_runs() -> None:
    [hint] = hints_dm.after_install("deadbe01", _ROUTE, answer=ActAnswer.ALREADY_INSTALLED)

    assert "nothing to install" in hint.text
