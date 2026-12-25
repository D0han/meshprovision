"""``mesh status`` against respx-mocked loranet.pl and lorastats.pl.

Covers JSON and table output, the HTTP-200-with-HTML soft-404 invalid
region guard, cache TTL behaviour, ``--watch``, and the read-only mtime
guarantee.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from meshprovision.datasources.loranet import LORANET_NODES_URL
from meshprovision.datasources.lorastats import LORASTATS_BASE_URL, LORASTATS_NODES_PATH
from meshprovision.nodeid import NodeId
from tests.conftest import BASE64_KEY_RE, SIX_DIGIT_RE
from tests.e2e.conftest import db_fingerprint, invoke

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    import respx
    from click.testing import CliRunner

    from meshprovision.db.nodes import NodeRecord

pytestmark = pytest.mark.e2e

_SECRET_KEY_NAMES = frozenset({"ble_pin", "key_ref"})


def _scan_document(value: object) -> None:
    """Recursively assert a decoded JSON document names/carries no secret."""
    if isinstance(value, dict):
        for key, val in value.items():
            assert key not in _SECRET_KEY_NAMES
            _scan_document(val)
    elif isinstance(value, list):
        for item in value:
            _scan_document(item)
    elif isinstance(value, str):
        assert not BASE64_KEY_RE.search(value)
        assert not SIX_DIGIT_RE.search(value)


def _seed_one_node(seed_db: Callable[..., Path], node_record_cls: type[NodeRecord]) -> str:
    """Seed the database with one node and return its hex id."""
    record = node_record_cls(
        node_id="deadbe01",
        short_name="MTa1",
        long_name="Meshtastic MTa1",
        hw_model="RAK4631",
        role="CLIENT",
        region="EU_868",
    )
    seed_db(nodes=[record])
    return "deadbe01"


def test_json_run_reports_an_online_node(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}):
        result = invoke(runner, ["status", "--json"], env)

    assert result.exit_code == 0
    document = json.loads(result.stdout)
    assert set(document) >= {
        "generated_at",
        "thresholds",
        "counts",
        "cache",
        "data_as_of",
        "failures",
        "nodes",
    }
    (node_doc,) = document["nodes"]
    assert node_doc["availability"] == "online"
    assert set(node_doc["sources"]) == {"loranet", "lorastats"}

    # data_as_of stays UTC/Z-suffixed like every other JSON timestamp --
    # only the rich table localizes (see the table-run test below).
    assert set(document["data_as_of"]) == {"loranet", "lorastats"}
    assert document["data_as_of"]["loranet"].endswith("Z")
    assert document["data_as_of"]["lorastats"].endswith("Z")

    _scan_document(document)


def test_a_database_node_no_source_has_seen_exits_seven(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """A provisioned node neither source reports was 'unknown' with exit 0 (docs promise 7)."""
    from meshprovision.db.nodes import NodeRecord

    _seed_one_node(seed_db, NodeRecord)

    with mock_sources(nodes={}):
        strict = invoke(runner, ["status", "--json"], env)
        lenient = invoke(runner, ["status", "--json", "--no-fail-on-offline"], env)

    assert strict.exit_code == 7
    document = json.loads(strict.stdout)
    assert (document["counts"]["unknown"], document["unseen"]) == (1, 1)
    assert lenient.exit_code == 0


def test_json_run_carries_the_metrics_time_and_the_seen_by_windows(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    now = int(time.time())
    day = 24 * 3600
    fields = {
        "shortName": "MTa1",
        "batteryLevel": 80,
        "lastDeviceMetrics": now - 3 * 3600,
        "seenBy": {"gw1": now - 60, "gw2": now - 3 * day, "gw3": now - 20 * day},
    }

    with mock_sources(nodes={node_hex: fields}):
        result = invoke(runner, ["status", "--json", "--source", "loranet"], env)

    assert result.exit_code == 0
    (node_doc,) = json.loads(result.stdout)["nodes"]
    assert node_doc["seen_by_counts"] == {"day": 1, "week": 2, "month": 3}
    assert node_doc["neighbor_count"] == 3
    assert node_doc["last_device_metrics"].endswith("Z")
    assert node_doc["last_boot"] is None


def test_table_run_shows_short_name_and_online_label(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}):
        result = invoke(runner, ["status"], env)

    assert result.exit_code == 0
    assert "MTa1" in result.stdout
    assert "online" in result.stdout
    # The summary caption states how stale the data is, per source, in
    # local time (unlike --json's data_as_of, which stays UTC/Z).
    assert "data as of" in result.stdout
    assert result.stderr == ""


def test_table_run_colors_rows_on_a_color_terminal(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every other e2e run sets NO_COLOR; this one checks the row color reaches the terminal."""
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60
    monkeypatch.delenv("NO_COLOR", raising=False)
    color_env = {name: value for name, value in env.items() if name != "NO_COLOR"}
    color_env |= {"FORCE_COLOR": "1", "TERM": "xterm-256color"}

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}):
        result = invoke(runner, ["status"], color_env)

    assert result.exit_code == 0
    (row,) = [line for line in result.stdout.splitlines() if "MTa1" in line]
    assert "\x1b[32m" in row  # green: seen within 24 hours


