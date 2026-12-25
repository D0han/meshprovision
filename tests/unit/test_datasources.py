"""Tests for meshprovision.datasources.models, loranet, and lorastats."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx

from meshprovision.cache.http import CachedHTTPClient
from meshprovision.datasources import loranet as loranet_module
from meshprovision.datasources import lorastats as lorastats_module
from meshprovision.datasources.base import SOURCE_LORANET, BaseHTTPDataSource
from meshprovision.datasources.loranet import LORANET_NODES_URL, LoranetSource, parse_node
from meshprovision.datasources.lorastats import (
    LORASTATS_BASE_URL,
    LORASTATS_NODES_PATH,
    LorastatsSource,
    validate_regions,
)
from meshprovision.datasources.models import (
    LAST_SEEN_FUTURE_SKEW,
    MAX_SEEN_BY_TOPICS,
    CoercionTracker,
    NodeObservation,
    coerce_float,
    coerce_int,
    coerce_str,
    e7_to_degrees,
    parse_epoch,
    parse_iso8601,
)
from meshprovision.enums import role_table
from meshprovision.errors import (
    ExitCode,
    InvalidResponseError,
    MissingContactError,
    SettingsError,
)
from meshprovision.nodeid import NodeId
from meshprovision.status.report import build_report, collect_observations

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# models.py coercion helpers.
# ---------------------------------------------------------------------------


def test_coerce_float() -> None:
    assert coerce_float(1) == 1.0
    assert coerce_float(1.5) == 1.5
    assert coerce_float("2.5") == 2.5
    assert coerce_float(True) is None
    assert coerce_float(float("nan")) is None
    assert coerce_float(float("inf")) is None
    assert coerce_float("garbage") is None
    assert coerce_float(None) is None


def test_coerce_int() -> None:
    assert coerce_int(5) == 5
    assert coerce_int(True) is None
    assert coerce_int("42") == 42
    assert coerce_int("not-a-digit") is None


def test_coerce_str() -> None:
    assert coerce_str("  hi  ") == "hi"
    assert coerce_str("   ") is None
    assert coerce_str(5) is None


def test_coerce_str_escapes_terminal_control_sequences() -> None:
    """Regression test for Round 37's terminal-escape-injection fix (S6).

    ``coerce_str`` is the ingress boundary for every loranet/lorastats
    field -- a malicious or MITM'd upstream must never be able to smuggle
    a raw ESC/CSI/OSC sequence through it into a later terminal render.
    """
    result = coerce_str("X\x1b]52;c;cm0gLXJmIH4K\x07\x1b[1A")
    assert result is not None
    assert "\x1b" not in result
    assert "\x07" not in result
    assert "\\x1b" in result


def test_e7_to_degrees() -> None:
    assert e7_to_degrees(500000000, limit=90.0) == 50.0
    assert e7_to_degrees(True, limit=90.0) is None
    assert e7_to_degrees(999999999999, limit=90.0) is None


def test_e7_to_degrees_accepts_the_exact_inclusive_limit() -> None:
    """The limit check is inclusive: exactly +/-90 / +/-180 is a real coordinate.

    The North/South poles and the antimeridian are valid positions, so
    ``-limit <= degrees <= limit`` must not tighten to a strict ``<``.
    """
    assert e7_to_degrees(900_000_000, limit=90.0) == 90.0
    assert e7_to_degrees(-900_000_000, limit=90.0) == -90.0
    assert e7_to_degrees(1_800_000_000, limit=180.0) == 180.0
    assert e7_to_degrees(-1_800_000_000, limit=180.0) == -180.0

    # One E7 tick past the limit is out of range in both directions.
    assert e7_to_degrees(900_000_001, limit=90.0) is None
    assert e7_to_degrees(-900_000_001, limit=90.0) is None
    assert e7_to_degrees(1_800_000_001, limit=180.0) is None
    assert e7_to_degrees(-1_800_000_001, limit=180.0) is None


def test_parse_epoch() -> None:
    result = parse_epoch(1_700_000_000)
    assert result is not None
    assert result.tzinfo is not None
    assert parse_epoch(0) is None
    assert parse_epoch(-1) is None
    assert parse_epoch(True) is None


def test_parse_iso8601_z_suffix() -> None:
    result = parse_iso8601("2026-08-25T03:14:10Z")
    assert result == datetime(2026, 8, 25, 3, 14, 10, tzinfo=UTC)


def test_parse_iso8601_explicit_offset() -> None:
    result = parse_iso8601("2026-08-25T03:14:10+02:00")
    assert result == datetime(2026, 8, 25, 1, 14, 10, tzinfo=UTC)


def test_parse_iso8601_naive_summer_warsaw_is_utc_plus_2() -> None:
    # Warsaw is UTC+2 in summer (CEST).
    result = parse_iso8601("2026-07-15T12:00:00")
    assert result == datetime(2026, 7, 15, 10, 0, 0, tzinfo=UTC)


def test_parse_iso8601_naive_winter_warsaw_is_utc_plus_1() -> None:
    # Warsaw is UTC+1 in winter (CET).
    result = parse_iso8601("2026-01-15T12:00:00")
    assert result == datetime(2026, 1, 15, 11, 0, 0, tzinfo=UTC)


def test_parse_iso8601_rejects_a_lowercase_z_suffix() -> None:
    """Only an uppercase ``Z`` is the ISO 8601 UTC designator.

    The ``endswith("Z")`` rewrite is deliberately case-sensitive, and
    ``datetime.fromisoformat`` rejects a lowercase ``z`` outright -- so a
    lowercase-suffixed timestamp must come back ``None`` rather than
    being silently parsed as a naive local time and shifted by the
    assumed offset.
    """
    assert parse_iso8601("2026-01-01T10:00:00z") is None
    assert parse_iso8601("2026-01-01T10:00:00Z") == datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC)


def test_parse_iso8601_naive_uses_the_given_assume_tz_not_utc_or_system_local() -> None:
    """Regression test: a naive parse must attach ``assume_tz``, not fall back to local time.

    ``parsed.replace(tzinfo=assume_tz)`` regressing to ``tzinfo=None``
    would be invisible whenever the machine running the tests happens to
    share LORASTATS_NAIVE_TZ (Europe/Warsaw), because ``astimezone()`` on
    a naive datetime assumes system local time and lands on the same
    answer. Passing an explicit, deliberately different offset makes the
    assumption load-bearing regardless of the host's timezone.
    """
    tokyo = timezone(timedelta(hours=9))

    # 2026-01-15 12:00 at UTC+9 is 03:00 UTC. Neither UTC (12:00) nor
    # Europe/Warsaw in winter (11:00) produces this answer.
    assert parse_iso8601("2026-01-15T12:00:00", assume_tz=tokyo) == datetime(
        2026, 1, 15, 3, 0, 0, tzinfo=UTC
    )

    # A value that already carries an offset ignores assume_tz entirely.
    assert parse_iso8601("2026-01-15T12:00:00+00:00", assume_tz=tokyo) == datetime(
        2026, 1, 15, 12, 0, 0, tzinfo=UTC
    )


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("0001-01-01T00:00:00", id="naive-min-value-overflows"),
        pytest.param("0001-01-01T00:00:00Z", id="utc-min-value"),
        pytest.param("9999-12-31T23:59:59", id="naive-max-value"),
        pytest.param("9999-12-31T23:59:59-05:00", id="offset-max-value-overflows"),
    ],
)
def test_parse_iso8601_rejects_a_timestamp_at_the_edge_of_the_datetime_range(value: str) -> None:
    """A .NET DateTime.MinValue/MaxValue "never" sentinel is unparseable, never a crash.

    Two of these used to raise OverflowError out of the UTC conversion
    (crashing all of ``mesh status``); the other two parsed, then crashed
    the table's local-time rendering in a timezone that pushed them past
    the edge. Round 41's logic review, Finding 2.
    """
    assert parse_iso8601(value) is None


def test_parse_epoch_rejects_the_last_representable_day() -> None:
    """9999-12-31T23:59:59Z cannot be shown in any timezone east of UTC."""
    assert parse_epoch(253_402_300_799) is None


def test_parse_iso8601_and_parse_epoch_keep_a_timestamp_just_inside_the_renderable_range() -> None:
    assert parse_iso8601("0001-01-03T00:00:00Z") == datetime(1, 1, 3, tzinfo=UTC)
    assert parse_iso8601("9999-12-29T00:00:00Z") == datetime(9999, 12, 29, tzinfo=UTC)
    assert parse_epoch(253_402_300_799 - 3 * 86_400) == datetime(
        9999, 12, 28, 23, 59, 59, tzinfo=UTC
    )


def test_node_observation_rejects_naive_datetime() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        NodeObservation(
            node_id="deadbe01",
            source="loranet",
            observed_at=datetime(2026, 1, 1),  # noqa: DTZ001 -- deliberately naive
        )


def test_node_observation_coerces_node_id() -> None:
    obs = NodeObservation(node_id="deadbe01", source="loranet", observed_at=datetime.now(tz=UTC))
    assert obs.node_id == NodeId.from_hex("deadbe01")


def test_coercion_tracker_counts_only_present_but_uncoercible_values() -> None:
    tracker = CoercionTracker()

    # Absent (None) is never a failure -- the field simply wasn't reported.
    assert tracker.coerce(None, coerce_int) is None
    assert tracker.failures == 0

    # Present but uncoercible IS a failure, and the coerced result is
    # still returned (None), consistent with coerce_*'s own contract.
    assert tracker.coerce("not-a-number", coerce_int) is None
    assert tracker.failures == 1

    # Present and coercible is never a failure.
    assert tracker.coerce("5", coerce_int) == 5
    assert tracker.failures == 1


@pytest.mark.parametrize("blank", ["", "  "])
def test_a_blank_text_field_is_unset_not_a_coercion_failure(blank: str) -> None:
    tracker = CoercionTracker()

    assert tracker.coerce(blank, coerce_str) is None
    assert tracker.failures == 0

    # Blank where a number belongs, or a number where text does, still is one.
    assert tracker.coerce(blank, coerce_int) is None
    assert tracker.coerce(5, coerce_str) is None
    assert tracker.failures == 2


# ---------------------------------------------------------------------------
# base.py: BaseHTTPDataSource.get_json.
# ---------------------------------------------------------------------------


class _RecordingClient:
    """A CachedHTTPClient stand-in that records the kwargs of every get()."""

    def __init__(self, payload: object) -> None:
        self.payload = payload
        self.calls: list[dict[str, object]] = []

    def get(self, url: str, **kwargs: object) -> object:
        self.calls.append({"url": url, **kwargs})
        payload = self.payload
        return type(
            "_Response",
            (),
            {"json": staticmethod(lambda: payload), "fetched_at": 1_700_000_000.0},
        )()


def test_get_json_threads_ttl_params_and_source_through_to_the_client() -> None:
    """Regression test: every get_json kwarg must reach CachedHTTPClient.get().

    ``ttl=`` in particular is the caller's freshness-window override; a
    dropped (or hard-coded ``None``) passthrough would silently fall back
    to the client's default TTL, so a caller asking for a tighter window
    would keep being served a stale cache entry with no visible symptom.
    """
    client = _RecordingClient({"ok": True})
    source = BaseHTTPDataSource(client, source_name=SOURCE_LORANET)  # type: ignore[arg-type]

    assert source.get_json(
        "https://example.invalid/x",
        params={"node": "deadbe01"},
        ttl=12.5,
        force_refresh=True,
    ) == {"ok": True}

    assert client.calls == [
        {
            "url": "https://example.invalid/x",
            "params": {"node": "deadbe01"},
            "ttl": 12.5,
            "force_refresh": True,
            "source": SOURCE_LORANET,
        }
    ]


def test_get_json_defaults_leave_ttl_and_force_refresh_to_the_client() -> None:
    """With no overrides, get_json must pass None -- not invent a default."""
    client = _RecordingClient([])
    source = BaseHTTPDataSource(client, source_name=SOURCE_LORANET)  # type: ignore[arg-type]

    source.get_json("https://example.invalid/y")

    assert client.calls == [
        {
            "url": "https://example.invalid/y",
            "params": None,
            "ttl": None,
            "force_refresh": None,
            "source": SOURCE_LORANET,
        }
    ]


# ---------------------------------------------------------------------------
# lorastats: parse_node.
# ---------------------------------------------------------------------------


def test_lorastats_parse_node_maps_enums() -> None:
    obs = lorastats_module.parse_node(
        {"NodeId": "deadbe01", "ShortName": "abcd", "LongName": "A Node", "Role": 0, "HwModel": 9},
        region="PL",
        observed_at=datetime.now(tz=UTC),
    )
    assert obs is not None
    assert obs.role == "CLIENT"
    assert obs.hw_model == "RAK4631"
    assert obs.short_name == "abcd"


def test_lorastats_parse_node_uncoercible_timestamps_counted_as_field_coercions() -> None:
    """LastSeen/LastBoot must route through the tracker like every other field."""
    tracker = CoercionTracker()
    obs = lorastats_module.parse_node(
        {"NodeId": "deadbe01", "LastSeen": "not-a-timestamp", "LastBoot": "also-not-one"},
        region="PL",
        observed_at=datetime.now(tz=UTC),
        coercion_tracker=tracker,
    )
    assert obs is not None
    assert obs.last_seen is None
    assert obs.last_boot is None
    assert tracker.failures == 2


def test_lorastats_parse_node_counts_a_min_value_last_boot_and_keeps_last_seen() -> None:
    """One sentinel field costs only that field, not the record (or the whole report)."""
    tracker = CoercionTracker()
    obs = lorastats_module.parse_node(
        {
            "NodeId": "deadbe01",
            "LastSeen": "2026-10-07T10:00:00Z",
            "LastBoot": "0001-01-01T00:00:00",
        },
        region="PL",
        observed_at=datetime.now(tz=UTC),
        coercion_tracker=tracker,
    )
    assert obs is not None
    assert obs.last_seen == datetime(2026, 10, 7, 10, 0, 0, tzinfo=UTC)
    assert obs.last_boot is None
    assert tracker.failures == 1


def test_lorastats_parse_node_missing_node_id_returns_none() -> None:
    assert lorastats_module.parse_node({}, region="PL", observed_at=datetime.now(tz=UTC)) is None


def test_lorastats_parse_node_unparsable_node_id_returns_none() -> None:
    assert (
        lorastats_module.parse_node(
            {"NodeId": "zzzz"}, region="PL", observed_at=datetime.now(tz=UTC)
        )
        is None
    )


def test_validate_regions_strips_dedups_rejects() -> None:
    assert validate_regions([" PL ", "PL", "US"]) == ("PL", "US")
    with pytest.raises(SettingsError):
        validate_regions([])
    with pytest.raises(SettingsError):
        validate_regions(["   "])
    with pytest.raises(SettingsError):
        validate_regions(["bad/region"])


@pytest.mark.parametrize("region", ["Zachód", "Górny Śląsk", "a.b", "Region-2_x", "x" * 64])
def test_validate_regions_accepts_any_plausible_region_name(region: str) -> None:
    assert validate_regions([region]) == (region,)


_ZACHOD_NFC = "Zachód"
_ZACHOD_NFD = "Zachód"


def test_validate_regions_treats_nfc_and_nfd_spellings_as_one_region() -> None:
    """Both spellings were kept, so every node not found cost one request per spelling."""
    assert validate_regions([_ZACHOD_NFC, _ZACHOD_NFD]) == (_ZACHOD_NFC,)
    assert validate_regions([_ZACHOD_NFD]) == (_ZACHOD_NFC,)


def test_validate_regions_folds_neither_case_nor_compatibility_forms() -> None:
    """Only canonical equivalence is safe to assume; lorastats.pl's own matching is unknown."""
    assert validate_regions(["PL", "pl", "\uff30\uff2c"]) == ("PL", "pl", "\uff30\uff2c")


