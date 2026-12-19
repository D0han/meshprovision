"""The cross-region key view: a key on ids in several regions is judged as one."""

from __future__ import annotations

import io
import json

import pytest
from rich.console import Console

import meshprovision.network.report as report_module
from meshprovision.health.history import DAY_SECONDS, floor_hour
from meshprovision.network.crossregion import CrossRegionFinding, cross_region_findings
from meshprovision.network.keys import (
    FindingKind,
    FleetKey,
    KeyAudit,
    KeyFinding,
    KeyScan,
    KeySeen,
    Severity,
    scan_keys,
)
from meshprovision.network.render import keys_to_json_dict, render_keys_console
from meshprovision.network.report import FleetNode, NetworkReport, RegionReport
from tests.unit.network_fixtures import NOW

pytestmark = pytest.mark.unit

_H = floor_hour(NOW)
_KEY = "sha256:ecbba2d8" + "0" * 8
_START = NOW - 30 * DAY_SECONDS
_OTHER_KEY = "sha256:" + "2" * 16
_THIRD_KEY = "sha256:" + "3" * 16


def _seen(
    node: str,
    digest: str = _KEY,
    *,
    hour: int = _H,
    short_name: str | None = None,
    derived: bool = False,
) -> KeySeen:
    return KeySeen(
        node, digest, hour + 60, hour + 3000, (hour,), short_name=short_name, derived=derived
    )


def _scan(*seen: KeySeen, fleet: tuple[FleetKey, ...] = ()):  # noqa: ANN202
    return scan_keys(seen, fleet, start=_START)


def _five(prefix: str) -> tuple[KeySeen, ...]:
    return tuple(_seen(f"{prefix}000000{i}") for i in range(5))


def test_five_ids_in_each_of_two_regions_are_one_clone_of_ten() -> None:
    waw = _scan(*_five("a"))
    west = _scan(*_five("b"))

    [found] = cross_region_findings([("Warszawa", waw), ("Zachod", west)], ())

    assert found.finding.kind is FindingKind.CLONE
    assert found.finding.severity is Severity.CRITICAL
    assert len(found.finding.nodes) == 10
    assert found.regions["a0000000"] == ("Warszawa",)
    assert found.regions["b0000004"] == ("Zachod",)


def test_a_finding_one_region_already_reported_whole_is_not_repeated() -> None:
    waw = _scan(*_five("a"))
    quiet = _scan(_seen("c0000001", "sha256:" + "1" * 16))

    assert cross_region_findings([("Warszawa", waw), ("Zachod", quiet)], ()) == ()


def test_one_node_heard_in_two_regions_is_not_its_own_clone() -> None:
    one = _scan(_seen("a0000001"))
    two = _scan(_seen("a0000001"))

    assert cross_region_findings([("Warszawa", one), ("Zachod", two)], ()) == ()


def test_fewer_than_two_regions_have_nothing_to_merge() -> None:
    assert cross_region_findings([("Warszawa", _scan(*_five("a")))], ()) == ()
    assert cross_region_findings([], ()) == ()


def test_our_key_on_other_ids_is_already_reported_whole_by_each_region() -> None:
    mine = FleetKey("a0000000", _KEY)
    waw = _scan(*_five("a"), fleet=(mine,))
    west = _scan(*_five("b"), fleet=(mine,))

    assert cross_region_findings([("Warszawa", waw), ("Zachod", west)], (mine,)) == ()


def _report(*, fleet: tuple[FleetNode, ...] = ()) -> NetworkReport:
    regions = (
        RegionReport("Warszawa", NOW, _scan(*_five("a"))),
        RegionReport("Zachod", NOW, _scan(*_five("b"))),
        RegionReport("Never", None, _scan()),
    )
    return NetworkReport(NOW, 30, fleet, regions, None)


def test_the_console_names_the_ids_by_region() -> None:
    out = io.StringIO()
    render_keys_console(_report(), console=Console(file=out, width=200))

    text = out.getvalue()
    assert "Across regions: Warszawa, Zachod" in text
    assert "10 nodes heard at the same time" in text
    assert "a0000000: Warszawa" in text
    assert "b0000004: Zachod" in text


def test_the_console_says_when_no_key_spans_regions() -> None:
    report = _report()
    quiet = RegionReport("Zachod", NOW, _scan(_seen("c0000001", "sha256:" + "1" * 16)))
    report = NetworkReport(NOW, 30, (), (report.regions[0], quiet), None)
    out = io.StringIO()
    render_keys_console(report, console=Console(file=out, width=200))

    assert "No key spans regions beyond what each region reported." in out.getvalue()