def test_default_run_is_silent_on_stderr_with_the_builtin_log_level(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """Regression test: a plain ``mesh status`` must not print "fetching ..." lines.

    Unlike the sibling table-run test above, this one removes
    ``MESHPROVISION_LOG_LEVEL`` from ``env`` (``tests/conftest.py``
    pins it to ``WARNING`` for the whole suite) so the built-in
    default -- not the test harness's override -- is what is actually
    exercised.
    """
    from meshprovision.db.nodes import NodeRecord

    del env["MESHPROVISION_LOG_LEVEL"]
    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}):
        result = invoke(runner, ["status"], env)

    assert result.exit_code == 0
    assert result.stderr == ""


def test_verbose_flag_restores_the_fetch_trace(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """``-v`` is the documented way back to the per-request fetch trace."""
    from meshprovision.db.nodes import NodeRecord

    del env["MESHPROVISION_LOG_LEVEL"]
    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}):
        result = invoke(runner, ["-v", "status"], env)

    assert result.exit_code == 0
    assert "fetching GET" in result.stderr


def test_table_run_never_interprets_a_node_name_as_rich_markup(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60
    hostile_name = "[bold red]INJECTED[/bold red][link=file:///etc/passwd]click[/link]"
    # Force a wide console so the cell isn't word-wrapped across lines --
    # Rich reads COLUMNS when it can't detect a real terminal (as under
    # CliRunner), and a wrap would otherwise interleave other columns'
    # text between the two halves of this cell in the captured output.
    wide_env = {**env, "COLUMNS": "300"}

    with mock_sources(nodes={node_hex: {"shortName": hostile_name, "seenBy": {"gw1": recent}}}):
        result = invoke(runner, ["status"], wide_env)

    assert result.exit_code == 0
    # Rendered literally -- the console must not parse a device-reported
    # name (sourced from third-party mesh aggregators, not this operator)
    # as Rich markup, which could otherwise produce a spoofed terminal
    # hyperlink or swallow the tag as invisible styling.
    assert hostile_name in result.stdout


def test_offline_node_exit_code_and_no_fail_on_offline(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    stale = int(time.time()) - 48 * 3600

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": stale}}}):
        degraded = invoke(runner, ["status", "--json"], env)
        assert degraded.exit_code == 7

        ok = invoke(runner, ["status", "--json", "--no-fail-on-offline"], env)
        assert ok.exit_code == 0


def test_unobserved_node_still_shows_its_database_name(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """A node no source has ever seen must still be identifiable by name.

    Regression test: the Short/Long columns (and JSON `short_name`/
    `long_name`) used to fall back to nothing but the observations, so a
    node absent from both loranet.pl and lorastats.pl rendered `-` even
    though its name was sitting right there in the `Nodes` sheet.
    """
    from meshprovision.db.nodes import NodeRecord

    _seed_one_node(seed_db, NodeRecord)

    with mock_sources():  # neither source reports this (or any) node
        json_result = invoke(runner, ["status", "--json", "--no-fail-on-offline"], env)
        table_result = invoke(runner, ["status", "--no-fail-on-offline"], env)

    assert json_result.exit_code == 0
    (node_doc,) = json.loads(json_result.stdout)["nodes"]
    assert node_doc["short_name"] == "MTa1"
    assert node_doc["long_name"] == "Meshtastic MTa1"
    assert node_doc["sources"] == []
    assert node_doc["database"]["short_name"] == "MTa1"

    assert table_result.exit_code == 0
    assert "MTa1" in table_result.stdout


def test_invalid_region_returns_html_with_http_200(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    with mock_sources(
        nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}},
        lorastats_body="<html>API docs</html>",
        region="NOTAREGION",
    ):
        result = invoke(
            runner,
            ["--no-cache", "status", "--json", "--region", "NOTAREGION"],
            env,
        )

    assert result.exit_code == 7
    document = json.loads(result.stdout)
    assert document["failures"]
    failure = document["failures"][0]
    assert failure["source"] == "lorastats"
    assert "did not return JSON" in failure["message"]
    assert "text/html" in failure["message"]
    (node_doc,) = document["nodes"]
    assert "loranet" in node_doc["sources"]


def test_a_redirect_loop_on_one_source_degrades_rather_than_crashes(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """`httpx.TooManyRedirects` must reach the CLI as a degraded source, not a traceback.

    Regression test for the `cache/http.py` gap where `TooManyRedirects`
    and `DecodingError` (both `httpx.RequestError`, neither a
    `TransportError`) escaped `CachedHTTPClient` unwrapped, past
    `collect_observations`'s ``DataSourceError`` catch and past
    `handle_cli_errors`, crashing `mesh status` instead of degrading just
    the one affected source.
    """
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    router = mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}})
    router.get(LORANET_NODES_URL).mock(
        return_value=httpx.Response(302, headers={"Location": LORANET_NODES_URL})
    )

    with router:
        result = invoke(runner, ["--no-cache", "status", "--json"], env)

    assert result.exit_code == 7
    document = json.loads(result.stdout)
    assert document["failures"]
    failure = document["failures"][0]
    assert failure["source"] == "loranet"
    (node_doc,) = document["nodes"]
    assert "lorastats" in node_doc["sources"]
    assert "loranet" not in node_doc["sources"]