def test_region_pattern_does_not_match_before_a_trailing_newline() -> None:
    assert lorastats_module.REGION_PATTERN.match("PL\n") is None


@pytest.mark.parametrize(
    "region", ["a/b", "a\\b", ".", "..", "a?b", "a#b", "a%2Fb", "a\x00b", "a\nb", "x" * 65]
)
def test_validate_regions_rejects_anything_that_could_alter_the_url_path(region: str) -> None:
    with pytest.raises(SettingsError):
        validate_regions([region])


@respx.mock
def test_lorastats_percent_encodes_a_non_ascii_region_in_the_request_path(tmp_path: Path) -> None:
    route = respx.get(url__startswith=f"{LORASTATS_BASE_URL}/API/Zach%C3%B3d/Nodes/JSON").mock(
        return_value=httpx.Response(
            200,
            json=[{"NodeId": "deadbe01", "ShortName": "D0h7", "LastBoot": "2026-06-05T01:29:46Z"}],
        )
    )
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=["Zachód"])

    obs = source.fetch_node("deadbe01")

    assert route.call_count == 1
    assert obs is not None
    assert obs.region_queried == "Zachód"
    assert obs.last_boot == datetime(2026, 6, 5, 1, 29, 46, tzinfo=UTC)


@respx.mock
def test_lorastats_requests_an_nfd_region_by_its_nfc_spelling(tmp_path: Path) -> None:
    route = respx.get(url__startswith=f"{LORASTATS_BASE_URL}/API/Zach%C3%B3d/Nodes/JSON").mock(
        return_value=httpx.Response(200, json=[])
    )
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=[_ZACHOD_NFD])

    assert source.fetch_node("deadbe01") is None
    assert route.call_count == 1


def test_lorastats_blank_contact_raises(tmp_path: Path) -> None:
    from meshprovision.cache.http import CachedHTTPClient as _Client

    client = _Client(cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)")
    try:
        with pytest.raises(MissingContactError):
            LorastatsSource(client, contact="   ")
    finally:
        client.close()


@respx.mock
def test_lorastats_fetch_node_empty_array_returns_none(tmp_path: Path) -> None:
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json=[]))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))
    assert source.fetch_node("deadbe01") is None


@respx.mock
def test_lorastats_fetch_node_matches_by_node_id(tmp_path: Path) -> None:
    records = [{"NodeId": "aaaaaaaa"}, {"NodeId": "deadbe01", "ShortName": "found"}]
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json=records))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))
    obs = source.fetch_node("deadbe01")
    assert obs is not None
    assert obs.short_name == "found"