def test_a_single_region_prints_no_cross_region_section() -> None:
    report = NetworkReport(NOW, 30, (), (_report().regions[0],), None)
    out = io.StringIO()
    render_keys_console(report, console=Console(file=out, width=200))

    assert "Across regions" not in out.getvalue()


def test_the_json_lists_the_cross_region_findings() -> None:
    document = json.loads(json.dumps(keys_to_json_dict(_report())))

    [item] = document["cross_region"]
    assert item["kind"] == "clone"
    assert item["severity"] == "critical"
    assert len(item["nodes"]) == 10
    assert (item["checks"], item["last_heard"]) == ([], None)
    assert item["regions"]["a0000000"] == ["Warszawa"]


def test_one_run_pools_the_regions_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def counting(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        calls.append(1)
        return cross_region_findings(*args, **kwargs)

    monkeypatch.setattr(report_module, "cross_region_findings", counting)
    report = _report()

    render_keys_console(report, console=Console(file=io.StringIO(), width=200))
    keys_to_json_dict(report)
    assert report.keys_critical is False

    assert len(calls) == 1


def test_a_key_change_seen_only_across_regions_is_reported() -> None:
    old = KeySeen("a0000001", _KEY, _H - 7140, _H - 4200, (_H - 7200,), derived=True)
    new = _seen("a0000001", _OTHER_KEY)
    ours = (FleetNode("a0000001", "MINE", FleetKey("a0000001")),)
    regions = (
        RegionReport("Warszawa", NOW, _scan(old, fleet=(ours[0].key,))),
        RegionReport("Zachod", NOW, _scan(new, fleet=(ours[0].key,))),
    )
    report = NetworkReport(NOW, 30, ours, regions, None)

    [found] = report.cross_region

    assert found.finding.kind is FindingKind.KEY_CHANGED
    assert found.finding.severity is Severity.CRITICAL
    assert found.regions == {"a0000001": ("Warszawa", "Zachod")}
    assert report.keys_critical is True
    assert report.exit_code(crypto=report.keys_critical) == 6


def test_a_key_change_one_region_saw_whole_is_not_repeated() -> None:
    old = KeySeen("a0000001", _KEY, _H - 7140, _H - 4200, (_H - 7200,))
    new = _seen("a0000001", _OTHER_KEY)

    assert cross_region_findings([("Warszawa", _scan(old, new)), ("Zachod", _scan(new))], ()) == ()


def test_a_key_changes_regions_keep_the_order_they_were_given_in() -> None:
    old = KeySeen("a0000001", _KEY, _H - 7140, _H - 4200, (_H - 7200,))
    new = _seen("a0000001", _OTHER_KEY)
    scans = [("Zachod", _scan(old)), ("Warszawa", _scan(new)), ("Krakow", _scan(old))]

    [found] = cross_region_findings(scans, ())

    assert found.regions == {"a0000001": ("Zachod", "Warszawa", "Krakow")}


def test_a_clone_one_region_reported_is_not_repeated_in_another_order() -> None:
    earlier = _seen("b0000001", hour=_H - 5 * 3600)
    b1 = _seen("b0000001")
    b2 = KeySeen("b0000002", _KEY, _H + 30, _H + 3000, (_H,))
    zachod = _scan(b1, b2)
    assert zachod.findings[0].nodes == ("b0000002", "b0000001")

    assert cross_region_findings([("Warszawa", _scan(earlier)), ("Zachod", zachod)], ()) == ()


# Round 86 mutation pins (rs86-tests S1-S11).


def _two(
    first: KeyScan,
    second: KeyScan,
    *,
    fleet: tuple[FleetNode, ...] = (),
    names: tuple[str, str] = ("A", "B"),
) -> NetworkReport:
    regions = (RegionReport(names[0], NOW, first), RegionReport(names[1], NOW, second))
    return NetworkReport(NOW, 30, fleet, regions, None)


def _console(report: NetworkReport) -> str:
    out = io.StringIO()
    render_keys_console(report, console=Console(file=out, width=200))
    return out.getvalue()


@pytest.mark.parametrize("order", [(0, 1, 2), (1, 0, 2), (2, 1, 0)])
def test_one_ids_hours_from_two_regions_together_make_the_clone(order: tuple[int, ...]) -> None:
    parts = [
        ("A", _scan(_seen("a0000001", hour=_H - 2 * 3600))),
        ("B", _scan(_seen("a0000001", hour=_H - 4 * 3600))),
        ("C", _scan(_seen("b0000001", hour=_H - 4 * 3600))),
    ]

    [found] = cross_region_findings([parts[i] for i in order], ())

    assert found.finding.kind is FindingKind.CLONE
    assert len(found.regions["a0000001"]) == 2


def test_a_finding_of_another_kind_on_the_same_key_and_ids_is_listed() -> None:
    mine = FleetKey("f0000001", _KEY)
    moved = _scan(_seen("b0000001", hour=_H - 2 * 3600, derived=True), fleet=(mine,))
    home = _scan(_seen("f0000001", hour=_H - 4 * 3600), fleet=(mine,))
    assert moved.findings[0].kind is FindingKind.OUR_KEY_ELSEWHERE

    [found] = cross_region_findings([("A", moved), ("B", home)], (mine,))

    assert found.finding.kind is FindingKind.MIGRATION


def test_a_finding_on_another_key_with_the_same_ids_is_listed() -> None:
    first = _scan(_seen("a0000001"), _seen("a0000002"), _seen("a0000001", _OTHER_KEY))
    second = _scan(_seen("a0000002", _OTHER_KEY))

    found = cross_region_findings([("A", first), ("B", second)], ())

    clones = [f.finding.digest for f in found if f.finding.kind is FindingKind.CLONE]
    assert clones == [_OTHER_KEY]


def _ours() -> tuple[FleetNode, ...]:
    return (FleetNode("f0000001", "F", FleetKey("f0000001")),)


def test_a_clone_of_ours_across_regions_exits_six() -> None:
    keys = tuple(member.key for member in _ours())
    report = _two(
        _scan(_seen("f0000001"), fleet=keys), _scan(_seen("b0000001"), fleet=keys), fleet=_ours()
    )

    assert report.keys_critical is True
    assert report.exit_code(crypto=report.keys_critical) == 6
    assert keys_to_json_dict(report)["cross_region"][0]["fleet"] is True


def test_a_clone_of_outsiders_across_regions_does_not_exit_six() -> None:
    report = _two(_scan(_seen("a0000001")), _scan(_seen("b0000001")))

    assert report.cross_region
    assert report.keys_critical is False


def test_a_hand_over_of_ours_across_regions_does_not_exit_six() -> None:
    keys = tuple(member.key for member in _ours())
    report = _two(
        _scan(_seen("f0000001", hour=_H - 2 * 3600), fleet=keys),
        _scan(_seen("b0000001"), fleet=keys),
        fleet=_ours(),
    )

    assert report.cross_region[0].finding.severity is Severity.WARNING
    assert report.keys_critical is False


def test_the_section_names_ids_from_every_region_and_is_terminal_safe() -> None:
    first = _scan(*(_seen(f"a000000{i}", short_name=f"NA{i}") for i in range(5)))
    second = _scan(*(_seen(f"b000000{i}", short_name=f"NB{i}") for i in range(5)))

    text = _console(_two(first, second, names=("Wa\x1bw", "Zb\x07")))

    assert "a0000000 NA0: " in text
    assert "b0000000 NB0: " in text
    assert "\x1b" not in text
    assert "\x07" not in text
    assert "\n\nAcross regions" in text


def test_every_cross_region_finding_is_listed() -> None:
    first = _scan(*_five("a"), *(_seen(f"c000000{i}", _OTHER_KEY) for i in range(5)))
    second = _scan(*_five("b"), *(_seen(f"d000000{i}", _OTHER_KEY) for i in range(5)))
    report = _two(first, second)

    text = _console(report)

    assert len(report.cross_region) == 2
    assert text.count("10 nodes heard at the same time") == 2
    assert "a0000000: A" in text
    assert "c0000000: A" in text
    assert "d0000000: B" in text
    assert len(keys_to_json_dict(report)["cross_region"]) == 2


def test_an_id_heard_in_two_regions_lists_both_by_name() -> None:
    regions = (
        RegionReport("A", NOW, _scan(_seen("a0000001", hour=_H - 2 * 3600, short_name="AAA"))),
        RegionReport("B", NOW, _scan(_seen("a0000001", hour=_H - 4 * 3600))),
        RegionReport("C", NOW, _scan(_seen("b0000001", hour=_H - 4 * 3600, short_name="BBB"))),
    )
    report = NetworkReport(NOW, 30, (), regions, None)

    text = _console(report)

    assert "a0000001 AAA: A, B" in text
    assert "AAA" in text.split("Across regions")[1].splitlines()[1]
    assert keys_to_json_dict(report)["cross_region"][0]["regions"]["a0000001"] == ["A", "B"]


def test_a_regions_milder_key_change_does_not_hide_the_pools_critical_one() -> None:
    lost = KeySeen(
        "a0000001", _KEY, _H - 4 * 3600 + 60, _H - 4 * 3600 + 600, (_H - 4 * 3600,), derived=True
    )
    between = KeySeen(
        "a0000001", _THIRD_KEY, _H - 2 * 3600 + 60, _H - 2 * 3600 + 600, (_H - 2 * 3600,)
    )
    new = _seen("a0000001", _OTHER_KEY)
    ours = (FleetNode("a0000001", "MINE", FleetKey("a0000001")),)
    keys = (ours[0].key,)
    zachod = _scan(between, new, fleet=keys)
    assert [(f.kind, f.severity) for f in zachod.findings] == [
        (FindingKind.KEY_CHANGED, Severity.WARNING)
    ]
    report = NetworkReport(
        NOW,
        30,
        ours,
        (
            RegionReport("Warszawa", NOW, _scan(lost, fleet=keys)),
            RegionReport("Zachod", NOW, zachod),
        ),
        None,
    )

    [found] = report.cross_region

    assert (found.finding.kind, found.finding.severity) == (
        FindingKind.KEY_CHANGED,
        Severity.CRITICAL,
    )
    assert found.regions == {"a0000001": ("Warszawa", "Zachod")}
    assert report.exit_code(crypto=report.keys_critical) == 6


def test_a_region_already_as_serious_hides_the_pooled_finding() -> None:
    lost = KeySeen(
        "a0000001", _KEY, _H - 4 * 3600 + 60, _H - 4 * 3600 + 600, (_H - 4 * 3600,), derived=True
    )
    new = _seen("a0000001", _OTHER_KEY)

    assert cross_region_findings([("Warszawa", _scan(lost, new)), ("Zachod", _scan(new))], ()) == ()


def test_a_key_change_back_to_an_older_key_in_another_region_is_listed_again() -> None:
    old = KeySeen("a0000001", _KEY, _H - 4 * 3600 + 60, _H - 4 * 3600 + 600, (_H - 4 * 3600,))
    new = KeySeen("a0000001", _OTHER_KEY, _H - 2 * 3600 + 60, _H - 2 * 3600 + 600, (_H - 2 * 3600,))
    warszawa = _scan(old, new)
    assert [(f.kind, f.digest) for f in warszawa.findings] == [
        (FindingKind.KEY_CHANGED, _OTHER_KEY)
    ]

    [found] = cross_region_findings(
        [("Warszawa", warszawa), ("Zachod", _scan(_seen("a0000001")))], ()
    )

    assert (found.finding.kind, found.finding.digest) == (FindingKind.KEY_CHANGED, _KEY)
    assert found.regions == {"a0000001": ("Warszawa", "Zachod")}


def test_the_json_gives_a_weak_keys_checks_per_region_and_across_regions() -> None:
    audit = KeyAudit(Severity.CRITICAL, ("blocklist", "low_entropy"))
    weak = KeySeen("5e000001", _KEY, _H + 60, _H + 3000, (_H,), audit=audit)
    report = _two(_scan(weak), _scan())
    pooled = KeyFinding(
        FindingKind.WEAK_KEY, Severity.CRITICAL, _KEY, ("5e000001",), False, checks=audit.checks
    )
    # No pooled scan of real sightings yields a weak key that no region reported
    # (each region reports it for its single id), so the pooled finding is set.
    object.__setattr__(
        report, "_cross_region", (CrossRegionFinding(pooled, {"5e000001": ("A", "B")}),)
    )

    document = json.loads(json.dumps(keys_to_json_dict(report)))

    [finding] = document["regions"][0]["findings"]
    assert (finding["kind"], finding["checks"]) == ("weak-key", ["blocklist", "low_entropy"])
    [item] = document["cross_region"]
    assert item["checks"] == ["blocklist", "low_entropy"]


def test_the_most_serious_of_the_regions_reports_hides_the_pooled_finding() -> None:
    lost = KeySeen(
        "a0000001", _KEY, _H - 4 * 3600 + 60, _H - 4 * 3600 + 600, (_H - 4 * 3600,), derived=True
    )
    between = KeySeen(
        "a0000001", _THIRD_KEY, _H - 2 * 3600 + 60, _H - 2 * 3600 + 600, (_H - 2 * 3600,)
    )
    new = _seen("a0000001", _OTHER_KEY)
    scans = [("Warszawa", _scan(lost, new)), ("Zachod", _scan(between, new))]
    assert [f.severity for _, scan in scans for f in scan.findings] == [
        Severity.CRITICAL,
        Severity.WARNING,
    ]

    assert cross_region_findings(scans, ()) == ()
