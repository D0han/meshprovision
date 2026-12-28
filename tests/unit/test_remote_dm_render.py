"""The text and JSON report of a planned admin command."""

from __future__ import annotations

import json

import pytest

from meshprovision.dm.parse import DmCommand
from meshprovision.remote.dm_render import dm_plan_to_json, render_dm_text
from tests.unit.test_remote_dm_plan import KEY, _charge, _dest, _plan

pytestmark = pytest.mark.unit


def test_the_text_of_an_allowed_command() -> None:
    lines = render_dm_text(_plan(command=DmCommand.DIRECTS)).split("\n")

    assert lines[0] == (
        "Dry run of !directs to !deadbe01: nothing was sent and no radio was contacted."
    )
    assert lines[3].startswith("Verdict: allowed offline")
    assert "Refused:" not in lines
    assert "Gateway: !deadbe0a, authorized, 5 transmissions if it is not answered" in lines
    assert (
        "Request: !directs, 54 B at most; answer: 2 packets of 199 B expected, 3 assumed at most"
        in lines
    )
    assert "  1 link: 7.4 s / 7.4 s" in lines
    assert "  4 links: 53.8 s / 87.6 s" in lines
    assert (
        "  each relay   4.13 s / 6.08 s (7.11 s / 10.46 s at the largest answer assumed)" in lines
    )
    assert "  last hour    0.00 s per relay, spent on earlier commands" in lines


def test_the_text_of_a_refused_one() -> None:
    text = render_dm_text(_plan(destination=_dest(firmware=""), build_env="", journal=None))

    assert "Verdict: refused\nRefused:\n  not_a_fork_build: " in text
    assert "firmware not recorded, build not recorded" in text
    assert "answer: 1 packet of 224 B expected\n" in text
    assert "last hour    unknown (the airtime journal cannot be read)" in text


@pytest.mark.parametrize("firmware", ["2.8.4\nVerdict: allowed", "2.8.4.9634bd4\n"])
def test_a_line_break_in_a_recorded_value_adds_no_line(firmware: str) -> None:
    clean = render_dm_text(_plan(destination=_dest(firmware=firmware.replace("\n", " "))))
    text = render_dm_text(
        _plan(destination=_dest(firmware=firmware), build_env="rak4631\nVerdict: allowed")
    )

    assert not any(line.startswith("Verdict: allowed") for line in text.split("\n"))
    assert "\\x0a" in text
    assert len(text.split("\n")) == len(clean.split("\n"))


def test_the_text_without_an_estimate() -> None:
    text = render_dm_text(_plan(region="US"))

    assert text.endswith("No airtime estimate: the region or the preset is outside the model.")


def test_the_document() -> None:
    document = dm_plan_to_json(_plan(journal=(_charge(600, 1.23456),)))
    estimate = document.pop("estimate")
    document.pop("notes")

    assert document == {
        "dry_run": True,
        "sent": False,
        "node": "!deadbe01",
        "command": "ver",
        "verdict": "allowed",
        "refusals": [],
        "firmware": {
            "recorded": "2.8.4.2612262108",
            "build_env": "seeed_solar-tiny-router-gps",
        },
        "gateway": {
            "node": "!deadbe0a",
            "authorization": "authorized",
            "unanswered_attempts": 5,
        },
        "destination_air_util_tx": {"percent": 1.0, "age_seconds": 60.0},
        "requests": [
            {"text": "!ver", "request_bytes": 54, "reply_bytes": [224], "max_reply_packets": 1}
        ],
    }
    assert isinstance(estimate, dict)
    assert estimate["spent_seconds"] == 1.235
    assert estimate["ledger"]["relay_seconds"] == 2.552
    assert estimate["ledger_worst_case"]["relay_seconds"] == 3.753
    assert estimate["timings"][0] == {
        "links": 1,
        "deadline_typical": 7.414,
        "deadline_worst_case": 7.414,
    }


def test_the_document_without_an_estimate_or_a_reading_and_without_keys() -> None:
    document = dm_plan_to_json(_plan(region="US", destination=_dest(air_util_tx=None)))

    assert document["estimate"] is None
    assert document["destination_air_util_tx"] is None
    text = json.dumps(document)
    assert KEY.hex() not in text