@respx.mock
def test_lorastats_present_but_uncoercible_field_counted_as_a_field_coercion_not_a_skip(
    tmp_path: Path,
) -> None:
    """A malformed-but-present field must not be conflated with a whole-record skip."""
    records = [{"NodeId": "deadbe01", "ShortName": "found", "Role": "not-a-number"}]
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json=records))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))

    obs = source.fetch_node("deadbe01")

    assert obs is not None
    assert obs.short_name == "found"
    assert obs.role_value is None
    assert source.last_fetch_skipped == 0
    assert source.last_fetch_field_coercions == 1


@respx.mock
def test_lorastats_fetch_node_ignores_a_record_for_a_different_node(tmp_path: Path) -> None:
    records = [{"NodeId": "aaaaaaaa", "ShortName": "fallback"}]
    route = respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json=records))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))
    assert source.fetch_node("deadbe01") is None
    assert route.called  # the request was made; None is a match failure, not a short-circuit


@respx.mock
def test_lorastats_fetch_node_tolerant_id_forms_still_match(tmp_path: Path) -> None:
    records = [{"NodeId": "!DEADBE01", "ShortName": "found"}]
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json=records))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))
    obs = source.fetch_node("deadbe01")
    assert obs is not None
    assert obs.short_name == "found"


@respx.mock
def test_lorastats_fetch_node_tries_next_region_after_a_malformed_record(tmp_path: Path) -> None:
    respx.get(f"{LORASTATS_BASE_URL}/Node/deadbe01/Status").mock(
        return_value=httpx.Response(200, text="Wszystko OK.")
    )
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json=[{"ShortName": "no id"}]))
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='XX')}"
    ).mock(return_value=httpx.Response(200, json=[{"NodeId": "deadbe01", "ShortName": "found"}]))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL", "XX"))
    obs = source.fetch_node("deadbe01")
    assert obs is not None
    assert obs.short_name == "found"
    assert source.last_fetch_skipped == 1


@respx.mock
def test_lorastats_fetch_nodes_last_fetch_skipped_sums_across_ids_and_resets(
    tmp_path: Path,
) -> None:
    """Regression test: last_fetch_skipped sums per-id skips and resets between calls."""
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(
        return_value=httpx.Response(
            200, json=[{"NodeId": "deadbe03", "ShortName": "found"}, {"ShortName": "no id"}]
        )
    )
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))

    # Neither id is found (the PL records are deadbe03's and a malformed
    # one), and each of the two lookups skips exactly the malformed record
    # while scanning for its match -- 1 + 1 = 2.
    result = source.fetch_nodes([NodeId.from_hex("deadbe01"), NodeId.from_hex("deadbe02")])
    assert result == {}
    assert source.last_fetch_skipped == 2

    # A subsequent clean lookup (deadbe03, matched on the first record
    # scanned, before the malformed one) must reset the counter to 0,
    # not accumulate on top of the dirty call above.
    clean = source.fetch_node("deadbe03")
    assert clean is not None
    assert source.last_fetch_skipped == 0


@respx.mock
def test_lorastats_fetch_nodes_sums_field_coercions_across_ids(tmp_path: Path) -> None:
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(
        return_value=httpx.Response(
            200,
            json=[
                {"NodeId": "deadbe01", "Role": "not-a-number"},
                {"NodeId": "deadbe02", "Role": "not-a-number"},
            ],
        )
    )
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))

    result = source.fetch_nodes([NodeId.from_hex("deadbe01"), NodeId.from_hex("deadbe02")])

    assert len(result) == 2
    assert source.last_fetch_field_coercions == 2


@respx.mock
def test_lorastats_fetch_node_is_none_before_any_fetch_but_set_after_a_miss(
    tmp_path: Path,
) -> None:
    """A request that found no match still counts as data having been fetched."""
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json=[]))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))
    assert source.last_fetch_data_as_of is None

    assert source.fetch_node("deadbe01") is None
    assert source.last_fetch_data_as_of is not None


@respx.mock
def test_lorastats_fetch_nodes_last_fetch_data_as_of_is_the_oldest_across_ids(
    tmp_path: Path,
) -> None:
    """Regression test: last_fetch_data_as_of is the OLDEST fetch across every id.

    A worst-case staleness bound for the whole ``fetch_nodes`` call, not
    the newest (which would understate how stale the call's least-recent
    contribution actually is).
    """
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(
        side_effect=[
            httpx.Response(200, json=[{"NodeId": "deadbe01", "ShortName": "a"}]),
            httpx.Response(200, json=[{"NodeId": "deadbe02", "ShortName": "b"}]),
        ]
    )
    clock_values = iter([1_700_000_000.0, 1_700_000_050.0])
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache",
        user_agent="mp/1 (+d0hanzibi+t@gmail.com)",
        clock=lambda: next(clock_values),
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))

    result = source.fetch_nodes([NodeId.from_hex("deadbe01"), NodeId.from_hex("deadbe02")])

    assert set(result) == {NodeId.from_hex("deadbe01"), NodeId.from_hex("deadbe02")}
    assert source.last_fetch_data_as_of == datetime.fromtimestamp(1_700_000_000.0, tz=UTC)


@respx.mock
def test_lorastats_fetch_nodes_last_fetch_data_as_of_resets_between_calls(tmp_path: Path) -> None:
    """Regression test: the value reflects only the *last* fetch_nodes call."""
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json=[{"NodeId": "deadbe01", "ShortName": "a"}]))
    clock_values = iter([1_700_000_000.0, 1_700_001_000.0])
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache",
        user_agent="mp/1 (+d0hanzibi+t@gmail.com)",
        # Bypass the cache read on every call so both fetches genuinely
        # hit the network (same URL+params would otherwise be a cache
        # hit the second time, never advancing the clock).
        force_refresh=True,
        clock=lambda: next(clock_values),
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))

    source.fetch_nodes([NodeId.from_hex("deadbe01")])
    assert source.last_fetch_data_as_of == datetime.fromtimestamp(1_700_000_000.0, tz=UTC)

    source.fetch_nodes([NodeId.from_hex("deadbe01")])
    assert source.last_fetch_data_as_of == datetime.fromtimestamp(1_700_001_000.0, tz=UTC)


def _lorastats_source_at(
    tmp_path: Path, now: list[float], *, ttl: float
) -> tuple[LorastatsSource, respx.Route]:
    route = respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json=[{"NodeId": "deadbe01", "ShortName": "a"}]))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache",
        user_agent="mp/1 (+d0hanzibi+t@gmail.com)",
        ttl=ttl,
        clock=lambda: now[0],
    )
    return LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",)), route


@respx.mock
def test_lorastats_reuses_a_response_for_a_minute_even_with_a_zero_client_ttl(
    tmp_path: Path,
) -> None:
    """`--cache-ttl 0` with a short --watch interval sent one request per node per poll."""
    now = [1_700_000_000.0]
    source, route = _lorastats_source_at(tmp_path, now, ttl=0.0)
    ids = [NodeId.from_hex("deadbe01")]

    source.fetch_nodes(ids)
    now[0] += 60  # the documented floor
    source.fetch_nodes(ids)
    assert route.call_count == 1

    now[0] += 1
    source.fetch_nodes(ids)
    assert route.call_count == 2

    source.fetch_nodes(ids, force_refresh=True)
    assert route.call_count == 3


@respx.mock
def test_lorastats_keeps_a_client_ttl_longer_than_its_floor(tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    source, route = _lorastats_source_at(tmp_path, now, ttl=300.0)
    ids = [NodeId.from_hex("deadbe01")]

    source.fetch_nodes(ids)
    now[0] += 300
    source.fetch_nodes(ids)
    assert route.call_count == 1

    now[0] += 1
    source.fetch_nodes(ids)
    assert route.call_count == 2


@respx.mock
def test_lorastats_fetch_nodes_never_files_an_observation_under_a_foreign_id(
    tmp_path: Path,
) -> None:
    records = [{"NodeId": "deadbeef", "ShortName": "wrong node"}]
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json=records))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))
    assert source.fetch_nodes([NodeId.from_hex("cafefeed")]) == {}


@respx.mock
def test_lorastats_fetch_node_passes_lowercase_hex_query(tmp_path: Path) -> None:
    route = respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json=[]))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))
    source.fetch_node("DEADBE01")
    assert route.calls[0].request.url.params.get("node") == "deadbe01"


@respx.mock
def test_lorastats_html_body_raises_invalid_response(tmp_path: Path) -> None:
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, html="<html>nope</html>"))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))
    with pytest.raises(InvalidResponseError):
        source.fetch_node("deadbe01")


@respx.mock
def test_lorastats_json_object_instead_of_array_raises(tmp_path: Path) -> None:
    respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(200, json={"not": "a list"}))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LorastatsSource(client, contact="d0hanzibi+t@gmail.com", regions=("PL",))
    with pytest.raises(InvalidResponseError):
        source.fetch_node("deadbe01")


def test_match_record_skips_a_non_dict_record_without_crashing() -> None:
    """A non-dict entry in the records list must be skipped, counted, and not crash.

    Regression guard: no existing test exercises a malformed-upstream
    response containing something other than an object (e.g. a stray
    string or null in the JSON array) -- realistic if lorastats.pl's
    output ever partially degrades.
    """
    nid = NodeId.from_hex("deadbe01")
    records: list[object] = ["not a dict", {"NodeId": "deadbe01"}]

    record, skipped = lorastats_module._match_record(records, nid)

    assert record == {"NodeId": "deadbe01"}
    assert skipped == 1


