"""``fleets.yaml``: reading it, and laying a fleet's settings over the template."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from meshprovision.config.fleets import (
    FLEETS_FILE_NAME,
    FLEETS_MAX_BYTES,
    Fleets,
    NameSource,
    fleets_path,
    read_fleets,
)
from meshprovision.config.template import TemplateConfig, load_template, load_template_text
from meshprovision.errors import ExitCode, TemplateValidationError
from meshprovision.fleet import Watch
from tests.conftest import EXAMPLE_TEMPLATE

pytestmark = pytest.mark.unit

_EXAMPLE_FLEETS = EXAMPLE_TEMPLATE.with_name("fleets.example.yaml")

_TEMPLATE = """\
version: 1
short_name_pattern: "MT{n}{n}"
long_name_pattern: "Example MT{n}{n}"
disabled_options: [mqtt, serial]
admin_nodes: [ADMIN1]
device: {role: CLIENT, node_info_broadcast_secs: 10800}
lora: {region: EU_868, hop_limit: 3, override_duty_cycle: false}
security: {is_managed: false}
"""


def _fleets(tmp_path: Path, text: str) -> Fleets:
    (tmp_path / FLEETS_FILE_NAME).write_text(text, encoding="utf-8")
    fleets = read_fleets(tmp_path / "template.yaml")
    assert fleets is not None
    return fleets


def _refusal(tmp_path: Path, text: str) -> str:
    with pytest.raises(TemplateValidationError) as caught:
        _fleets(tmp_path, text)
    assert caught.value.exit_code == ExitCode.CONFIG
    assert str(tmp_path / FLEETS_FILE_NAME) in caught.value.message
    return caught.value.user_message


# --- the file ---------------------------------------------------------------------


def test_no_file_is_no_fleets(tmp_path: Path) -> None:
    assert read_fleets(tmp_path / "template.yaml") is None
    assert read_fleets(tmp_path / "no-such-directory" / "template.yaml") is None
    (tmp_path / "file").touch()
    assert read_fleets(tmp_path / "file" / "template.yaml") is None


def test_the_file_is_beside_the_template_path_as_given(tmp_path: Path) -> None:
    """A linked template keeps its fleets beside the link, not beside the target."""
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "real.yaml").write_text(_TEMPLATE, encoding="utf-8")
    link = tmp_path / "template.yaml"
    link.symlink_to(tmp_path / "elsewhere" / "real.yaml")

    assert fleets_path(link) == tmp_path / "fleets.yaml"


@pytest.mark.parametrize(("template", "expected"), [(".", "fleets.yaml"), ("/", "/fleets.yaml")])
def test_a_template_path_without_a_file_name_has_a_fleets_path(
    template: str, expected: str
) -> None:
    assert fleets_path(Path(template)) == Path(expected)


def test_a_file_too_large_for_fleets_is_refused_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = "version: 1\n"
    largest = body + "#" * (FLEETS_MAX_BYTES - len(body))
    assert dict(_fleets(tmp_path, largest).rules) == {}

    (tmp_path / FLEETS_FILE_NAME).write_text(largest + "#", encoding="utf-8")
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_k: pytest.fail("it was read"))
    with pytest.raises(TemplateValidationError, match="over the limit of 256 KiB"):
        read_fleets(tmp_path / "template.yaml")


def test_an_unknown_key_cannot_print_a_line_of_its_own(tmp_path: Path) -> None:
    message = _refusal(tmp_path, 'fleets: {a: {"x\\nmesh OK": 1}}\n')

    assert "fleets.a.x\\x0amesh OK: Extra inputs" in message


def test_each_fleet_has_its_own_rules_and_the_defaults(tmp_path: Path) -> None:
    fleets = _fleets(
        tmp_path,
        "version: 1\n"
        "fleets:\n"
        "  hilltops: {names: manual, watch: Critical}\n"
        "  pocket:\n"
        "  friends: {manage: false, watch: quiet}\n",
    )

    assert fleets.path == tmp_path / FLEETS_FILE_NAME
    assert list(fleets.rules) == ["hilltops", "pocket", "friends"]
    hilltops, pocket, friends = fleets.rules.values()
    assert (hilltops.manage, hilltops.names, hilltops.watch) == (
        True,
        NameSource.MANUAL,
        Watch.CRITICAL,
    )
    assert (pocket.manage, pocket.names, pocket.watch) == (True, NameSource.PATTERN, Watch.NORMAL)
    assert (friends.manage, friends.watch) == (False, Watch.QUIET)


@pytest.mark.parametrize("text", ["version: 1\n", "fleets:\n", "fleets: {}\n"])
def test_a_file_may_name_no_fleet(tmp_path: Path, text: str) -> None:
    assert dict(_fleets(tmp_path, text).rules) == {}


@pytest.mark.parametrize("text", ["", "# version: 1\n"])
def test_an_empty_file_is_refused(tmp_path: Path, text: str) -> None:
    message = _refusal(tmp_path, text)

    assert "is empty" in message
    assert "Delete it" in message


def test_a_newer_file_is_refused_before_what_it_adds(tmp_path: Path) -> None:
    message = _refusal(tmp_path, "version: 2\nregions: {}\n")

    assert "version 2 is newer than this meshprovision understands (version 1)" in message
    assert "regions" not in message


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("- hilltops\n", "must be a mapping", id="list"),
        pytest.param("fleets: [hilltops]\n", "fleets: ", id="fleets-list"),
        pytest.param("version: 0\n", "version: ", id="version-zero"),
        pytest.param('version: "2"\n', "version: ", id="version-text"),
        pytest.param("version: true\n", "version: ", id="version-true"),
        pytest.param("fleet: {}\n", "fleet: Extra inputs", id="unknown-top-key"),
        pytest.param("fleets: {a: {nmaes: manual}}\n", "fleets.a.nmaes: Extra", id="unknown-key"),
        pytest.param("fleets: {a: 5}\n", "fleets.a: ", id="fleet-number"),
        pytest.param("fleets: {a: {names: auto}}\n", "fleets.a.names: ", id="names"),
        pytest.param("fleets: {a: {watch: loud}}\n", "fleets.a.watch: ", id="watch"),
        pytest.param("fleets: {a: {watch: off}}\n", "fleets.a.watch: ", id="watch-boolean"),
        pytest.param("fleets: {a: {manage: 0}}\n", "fleets.a.manage: ", id="manage"),
        pytest.param("fleets: {a: {set: [x]}}\n", "fleets.a.set: ", id="set-list"),
        pytest.param("fleets: {Hill Tops: {}}\n", "'Hill Tops' is not a fleet name", id="name"),
        pytest.param('fleets: {"": {}}\n', "a fleet name is empty", id="empty-name"),
        pytest.param("fleets: {2026: {}}\n", "put it in quotes", id="number-as-name"),
        pytest.param("fleets: {on: {}}\n", "put it in quotes", id="boolean-as-name"),
        pytest.param("fleets: {a: {}, A: {}}\n", "fleet 'a' is given twice", id="twice-by-case"),
        pytest.param("fleets:\n  a: {}\n  a: {}\n", "found duplicate key 'a'", id="twice"),
        pytest.param(
            "fleets:\n  a:\n    set:\n      lora: {hop_limit: 3, hop_limit: 4}\n",
            "found duplicate key 'hop_limit'",
            id="twice-in-set",
        ),
        pytest.param(
            "fleets:\n  a: &a {names: manual}\n  b: *a\n", "aliases (*name) are not", id="alias"
        ),
    ],
)
def test_a_wrong_file_is_refused(tmp_path: Path, text: str, expected: str) -> None:
    assert expected in _refusal(tmp_path, text)


@pytest.mark.parametrize("field", ["admin_nodes", "security", "version"])
@pytest.mark.parametrize("value", ["[]", "{is_managed: false}", "1"])
def test_set_refuses_what_every_fleet_shares(tmp_path: Path, field: str, value: str) -> None:
    message = _refusal(tmp_path, f"fleets: {{hilltops: {{set: {{{field}: {value}}}}}}}\n")

    assert "fleets.hilltops.set: " in message
    assert f"{field} cannot be set for one fleet" in message


def test_set_refuses_a_shared_field_brought_in_by_a_merge(tmp_path: Path) -> None:
    message = _refusal(tmp_path, "fleets: {a: {set: {<<: {admin_nodes: []}}}}\n")

    assert "admin_nodes cannot be set for one fleet" in message


@pytest.mark.parametrize(
    ("entry", "named"),
    [
        ("set: {lora: {hop_limit: 4}}", "set"),
        ("set: {}", "set"),
        ("names: pattern", "names"),
        ("names: manual, set: {}", "names, set"),
    ],
)
def test_an_unmanaged_fleet_takes_no_settings(tmp_path: Path, entry: str, named: str) -> None:
    message = _refusal(tmp_path, f"fleets: {{friends: {{manage: false, {entry}}}}}\n")

    assert f"fleets.friends: Value error, manage: false leaves no use for {named}" in message


def test_what_is_there_but_is_no_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / FLEETS_FILE_NAME
    os.mkfifo(path)
    with pytest.raises(TemplateValidationError, match="not a regular file"):
        read_fleets(tmp_path / "template.yaml")
    path.unlink()

    path.symlink_to(tmp_path / "gone.yaml")
    with pytest.raises(TemplateValidationError, match="does not exist"):
        read_fleets(tmp_path / "template.yaml")


def test_an_unreadable_or_non_utf8_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / FLEETS_FILE_NAME
    path.write_bytes(b"version: 1 # \xff\n")
    with pytest.raises(TemplateValidationError, match="must be UTF-8"):
        read_fleets(tmp_path / "template.yaml")

    def _denied(*_args: object, **_kwargs: object) -> str:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_text", _denied)
    with pytest.raises(TemplateValidationError, match="Could not read"):
        read_fleets(tmp_path / "template.yaml")


# --- the overlay ------------------------------------------------------------------


def _overlaid(tmp_path: Path, settings: str) -> TemplateConfig:
    fleets = _fleets(tmp_path, f"fleets:\n  hilltops:\n    set: {settings}\n")
    return fleets.template_for("hilltops", load_template_text(_TEMPLATE))


def test_set_merges_mappings_and_replaces_lists(tmp_path: Path) -> None:
    base = load_template_text(_TEMPLATE)

    merged = _overlaid(
        tmp_path,
        "{device: {role: router_late}, disabled_options: [paxcounter], power: "
        "{is_power_saving: true}, is_unmessagable: true}",
    )

    assert merged.device.role == "ROUTER_LATE"
    assert merged.device.node_info_broadcast_secs == 10800
    assert merged.disabled_options == ("paxcounter",)
    assert merged.power.is_power_saving is True
    assert merged.is_unmessagable is True
    assert merged.power.model_fields_set == {"is_power_saving"}
    untouched = {"device", "disabled_options", "power", "is_unmessagable"}
    assert merged.model_dump(exclude=untouched) == base.model_dump(exclude=untouched)


@pytest.mark.parametrize("template", [_TEMPLATE, EXAMPLE_TEMPLATE.read_text(encoding="utf-8")])
def test_a_fleet_without_set_has_the_template_itself(tmp_path: Path, template: str) -> None:
    base = load_template_text(template)

    for entry in ("", "{set: {}}"):
        assert _fleets(tmp_path, f"fleets:\n  a: {entry}\n").template_for("a", base) == base


def test_the_template_is_not_changed_by_an_overlay(tmp_path: Path) -> None:
    base = load_template_text(_TEMPLATE)
    fleets = _fleets(
        tmp_path,
        "fleets:\n  a: {set: {lora: {hop_limit: 5}}}\n  b: {set: {lora: {hop_limit: 6}}}\n",
    )

    limits = [fleets.template_for(name, base).lora.hop_limit for name in ("a", "b", "a")]

    assert limits == [5, 6, 5]
    assert base == load_template_text(_TEMPLATE)


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        pytest.param("{lora: {hop_limt: 3}}", "lora.hop_limt: Extra inputs", id="typo"),
        pytest.param("{device: {role: ROUTR}}", "device.role 'ROUTR' is not a known", id="enum"),
        pytest.param("{short_name_pattern: 'HILL{n}'}", "firmware limit is 4 bytes", id="pattern"),
        pytest.param("{enabled_options: [mqtt]}", "in both enabled_options", id="across-lists"),
        pytest.param("{lora: }", "lora: Input should be", id="emptied-section"),
        pytest.param("{lora: 3}", "lora: Input should be", id="scalar-for-section"),
        pytest.param("{private_key: x}", "private_key: Extra inputs", id="unknown"),
    ],
)
def test_a_wrong_setting_names_the_file_and_the_fleet(
    tmp_path: Path, settings: str, expected: str
) -> None:
    with pytest.raises(TemplateValidationError) as caught:
        _overlaid(tmp_path, settings)

    message = caught.value.message
    assert f"{tmp_path / FLEETS_FILE_NAME}, fleet hilltops" in message
    assert expected in message


def test_an_error_in_a_fleet_keeps_its_hint_and_field(tmp_path: Path) -> None:
    with pytest.raises(TemplateValidationError) as caught:
        _overlaid(tmp_path, "{device: {role: ROUTR}}")

    assert caught.value.field == "device.role"
    assert "Did you mean ROUTER" in (caught.value.hint or "")


# --- the shipped example ----------------------------------------------------------


def test_the_example_loads_over_the_example_template(tmp_path: Path) -> None:
    fleets = _fleets(tmp_path, _EXAMPLE_FLEETS.read_text(encoding="utf-8"))
    template = load_template(EXAMPLE_TEMPLATE)

    managed = [name for name, rules in fleets.rules.items() if rules.manage]
    for name in managed:
        assert fleets.template_for(name, template).admin_nodes == template.admin_nodes
    assert len(managed) < len(fleets.rules)
    assert fleets.rules["hilltops"].names is NameSource.MANUAL