def test_a_malformed_retry_after_on_a_429_degrades_rather_than_crashes(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """A UTF-8 ``"²"`` Retry-After raised ValueError out of the CLI (a traceback, exit 1)."""
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    router = mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}})
    router.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(429, headers={"Retry-After": "²".encode()}))

    with router:
        result = invoke(runner, ["--no-cache", "status", "--json"], env)

    assert result.exit_code == 7
    document = json.loads(result.stdout)
    (failure,) = document["failures"]
    assert failure["source"] == "lorastats"
    assert "HTTP 429" in failure["message"]
    (node_doc,) = document["nodes"]
    assert node_doc["sources"] == ["loranet"]


def test_cache_behaviour_hits_then_force_refresh(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}) as router:
        loranet_route = next(r for r in router.routes if "loranet.pl" in str(r.pattern))

        first = invoke(runner, ["status", "--json"], env)
        assert first.exit_code == 0
        assert loranet_route.call_count == 1

        second = invoke(runner, ["status", "--json"], env)
        assert second.exit_code == 0
        assert loranet_route.call_count == 1
        second_doc = json.loads(second.stdout)
        assert second_doc["cache"]["hits"] > 0
        assert second_doc["cache"]["network_requests"] == 0

        third = invoke(runner, ["--force-refresh", "status", "--json"], env)
        assert third.exit_code == 0
        assert loranet_route.call_count == 2


def test_a_maintenance_page_from_loranet_is_not_replayed_from_the_cache(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """The next run refetches a rejected 2xx body instead of failing for the whole TTL."""
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60
    router = mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}})
    loranet_route = next(r for r in router.routes if "loranet.pl" in str(r.pattern))
    valid_dump = loranet_route.return_value
    loranet_route.side_effect = [httpx.Response(200, html="<html>maintenance</html>"), valid_dump]

    with router:
        first = invoke(runner, ["status", "--json"], env)
        second = invoke(runner, ["status", "--json"], env)
        assert loranet_route.call_count == 2

    assert first.exit_code == 7
    assert json.loads(first.stdout)["failures"][0]["source"] == "loranet"
    assert second.exit_code == 0, second.output
    assert json.loads(second.stdout)["failures"] == []


def test_watch_two_cache_respecting_polls(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    calls = {"n": 0}

    def fake_sleep(_seconds: float) -> None:
        calls["n"] += 1
        if calls["n"] >= 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", fake_sleep)

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}) as router:
        loranet_route = next(r for r in router.routes if "loranet.pl" in str(r.pattern))
        result = invoke(runner, ["status", "--watch", "--interval", "1", "--json"], env)
        assert loranet_route.call_count == 1

    assert result.stdout.count('"generated_at"') == 2
    assert "cache: 2 hit(s)" in result.stderr
    assert result.stderr.rstrip().endswith("Stopped.")


def test_read_only_guarantee_across_run_modes(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from meshprovision.db import backups
    from meshprovision.db.known_good import known_good_info
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60
    db_path = Path(env["MESHPROVISION_DB_PATH"])

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}):
        before = db_fingerprint(db_path)
        invoke(runner, ["status"], env)
        assert db_fingerprint(db_path) == before

        # The one intended exception: a successful load refreshes the
        # known-good safety copy (a side-channel file, never a write to
        # the live database itself -- see load_database()'s docstring).
        known_good = known_good_info(db_path)
        assert known_good is not None
        first_known_good_mtime = known_good.path.stat().st_mtime

        invoke(runner, ["status", "--json"], env)
        assert db_fingerprint(db_path) == before
        # Unchanged database -> the refresh is a no-op stat() call, not a
        # rewrite (see refresh_known_good()'s mtime-skip).
        assert known_good.path.stat().st_mtime == first_known_good_mtime

        calls = {"n": 0}

        def fake_sleep(_seconds: float) -> None:
            calls["n"] += 1
            if calls["n"] >= 2:
                raise KeyboardInterrupt

        monkeypatch.setattr(time, "sleep", fake_sleep)
        invoke(runner, ["status", "--watch", "--interval", "1"], env)
        assert db_fingerprint(db_path) == before

    backups_dir = backups.backup_dir_for(db_path)
    assert not any(backups_dir.glob(f"{db_path.stem}-*{db_path.suffix}"))
    # The known-good copy plus its provenance sidecar -- nothing else.
    sidecar = backups_dir / f"{db_path.stem}.known-good.json"
    assert {p.resolve() for p in backups_dir.iterdir()} == {
        known_good.path.resolve(),
        sidecar.resolve(),
    }


def test_missing_contact_exits_two(runner: CliRunner, env: dict[str, str]) -> None:
    env = dict(env)
    del env["MESHPROVISION_CONTACT"]

    result = invoke(runner, ["status", "--json"], env)

    assert result.exit_code == 2
    assert "MESHPROVISION_CONTACT" in result.stderr
    assert "lorastats.pl" in result.stderr


@pytest.mark.parametrize("source", ["lorastats", "loranet"])
def test_a_placeholder_contact_exits_two_before_any_request(
    runner: CliRunner,
    env: dict[str, str],
    mock_sources: Callable[..., respx.MockRouter],
    source: str,
) -> None:
    env = {**env, "MESHPROVISION_CONTACT": "you@example.com"}

    with mock_sources(nodes={}) as router:
        result = invoke(runner, ["status", "--json", "--source", source], env)
        assert all(route.call_count == 0 for route in router.routes)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "MESHPROVISION_CONTACT: Contact 'you@example.com' is a placeholder" in result.stderr
    assert "set in your environment, which overrides .env" in result.stderr