def test_match_record_skips_an_unparsable_node_id_without_crashing() -> None:
    """A record whose NodeId string doesn't parse must be skipped, counted, and not crash.

    Distinct from the existing "missing NodeId key" case -- this is a
    NodeId field that's present but garbage, which takes a different
    branch (NodeIdError from NodeId.from_hex, not the isinstance check).
    """
    nid = NodeId.from_hex("deadbe01")
    records: list[object] = [{"NodeId": "not-valid-hex"}, {"NodeId": "deadbe01"}]

    record, skipped = lorastats_module._match_record(records, nid)

    assert record == {"NodeId": "deadbe01"}
    assert skipped == 1


# ---------------------------------------------------------------------------
# loranet.
# ---------------------------------------------------------------------------


@respx.mock
def test_loranet_raw_index_memoizes(tmp_path: Path) -> None:
    route = respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json={"1": {}}))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    source.raw_index()
    source.fetch_nodes([NodeId.from_hex("deadbe01")])
    assert route.call_count == 1


def _loranet_client_at(tmp_path: Path, now: list[float], *, ttl: float) -> CachedHTTPClient:
    return CachedHTTPClient(
        cache_dir=tmp_path / "cache",
        user_agent="mp/1 (+d0hanzibi+t@gmail.com)",
        ttl=ttl,
        clock=lambda: now[0],
    )


@respx.mock
def test_loranet_reuses_the_dump_for_a_minute_even_with_a_zero_client_ttl(
    tmp_path: Path,
) -> None:
    """`--cache-ttl 0 status --watch` downloaded the ~13 MB dump on every 5 s poll."""
    route = respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json={"1": {}}))
    now = [1_700_000_000.0]
    client = _loranet_client_at(tmp_path, now, ttl=0.0)

    LoranetSource(client).raw_index()  # each --watch poll builds a new source
    now[0] += 60  # the documented floor
    LoranetSource(client).raw_index()
    assert route.call_count == 1

    now[0] += 1
    LoranetSource(client).raw_index()
    assert route.call_count == 2

    LoranetSource(client).raw_index(force_refresh=True)
    assert route.call_count == 3


@respx.mock
def test_loranet_keeps_a_client_ttl_longer_than_its_floor(tmp_path: Path) -> None:
    route = respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json={"1": {}}))
    now = [1_700_000_000.0]
    client = _loranet_client_at(tmp_path, now, ttl=300.0)

    LoranetSource(client).raw_index()
    now[0] += 300
    LoranetSource(client).raw_index()
    assert route.call_count == 1

    now[0] += 1
    LoranetSource(client).raw_index()
    assert route.call_count == 2


@respx.mock
def test_loranet_raw_index_memo_short_circuits_before_get_json(tmp_path: Path, monkeypatch) -> None:
    """Regression test: the in-memory memo must be observed in isolation.

    Counting the respx route's calls cannot see this guard at all: the
    injected CachedHTTPClient's own disk-backed TTL cache sits between
    raw_index() and the network, so a fully broken memo still produces
    exactly one network request. Spying on get_json -- the boundary the
    memo actually short-circuits -- is what makes the guard observable.
    """
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json={"1": {}}))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)", ttl=10000
    )
    source = LoranetSource(client)
    real_get_json = source.get_json
    calls = 0

    def counting_get_json(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        return real_get_json(*args, **kwargs)

    monkeypatch.setattr(source, "get_json", counting_get_json)

    source.raw_index()
    assert calls == 1

    # Second call, force_refresh left unset: the memo must serve it
    # without touching get_json at all.
    source.raw_index()
    assert calls == 1

    # ...and so must every downstream consumer of the memo.
    source.fetch_all()
    source.fetch_nodes([NodeId.from_hex("deadbe01")])
    assert calls == 1


@respx.mock
def test_loranet_raw_index_force_refresh_returns_the_fresh_value_over_a_live_memo(
    tmp_path: Path,
) -> None:
    """Regression test: force_refresh must beat an already-populated memo.

    This deliberately leaves ``_index`` populated -- inverting the guard to
    ``... and force_refresh`` would otherwise hand back the stale memo
    here, while a test that clears the memo first cannot tell the two
    apart.
    """
    key = NodeId.from_hex("deadbe01").decimal
    route = respx.get(LORANET_NODES_URL).mock(
        return_value=httpx.Response(200, json={key: {"shortName": "stale"}})
    )
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)", ttl=10000
    )
    source = LoranetSource(client)

    assert source.raw_index()[key]["shortName"] == "stale"

    route.mock(return_value=httpx.Response(200, json={key: {"shortName": "fresh"}}))
    assert source.raw_index(force_refresh=True)[key]["shortName"] == "fresh"

    # The refreshed value replaces the memo, so a following default call
    # serves "fresh" too -- never the resurrected original.
    assert source.raw_index()[key]["shortName"] == "fresh"


@respx.mock
def test_loranet_last_fetch_data_as_of_is_none_before_any_fetch(tmp_path: Path) -> None:
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)
    assert source.last_fetch_data_as_of is None


@respx.mock
def test_loranet_fetch_all_sets_last_fetch_data_as_of_to_the_network_fetch_time(
    tmp_path: Path,
) -> None:
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json={"1": {}}))
    epoch = 1_700_000_000.0
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache",
        user_agent="mp/1 (+d0hanzibi+t@gmail.com)",
        clock=lambda: epoch,
    )
    source = LoranetSource(client)

    source.fetch_all()

    assert source.last_fetch_data_as_of == datetime.fromtimestamp(epoch, tz=UTC)


@respx.mock
def test_loranet_raw_index_memo_preserves_the_original_fetch_time(tmp_path: Path) -> None:
    """Regression test: the in-memory memo must not report the *current* clock as data_as_of.

    A second, memoized ``fetch_nodes`` call issues no HTTP request at
    all -- if ``last_fetch_data_as_of`` were left tracking "now" instead
    of the fetch that actually produced the memoized data, an operator
    would be told the data is fresher than it really is.
    """
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json={"1": {}}))
    clock_state = {"now": 1_700_000_000.0}
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache",
        user_agent="mp/1 (+d0hanzibi+t@gmail.com)",
        ttl=10000,
        clock=lambda: clock_state["now"],
    )
    source = LoranetSource(client)

    source.fetch_all()
    first = source.last_fetch_data_as_of
    assert first == datetime.fromtimestamp(1_700_000_000.0, tz=UTC)

    clock_state["now"] = 1_700_000_600.0  # 10 minutes later, well within the TTL
    source.fetch_nodes([NodeId.from_hex("deadbe01")])  # the in-memory memo path; no HTTP call
    assert source.last_fetch_data_as_of == first


@respx.mock
def test_loranet_invalidate_then_force_refresh_advances_last_fetch_data_as_of(
    tmp_path: Path,
) -> None:
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json={"1": {}}))
    clock_state = {"now": 1_700_000_000.0}
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache",
        user_agent="mp/1 (+d0hanzibi+t@gmail.com)",
        ttl=10000,
        clock=lambda: clock_state["now"],
    )
    source = LoranetSource(client)

    source.fetch_all()
    first = source.last_fetch_data_as_of

    clock_state["now"] = 1_700_000_900.0
    source.fetch_all(force_refresh=True)

    assert source.last_fetch_data_as_of == datetime.fromtimestamp(1_700_000_900.0, tz=UTC)
    assert source.last_fetch_data_as_of != first


@respx.mock
def test_loranet_empty_dump_is_a_source_failure_that_degrades_the_report(tmp_path: Path) -> None:
    """E38-3: an empty dump must never silently mark every node UNKNOWN.

    Before the fix, ``{}`` passed ``require_json_object`` unchanged, so
    every id simply came back absent -- no error, no warning, and a
    healthy exit code despite the source having nothing to say.
    """
    nid = NodeId.from_hex("deadbe01")
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json={}))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    with pytest.raises(InvalidResponseError, match="empty"):
        source.raw_index()

    collected = collect_observations([source], [nid])
    assert [f.source for f in collected.failures] == [SOURCE_LORANET]
    report = build_report(
        records={},
        observations_by_source=collected.observations,
        node_ids=[nid],
        failures=collected.failures,
        now=datetime.now(tz=UTC),
    )
    assert report.exit_code() == ExitCode.STATUS_DEGRADED


@respx.mock
def test_loranet_hex_keyed_dump_is_a_source_failure(tmp_path: Path) -> None:
    """E38-3: a dump re-keyed to hex (a format loranet doesn't use today) must also fail loud."""
    nid = NodeId.from_hex("deadbe01")
    respx.get(LORANET_NODES_URL).mock(
        return_value=httpx.Response(200, json={"!deadbe01": {"shortName": "abcd"}})
    )
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    with pytest.raises(InvalidResponseError, match="decimal node ids"):
        source.raw_index()

    collected = collect_observations([source], [nid])
    assert [f.source for f in collected.failures] == [SOURCE_LORANET]


@respx.mock
def test_loranet_one_bad_key_among_good_ones_does_not_fail_the_source(tmp_path: Path) -> None:
    """Guard against over-rejection: a single bad key must not sink an otherwise-fine dump."""
    nid = NodeId.from_hex("deadbe01")
    payload = {
        "!deadbe02": {"shortName": "unparsable key, ignored"},
        nid.decimal: {"shortName": "abcd"},
    }
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    collected = collect_observations([source], [nid])

    assert collected.failures == ()
    assert collected.observations[SOURCE_LORANET][nid].short_name == "abcd"


@respx.mock
def test_loranet_decimal_key_parsed_with_from_decimal(tmp_path: Path) -> None:
    nid = NodeId.from_hex("deadbe01")
    payload = {nid.decimal: {"shortName": "abcd"}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()
    assert nid in result
    assert result[nid].short_name == "abcd"


@respx.mock
def test_loranet_zero_zero_position_becomes_none(tmp_path: Path) -> None:
    nid = NodeId.from_hex("deadbe01")
    payload = {nid.decimal: {"latitude": 0, "longitude": 0}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()
    assert result[nid].latitude is None
    assert result[nid].longitude is None


def test_loranet_a_position_on_the_equator_or_prime_meridian_is_kept() -> None:
    """Only the (0, 0) pair means "no position", not either coordinate alone."""
    nid = NodeId.from_hex("deadbe01")
    now = datetime.now(tz=UTC)

    on_equator = parse_node(nid, {"latitude": 0, "longitude": 210_000_000}, observed_at=now)
    on_meridian = parse_node(nid, {"latitude": 520_000_000, "longitude": 0}, observed_at=now)

    assert (on_equator.latitude, on_equator.longitude) == (0.0, 21.0)
    assert (on_meridian.latitude, on_meridian.longitude) == (52.0, 0.0)


@respx.mock
def test_loranet_seen_by_derives_neighbor_count_and_last_seen(tmp_path: Path) -> None:
    nid = NodeId.from_hex("deadbe01")
    payload = {nid.decimal: {"seenBy": {"gw1": 1_700_000_000, "gw2": 1_700_000_100}}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()
    obs = result[nid]
    assert obs.neighbor_count == 2
    assert obs.seen_by == ("gw1", "gw2")
    assert obs.last_seen == datetime.fromtimestamp(1_700_000_100, tz=UTC)
    assert obs.seen_by_times == (
        datetime.fromtimestamp(1_700_000_000, tz=UTC),
        datetime.fromtimestamp(1_700_000_100, tz=UTC),
    )


@pytest.mark.parametrize(
    "map_topic", ["msh/PL/2/map/", "msh/EU_868/DE/S-H/2/map/", "msh/PL/2/map", "msh/2/map/"]
)
@respx.mock
def test_loranet_seen_by_does_not_count_the_map_report_topic_as_a_gateway(
    tmp_path: Path, map_topic: str
) -> None:
    nid = NodeId.from_hex("250643bc")
    gateway = "msh/PL/2/e/ShortSlow/!0f145928"
    payload = {nid.decimal: {"seenBy": {gateway: 1_700_000_000, map_topic: 1_700_000_500}}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )

    obs = LoranetSource(client).fetch_all()[nid]

    assert obs.neighbor_count == 1
    assert obs.seen_by == (gateway,)
    assert obs.seen_by_times == (datetime.fromtimestamp(1_700_000_000, tz=UTC),)


@pytest.mark.parametrize(
    "own_topic",
    ["msh/PL/2/e/ShortSlow/!250643bc", "msh/EU_868/2/e/LongFast/!250643bc/"],
)
@respx.mock
def test_loranet_seen_by_does_not_count_the_node_uplinking_itself(
    tmp_path: Path, own_topic: str
) -> None:
    nid = NodeId.from_hex("250643bc")
    gateway = "msh/PL/2/e/ShortSlow/!0f145928"
    payload = {nid.decimal: {"seenBy": {own_topic: 1_700_000_900, gateway: 1_700_000_000}}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )

    obs = LoranetSource(client).fetch_all()[nid]

    assert obs.neighbor_count == 1
    assert obs.seen_by == (gateway,)
    assert obs.seen_by_times == (datetime.fromtimestamp(1_700_000_000, tz=UTC),)
    # The node did send that packet, so it still proves the node alive.
    assert obs.last_seen == datetime.fromtimestamp(1_700_000_900, tz=UTC)


@respx.mock
def test_loranet_a_node_seen_only_by_itself_has_no_gateways(tmp_path: Path) -> None:
    nid = NodeId.from_hex("250643bc")
    own = "msh/PL/2/e/ShortSlow/!250643bc"
    payload = {nid.decimal: {"seenBy": {own: 1_700_000_900, "msh/PL/2/map/": 1_700_001_000}}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )

    obs = LoranetSource(client).fetch_all()[nid]

    assert (obs.neighbor_count, obs.seen_by, obs.seen_by_times) == (0, (), ())
    assert obs.last_seen == datetime.fromtimestamp(1_700_000_900, tz=UTC)
    assert obs.self_uplink_seen == datetime.fromtimestamp(1_700_000_900, tz=UTC)


@respx.mock
def test_loranet_another_nodes_topic_is_still_a_gateway(tmp_path: Path) -> None:
    nid = NodeId.from_hex("250643bc")
    payload = {nid.decimal: {"seenBy": {"msh/PL/2/e/ShortSlow/!250643bd": 1_700_000_000}}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )

    assert LoranetSource(client).fetch_all()[nid].neighbor_count == 1


@respx.mock
def test_loranet_seen_by_with_only_the_map_topic_is_present_but_empty(tmp_path: Path) -> None:
    nid = NodeId.from_hex("250643bc")
    payload = {nid.decimal: {"seenBy": {"msh/PL/2/map/": 1_700_000_500}}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )

    obs = LoranetSource(client).fetch_all()[nid]

    assert (obs.neighbor_count, obs.seen_by, obs.seen_by_times) == (0, (), ())


@respx.mock
def test_loranet_a_topic_that_merely_ends_in_map_text_is_still_a_gateway(tmp_path: Path) -> None:
    nid = NodeId.from_hex("250643bc")
    payload = {nid.decimal: {"seenBy": {"msh/PL/2/e/Long/!bigmap": 1_700_000_000}}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )

    assert LoranetSource(client).fetch_all()[nid].neighbor_count == 1


@respx.mock
def test_loranet_seen_by_times_leave_out_an_unparsable_relay_time(tmp_path: Path) -> None:
    nid = NodeId.from_hex("deadbe01")
    payload = {nid.decimal: {"seenBy": {"gw1": 1_700_000_000, "gw2": "never"}}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    obs = source.fetch_all()[nid]

    assert obs.neighbor_count == 2
    assert obs.seen_by_times == (datetime.fromtimestamp(1_700_000_000, tz=UTC),)
    assert source.last_fetch_field_coercions == 1


def test_loranet_seen_by_times_keep_every_topic_beyond_the_seen_by_cap() -> None:
    """Only the topic names are capped; the Seen By window counts need every relay time."""
    topics = {f"gw{i:03d}": 1_700_000_000 + i for i in range(MAX_SEEN_BY_TOPICS + 8)}

    obs = parse_node(
        NodeId.from_hex("deadbe01"), {"seenBy": topics}, observed_at=datetime.now(tz=UTC)
    )

    assert len(obs.seen_by) == MAX_SEEN_BY_TOPICS
    assert len(obs.seen_by_times) == MAX_SEEN_BY_TOPICS + 8
    assert obs.neighbor_count == MAX_SEEN_BY_TOPICS + 8


@respx.mock
@pytest.mark.parametrize(
    ("seen_by_value", "expect_last_seen", "expect_failures"),
    [
        pytest.param(
            {"t": 1_758_700_000},
            datetime.fromtimestamp(1_758_700_000, tz=UTC),
            0,
            id="int-epoch",
        ),
        pytest.param(
            {"t": 1_758_700_000.5},
            datetime.fromtimestamp(1_758_700_000.5, tz=UTC),
            0,
            id="float-epoch-now-works",
        ),
        pytest.param({"t": "1758700000"}, None, 1, id="numeric-string-stays-a-failure"),
        pytest.param([["t", 1_758_700_000]], None, 1, id="wrong-shape-list"),
        pytest.param({"a": "x", "b": "y"}, None, 1, id="all-values-unparsable-counts-once"),
        pytest.param(None, None, 0, id="explicit-json-null-same-as-absent"),
        pytest.param("gw1", None, 1, id="bare-string-not-a-mapping"),
        pytest.param({"t": -5}, None, 1, id="non-positive-epoch-rejected"),
        pytest.param({"t": 0}, None, 1, id="zero-epoch-rejected"),
        pytest.param({"t": True}, None, 1, id="bool-not-an-epoch"),
    ],
)
def test_loranet_seen_by_shapes_tracked_as_coercion_failures(
    tmp_path: Path,
    seen_by_value: object,
    expect_last_seen: datetime | None,
    expect_failures: int,
) -> None:
    """``seenBy`` drift must reach the coercion tracker, not silently vanish.

    Every shape here besides a genuine ``int``/``float`` epoch must count
    against the field, so an upstream schema change degrades ``mesh
    status``'s exit code instead of looking identical to those nodes
    simply being offline.
    """
    nid = NodeId.from_hex("deadbe01")
    payload = {nid.decimal: {"seenBy": seen_by_value}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()

    assert result[nid].last_seen == expect_last_seen
    assert source.last_fetch_field_coercions == expect_failures


@respx.mock
def test_loranet_seen_by_absent_key_not_counted_as_a_coercion_failure(tmp_path: Path) -> None:
    nid = NodeId.from_hex("deadbe01")
    payload = {nid.decimal: {"shortName": "no-seen-by-key-at-all"}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()

    assert result[nid].last_seen is None
    assert source.last_fetch_field_coercions == 0


@respx.mock
def test_loranet_mass_uncoercible_seen_by_degrades_the_status_report(tmp_path: Path) -> None:
    """The failure mode E7 exists to prevent: reaches all the way to the exit code.

    If loranet ever sends every node's ``seenBy`` as a shape
    ``_parse_seen_by`` can't parse, ``last_seen`` silently disappears for
    the whole fleet -- unless the coercion also reaches the tracker and
    degrades ``mesh status``'s exit code. Without that, a monitoring/cron
    job watching the exit code would see a healthy run.
    """
    nid1 = NodeId.from_hex("deadbe01")
    nid2 = NodeId.from_hex("deadbe02")
    payload = {
        nid1.decimal: {"seenBy": {"gw1": "1758700000"}},
        nid2.decimal: {"seenBy": {"gw1": "1758700100"}},
    }
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    collected = collect_observations([source], [nid1, nid2])
    report = build_report(
        records={},
        observations_by_source=collected.observations,
        node_ids=[nid1, nid2],
        now=datetime.now(tz=UTC),
    )
    report = dataclasses.replace(report, field_coercions=collected.field_coercions)

    assert collected.field_coercions == {SOURCE_LORANET: 2}
    assert report.exit_code() == ExitCode.STATUS_DEGRADED


@respx.mock
def test_loranet_last_seen_prefers_the_most_recent_of_all_three_activity_signals(
    tmp_path: Path,
) -> None:
    """Regression test: last_seen must reflect ALL of a node's activity signals.

    last_seen is documented as "the node's most recent activity," not
    "the most recent seenBy relay" -- a device-metrics or map report is
    just as much activity, and ignoring them could report a node
    STALE/OFFLINE minutes after it was genuinely active.
    """
    nid = NodeId.from_hex("deadbe01")
    payload = {
        nid.decimal: {
            "seenBy": {"gw1": 1_700_000_000},  # oldest
            "lastMapReport": 1_700_000_500,  # middle
            "lastDeviceMetrics": 1_700_000_900,  # most recent -- must win
        }
    }
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()
    obs = result[nid]
    assert obs.last_seen == datetime.fromtimestamp(1_700_000_900, tz=UTC)
    assert obs.last_device_metrics == datetime.fromtimestamp(1_700_000_900, tz=UTC)
    assert obs.last_map_report == datetime.fromtimestamp(1_700_000_500, tz=UTC)


@pytest.mark.parametrize("newest", ["seenBy", "lastMapReport", "lastDeviceMetrics"])
def test_loranet_last_seen_is_the_newest_of_the_three_activity_signals(newest: str) -> None:
    """Each signal must count: the test above only ever makes lastDeviceMetrics newest."""
    epochs = dict.fromkeys(("seenBy", "lastMapReport", "lastDeviceMetrics"), 1_700_000_000)
    epochs[newest] = 1_700_000_900
    payload = {
        "seenBy": {"gw1": epochs["seenBy"]},
        "lastMapReport": epochs["lastMapReport"],
        "lastDeviceMetrics": epochs["lastDeviceMetrics"],
    }

    obs = parse_node(NodeId.from_hex("deadbe01"), payload, observed_at=datetime.now(tz=UTC))

    assert obs.last_seen == datetime.fromtimestamp(1_700_000_900, tz=UTC)


@respx.mock
def test_loranet_last_seen_falls_back_to_device_metrics_with_no_seen_by(tmp_path: Path) -> None:
    nid = NodeId.from_hex("deadbe01")
    payload = {nid.decimal: {"lastDeviceMetrics": 1_700_000_900}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()
    obs = result[nid]
    assert obs.neighbor_count is None
    assert obs.last_seen == datetime.fromtimestamp(1_700_000_900, tz=UTC)


@respx.mock
def test_loranet_malformed_entry_skipped_not_fatal(tmp_path: Path) -> None:
    good_nid = NodeId.from_hex("deadbe01")
    payload = {
        good_nid.decimal: {"shortName": "good"},
        "not-a-decimal-key": {"shortName": "bad"},
        "9999999999": "not-a-dict",
    }
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()
    assert good_nid in result
    assert len(result) == 1
    assert source.last_fetch_skipped == 2


@respx.mock
def test_loranet_present_but_uncoercible_field_counted_as_a_field_coercion_not_a_skip(
    tmp_path: Path,
) -> None:
    """A malformed-but-present field must not be conflated with a whole-entry skip.

    The entry itself still parses into a real NodeObservation (voltage
    just ends up None); last_fetch_skipped must stay 0 for it, while
    last_fetch_field_coercions must count the one bad field.
    """
    nid = NodeId.from_hex("deadbe01")
    payload = {nid.decimal: {"shortName": "good", "voltage": "not-a-number"}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()

    assert nid in result
    assert result[nid].voltage is None
    assert result[nid].short_name == "good"
    assert source.last_fetch_skipped == 0
    assert source.last_fetch_field_coercions == 1


@respx.mock
def test_loranet_uncoercible_position_counted_as_field_coercions(tmp_path: Path) -> None:
    """latitude/longitude must route through the tracker like every other field."""
    nid = NodeId.from_hex("deadbe01")
    payload = {
        nid.decimal: {"shortName": "good", "latitude": "not-a-number", "longitude": 12345678}
    }
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()

    assert result[nid].latitude is None
    assert result[nid].longitude == pytest.approx(1.2345678)
    assert source.last_fetch_skipped == 0
    assert source.last_fetch_field_coercions == 1


@respx.mock
def test_loranet_uncoercible_hw_model_counted_as_one_field_coercion_not_two(
    tmp_path: Path,
) -> None:
    """A malformed hwModel must count once, not once per derived output (name + value)."""
    nid = NodeId.from_hex("deadbe01")
    payload = {nid.decimal: {"shortName": "good", "hwModel": [1, 2, 3]}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()

    assert result[nid].hw_model is None
    assert result[nid].hw_model_value is None
    assert source.last_fetch_skipped == 0
    assert source.last_fetch_field_coercions == 1


@respx.mock
def test_loranet_unresolvable_but_well_typed_enum_value_not_counted_as_a_coercion_failure(
    tmp_path: Path,
) -> None:
    """A forward-incompatible-but-well-typed enum value is not a coercion failure."""
    nid = NodeId.from_hex("deadbe01")
    payload = {nid.decimal: {"shortName": "good", "hwModel": 99999}}
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()

    assert result[nid].hw_model == "99999"
    assert result[nid].hw_model_value is None
    assert source.last_fetch_field_coercions == 0


@respx.mock
def test_loranet_fetch_nodes_last_fetch_field_coercions_resets_between_calls(
    tmp_path: Path,
) -> None:
    """Regression test: the counter reflects only the *last* fetch_nodes call."""
    bad_nid = NodeId.from_hex("deadbe01")
    good_nid = NodeId.from_hex("deadbe02")
    payload = {
        bad_nid.decimal: {"shortName": "bad", "voltage": "not-a-number"},
        good_nid.decimal: {"shortName": "good", "voltage": 3.7},
    }
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    source.fetch_nodes([bad_nid])
    assert source.last_fetch_field_coercions == 1

    source.fetch_nodes([good_nid])
    assert source.last_fetch_field_coercions == 0


@respx.mock
def test_loranet_fetch_nodes_last_fetch_skipped_resets_and_excludes_absent_ids(
    tmp_path: Path,
) -> None:
    """Regression test: last_fetch_skipped counts parse failures, not absent ids.

    An id simply missing from the dump is never a parse failure -- it
    must not be counted -- and the counter must reset between calls
    rather than accumulate forever.
    """
    good_nid = NodeId.from_hex("deadbe01")
    absent_nid = NodeId.from_hex("deadbe02")
    malformed_nid = NodeId.from_hex("deadbe03")
    payload = {
        good_nid.decimal: {"shortName": "good"},
        malformed_nid.decimal: "not-a-dict",
    }
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_nodes([good_nid, absent_nid, malformed_nid])
    assert set(result) == {good_nid}
    assert source.last_fetch_skipped == 1

    # A second, all-clean fetch must reset the counter, not accumulate.
    clean_result = source.fetch_nodes([good_nid])
    assert set(clean_result) == {good_nid}
    assert source.last_fetch_skipped == 0


@respx.mock
def test_loranet_fetch_nodes_counts_a_present_null_entry_as_skipped(tmp_path: Path) -> None:
    """Regression test: a present-but-null dump entry is not the same as an absent key.

    dict.get() returns None both when a key is absent AND when it is
    present with a JSON null value -- fetch_nodes must not conflate
    "never in the dump" (never a parse failure) with "in the dump but
    failed to parse" (must be counted), or a source that starts emitting
    null for some entries would silently vanish from last_fetch_skipped.
    """
    good_nid = NodeId.from_hex("deadbe01")
    null_nid = NodeId.from_hex("deadbe02")
    payload = {
        good_nid.decimal: {"shortName": "good"},
        null_nid.decimal: None,
    }
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_nodes([good_nid, null_nid])
    assert set(result) == {good_nid}
    assert source.last_fetch_skipped == 1


def test_loranet_parse_node_maps_every_field_from_its_own_json_key() -> None:
    """Regression test: pin parse_node's whole JSON-key -> field wiring.

    parse_node is the entire loranet -> NodeObservation contract, and
    every field is independently droppable: reading the wrong key (or no
    key) silently yields None rather than an error, so only a
    field-by-field assertion over a fully-populated payload can catch it.
    The trailing "which fields are still None" check keeps this test
    honest as NodeObservation grows.
    """
    node_id = NodeId.from_hex("deadbe01")
    observed_at = datetime(2026, 8, 25, 3, 14, 10, tzinfo=UTC)
    tracker = CoercionTracker()
    payload = {
        "shortName": "  abcd  ",  # stripped by coerce_str
        "longName": "Alpha Node",
        "hwModel": "RAK4631",
        "role": "ROUTER",
        "region": "EU_868",
        "modemPreset": "LONG_FAST",
        "fwVersion": "2.7.11",
        "latitude": 521_234_567,
        "longitude": 210_123_456,
        "altitude": 123,
        "precision": 16,
        "batteryLevel": 87,
        "voltage": 4.05,
        "chUtil": 7.5,
        "airUtilTx": 1.25,
        "temperature": 21.5,
        "uptime": 98_765,
        "onlineLocalNodes": 12,
        "hasDefaultCh": False,
        "seenBy": {
            "gw2": 1_700_000_100,
            "gw1": 1_700_000_000,
            "msh/PL/2/e/ShortSlow/!deadbe01": 1_700_000_200,
        },
        "lastDeviceMetrics": 1_700_000_500,
        "lastMapReport": 1_700_000_300,
    }

    obs = parse_node(node_id, payload, observed_at=observed_at, coercion_tracker=tracker)

    assert obs.node_id == node_id
    assert obs.source == SOURCE_LORANET
    assert obs.observed_at == observed_at

    assert obs.short_name == "abcd"
    assert obs.long_name == "Alpha Node"
    assert obs.hw_model == "RAK4631"
    assert obs.hw_model_value == 9
    assert obs.role == "ROUTER"
    assert obs.role_value == 2
    assert obs.region == "EU_868"
    assert obs.modem_preset == "LONG_FAST"
    assert obs.firmware_version == "2.7.11"

    assert obs.latitude == pytest.approx(52.1234567)
    assert obs.longitude == pytest.approx(21.0123456)
    assert obs.altitude == 123
    assert obs.position_precision == 16

    assert obs.battery_level == 87
    assert obs.voltage == pytest.approx(4.05)
    assert obs.channel_utilization == pytest.approx(7.5)
    assert obs.air_util_tx == pytest.approx(1.25)
    assert obs.uptime_seconds == 98_765
    assert obs.online_local_nodes == 12

    assert obs.neighbor_count == 2  # the node's own topic is not another node hearing it
    assert obs.seen_by == ("gw1", "gw2")  # sorted, not payload order
    assert obs.self_uplink_seen == datetime.fromtimestamp(1_700_000_200, tz=UTC)
    assert obs.last_device_metrics == datetime.fromtimestamp(1_700_000_500, tz=UTC)
    assert obs.last_map_report == datetime.fromtimestamp(1_700_000_300, tz=UTC)
    # The newest of seenBy's max (…100), lastDeviceMetrics (…500) and
    # lastMapReport (…300).
    assert obs.last_seen == datetime.fromtimestamp(1_700_000_500, tz=UTC)

    # Nothing in this payload was uncoercible.
    assert tracker.failures == 0

    # Completeness guard: with every loranet-reported key populated, the
    # only fields left unset are the two loranet genuinely never reports.
    # A newly added field wired from the wrong key would show up here.
    assert {name for name, value in obs if value is None} == {"region_queried", "last_boot"}


@respx.mock
def test_loranet_fetch_all_skipped_counts_every_skip_not_just_the_first(tmp_path: Path) -> None:
    """Regression test: last_fetch_skipped is a running count, not a "saw one" flag.

    Both skip paths in fetch_all (an unparsable key and an unparsable
    entry) increment the same counter, so the scenario needs at least two
    skips *of each kind* -- with one of each, a counter that latches at 1
    on either path still lands on the correct total by accident.
    """
    good_nid = NodeId.from_hex("deadbe01")
    payload = {
        good_nid.decimal: {"shortName": "good"},
        # Three unparsable keys: "not a decimal at all", and two decimals
        # too large to be a node id. All fail at _parse_key.
        "not-a-decimal-key": {"shortName": "bad key"},
        "9999999999": {"shortName": "out-of-range key"},
        # Longer than int() will parse at all (4300 digits).
        "7" * 5000: {"shortName": "huge key"},
        # Two well-formed keys whose *payload* is not a JSON object.
        # Both fail one step later, at _parse_entry.
        NodeId.from_hex("deadbe02").decimal: "not-a-dict",
        NodeId.from_hex("deadbe03").decimal: 12345,
    }
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_all()

    assert set(result) == {good_nid}
    assert source.last_fetch_skipped == 5


@respx.mock
def test_loranet_fetch_nodes_skipped_counts_every_skip_not_just_the_first(tmp_path: Path) -> None:
    """Regression test: fetch_nodes' skip counter must accumulate across ids."""
    good_nid = NodeId.from_hex("deadbe01")
    bad_nids = [
        NodeId.from_hex("deadbe02"),
        NodeId.from_hex("deadbe03"),
        NodeId.from_hex("dead0004"),
    ]
    payload: dict[str, object] = {good_nid.decimal: {"shortName": "good"}}
    payload.update({nid.decimal: "not-a-dict" for nid in bad_nids})
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)

    result = source.fetch_nodes([good_nid, *bad_nids])

    assert set(result) == {good_nid}
    assert source.last_fetch_skipped == 3


def test_loranet_enum_resolution_rejects_a_boolean() -> None:
    """A JSON ``true``/``false`` is not an enum lookup key, despite bool being an int.

    Python's ``True == 1`` would otherwise resolve ``role: true`` to
    whichever role happens to be numbered 1, inventing a confident wrong
    answer from a clearly malformed payload -- the same reason
    coerce_int/coerce_float/e7_to_degrees/parse_epoch all reject bool.
    """
    role = role_table()
    for raw in (True, False):
        assert loranet_module._typed_enum_raw(raw) is None
        assert loranet_module._resolve_enum_name(role, raw) is None
        assert loranet_module._resolve_enum_value(role, raw) is None

    # A well-typed int of the same numeric value still resolves, so the
    # guard is rejecting the *type*, not the value.
    assert loranet_module._resolve_enum_name(role, 1) is not None
    assert loranet_module._resolve_enum_value(role, 1) == 1


def test_loranet_parse_node_treats_a_boolean_enum_field_as_uncoercible() -> None:
    """End-to-end: a boolean role/hwModel/region is dropped and counted, not resolved."""
    tracker = CoercionTracker()

    obs = parse_node(
        NodeId.from_hex("deadbe01"),
        {"shortName": "good", "role": True, "hwModel": False, "region": True},
        observed_at=datetime.now(tz=UTC),
        coercion_tracker=tracker,
    )

    assert obs.short_name == "good"
    assert obs.role is None
    assert obs.role_value is None
    assert obs.hw_model is None
    assert obs.hw_model_value is None
    assert obs.region is None
    # Three present-but-uncoercible fields, counted once each (not once
    # per derived name/value output).
    assert tracker.failures == 3


@respx.mock
def test_loranet_json_array_payload_raises_invalid_response(tmp_path: Path) -> None:
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=[1, 2, 3]))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )
    source = LoranetSource(client)
    with pytest.raises(InvalidResponseError):
        source.raw_index()


# --- numbers too large to represent -------------------------------------------------------------


@pytest.mark.parametrize("value", [10**400, -(10**400)], ids=["positive", "negative"])
def test_float_coercions_reject_an_int_too_large_for_a_float(value: int) -> None:
    assert coerce_float(value) is None
    assert e7_to_degrees(value, limit=90.0) is None


def test_coerce_int_rejects_a_digit_string_past_the_conversion_limit() -> None:
    assert coerce_int("1" * 5000) is None


def test_loranet_parse_node_counts_oversized_numbers_instead_of_raising() -> None:
    tracker = CoercionTracker()
    huge = 10**400

    obs = parse_node(
        NodeId.from_hex("deadbe01"),
        {"voltage": huge, "chUtil": huge, "latitude": huge, "longitude": huge},
        observed_at=datetime.now(tz=UTC),
        coercion_tracker=tracker,
    )

    assert (obs.voltage, obs.channel_utilization, obs.latitude, obs.longitude) == (None,) * 4
    assert tracker.failures == 4


def test_lorastats_parse_node_counts_an_oversized_digit_string_instead_of_raising() -> None:
    tracker = CoercionTracker()

    obs = lorastats_module.parse_node(
        {"NodeId": "deadbe01", "Role": "1" * 5000},
        region="PL",
        observed_at=datetime.now(tz=UTC),
        coercion_tracker=tracker,
    )

    assert obs is not None
    assert obs.role_value is None
    assert tracker.failures == 1


# ---------------------------------------------------------------------------
# A rejected 2xx response is evicted from the disk cache, not replayed.
# ---------------------------------------------------------------------------

_VALID_DUMP = {NodeId.from_hex("deadbe01").decimal: {"shortName": "good"}}


def _client(tmp_path: Path) -> CachedHTTPClient:
    return CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )


@pytest.mark.parametrize(
    "bad",
    [
        httpx.Response(200, text="<html>maintenance</html>"),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"not-a-node-id": {}}),
        httpx.Response(200, json=[]),
    ],
    ids=["html", "empty-object", "no-decimal-keys", "not-an-object"],
)
@respx.mock
def test_loranet_rejected_dump_is_fetched_again_on_the_next_run(
    tmp_path: Path, bad: httpx.Response
) -> None:
    route = respx.get(LORANET_NODES_URL).mock(
        side_effect=[bad, httpx.Response(200, json=_VALID_DUMP)]
    )

    with pytest.raises(InvalidResponseError):
        LoranetSource(_client(tmp_path)).fetch_all()
    result = LoranetSource(_client(tmp_path)).fetch_all()

    assert route.call_count == 2
    assert NodeId.from_hex("deadbe01") in result


@respx.mock
def test_loranet_a_rejected_dump_served_from_the_cache_is_evicted_too(tmp_path: Path) -> None:
    route = respx.get(LORANET_NODES_URL).mock(
        side_effect=[
            httpx.Response(200, text="<html>maintenance</html>"),
            httpx.Response(200, json=_VALID_DUMP),
        ]
    )
    _client(tmp_path).get(LORANET_NODES_URL)  # caches the bad body, as an older run did

    with pytest.raises(InvalidResponseError):
        LoranetSource(_client(tmp_path)).fetch_all()
    assert route.call_count == 1  # served from the cache
    result = LoranetSource(_client(tmp_path)).fetch_all()

    assert route.call_count == 2
    assert NodeId.from_hex("deadbe01") in result


@respx.mock
def test_loranet_an_unparsable_entry_does_not_evict_a_valid_dump(tmp_path: Path) -> None:
    payload = {**_VALID_DUMP, "not-a-decimal-key": {"shortName": "bad"}}
    route = respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))

    first = LoranetSource(_client(tmp_path))
    first.fetch_all()
    second = LoranetSource(_client(tmp_path))
    second.fetch_all()

    assert first.last_fetch_skipped == 1
    assert second.last_fetch_skipped == 1
    assert route.call_count == 1