def test_a_non_ascii_contact_exits_two_instead_of_failing_in_the_header(
    runner: CliRunner, env: dict[str, str], mock_sources: Callable[..., respx.MockRouter]
) -> None:
    env = {**env, "MESHPROVISION_CONTACT": "Paweł Nowak <d0hanzibi+pn@gmail.com>"}

    with mock_sources(nodes={}) as router:
        result = invoke(runner, ["status", "--json"], env)
        assert all(route.call_count == 0 for route in router.routes)

    assert result.exit_code == 2, result.output
    assert "punycode (xn--...)" in result.stderr


def test_source_filter_makes_zero_lorastats_requests(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}) as router:
        lorastats_route = next(r for r in router.routes if "lorastats.pl" in str(r.pattern))
        result = invoke(runner, ["status", "--json", "--source", "loranet"], env)
        assert result.exit_code == 0
        assert lorastats_route.call_count == 0


def test_loranet_only_does_not_require_contact(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    env = dict(env)
    del env["MESHPROVISION_CONTACT"]

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}) as router:
        lorastats_route = next(r for r in router.routes if "lorastats.pl" in str(r.pattern))
        result = invoke(runner, ["status", "--json", "--source", "loranet"], env)
        assert result.exit_code == 0
        assert lorastats_route.call_count == 0