@respx.mock
def test_lorastats_rejected_node_response_is_fetched_again_on_the_next_run(
    tmp_path: Path,
) -> None:
    route = respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(
        side_effect=[
            httpx.Response(200, text="<html>soft 404</html>"),
            httpx.Response(200, json=[{"NodeId": "deadbe01", "ShortName": "found"}]),
        ]
    )

    with pytest.raises(InvalidResponseError):
        LorastatsSource(
            _client(tmp_path), contact="d0hanzibi+t@gmail.com", regions=("PL",)
        ).fetch_node("deadbe01")
    obs = LorastatsSource(
        _client(tmp_path), contact="d0hanzibi+t@gmail.com", regions=("PL",)
    ).fetch_node("deadbe01")

    assert route.call_count == 2
    assert obs is not None
    assert obs.short_name == "found"


@respx.mock
def test_lorastats_a_non_array_json_body_is_evicted(tmp_path: Path) -> None:
    route = respx.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(side_effect=[httpx.Response(200, json={"error": "busy"}), httpx.Response(200, json=[])])

    with pytest.raises(InvalidResponseError):
        LorastatsSource(
            _client(tmp_path), contact="d0hanzibi+t@gmail.com", regions=("PL",)
        ).fetch_node("deadbe01")
    obs = LorastatsSource(
        _client(tmp_path), contact="d0hanzibi+t@gmail.com", regions=("PL",)
    ).fetch_node("deadbe01")

    assert route.call_count == 2
    assert obs is None


# --- unrecognised enum text ---------------------------------------------------------------------


def test_loranet_unrecognised_enum_text_is_stripped_escaped_and_capped() -> None:
    obs = parse_node(
        NodeId.from_hex("deadbe01"),
        {"role": "ROUTER\nVerdict: OK", "hwModel": "\x1b[31mX", "region": "  99  "},
        observed_at=datetime.now(tz=UTC),
    )

    assert obs.role == "ROUTER\\x0aVerdict: OK"
    assert obs.hw_model == "\\x1b[31mX"
    assert obs.region == "99"


def test_loranet_unrecognised_enum_text_longer_than_64_characters_is_dropped() -> None:
    role = role_table()

    assert loranet_module._resolve_enum_name(role, "A" * 64) == "A" * 64
    assert loranet_module._resolve_enum_name(role, "A" * 65) is None
    # The cap counts the escaped text: 16 ESC bytes print as 64 characters.
    assert loranet_module._resolve_enum_name(role, "\x1b" * 16) == "\\x1b" * 16
    assert loranet_module._resolve_enum_name(role, "\x1b" * 17) is None
    assert loranet_module._resolve_enum_name(role, "   ") is None


def test_loranet_known_enum_values_still_resolve_to_their_canonical_names() -> None:
    role = role_table()

    assert [
        loranet_module._resolve_enum_name(role, raw) for raw in ("ROUTER", "CLIENT_MUTE", 2)
    ] == [
        "ROUTER",
        "CLIENT_MUTE",
        "ROUTER",
    ]
    assert loranet_module._resolve_enum_name(role, 99) == "99"