def test_status_with_only_lorastats_never_queries_loranet(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": 1}}}) as router:
        loranet_route = next(r for r in router.routes if "loranet.pl" in str(r.pattern))
        result = invoke(runner, ["status", "--json", "--source", "lorastats"], env)

    assert loranet_route.call_count == 0
    assert json.loads(result.stdout)["cache"]["network_requests"] == 1


def test_run_status_leaves_a_caller_supplied_client_open(
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The --watch loop reuses one client across polls; run_status must not close it."""
    from meshprovision.cache.http import CachedHTTPClient
    from meshprovision.config.settings import Settings
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.status.report import StatusOptions, run_status

    node_hex = _seed_one_node(seed_db, NodeRecord)
    settings = Settings(
        db_path=Path(env["MESHPROVISION_DB_PATH"]),
        cache_dir=Path(env["MESHPROVISION_CACHE_DIR"]),
        contact=env["MESHPROVISION_CONTACT"],
    )
    client = CachedHTTPClient(
        cache_dir=settings.cache_dir, user_agent=settings.user_agent(), ttl=300.0
    )
    really_close = client.close
    close_calls: list[str] = []
    monkeypatch.setattr(client, "close", lambda: close_calls.append("close"))

    try:
        with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": 1}}}):
            run_status(settings, StatusOptions(regions=("PL",)), client=client)
    finally:
        really_close()

    assert close_calls == []


def test_status_json_reports_the_default_thresholds(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": 1}}}):
        result = invoke(runner, ["status", "--json"], env)

    assert json.loads(result.stdout)["thresholds"] == {
        "stale_after_seconds": 7200,
        "offline_after_seconds": 86400,
    }


def test_lorastats_source_still_requires_contact(runner: CliRunner, env: dict[str, str]) -> None:
    env = dict(env)
    del env["MESHPROVISION_CONTACT"]

    result = invoke(runner, ["status", "--json", "--source", "lorastats"], env)

    assert result.exit_code == 2
    assert "MESHPROVISION_CONTACT" in result.stderr


def test_node_filter_restricts_the_report(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    record_a = NodeRecord(node_id="deadbe01", short_name="AAAA", region="EU_868")
    record_b = NodeRecord(node_id="deadbe02", short_name="BBBB", region="EU_868")
    seed_db(nodes=[record_a, record_b])
    recent = int(time.time()) - 60

    with mock_sources(
        nodes={
            "deadbe01": {"shortName": "AAAA", "seenBy": {"gw1": recent}},
            "deadbe02": {"shortName": "BBBB", "seenBy": {"gw1": recent}},
        }
    ):
        result = invoke(runner, ["status", "--json", "--node", "!deadbe01"], env)

    assert result.exit_code == 0
    document = json.loads(result.stdout)
    assert len(document["nodes"]) == 1
    assert document["nodes"][0]["node_id"] == "deadbe01"


def test_duplicate_node_spellings_are_reported_once(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """Regression test for Round 35's status-reporting review, Finding 4.

    NodeId accepts several spellings of the same id, so
    `--node deadbe01 --node '!deadbe01'` used to report the one real
    node twice and double-count it in the availability breakdown.
    """
    from meshprovision.db.nodes import NodeRecord

    seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="AAAA", region="EU_868")])
    recent = int(time.time()) - 60

    with mock_sources(nodes={"deadbe01": {"shortName": "AAAA", "seenBy": {"gw1": recent}}}):
        result = invoke(
            runner, ["status", "--json", "--node", "deadbe01", "--node", "!deadbe01"], env
        )

    assert result.exit_code == 0
    document = json.loads(result.stdout)
    assert [n["node_id"] for n in document["nodes"]] == ["deadbe01"]


@pytest.mark.parametrize(
    "node_args",
    [
        pytest.param(["--node", "zzz"], id="alone"),
        pytest.param(["--node", "!deadbe01", "--node", "zzz"], id="after-a-valid-one"),
    ],
)
def test_status_rejects_an_unparseable_node_id_as_a_usage_error(
    runner: CliRunner, env: dict[str, str], node_args: list[str]
) -> None:
    result = invoke(runner, ["status", "--json", *node_args], env)

    assert result.exit_code == 2
    assert "Invalid value for '--node': Cannot parse node id: 'zzz'" in result.stderr
    assert result.stdout == ""


def test_archived_node_is_excluded_by_default_but_shown_if_explicitly_requested(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """A node archived via `mesh db forget` must not clutter the default report.

    It was deliberately decommissioned; showing it as perpetually
    "offline" on every run would be noise, not signal. An explicit
    `--node` request for it specifically still wins, though -- the
    operator asked for it by name.
    """
    from datetime import UTC, datetime

    from meshprovision.db.nodes import NodeRecord

    active = NodeRecord(node_id="deadbe01", short_name="AAAA", region="EU_868")
    archived = NodeRecord(
        node_id="deadbe02",
        short_name="BBBB",
        region="EU_868",
        archived_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    seed_db(nodes=[active, archived])
    recent = int(time.time()) - 60

    with mock_sources(
        nodes={
            "deadbe01": {"shortName": "AAAA", "seenBy": {"gw1": recent}},
            "deadbe02": {"shortName": "BBBB", "seenBy": {"gw1": recent}},
        }
    ):
        default_result = invoke(runner, ["status", "--json"], env)
        explicit_result = invoke(runner, ["status", "--json", "--node", "!deadbe02"], env)

    assert default_result.exit_code == 0
    default_document = json.loads(default_result.stdout)
    assert [n["node_id"] for n in default_document["nodes"]] == ["deadbe01"]

    assert explicit_result.exit_code == 0
    explicit_document = json.loads(explicit_result.stdout)
    assert [n["node_id"] for n in explicit_document["nodes"]] == ["deadbe02"]


def test_all_archived_database_table_names_the_archived_count(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """Regression test for Round 35's status-reporting review, Finding 3.

    A database holding only archived nodes is not empty, but
    run_status's default report excludes them -- the table's empty-state
    message must say so ("No active nodes (N archived)"), not the false
    "No nodes in the database".
    """
    from datetime import UTC, datetime

    from meshprovision.db.nodes import NodeRecord

    archived = NodeRecord(
        node_id="deadbe01",
        short_name="AAAA",
        region="EU_868",
        archived_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    seed_db(nodes=[archived])

    with mock_sources(nodes={}):
        result = invoke(runner, ["status"], env)

    assert result.exit_code == 0
    assert "No active nodes (1 archived)" in result.stdout


def test_threshold_ordering_is_validated(runner: CliRunner, env: dict[str, str]) -> None:
    result = invoke(runner, ["status", "--stale-after", "30", "--offline-after", "10"], env)
    assert result.exit_code == 2
    assert "strictly less than" in result.stderr


def test_loranet_decimal_key_matches_from_hex_decimal() -> None:
    """Sanity check the design note: never hand-write a loranet dump key."""
    assert NodeId.from_hex("deadbe01").decimal == str(int("deadbe01", 16))


def _mock_loranet_raw_long_name(
    mock_sources: Callable[..., respx.MockRouter], node_hex: str, long_name_json: str
) -> respx.MockRouter:
    r"""Mock both sources, then serve loranet's dump as raw JSON text.

    ``long_name_json`` is spliced into the body verbatim, so it can carry
    a ``\ud800`` escape: valid JSON that decodes to a lone surrogate,
    which ``httpx.Response(json=...)`` itself can't encode.
    """
    recent = int(time.time()) - 60
    router = mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}})
    body = (
        f'{{"{NodeId.from_hex(node_hex).decimal}": {{"shortName": "MTa1", '
        f'"longName": "{long_name_json}", "seenBy": {{"gw1": {recent}}}}}}}'
    )
    router.get(LORANET_NODES_URL).mock(
        return_value=httpx.Response(
            200, content=body.encode(), headers={"content-type": "application/json"}
        )
    )
    return router


def test_table_run_escapes_a_lone_surrogate_in_a_node_name(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """A self-reported name holding a lone surrogate is shown escaped, not a crash.

    Unescaped, writing it to the UTF-8 stdout raised ``UnicodeEncodeError``
    (exit 1) on every run for the whole cache TTL.
    """
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    with _mock_loranet_raw_long_name(mock_sources, node_hex, "Evil\\ud800Name"):
        result = invoke(runner, ["status", "--source", "loranet"], {**env, "COLUMNS": "300"})

    assert result.exit_code == 0
    assert "Evil\\ud800Name" in result.stdout


def test_json_run_escapes_a_lone_surrogate_in_a_node_name(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    with _mock_loranet_raw_long_name(mock_sources, node_hex, "Evil\\ud800Name"):
        result = invoke(runner, ["status", "--json", "--source", "loranet"], env)

    assert result.exit_code == 0
    (node_doc,) = json.loads(result.stdout)["nodes"]
    assert node_doc["long_name"] == "Evil\\ud800Name"


@pytest.fixture
def warsaw_local_tz(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run the test with the C library's local timezone set to Europe/Warsaw (UTC+1/+2).

    ``time.tzset()`` runs again only after the monkeypatch context has
    restored ``TZ``, so the process's local timezone is back to normal
    for every later test.
    """
    with monkeypatch.context() as patch:
        patch.setenv("TZ", "Europe/Warsaw")
        time.tzset()
        yield
    time.tzset()


def test_an_online_node_with_a_blank_upstream_name_exits_zero(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    fields = {"shortName": "", "longName": "  ", "seenBy": {"gw1": int(time.time()) - 60}}
    with mock_sources(nodes={node_hex: fields}):
        result = invoke(runner, ["status", "--source", "loranet"], env)

    assert result.exit_code == 0, result.output
    assert "could not be coerced" not in result.stdout


@pytest.mark.usefixtures("warsaw_local_tz")
def test_table_run_survives_timestamps_at_the_edge_of_the_datetime_range(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """A "never" sentinel from either source is an unparseable field, not a crash.

    lorastats' naive ``0001-01-01T00:00:00`` (.NET ``DateTime.MinValue``)
    used to raise ``OverflowError`` while being converted to UTC; loranet's
    epoch ``253402300799`` (9999-12-31T23:59:59Z) parsed, then crashed the
    table's local-time rendering east of UTC. Round 41's logic review,
    Finding 2.
    """
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    fields = {
        "shortName": "MTa1",
        "seenBy": {"gw1": 253_402_300_799},
        "last_seen_iso": "0001-01-01T00:00:00",
    }
    with mock_sources(nodes={node_hex: fields}):
        result = invoke(runner, ["status"], {**env, "COLUMNS": "300"})

    # Degraded (7) only because the node is now "unknown", never 1 (a crash).
    assert result.exit_code == 7
    assert "never" in result.stdout
    assert "loranet: 1 field(s) could not be coerced" in result.stdout
    assert "lorastats: 1 field(s) could not be coerced" in result.stdout


@pytest.mark.parametrize(
    ("args", "option"),
    [
        pytest.param(["--stale-after", "inf"], "--stale-after", id="stale-after-inf"),
        pytest.param(["--stale-after", "nan"], "--stale-after", id="stale-after-nan"),
        pytest.param(["--stale-after", "1e12"], "--stale-after", id="stale-after-huge"),
        pytest.param(["--offline-after", "nan"], "--offline-after", id="offline-after-nan"),
        pytest.param(["--offline-after", "1e12"], "--offline-after", id="offline-after-huge"),
        pytest.param(["--watch", "--interval", "nan"], "--interval", id="interval-nan"),
        pytest.param(["--watch", "--interval", "inf"], "--interval", id="interval-inf"),
        pytest.param(["--watch", "--interval", "1e10"], "--interval", id="interval-huge"),
    ],
)
def test_status_rejects_an_unusable_number_as_a_usage_error(
    runner: CliRunner,
    env: dict[str, str],
    mock_sources: Callable[..., respx.MockRouter],
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    option: str,
) -> None:
    """``nan``, ``inf`` or a huge value is a usage error naming the option, not a traceback.

    Most used to crash with exit code 1: the thresholds while being turned
    into a ``timedelta``, the interval in ``time.sleep`` after the first
    poll. A ``nan`` threshold exited 2, but with "cannot convert float NaN
    to integer" and a hint about the thresholds' order. Round 41's logic
    review, Finding 3.
    """

    def stop_watching(_seconds: float) -> None:
        # Ends a --watch run that got past option parsing (a regression)
        # instead of looping forever on the suite's no-op sleep stub.
        raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", stop_watching)

    with mock_sources(nodes={}):
        result = invoke(runner, ["status", *args], env)

    assert result.exit_code == 2
    assert f"Invalid value for '{option}'" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("cache_ttl", "poll"),
    [
        pytest.param("inf", 604_800.0, id="infinite-ttl-capped-at-a-week"),
        pytest.param("0", 5.0, id="zero-ttl-floored-at-five-seconds"),
    ],
)
def test_watch_clamps_the_cache_ttl_default_poll(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    monkeypatch: pytest.MonkeyPatch,
    cache_ttl: str,
    poll: float,
) -> None:
    """The default --watch poll is the cache TTL clamped to [5 s, one week].

    An infinite TTL ("never expire") must not become an infinite sleep:
    ``time.sleep(inf)`` raised ``OverflowError`` after the first poll. A
    zero TTL must not become a tight loop re-fetching lorastats.pl.
    """
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    slept: list[float] = []

    def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", fake_sleep)

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": 1}}}):
        result = invoke(
            runner, ["--cache-ttl", cache_ttl, "status", "--watch", "--no-fail-on-offline"], env
        )

    assert slept == [poll]
    assert result.exit_code == 0
    assert result.stderr.rstrip().endswith("Stopped.")


def test_a_cache_entry_with_an_out_of_range_fetch_time_is_refetched(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """A hand-edited ``fetched_at`` of 1e300 crashed every later run with OverflowError."""
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}) as router:
        loranet_route = next(r for r in router.routes if "loranet.pl" in str(r.pattern))
        assert invoke(runner, ["status", "--json"], env).exit_code == 0
        entries = list(Path(env["MESHPROVISION_CACHE_DIR"]).rglob("*.json"))
        assert entries
        for entry_path in entries:
            entry = json.loads(entry_path.read_text())
            entry["fetched_at"] = 1e300
            entry_path.write_text(json.dumps(entry))

        result = invoke(runner, ["status", "--json"], env)

        assert loranet_route.call_count == 2

    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["cache"]["hits"] == 0
    assert document["cache"]["network_requests"] > 0


def test_watch_reports_each_polls_own_cache_counts(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The per-poll cache line and JSON block were running totals across polls.

    Polls after the first showed the first poll's requests again although
    they made none, and their hits kept growing.
    """
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60
    calls = {"n": 0}

    def fake_sleep(_seconds: float) -> None:
        calls["n"] += 1
        if calls["n"] >= 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", fake_sleep)

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}):
        result = invoke(runner, ["status", "--watch", "--interval", "1", "--json"], env)

    decoder = json.JSONDecoder()
    text = result.stdout.lstrip()
    caches = []
    while text:
        document, end = decoder.raw_decode(text)
        caches.append(document["cache"])
        text = text[end:].lstrip()
    assert caches == [
        {"hits": 0, "misses": 2, "network_requests": 2},
        {"hits": 2, "misses": 0, "network_requests": 0},
        {"hits": 2, "misses": 0, "network_requests": 0},
    ]
    assert result.stderr.count("cache: 2 hit(s), 0 miss(es), 0 request(s)") == 2


_WATCH_POLLS = 5


def _seed_twenty_nodes(
    seed_db: Callable[..., Path], node_record_cls: type[NodeRecord]
) -> dict[str, dict[str, object]]:
    """Seed twenty nodes and return their loranet-shaped ``mock_sources`` fixture entries."""
    recent = int(time.time()) - 60
    hex_ids = [f"deadbe{index:02x}" for index in range(1, 21)]
    seed_db(
        nodes=[
            node_record_cls(
                node_id=hex_id,
                short_name=f"M{index:03d}",
                long_name=f"Meshtastic M{index:03d}",
                hw_model="RAK4631",
                role="CLIENT",
                region="EU_868",
            )
            for index, hex_id in enumerate(hex_ids, start=1)
        ]
    )
    return {hex_id: {"shortName": "x", "seenBy": {"gw1": recent}} for hex_id in hex_ids}


def _stop_after_polls(monkeypatch: pytest.MonkeyPatch, polls: int) -> None:
    calls = {"n": 0}

    def fake_sleep(_seconds: float) -> None:
        calls["n"] += 1
        if calls["n"] >= polls:
            raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", fake_sleep)


def _json_documents(stdout: str) -> list[Any]:
    """Decode the JSON documents a ``--watch --json`` run printed, one per poll."""
    decoder = json.JSONDecoder()
    text = stdout.lstrip()
    documents = []
    while text:
        document, end = decoder.raw_decode(text)
        documents.append(document)
        text = text[end:].lstrip()
    return documents


@pytest.mark.parametrize(
    "global_args",
    [
        pytest.param(["--cache-ttl", "0"], id="zero-ttl"),
        pytest.param(["--no-cache", "--cache-ttl", "0"], id="no-cache-and-zero-ttl"),
    ],
)
def test_watch_with_a_zero_cache_ttl_asks_lorastats_once_per_node(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    monkeypatch: pytest.MonkeyPatch,
    global_args: list[str],
) -> None:
    """`--cache-ttl 0` made every poll ask lorastats about every node: 100 requests here.

    With `--no-cache` as well, only the first poll bypasses the cache (and
    the 60 s lorastats floor); it used to bypass both on every poll.
    """
    from meshprovision.db.nodes import NodeRecord

    nodes = _seed_twenty_nodes(seed_db, NodeRecord)
    _stop_after_polls(monkeypatch, _WATCH_POLLS)

    with mock_sources(nodes=nodes) as router:
        lorastats_route = next(r for r in router.routes if "lorastats.pl" in str(r.pattern))
        result = invoke(
            runner, [*global_args, "status", "--watch", "--interval", "1", "--json"], env
        )
        assert lorastats_route.call_count == len(nodes)

    assert len(_json_documents(result.stdout)) == _WATCH_POLLS
    assert result.exit_code == 0


def test_watch_stops_asking_lorastats_after_a_429(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every --watch poll asked lorastats again, inside the hour its 429 asked for."""
    from meshprovision.db.nodes import NodeRecord

    nodes = _seed_twenty_nodes(seed_db, NodeRecord)
    _stop_after_polls(monkeypatch, _WATCH_POLLS)
    router = mock_sources(nodes=nodes)
    router.get(
        url__startswith=f"{LORASTATS_BASE_URL}{LORASTATS_NODES_PATH.format(region='PL')}"
    ).mock(return_value=httpx.Response(429, headers={"Retry-After": "3600"}))

    with router:
        lorastats_route = next(r for r in router.routes if "lorastats.pl" in str(r.pattern))
        result = invoke(runner, ["status", "--watch", "--interval", "1", "--json"], env)
        assert lorastats_route.call_count == 1

    documents = _json_documents(result.stdout)
    assert len(documents) == _WATCH_POLLS
    messages = [[failure["message"] for failure in d["failures"]] for d in documents]
    assert "returned HTTP 429" in messages[0][0]
    for later in messages[1:]:
        (message,) = later
        assert "not requested: lorastats.pl rate-limited this client" in message
    assert result.exit_code == 7


def test_watch_no_cache_refetches_on_the_first_poll_only(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`--no-cache --watch --interval 1` must not query lorastats per node on every poll."""
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    recent = int(time.time()) - 60
    _stop_after_polls(monkeypatch, 3)

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": recent}}}) as router:
        warm = invoke(runner, ["status", "--json"], env)  # an older entry for --no-cache to bypass
        loranet_route = next(r for r in router.routes if "loranet.pl" in str(r.pattern))
        lorastats_route = next(r for r in router.routes if "lorastats.pl" in str(r.pattern))
        result = invoke(
            runner, ["--no-cache", "status", "--watch", "--interval", "1", "--json"], env
        )
        assert (loranet_route.call_count, lorastats_route.call_count) == (2, 2)

    assert warm.exit_code == 0
    assert len(_json_documents(result.stdout)) == 3
    assert "cache: 0 hit(s)" in result.stderr
    assert result.stderr.count("0 request(s)") == 2


def test_run_status_counts_only_its_own_requests_on_a_reused_client(
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    from meshprovision.cache.http import CachedHTTPClient
    from meshprovision.config.settings import Settings
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.status.report import StatusOptions, run_status

    node_hex = _seed_one_node(seed_db, NodeRecord)
    settings = Settings(
        db_path=Path(env["MESHPROVISION_DB_PATH"]),
        cache_dir=Path(env["MESHPROVISION_CACHE_DIR"]),
        contact=env["MESHPROVISION_CONTACT"],
    )
    options = StatusOptions(regions=("PL",))

    with mock_sources(nodes={node_hex: {"shortName": "MTa1", "seenBy": {"gw1": 1}}}):
        client = CachedHTTPClient(
            cache_dir=settings.cache_dir, user_agent=settings.user_agent(), ttl=300.0
        )
        with client:
            first = run_status(settings, options, client=client)
            second = run_status(settings, options, client=client)

    assert (first.cache_hits, first.cache_misses, first.network_requests) == (0, 2, 2)
    assert (second.cache_hits, second.cache_misses, second.network_requests) == (2, 0, 0)
    assert client.stats.hits == 2


def test_a_node_seen_during_the_fetch_is_never_in_the_future(
    env: dict[str, str], seed_db: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ages are measured against a clock read after collection, not before it.

    The fake source stamps ``last_seen`` with the time it returns -- what a
    real source reports for a node heard while its (possibly slow, retried)
    download was in flight.
    """
    from datetime import UTC, datetime, timedelta

    from meshprovision.config.settings import Settings
    from meshprovision.datasources.models import NodeObservation
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.status import report as report_module
    from meshprovision.status.report import StatusOptions, run_status

    class _JustHeardLoranet:
        name = "loranet"
        last_fetch_skipped = 0
        last_fetch_field_coercions = 0
        last_fetch_data_as_of = None

        def __init__(self, _client: object) -> None:
            pass

        def fetch_nodes(
            self, ids: Sequence[NodeId], **_options: object
        ) -> dict[NodeId, NodeObservation]:
            heard = datetime.now(tz=UTC)
            return {
                node_id: NodeObservation(
                    node_id=node_id, source="loranet", observed_at=heard, last_seen=heard
                )
                for node_id in ids
            }

    _seed_one_node(seed_db, NodeRecord)
    monkeypatch.setattr(report_module, "LoranetSource", _JustHeardLoranet)
    settings = Settings(
        db_path=Path(env["MESHPROVISION_DB_PATH"]), cache_dir=Path(env["MESHPROVISION_CACHE_DIR"])
    )

    report = run_status(settings, StatusOptions(sources=("loranet",)))

    node = report.nodes[0]
    assert node.age is not None
    assert node.age >= timedelta(0)
    assert node.age_text == "just now"


def test_a_429_stops_the_next_mesh_status_run_from_asking_lorastats(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """A cron'd or repeated `mesh status` asked again at once a host that said wait."""
    from meshprovision.db.nodes import NodeRecord

    node_hex = _seed_one_node(seed_db, NodeRecord)
    nodes = {node_hex: {"shortName": "x", "seenBy": {"gw1": int(time.time()) - 60}}}
    first = mock_sources(nodes=nodes, lorastats_body="", lorastats_status=429)
    with first:
        assert invoke(runner, ["status", "--json"], env).exit_code == 7

    second = mock_sources(nodes=nodes)
    with second:
        result = invoke(runner, ["--no-cache", "status", "--json"], env)
        lorastats_route = next(r for r in second.routes if "lorastats.pl" in str(r.pattern))
        loranet_route = next(r for r in second.routes if "loranet.pl" in str(r.pattern))
        assert lorastats_route.call_count == 0
        assert loranet_route.call_count == 1

    assert result.exit_code == 7
    (failure,) = json.loads(result.stdout)["failures"]
    assert failure["source"] == "lorastats"
    assert "not requested: lorastats.pl rate-limited this client" in failure["message"]


@pytest.mark.parametrize("option", ["--stale-after", "--offline-after"])
def test_a_threshold_that_rounds_to_zero_gets_its_own_hint(
    runner: CliRunner, env: dict[str, str], option: str
) -> None:
    result = invoke(runner, ["status", option, "1e-300"], env)

    assert result.exit_code == 2
    assert "must be positive" in result.stderr
    assert "rounds to zero" in result.stderr
    assert "strictly less than" not in result.stderr