@respx.mock
def test_loranet_self_uplink_seen_is_the_newest_of_the_nodes_own_topics(tmp_path: Path) -> None:
    nid = NodeId.from_hex("250643bc")
    payload = {
        nid.decimal: {
            "seenBy": {
                "msh/PL/2/e/ShortSlow/!250643bc": 1_700_000_100,
                "msh/PL/2/e/LongFast/!250643bc": 1_700_000_900,
                "msh/PL/2/e/Other/!250643bc": 1_700_000_500,
            }
        }
    }
    respx.get(LORANET_NODES_URL).mock(return_value=httpx.Response(200, json=payload))
    client = CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="mp/1 (+d0hanzibi+t@gmail.com)"
    )

    obs = LoranetSource(client).fetch_all()[nid]

    assert obs.self_uplink_seen == datetime.fromtimestamp(1_700_000_900, tz=UTC)
    assert obs.neighbor_count == 0


_LORANET_READ_AT = datetime.fromtimestamp(1_700_000_000, tz=UTC)
_LORANET_NID = NodeId.from_hex("250643bc")
_LORANET_FUTURE = 1_700_000_000 + 3600


def test_loranet_future_device_metrics_time_does_not_hide_a_fresh_relay() -> None:
    payload = {
        "seenBy": {"msh/PL/2/e/LongFast/!aabbccdd": 1_700_000_000 - 600},
        "lastDeviceMetrics": _LORANET_FUTURE,
    }

    obs = parse_node(_LORANET_NID, payload, observed_at=_LORANET_READ_AT)

    assert obs.last_seen == datetime.fromtimestamp(1_700_000_000 - 600, tz=UTC)


def test_loranet_future_map_report_time_is_not_last_seen() -> None:
    payload = {"lastMapReport": _LORANET_FUTURE, "lastDeviceMetrics": 1_700_000_000 - 60}

    obs = parse_node(_LORANET_NID, payload, observed_at=_LORANET_READ_AT)

    assert obs.last_seen == datetime.fromtimestamp(1_700_000_000 - 60, tz=UTC)


def test_loranet_one_future_seen_by_topic_is_left_out() -> None:
    tracker = CoercionTracker()
    payload = {
        "seenBy": {
            "msh/PL/2/e/LongFast/!aabbccdd": _LORANET_FUTURE,
            "msh/PL/2/e/LongFast/!11223344": 1_700_000_000 - 120,
        }
    }

    obs = parse_node(_LORANET_NID, payload, observed_at=_LORANET_READ_AT, coercion_tracker=tracker)

    assert obs.last_seen == datetime.fromtimestamp(1_700_000_000 - 120, tz=UTC)
    assert obs.seen_by_times == (datetime.fromtimestamp(1_700_000_000 - 120, tz=UTC),)
    assert obs.neighbor_count == 2
    assert tracker.failures == 0


def test_loranet_future_own_topic_time_is_no_self_uplink() -> None:
    payload = {"seenBy": {"msh/PL/2/e/LongFast/!250643bc": _LORANET_FUTURE}}

    obs = parse_node(_LORANET_NID, payload, observed_at=_LORANET_READ_AT)

    assert obs.self_uplink_seen is None
    assert obs.last_seen is None


def test_loranet_time_within_the_skew_is_kept() -> None:
    payload = {"lastDeviceMetrics": 1_700_000_000 + 240}

    obs = parse_node(_LORANET_NID, payload, observed_at=_LORANET_READ_AT)

    assert obs.last_seen == datetime.fromtimestamp(1_700_000_000 + 240, tz=UTC)


def test_loranet_times_exactly_at_the_skew_are_kept() -> None:
    at_the_skew = _LORANET_READ_AT + LAST_SEEN_FUTURE_SKEW
    stamp = int(at_the_skew.timestamp())
    payload = {
        "seenBy": {"msh/PL/2/e/LongFast/!aabbccdd": stamp, "msh/PL/2/e/LongFast/!250643bc": stamp}
    }

    obs = parse_node(_LORANET_NID, payload, observed_at=_LORANET_READ_AT)

    assert obs.last_seen == at_the_skew
    assert obs.seen_by_times == (at_the_skew,)
    assert obs.self_uplink_seen == at_the_skew
