"""Tests for meshprovision.cache.http."""

from __future__ import annotations

import base64
import email.utils
import functools
import gzip
import inspect
import json
import os
import ssl
import stat
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast

import httpx
import pytest
import respx

from meshprovision.cache import http as http_module
from meshprovision.cache.http import (
    DEFAULT_BACKOFF_BASE,
    DEFAULT_BACKOFF_MAX,
    DEFAULT_MAX_RETRIES,
    RATE_LIMIT_FILENAME,
    RATE_LIMIT_VERSION,
    CachedHTTPClient,
    CachedResponse,
    cache_key,
)
from meshprovision.errors import (
    CacheError,
    HttpError,
    InvalidResponseError,
    MissingContactError,
    RateLimitCoolingDownError,
    RateLimitError,
    ResponseTooLargeError,
    SettingsError,
)

pytestmark = pytest.mark.unit

URL = "https://example.invalid/data.json"


def _make_client(
    tmp_path: Path,
    *,
    now: list[float],
    ttl: float = 300.0,
    force_refresh: bool = False,
    max_retries: int = DEFAULT_MAX_RETRIES,
    sleep: Callable[[float], None] = lambda _s: None,
    backoff_base: float = DEFAULT_BACKOFF_BASE,
    backoff_max: float = DEFAULT_BACKOFF_MAX,
) -> CachedHTTPClient:
    return CachedHTTPClient(
        cache_dir=tmp_path / "cache",
        user_agent="meshprovision/test (+d0hanzibi+t@gmail.com)",
        ttl=ttl,
        clock=lambda: now[0],
        sleep=sleep,
        force_refresh=force_refresh,
        max_retries=max_retries,
        backoff_base=backoff_base,
        backoff_max=backoff_max,
    )


# ---------------------------------------------------------------------------
# TTL semantics.
# ---------------------------------------------------------------------------


@respx.mock
def test_zero_network_calls_inside_ttl(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [1000.0]
    client = _make_client(tmp_path, now=now)

    first = client.get(URL)
    assert first.from_cache is False
    assert route.call_count == 1
    assert client.stats.network_requests == 1
    assert client.stats.misses == 1
    assert client.stats.writes == 1

    now[0] += 299
    second = client.get(URL)
    assert second.from_cache is True
    assert route.call_count == 1
    assert client.stats.network_requests == 1
    assert client.stats.hits == 1


@respx.mock
def test_ttl_expiry_triggers_exactly_one_refetch(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now, ttl=300.0)

    client.get(URL)
    assert route.call_count == 1

    now[0] += 301
    client.get(URL)
    assert route.call_count == 2
    assert client.stats.network_requests == 2

    client.get(URL)
    assert route.call_count == 2


@respx.mock
def test_force_refresh_always_bypasses_read(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    client.get(URL)  # seed the cache
    assert client.stats.hits == 0

    for _ in range(3):
        client.get(URL, force_refresh=True)
    assert route.call_count == 4
    assert client.stats.hits == 0
    assert client.stats.writes == 4


@respx.mock
def test_client_force_refresh_flag_and_call_override(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now, force_refresh=True)

    client.get(URL)
    client.get(URL)
    assert route.call_count == 2

    client.get(URL, force_refresh=False)
    assert route.call_count == 2
    assert client.stats.hits == 1


# ---------------------------------------------------------------------------
# cache_key.
# ---------------------------------------------------------------------------


def test_cache_key_never_collides_on_params() -> None:
    a = cache_key("GET", URL, {"node": "a"})
    b = cache_key("GET", URL, {"node": "b"})
    assert a != b


def test_cache_key_order_insensitive() -> None:
    a = cache_key("GET", URL, {"x": "1", "y": "2"})
    b = cache_key("GET", URL, {"y": "2", "x": "1"})
    assert a == b


def test_cache_key_list_values_expand() -> None:
    a = cache_key("GET", URL, {"x": ["1", "2"]})
    b = cache_key("GET", URL, [("x", "1"), ("x", "2")])
    assert a == b


def test_cache_key_none_and_bool_normalize() -> None:
    a = cache_key("GET", URL, {"x": None})
    b = cache_key("GET", URL, {"x": ""})
    assert a == b
    c = cache_key("GET", URL, {"x": True})
    d = cache_key("GET", URL, {"x": "true"})
    assert c == d


def test_cache_key_different_method_changes_key() -> None:
    assert cache_key("GET", URL) != cache_key("POST", URL)


def test_cache_key_is_64_lowercase_hex() -> None:
    key = cache_key("GET", URL)
    assert len(key) == 64
    assert key == key.lower()
    int(key, 16)


# ---------------------------------------------------------------------------
# _display_url: the query string shown in the "fetching ..." log line.
# ---------------------------------------------------------------------------


def test_display_url_without_params_is_unchanged() -> None:
    from meshprovision.cache.http import _display_url

    assert _display_url(URL, None) == URL
    assert _display_url(URL, {}) == URL


def test_display_url_appends_params_in_input_order() -> None:
    from meshprovision.cache.http import _display_url

    assert _display_url(URL, {"node": "ab446357"}) == f"{URL}?node=ab446357"
    assert (
        _display_url(URL, [("b", "2"), ("a", "1")]) == f"{URL}?b=2&a=1"
    )  # order preserved, unlike cache_key's sort


@respx.mock
def test_fetch_log_line_includes_the_query_string(tmp_path: Path, caplog) -> None:
    """Distinct per-node requests (lorastats.pl's ``?node=<hex>``) must log distinctly.

    Regression test: the fetch log previously rendered only the bare
    URL, so four distinct ``?node=`` requests during ``mesh status``
    printed as four identical "fetching ..." lines.
    """
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    client = _make_client(tmp_path, now=[0.0])

    with caplog.at_level("INFO", logger="meshprovision.cache.http"):
        client.get(URL, params={"node": "ab446357"})

    messages = [r.getMessage() for r in caplog.records]
    assert any("node=ab446357" in message for message in messages)


@respx.mock
def test_fetch_log_line_has_no_trailing_question_mark_without_params(
    tmp_path: Path, caplog
) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    client = _make_client(tmp_path, now=[0.0])

    with caplog.at_level("INFO", logger="meshprovision.cache.http"):
        client.get(URL)

    messages = [r.getMessage() for r in caplog.records if "fetching" in r.getMessage()]
    assert messages
    assert all("?" not in message for message in messages)


# ---------------------------------------------------------------------------
# Retry policy.
# ---------------------------------------------------------------------------


@respx.mock
def test_500_exhausts_retries_and_raises(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(500))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    assert exc_info.value.status_code == 500
    assert client.stats.retries == DEFAULT_MAX_RETRIES
    assert client.stats.network_requests == DEFAULT_MAX_RETRIES + 1


@respx.mock
def test_500_then_200_succeeds_with_one_retry(tmp_path: Path) -> None:
    route = respx.get(URL)
    route.side_effect = [httpx.Response(500), httpx.Response(200, json={"ok": True})]
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    response = client.get(URL)
    assert response.json() == {"ok": True}
    assert client.stats.retries == 1
    assert route.call_count == 2


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(httpx.Response(500), id="500"),
        pytest.param(httpx.ConnectError("refused"), id="transport"),
    ],
)
@respx.mock
def test_a_call_can_ask_for_fewer_retries_than_the_client(
    tmp_path: Path, failure: httpx.Response | Exception
) -> None:
    route = respx.get(URL)
    if isinstance(failure, Exception):
        route.mock(side_effect=failure)
    else:
        route.mock(return_value=failure)
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError, match=r"after 1 attempt\(s\)"):
        client.get(URL, max_retries=0)
    assert route.call_count == 1
    assert client.stats.retries == 0

    with pytest.raises(HttpError):
        client.get(URL, max_retries=1)
    assert route.call_count == 3


@respx.mock
def test_404_no_retry(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(404))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    assert exc_info.value.status_code == 404
    assert route.call_count == 1


@respx.mock
def test_429_rate_limited_with_retry_after(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(429, headers={"Retry-After": "30"}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    with pytest.raises(RateLimitError) as exc_info:
        client.get(URL)
    assert exc_info.value.retry_after == 30.0
    assert "lorastats" in (exc_info.value.hint or "").lower()


def test_parse_retry_after_header_absent_returns_none() -> None:
    from meshprovision.cache.http import _parse_retry_after

    assert _parse_retry_after(None, clock=lambda: 0.0) is None


@pytest.mark.parametrize("value", ["", "   "])
def test_parse_retry_after_empty_or_whitespace_returns_none(value: str) -> None:
    from meshprovision.cache.http import _parse_retry_after

    assert _parse_retry_after(value, clock=lambda: 0.0) is None


def test_parse_retry_after_http_date_computes_delay_from_clock() -> None:
    from meshprovision.cache.http import _parse_retry_after

    # Fri, 02 Jan 1970 00:00:30 GMT == epoch 30.0 (2 Jan minus 1 Jan = 86400s + 30s).
    header = "Fri, 02 Jan 1970 00:00:30 GMT"
    delay = _parse_retry_after(header, clock=lambda: 86400.0)
    assert delay == pytest.approx(30.0)


def test_parse_retry_after_http_date_in_past_clamps_to_zero() -> None:
    from meshprovision.cache.http import _parse_retry_after

    header = "Thu, 01 Jan 1970 00:00:00 GMT"
    delay = _parse_retry_after(header, clock=lambda: 1000.0)
    assert delay == 0.0


def test_parse_retry_after_date_without_timezone_returns_none() -> None:
    from meshprovision.cache.http import _parse_retry_after

    # A date string with no timezone/offset parses to a naive datetime,
    # which the tzinfo-None guard rejects rather than mis-computing a delay.
    assert _parse_retry_after("02 Jan 1970 00:00:30", clock=lambda: 0.0) is None


def test_parse_retry_after_malformed_date_returns_none() -> None:
    from meshprovision.cache.http import _parse_retry_after

    assert _parse_retry_after("not a date", clock=lambda: 0.0) is None


def test_parse_retry_after_a_year_past_a_c_long_returns_none() -> None:
    """Round 74 S4: parsedate_to_datetime raised OverflowError, a traceback."""
    from meshprovision.cache.http import _parse_retry_after

    huge = "Mon, 01 Jan 99999999999999999999 00:00:00 GMT"
    assert _parse_retry_after(huge, clock=lambda: 0.0) is None


@pytest.mark.parametrize(
    "value",
    ["²", "¹²", "١٢", "୧"],
    ids=["superscript-two", "superscript-twelve", "arabic-indic-twelve", "oriya-one"],
)
def test_parse_retry_after_non_ascii_digits_return_none(value: str) -> None:
    """``str.isdigit`` accepts these, but ``float`` rejects the superscripts with ValueError."""
    from meshprovision.cache.http import _parse_retry_after

    assert _parse_retry_after(value, clock=lambda: 0.0) is None


@respx.mock
def test_429_with_a_superscript_retry_after_is_a_rate_limit_error(tmp_path: Path) -> None:
    """Byte 0xB2 decodes as Latin-1 ``"²"``; it used to escape as a bare ValueError."""
    respx.get(URL).mock(return_value=httpx.Response(429, headers={"Retry-After": b"\xb2"}))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(RateLimitError) as exc_info:
        client.get(URL)
    assert exc_info.value.retry_after is None


# ---------------------------------------------------------------------------
# 429 cool-down.
# ---------------------------------------------------------------------------

_OTHER_HOST_URL = "https://other.invalid/data.json"


def _rate_limited_then_ok(retry_after: str | None) -> respx.Route:
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return respx.get(URL).mock(
        side_effect=[httpx.Response(429, headers=headers), httpx.Response(200, json={"a": 1})]
    )


def _assert_refused_unsent(client: CachedHTTPClient, route: respx.Route) -> RateLimitError:
    requests_before = client.stats.network_requests
    with pytest.raises(RateLimitError) as exc_info:
        client.get(URL)
    assert route.call_count == 1
    assert client.stats.network_requests == requests_before
    assert "not requested: example.invalid rate-limited this client" in str(exc_info.value)
    return exc_info.value


@respx.mock
def test_a_429_stops_requests_to_its_host_until_retry_after_has_passed(tmp_path: Path) -> None:
    route = _rate_limited_then_ok("120")
    now = [1000.0]
    client = _make_client(tmp_path, now=now)
    with pytest.raises(RateLimitError):
        client.get(URL)

    now[0] = 1119.0
    refused = _assert_refused_unsent(client, route)
    assert refused.retry_after == pytest.approx(1.0)
    assert "retrying after 1s" in str(refused)
    assert "lorastats.pl bans IP addresses" in (refused.hint or "")

    now[0] = 1120.0
    assert client.get(URL).json() == {"a": 1}
    assert route.call_count == 2


@respx.mock
def test_a_429_without_retry_after_cools_down_for_ten_minutes(tmp_path: Path) -> None:
    route = _rate_limited_then_ok(None)
    now = [1000.0]
    client = _make_client(tmp_path, now=now)
    with pytest.raises(RateLimitError):
        client.get(URL)

    now[0] = 1599.0
    _assert_refused_unsent(client, route)
    now[0] = 1600.0
    assert client.get(URL).json() == {"a": 1}


@respx.mock
def test_an_http_date_retry_after_sets_the_cool_down(tmp_path: Path) -> None:
    route = _rate_limited_then_ok(email.utils.formatdate(_NOW + 300, usegmt=True))
    now = [_NOW]
    client = _make_client(tmp_path, now=now)
    with pytest.raises(RateLimitError):
        client.get(URL)

    now[0] = _NOW + 299
    _assert_refused_unsent(client, route)
    now[0] = _NOW + 300
    assert client.get(URL).json() == {"a": 1}


@respx.mock
def test_a_huge_retry_after_cools_down_for_one_day_at_most(tmp_path: Path) -> None:
    route = _rate_limited_then_ok("9" * 400)
    now = [1000.0]
    client = _make_client(tmp_path, now=now)
    with pytest.raises(RateLimitError):
        client.get(URL)

    now[0] = 1000.0 + 86_399
    _assert_refused_unsent(client, route)
    now[0] = 1000.0 + 86_400
    assert client.get(URL).json() == {"a": 1}


@respx.mock
def test_a_zero_retry_after_allows_the_next_request_at_once(tmp_path: Path) -> None:
    route = _rate_limited_then_ok("0")
    client = _make_client(tmp_path, now=[1000.0])
    with pytest.raises(RateLimitError):
        client.get(URL)

    assert client.get(URL).json() == {"a": 1}
    assert route.call_count == 2


@respx.mock
def test_a_429_cool_down_does_not_stop_requests_to_another_host(tmp_path: Path) -> None:
    route = _rate_limited_then_ok("3600")
    other = respx.get(_OTHER_HOST_URL).mock(return_value=httpx.Response(200, json={"b": 2}))
    client = _make_client(tmp_path, now=[1000.0])
    with pytest.raises(RateLimitError):
        client.get(URL)

    assert client.get(_OTHER_HOST_URL).json() == {"b": 2}
    assert other.call_count == 1
    _assert_refused_unsent(client, route)


@respx.mock
def test_a_fresh_cache_entry_is_still_served_during_a_cool_down(tmp_path: Path) -> None:
    cached_url = "https://example.invalid/cached.json"
    cached = respx.get(cached_url).mock(return_value=httpx.Response(200, json={"c": 3}))
    route = _rate_limited_then_ok("3600")
    client = _make_client(tmp_path, now=[1000.0])
    client.get(cached_url)
    with pytest.raises(RateLimitError):
        client.get(URL)

    assert client.get(cached_url).from_cache is True
    with pytest.raises(RateLimitError, match="not requested"):
        client.get(cached_url, force_refresh=True)
    assert cached.call_count == 1
    assert route.call_count == 1


@respx.mock
def test_connect_error_raises_after_retries(tmp_path: Path) -> None:
    route = respx.get(URL).mock(side_effect=httpx.ConnectError("refused"))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    with pytest.raises(HttpError):
        client.get(URL)

    # The transport-error path must retry as many times as the 5xx path
    # does; asserting only that HttpError escapes would still pass if the
    # loop bailed out after a single attempt.
    assert route.call_count == DEFAULT_MAX_RETRIES + 1
    assert client.stats.retries == DEFAULT_MAX_RETRIES
    assert client.stats.network_requests == DEFAULT_MAX_RETRIES + 1


@respx.mock
def test_backoff_delays_grow_exponentially_from_the_base(tmp_path: Path) -> None:
    """Retry delays must be ``backoff_base * 2**attempt``, attempt zero-based."""
    respx.get(URL).mock(return_value=httpx.Response(500))
    delays: list[float] = []
    now = [0.0]
    client = _make_client(
        tmp_path, now=now, sleep=delays.append, backoff_base=0.25, backoff_max=1000.0
    )

    with pytest.raises(HttpError):
        client.get(URL)

    assert delays == [0.25, 0.5, 1.0]


@respx.mock
def test_backoff_delay_is_clamped_to_backoff_max(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(500))
    delays: list[float] = []
    now = [0.0]
    client = _make_client(
        tmp_path, now=now, sleep=delays.append, backoff_base=10.0, backoff_max=15.0
    )

    with pytest.raises(HttpError):
        client.get(URL)

    assert delays == [10.0, 15.0, 15.0]


@respx.mock
def test_unexpected_status_raises(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(304))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    assert "unexpected" in str(exc_info.value)


@respx.mock
def test_too_many_redirects_raises_http_error_without_retry(tmp_path: Path) -> None:
    """A redirect loop is a `RequestError`, not a `TransportError`: it must not be retried."""
    route = respx.get(URL).mock(return_value=httpx.Response(302, headers={"Location": URL}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    assert isinstance(exc_info.value.__cause__, httpx.TooManyRedirects)
    assert client.stats.retries == 0
    assert client.stats.network_requests == 1
    assert route.call_count > 1  # httpx itself follows the loop before giving up.
    assert "redirecting in a loop" in (exc_info.value.hint or "")


_DOWNGRADE_LOCATION = "http://evil.invalid/data.json?token=secret"


@respx.mock
def test_https_to_http_redirect_is_refused_without_retry_or_cache(tmp_path: Path) -> None:
    """An https -> http redirect must never be sent, retried, or cached."""
    respx.get(URL).mock(return_value=httpx.Response(302, headers={"Location": _DOWNGRADE_LOCATION}))
    downgraded = respx.route(host="evil.invalid").mock(
        return_value=httpx.Response(200, json={"a": 1})
    )
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    assert isinstance(exc_info.value.__cause__, http_module._InsecureRedirectError)
    assert downgraded.call_count == 0
    assert client.stats.retries == 0
    assert client.stats.network_requests == 1
    assert list((tmp_path / "cache").rglob("*.json")) == []


@respx.mock
@pytest.mark.parametrize(
    "location",
    ["http://example.invalid/data.json", "http://example.invalid:443/data.json"],
    ids=["same-host", "same-host-and-port"],
)
def test_a_same_host_https_to_http_redirect_is_refused_unsent(
    tmp_path: Path, location: str
) -> None:
    """Round 74 T4: the scheme alone decides; the host staying the same is no excuse."""
    respx.get(URL).mock(return_value=httpx.Response(302, headers={"Location": location}))
    downgraded = respx.route(scheme="http").mock(return_value=httpx.Response(200, json={"a": 1}))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    assert isinstance(exc_info.value.__cause__, http_module._InsecureRedirectError)
    assert downgraded.call_count == 0
    assert client.stats.network_requests == 1
    assert client.stats.retries == 0


@respx.mock
def test_https_downgrade_hint_names_target_without_query(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(301, headers={"Location": _DOWNGRADE_LOCATION}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    hint = exc_info.value.hint or ""
    assert "redirected to http://evil.invalid/data.json, which would drop HTTPS" in hint
    assert "secret" not in hint
    assert "secret" not in str(exc_info.value)


@respx.mock
def test_an_http_to_http_redirect_is_followed(tmp_path: Path) -> None:
    """Only a downgrade is refused: a plain HTTP request had no HTTPS to lose."""
    source = "http://example.invalid/data.json"
    respx.get(source).mock(
        return_value=httpx.Response(302, headers={"Location": "http://example.invalid/moved"})
    )
    moved = respx.get("http://example.invalid/moved").mock(
        return_value=httpx.Response(200, json={"a": 1})
    )
    client = _make_client(tmp_path, now=[0.0])

    assert client.get(source).json() == {"a": 1}
    assert moved.call_count == 1


@respx.mock
def test_relative_same_host_redirect_is_followed(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(301, headers={"Location": "/moved.json"}))
    moved = respx.get("https://example.invalid/moved.json").mock(
        return_value=httpx.Response(200, json={"a": 1})
    )
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    assert client.get(URL).json() == {"a": 1}
    assert moved.call_count == 1


class _UnreadBody(httpx.SyncByteStream):
    """A redirect body that records whether it was read or closed."""

    def __init__(self) -> None:
        self.read = False
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        self.read = True
        yield b"x" * 1024

    def close(self) -> None:
        self.closed = True


@respx.mock
def test_a_redirect_body_is_closed_without_being_read(tmp_path: Path) -> None:
    """A 3xx body is never read: httpx read each in full, before the size cap, and kept it."""
    body = _UnreadBody()
    respx.get(URL).mock(
        return_value=httpx.Response(302, headers={"Location": "/moved.json"}, stream=body)
    )
    respx.get("https://example.invalid/moved.json").mock(
        return_value=httpx.Response(200, json={"a": 1})
    )
    client = _make_client(tmp_path, now=[0.0])

    assert client.get(URL).json() == {"a": 1}
    assert body.read is False
    assert body.closed is True
    assert client.stats.network_requests == 1


def _redirect_chain(hops: int) -> respx.Route:
    """Mock ``URL?hop=n`` to redirect to ``hop=n+1`` until ``hops``, then answer 200."""

    def _handler(request: httpx.Request) -> httpx.Response:
        hop = int(request.url.params.get("hop", "0"))
        if hop < hops:
            return httpx.Response(302, headers={"Location": f"{URL}?hop={hop + 1}"})
        return httpx.Response(200, json={"hops": hop})

    return respx.get(url__startswith=URL).mock(side_effect=_handler)


@respx.mock
def test_a_chain_of_twenty_redirects_is_followed(tmp_path: Path) -> None:
    route = _redirect_chain(20)
    client = _make_client(tmp_path, now=[0.0])

    assert client.get(URL).json() == {"hops": 20}
    assert route.call_count == 21


@respx.mock
def test_a_twenty_first_redirect_fails_as_a_loop_without_retry(tmp_path: Path) -> None:
    route = _redirect_chain(21)
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    assert isinstance(exc_info.value.__cause__, httpx.TooManyRedirects)
    assert "redirecting in a loop (last URL: https://example.invalid/data.json)" in (
        exc_info.value.hint or ""
    )
    assert route.call_count == 21
    assert client.stats.network_requests == 1
    assert client.stats.retries == 0


@respx.mock
@pytest.mark.parametrize(
    "location",
    [b"/\x1b]52;c;QQ==\x07", b"https://\x9b31mX/", b"https://xn--/"],
    ids=["control-character-in-path", "c1-byte-in-host", "malformed-idna-host"],
)
def test_a_redirect_to_an_invalid_url_fails_once_without_retry(
    tmp_path: Path, location: bytes
) -> None:
    """An unparsable Location reached us as httpx's RemoteProtocolError, and was retried."""
    route = respx.get(URL).mock(return_value=httpx.Response(302, headers={"Location": location}))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    assert isinstance(exc_info.value.__cause__, http_module._InvalidRedirectError)
    message = str(exc_info.value)
    assert "the redirect target is not a valid URL" in message
    assert not [c for c in message if ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F]
    assert "sent a redirect to an invalid URL" in (exc_info.value.hint or "")
    assert route.call_count == 1
    assert client.stats.network_requests == 1
    assert client.stats.retries == 0


@respx.mock
def test_cross_host_https_redirect_is_followed(tmp_path: Path) -> None:
    respx.get(URL).mock(
        return_value=httpx.Response(302, headers={"Location": "https://cdn.example.invalid/d.json"})
    )
    cdn = respx.get("https://cdn.example.invalid/d.json").mock(
        return_value=httpx.Response(200, json={"a": 1})
    )
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    assert client.get(URL).json() == {"a": 1}
    assert cdn.call_count == 1


class _RawByteStream(httpx.SyncByteStream):
    """A byte stream whose content is not decoded until it is read.

    Passing bytes directly as `httpx.Response(content=...)` decodes them
    eagerly in `Response.__init__`, which would raise `DecodingError` at
    mock-setup time rather than when the client actually reads the
    response -- this stream defers that to match real network behavior.
    """

    def __init__(self, data: bytes) -> None:
        self._data = data

    def __iter__(self) -> object:
        yield self._data


@respx.mock
def test_undecodable_content_encoding_raises_http_error_without_retry(tmp_path: Path) -> None:
    """A body that fails to decode per its declared Content-Encoding must not be retried."""
    bad_response = httpx.Response(
        200,
        headers={"content-encoding": "gzip"},
        stream=_RawByteStream(b"not gzip data"),
    )
    route = respx.get(URL).mock(return_value=bad_response)
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    assert isinstance(exc_info.value.__cause__, httpx.DecodingError)
    assert client.stats.retries == 0
    assert client.stats.network_requests == 1
    assert route.call_count == 1


@respx.mock
@pytest.mark.parametrize(
    "headers",
    [
        [("content-encoding", "gzip, gzip")],
        [("content-encoding", "gzip"), ("content-encoding", "deflate")],
    ],
    ids=["one-header", "two-headers"],
)
def test_stacked_content_encodings_are_refused_unread_without_retry(
    tmp_path: Path, headers: list[tuple[str, str]]
) -> None:
    """Round 74 S3: `gzip, gzip` decoded one small chunk to hundreds of MB past the cap."""
    body = gzip.compress(gzip.compress(b'{"a": 1}'))
    route = respx.get(URL).mock(
        return_value=httpx.Response(200, headers=headers, stream=_RawByteStream(body))
    )
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    assert isinstance(exc_info.value.__cause__, http_module._StackedEncodingError)
    assert "more than one Content-Encoding" in str(exc_info.value)
    assert route.call_count == 1
    assert client.stats.retries == 0
    assert list((tmp_path / "cache").rglob("*.json")) == []


@respx.mock
def test_a_single_content_encoding_is_still_decoded(tmp_path: Path) -> None:
    body = gzip.compress(b'{"a": 1}')
    respx.get(URL).mock(
        return_value=httpx.Response(
            200, headers={"content-encoding": "gzip"}, stream=_RawByteStream(body)
        )
    )
    client = _make_client(tmp_path, now=[0.0])

    assert client.get(URL).json() == {"a": 1}


@respx.mock
@pytest.mark.parametrize("exc_type", [httpx.RemoteProtocolError, httpx.ReadTimeout])
def test_transport_errors_mid_body_are_retried_then_wrapped(
    tmp_path: Path, exc_type: type[httpx.TransportError]
) -> None:
    """`TransportError` subclasses still retry: the new `RequestError` arm must not steal them.

    `RemoteProtocolError` and `ReadTimeout` are `TransportError` subclasses
    and were already retried before the `RequestError` arm was added; this
    pins that the broader arm -- which sits after `TransportError` in the
    except chain -- does not change their behavior.
    """
    route = respx.get(URL).mock(side_effect=exc_type("simulated"))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    with pytest.raises(HttpError) as exc_info:
        client.get(URL)
    assert isinstance(exc_info.value.__cause__, exc_type)
    assert client.stats.retries == DEFAULT_MAX_RETRIES
    assert route.call_count == DEFAULT_MAX_RETRIES + 1


# ---------------------------------------------------------------------------
# JSON guard.
# ---------------------------------------------------------------------------


@respx.mock
def test_html_body_raises_invalid_response_error(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, html="<html>not json</html>"))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    response = client.get(URL)
    assert response.content_type is not None
    with pytest.raises(InvalidResponseError) as exc_info:
        response.json()
    assert "text/html" in exc_info.value.message


@respx.mock
def test_deeply_nested_json_body_raises_invalid_response_error(tmp_path: Path) -> None:
    depth = 100_000
    respx.get(URL).mock(return_value=httpx.Response(200, content=b"[" * depth + b"]" * depth))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(InvalidResponseError):
        client.get(URL).json()


@respx.mock
def test_an_integer_past_the_digit_limit_raises_invalid_response_error(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, content=b'{"a": ' + b"1" * 5000 + b"}"))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(InvalidResponseError):
        client.get(URL).json()


def _gzip_response(size: int) -> httpx.Response:
    return httpx.Response(
        200,
        content=gzip.compress(b" " * (size - 2) + b"{}"),
        headers={"content-type": "application/json", "content-encoding": "gzip"},
    )


@respx.mock
def test_a_body_decoding_past_the_cap_is_refused_once_and_never_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(http_module, "MAX_RESPONSE_BYTES", 4096)
    route = respx.get(URL).mock(return_value=_gzip_response(4097))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError, match="response body is larger than 4096 bytes"):
        client.get(URL)

    assert route.call_count == 1
    assert client.stats.writes == 0
    assert not any(path.is_file() for path in (tmp_path / "cache").rglob("*"))


@respx.mock
def test_a_body_exactly_at_the_cap_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(http_module, "MAX_RESPONSE_BYTES", 4096)
    respx.get(URL).mock(return_value=_gzip_response(4096))
    client = _make_client(tmp_path, now=[0.0])

    assert client.get(URL).json() == {}


class _BrokenBody(httpx.SyncByteStream):
    """A body that fails mid-read, as a dropped connection would."""

    def __iter__(self) -> Iterator[bytes]:
        yield b'{"a": '
        raise httpx.ReadError("connection reset mid-body")


@respx.mock
def test_a_transport_error_while_reading_the_body_is_retried(tmp_path: Path) -> None:
    route = respx.get(URL).mock(
        side_effect=[httpx.Response(200, stream=_BrokenBody()), httpx.Response(200, json={"a": 1})]
    )
    client = _make_client(tmp_path, now=[0.0])

    assert client.get(URL).json() == {"a": 1}
    assert route.call_count == 2


# ---------------------------------------------------------------------------
# Disk format and robustness.
# ---------------------------------------------------------------------------


@respx.mock
def test_only_allowlisted_response_headers_are_cached(tmp_path: Path) -> None:
    """A Set-Cookie (or any header a proxy adds) never reaches the on-disk cache."""
    headers = {"ETag": '"v1"', "Set-Cookie": "session=hunter2", "X-Other": "1"}
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}, headers=headers))
    client = _make_client(tmp_path, now=[0.0])

    fetched = client.get(URL)
    cached = client.get(URL)

    raw = client.path_for_key(cache_key("GET", URL)).read_text()
    assert set(json.loads(raw)["headers"]) == {"content-type", "etag"}
    assert "hunter2" not in raw
    assert cached.from_cache is True
    assert cached.headers == fetched.headers == json.loads(raw)["headers"]


@respx.mock
def test_path_for_key_shards_on_first_two_hex_chars(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)
    client.get(URL)

    key = cache_key("GET", URL)
    path = client.path_for_key(key)
    assert path.parent.name == key[:2]
    assert path.exists()

    entry = json.loads(path.read_text())
    assert entry["version"] == 1
    assert entry["key"] == key
    base64.b64decode(entry["body"], validate=True)
    assert "fetched_at" in entry


@respx.mock
def test_corrupt_entry_is_a_miss_and_unlinked(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)
    client.get(URL)

    key = cache_key("GET", URL)
    path = client.path_for_key(key)
    path.write_bytes(b"not valid json{{{")

    # Not stored again, so the file is gone only if the read removed it.
    response = client.get(URL, store=False)
    assert response.from_cache is False
    assert route.call_count == 2
    assert not path.exists()


@respx.mock
def test_version_bump_is_treated_as_miss(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)
    client.get(URL)

    key = cache_key("GET", URL)
    path = client.path_for_key(key)
    entry = json.loads(path.read_text())
    entry["version"] = 999
    path.write_text(json.dumps(entry))

    response = client.get(URL, store=False)
    assert response.from_cache is False
    assert route.call_count == 2
    assert not path.exists()


_NOW = 1_700_000_000.0
_A_YEAR = 365 * 86400.0


def _set_fetched_at(client: CachedHTTPClient, value: float) -> Path:
    path = client.path_for_key(cache_key("GET", URL))
    entry = json.loads(path.read_text())
    entry["fetched_at"] = value
    path.write_text(json.dumps(entry))
    return path


@respx.mock
@pytest.mark.parametrize(
    "fetched_at",
    [float("inf"), float("nan"), 1e300, -1.0, _NOW + _A_YEAR],
    ids=["inf", "nan", "1e300", "before-the-epoch", "a-year-ahead"],
)
def test_out_of_range_fetched_at_is_never_fresh_and_is_refetched(
    tmp_path: Path, fetched_at: float
) -> None:
    """An unusable or future ``fetched_at`` must never keep an entry fresh, or crash a reader.

    A TTL of a century makes every finite one of these "fresh" by age alone.
    """
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [_NOW]
    client = _make_client(tmp_path, now=now, ttl=100 * _A_YEAR)
    client.get(URL)
    path = _set_fetched_at(client, fetched_at)

    response = client.get(URL)

    assert response.from_cache is False
    assert response.fetched_at == _NOW
    assert route.call_count == 2
    assert json.loads(path.read_text())["fetched_at"] == _NOW


@respx.mock
@pytest.mark.parametrize("ahead", [60.0, 300.0], ids=["a-minute-ahead", "at-the-skew-limit"])
def test_fetched_at_slightly_ahead_of_the_clock_is_still_a_hit(
    tmp_path: Path, ahead: float
) -> None:
    """A small backwards clock correction (an NTP step) must not discard the cache."""
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [_NOW]
    client = _make_client(tmp_path, now=now)
    client.get(URL)
    _set_fetched_at(client, _NOW + ahead)

    response = client.get(URL)

    assert response.from_cache is True
    assert response.fetched_at == _NOW + ahead
    assert route.call_count == 1


@respx.mock
def test_500_response_never_written_to_disk(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(500))
    now = [0.0]
    client = _make_client(tmp_path, now=now, max_retries=0)

    with pytest.raises(HttpError):
        client.get(URL)

    key = cache_key("GET", URL)
    assert not client.path_for_key(key).exists()


@respx.mock
@pytest.mark.skipif(os.name != "posix", reason="permission bits are not meaningful on this OS")
def test_cache_root_is_owner_only_after_the_first_write(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    previous_umask = os.umask(0o000)
    try:
        client.get(URL)
    finally:
        os.umask(previous_umask)

    assert client.cache_dir.stat().st_mode & 0o777 == 0o700
    shard = client.path_for_key(cache_key("GET", URL)).parent
    assert shard.stat().st_mode & 0o777 == 0o700


@respx.mock
def test_write_failure_returns_the_response_uncached_and_logs_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    def _fail_replace(self: Path, target: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "replace", _fail_replace)

    with caplog.at_level("WARNING"):
        response = client.get(URL)

    assert response.status_code == 200
    assert response.from_cache is False
    assert "No space left on device" in caplog.text
    assert "MESHPROVISION_CACHE_DIR" in caplog.text

    path = client.path_for_key(cache_key("GET", URL))
    assert not path.exists()
    assert list(path.parent.glob(f"{path.name}.tmp-*")) == []
    assert client.stats.writes == 0

    # `_write_entry`'s own contract is unchanged: called directly, it still
    # raises `CacheError` with `__cause__` set to the underlying `OSError`.
    fetched = CachedResponse(
        status_code=200,
        headers={},
        content=b'{"a": 1}',
        url=URL,
        method="GET",
        fetched_at=now[0],
        cache_key=cache_key("GET", URL),
        from_cache=False,
    )
    with pytest.raises(CacheError) as excinfo:
        client._write_entry(path, fetched)
    assert excinfo.value.path == str(path)
    assert "No space left on device" in str(excinfo.value)
    assert excinfo.value.hint is not None
    assert "MESHPROVISION_CACHE_DIR" in excinfo.value.hint
    assert isinstance(excinfo.value.__cause__, OSError)


@respx.mock
def test_write_failure_before_the_temp_file_exists_still_returns_uncached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    real_open = os.open

    def _fail_creating(path: object, flags: int, *args: object, **kwargs: object) -> int:
        if flags & os.O_CREAT:
            raise OSError(13, "Permission denied")
        return real_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", _fail_creating)

    with caplog.at_level("WARNING"):
        response = client.get(URL)

    assert response.status_code == 200
    assert response.from_cache is False
    assert "Permission denied" in caplog.text
    assert client.stats.writes == 0

    path = client.path_for_key(cache_key("GET", URL))
    assert not path.exists()
    assert list(path.parent.glob(f"{path.name}.tmp-*")) == []


@respx.mock
def test_write_failure_from_a_missing_shard_directory_still_returns_uncached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    def _fail_mkdir(
        self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "mkdir", _fail_mkdir)

    with caplog.at_level("WARNING"):
        response = client.get(URL)

    assert response.status_code == 200
    assert response.from_cache is False
    assert "Permission denied" in caplog.text
    assert client.stats.writes == 0


# ---------------------------------------------------------------------------
# User-Agent invariants.
# ---------------------------------------------------------------------------


def test_blank_user_agent_raises(tmp_path: Path) -> None:
    with pytest.raises(MissingContactError):
        CachedHTTPClient(cache_dir=tmp_path / "cache", user_agent="   ")


def test_internal_client_verifies_tls_certificates(tmp_path: Path) -> None:
    """The self-built ``httpx.Client`` must carry a verifying SSL context.

    Every other test either mocks at the ``respx`` transport layer or
    injects its own ``httpx.Client``, so nothing else exercises the
    ``verify=True`` argument. Assert on the resulting ``ssl.SSLContext``
    rather than on a stored flag, since httpx keeps no public record of
    what ``verify`` was passed.
    """
    with CachedHTTPClient(
        cache_dir=tmp_path / "cache", user_agent="meshprovision/test (+d0hanzibi+t@gmail.com)"
    ) as client:
        context = client._client._transport._pool._ssl_context

    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


@respx.mock
def test_caller_user_agent_header_is_ignored(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    client.get(URL, headers={"User-Agent": "evil/1.0", "X-Custom": "yes"})
    request = route.calls[0].request
    assert request.headers["user-agent"] == "meshprovision/test (+d0hanzibi+t@gmail.com)"
    assert request.headers["x-custom"] == "yes"


@respx.mock
def test_caller_user_agent_is_ignored_in_any_spelling(tmp_path: Path) -> None:
    """A lowercase caller header must not ride along beside ours (lorastats policy)."""
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    client = _make_client(tmp_path, now=[0.0])

    client.get(URL, headers={"user-agent": "evil/1.0"})

    request = route.calls[0].request
    assert request.headers.get_list("user-agent") == ["meshprovision/test (+d0hanzibi+t@gmail.com)"]


@respx.mock
def test_request_zero_ttl_is_accepted_and_always_refetches(tmp_path: Path) -> None:
    """``ttl=0`` is legal and means "always refetch, still write"."""
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)

    client.get(URL, ttl=0)
    assert route.call_count == 1

    now[0] += 1
    second = client.get(URL, ttl=0)
    assert second.from_cache is False
    assert route.call_count == 2
    assert client.stats.hits == 0
    assert client.stats.writes == 2


@respx.mock
def test_request_negative_ttl_raises(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={}))
    now = [0.0]
    client = _make_client(tmp_path, now=now)
    with pytest.raises(SettingsError):
        client.get(URL, ttl=-1)


@respx.mock
def test_write_interrupted_by_ctrl_c_leaves_no_temp_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An entry's temp can be ~17 MB; only OSError used to clean it up."""
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    client = _make_client(tmp_path, now=[0.0])

    def interrupted_replace(self: Path, target: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(Path, "replace", interrupted_replace)

    with pytest.raises(KeyboardInterrupt):
        client.get(URL)

    path = client.path_for_key(cache_key("GET", URL))
    assert list(path.parent.glob(f"{path.name}.tmp-*")) == []


@respx.mock
def test_next_write_of_an_entry_sweeps_its_stale_temps_only(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    client = _make_client(tmp_path, now=[0.0])
    path = client.path_for_key(cache_key("GET", URL))
    path.parent.mkdir(parents=True)
    stale = path.with_name(f"{path.name}.tmp-999-deadbeef")
    young = path.with_name(f"{path.name}.tmp-998-cafef00d")
    other_key = path.with_name(f"{'0' * 64}.json.tmp-999-deadbeef")
    two_hours_ago = time.time() - 2 * 60 * 60
    for temp in (stale, young, other_key):
        temp.write_bytes(b"killed mid-write")
    os.utime(stale, (two_hours_ago, two_hours_ago))
    os.utime(other_key, (two_hours_ago, two_hours_ago))

    client.get(URL)

    assert not stale.exists()
    assert young.exists()
    assert other_key.exists()
    assert path.exists()


# ---------------------------------------------------------------------------
# evict: dropping a response the caller rejected.
# ---------------------------------------------------------------------------


@respx.mock
def test_evict_drops_the_entry_so_the_next_get_is_a_miss(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, text="<html>maintenance</html>"))
    client = _make_client(tmp_path, now=[0.0])
    first = client.get(URL)

    client.evict(first.cache_key)
    second = client.get(URL)

    assert not first.from_cache
    assert not second.from_cache
    assert route.call_count == 2


def test_evict_of_a_missing_entry_is_a_silent_no_op(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client = _make_client(tmp_path, now=[0.0])

    with caplog.at_level("WARNING", logger=http_module.__name__):
        client.evict(cache_key("GET", URL, None))

    assert caplog.records == []


def test_evict_logs_and_never_raises_when_the_entry_cannot_be_removed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client = _make_client(tmp_path, now=[0.0])
    key = cache_key("GET", URL, None)
    client.path_for_key(key).mkdir(parents=True)  # unlink() of a directory fails

    with caplog.at_level("WARNING", logger=http_module.__name__):
        client.evict(key)

    assert "could not drop rejected cache entry" in caplog.text


# ---------------------------------------------------------------------------
# Accepted non-2xx statuses (lorastats.pl's per-node status endpoint).
# ---------------------------------------------------------------------------


@respx.mock
def test_an_accepted_404_is_returned_instead_of_raised(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(404, text="Not Found"))
    client = _make_client(tmp_path, now=[0.0])

    response = client.get(URL, accept_statuses={404})

    assert (response.status_code, response.content, response.from_cache) == (
        404,
        b"Not Found",
        False,
    )
    assert route.call_count == 1


@respx.mock
def test_an_accepted_500_is_neither_retried_nor_raised(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(500))
    client = _make_client(tmp_path, now=[0.0])

    assert client.get(URL, accept_statuses={404, 500}).status_code == 500
    assert (client.stats.network_requests, client.stats.retries) == (1, 0)


@respx.mock
def test_a_5xx_outside_the_accepted_statuses_is_still_retried(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(503))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError) as exc_info:
        client.get(URL, accept_statuses={404, 500})
    assert exc_info.value.status_code == 503
    assert client.stats.network_requests == DEFAULT_MAX_RETRIES + 1


@respx.mock
def test_a_4xx_outside_the_accepted_statuses_is_still_raised(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(403))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError) as exc_info:
        client.get(URL, accept_statuses={404, 500})
    assert exc_info.value.status_code == 403


@respx.mock
def test_an_accepted_status_is_cached_for_the_ttl(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(404))
    now = [1000.0]
    client = _make_client(tmp_path, now=now, ttl=60.0)

    client.get(URL, accept_statuses={404})
    now[0] += 60
    cached = client.get(URL, accept_statuses={404})
    assert (cached.status_code, cached.from_cache, route.call_count) == (404, True, 1)

    now[0] += 1
    assert client.get(URL, accept_statuses={404}).from_cache is False
    assert route.call_count == 2


@respx.mock
def test_a_cached_status_is_a_miss_for_a_call_that_does_not_accept_it(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(404))
    client = _make_client(tmp_path, now=[1000.0])
    client.get(URL, accept_statuses={404})

    with pytest.raises(HttpError):
        client.get(URL)
    assert route.call_count == 2


@respx.mock
def test_429_cannot_be_an_accepted_status(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(429))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(ValueError, match="429"):
        client.get(URL, accept_statuses={404, 429})
    assert route.call_count == 0


@respx.mock
def test_accepting_a_status_keeps_a_429_and_its_cool_down(tmp_path: Path) -> None:
    route = _rate_limited_then_ok("120")
    client = _make_client(tmp_path, now=[1000.0])

    with pytest.raises(RateLimitError):
        client.get(URL, accept_statuses={404, 500})
    with pytest.raises(RateLimitError):
        client.get(URL, accept_statuses={404, 500})
    assert route.call_count == 1


@respx.mock
def test_a_call_can_lower_the_response_size_cap(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, content=b"x" * 1001))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(ResponseTooLargeError, match="larger than 1000 bytes"):
        client.get(URL, max_bytes=1000)
    assert route.call_count == 1
    assert client.stats.writes == 0


@respx.mock
def test_a_body_at_a_calls_size_cap_is_accepted(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, content=b"x" * 1000))
    client = _make_client(tmp_path, now=[0.0])

    assert len(client.get(URL, max_bytes=1000).content) == 1000


@respx.mock
def test_a_call_cannot_raise_the_size_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_module, "MAX_RESPONSE_BYTES", 4096)
    respx.get(URL).mock(return_value=httpx.Response(200, content=b"x" * 4097))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError, match="larger than 4096 bytes"):
        client.get(URL, max_bytes=10**9)


_OVER_CAP = b"x" * 1001


@respx.mock
def test_a_429_with_an_over_cap_body_still_starts_and_stores_its_cool_down(
    tmp_path: Path,
) -> None:
    route = respx.get(URL).mock(
        return_value=httpx.Response(429, headers={"Retry-After": "600"}, content=_OVER_CAP)
    )
    client = _make_client(tmp_path, now=[1000.0])

    with pytest.raises(RateLimitError) as exc_info:
        client.get(URL, max_bytes=1000)
    assert exc_info.value.retry_after == pytest.approx(600.0)
    assert _rate_limit_file(tmp_path).is_file()
    with pytest.raises(RateLimitCoolingDownError):
        _make_client(tmp_path, now=[1100.0]).get(URL, max_bytes=1000)
    assert route.call_count == 1


@respx.mock
def test_a_5xx_with_an_over_cap_body_is_still_retried(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(503, content=_OVER_CAP))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError) as exc_info:
        client.get(URL, max_bytes=1000)
    assert not isinstance(exc_info.value, ResponseTooLargeError)
    assert exc_info.value.status_code == 503
    assert client.stats.network_requests == DEFAULT_MAX_RETRIES + 1


@respx.mock
def test_a_refused_status_with_an_over_cap_body_is_reported_by_its_status(
    tmp_path: Path,
) -> None:
    respx.get(URL).mock(return_value=httpx.Response(404, content=_OVER_CAP))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError) as exc_info:
        client.get(URL, max_bytes=1000)
    assert not isinstance(exc_info.value, ResponseTooLargeError)
    assert exc_info.value.status_code == 404


@respx.mock
def test_an_accepted_status_body_keeps_the_size_cap(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(404, content=_OVER_CAP))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(ResponseTooLargeError, match="larger than 1000 bytes"):
        client.get(URL, max_bytes=1000, accept_statuses={404})


# ---------------------------------------------------------------------------
# 429 cool-downs shared through the cache directory.
# ---------------------------------------------------------------------------


def _rate_limit_file(tmp_path: Path) -> Path:
    return tmp_path / "cache" / RATE_LIMIT_FILENAME


def _write_cooldowns(tmp_path: Path, document: object) -> None:
    path = _rate_limit_file(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document if isinstance(document, str) else json.dumps(document))


def _stored_hosts(tmp_path: Path) -> dict[str, float]:
    document = json.loads(_rate_limit_file(tmp_path).read_text())
    assert document["version"] == RATE_LIMIT_VERSION
    hosts: dict[str, float] = document["hosts"]
    return hosts


@respx.mock
def test_a_429_stops_every_client_sharing_the_cache_directory(tmp_path: Path) -> None:
    route = respx.get(URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "3600"}),
            httpx.Response(200, json={"a": 1}),
        ]
    )
    with pytest.raises(RateLimitError):
        _make_client(tmp_path, now=[1000.0]).get(URL)
    now = [1100.0]
    other_process = _make_client(tmp_path, now=now, force_refresh=True, ttl=0.0)

    with pytest.raises(RateLimitCoolingDownError) as exc_info:
        other_process.get(URL)

    assert route.call_count == 1
    assert other_process.stats.network_requests == 0
    assert exc_info.value.retry_after == pytest.approx(3500.0)
    assert _stored_hosts(tmp_path) == {"example.invalid": 4600.0}
    now[0] = 4600.0
    assert other_process.get(URL).json() == {"a": 1}
    assert route.call_count == 2


@respx.mock
def test_a_client_made_before_another_ones_429_is_refused_too(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(429, headers={"Retry-After": "60"}))
    watching = _make_client(tmp_path, now=[1000.0])
    with pytest.raises(RateLimitError):
        _make_client(tmp_path, now=[1000.0]).get(URL)

    with pytest.raises(RateLimitCoolingDownError):
        watching.get(URL)
    assert route.call_count == 1


@respx.mock
def test_the_cool_down_file_is_owner_only_and_replaced_whole(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(429))
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache").chmod(0o755)  # mkdir's mode is cut by the umask
    with pytest.raises(RateLimitError):
        _make_client(tmp_path, now=[1000.0]).get(URL)

    path = _rate_limit_file(tmp_path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o755
    assert list(path.parent.glob("*.tmp-*")) == []
    assert _stored_hosts(tmp_path) == {"example.invalid": 1600.0}


@pytest.mark.parametrize(
    "document",
    [
        "{not json",
        {"version": 1, "hosts": {"example.invalid": 5000.0}, "pad": "x" * 9000},
        {"version": 2, "hosts": {"example.invalid": 5000.0}},
        {"hosts": {"example.invalid": 5000.0}},
        {"version": 1, "hosts": [["example.invalid", 5000.0]]},
        {"version": 1, "hosts": {"example.invalid": True}},
        {"version": 1, "hosts": {"example.invalid": "5000"}},
        {"version": 1, "hosts": {"example.invalid": None}},
        '{"version": 1, "hosts": {"example.invalid": NaN}}',
        '{"version": 1, "hosts": {"example.invalid": 1e400}}',
        '{"version": 1, "hosts": {"example.invalid": 1' + "0" * 400 + "}}",
        {"version": 1, "hosts": {"example.invalid": 1000.0}},
        {"version": 1, "hosts": {"example.invalid": 1000.0 + 86_400 + 300.5}},
        [1, 2],
    ],
    ids=[
        "corrupt",
        "too-large",
        "version-2",
        "no-version",
        "hosts-not-a-dict",
        "bool",
        "str",
        "null",
        "nan",
        "inf",
        "huge-int",
        "ended",
        "past-a-day",
        "not-an-object",
    ],
)
@respx.mock
def test_an_unusable_cool_down_file_never_stops_a_request(tmp_path: Path, document: object) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    _write_cooldowns(tmp_path, document)

    assert _make_client(tmp_path, now=[1000.0]).get(URL).json() == {"a": 1}
    assert route.call_count == 1


@respx.mock
def test_a_stored_cool_down_up_to_a_day_and_the_skew_ahead_is_honoured(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    _write_cooldowns(tmp_path, {"version": 1, "hosts": {"example.invalid": 1000.0 + 86_700}})

    with pytest.raises(RateLimitCoolingDownError):
        _make_client(tmp_path, now=[1000.0]).get(URL)
    assert route.call_count == 0


def test_only_host_names_of_dns_length_are_read() -> None:
    hosts = {"a" * 253: 2000.0, "b" * 254: 2000.0, "": 2000.0}

    assert http_module._valid_cooldowns({"version": 1, "hosts": hosts}, 1000.0) == {
        "a" * 253: 2000.0
    }


@respx.mock
def test_a_cool_down_of_one_host_does_not_stop_another(tmp_path: Path) -> None:
    other = respx.get(_OTHER_HOST_URL).mock(return_value=httpx.Response(200, json={"b": 2}))
    _write_cooldowns(tmp_path, {"version": 1, "hosts": {"example.invalid": 5000.0}})

    assert _make_client(tmp_path, now=[1000.0]).get(_OTHER_HOST_URL).json() == {"b": 2}
    assert other.call_count == 1


@respx.mock
def test_a_429_keeps_the_other_hosts_drops_ended_ones_and_keeps_the_sixteen_last(
    tmp_path: Path,
) -> None:
    respx.get(URL).mock(return_value=httpx.Response(429, headers={"Retry-After": "60"}))
    hosts = {f"h{index}.invalid": 2000.0 + index for index in range(20)}
    _write_cooldowns(tmp_path, {"version": 1, "hosts": {**hosts, "ended.invalid": 999.0}})

    with pytest.raises(RateLimitError):
        _make_client(tmp_path, now=[1000.0]).get(URL)

    stored = _stored_hosts(tmp_path)
    assert len(stored) == 16
    assert "example.invalid" not in stored  # it ends before the others
    assert stored == {f"h{index}.invalid": 2000.0 + index for index in range(4, 20)}


@respx.mock
def test_a_429_is_stored_next_to_the_other_hosts_and_drops_the_ended_ones(
    tmp_path: Path,
) -> None:
    respx.get(URL).mock(return_value=httpx.Response(429, headers={"Retry-After": "60"}))
    hosts = {"kept.invalid": 5000.0, "ended.invalid": 999.0}
    _write_cooldowns(tmp_path, {"version": 1, "hosts": hosts})

    with pytest.raises(RateLimitError):
        _make_client(tmp_path, now=[1000.0]).get(URL)

    assert _stored_hosts(tmp_path) == {"kept.invalid": 5000.0, "example.invalid": 1060.0}


@respx.mock
def test_a_429_keeps_the_later_end_another_process_stored_meanwhile(tmp_path: Path) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        _write_cooldowns(tmp_path, {"version": 1, "hosts": {"example.invalid": 8000.0}})
        return httpx.Response(429, headers={"Retry-After": "60"})

    respx.get(URL).mock(side_effect=answer)
    with pytest.raises(RateLimitError):
        _make_client(tmp_path, now=[1000.0]).get(URL)

    assert _stored_hosts(tmp_path) == {"example.invalid": 8000.0}


@respx.mock
def test_the_cool_down_ending_last_wins_between_memory_and_file(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(429, headers={"Retry-After": "60"}))
    now = [1000.0]
    client = _make_client(tmp_path, now=now)
    with pytest.raises(RateLimitError):
        client.get(URL)
    _write_cooldowns(tmp_path, {"version": 1, "hosts": {"example.invalid": 5000.0}})
    now[0] = 1100.0

    with pytest.raises(RateLimitCoolingDownError) as from_file:
        client.get(URL)
    _rate_limit_file(tmp_path).unlink()
    now[0] = 1050.0
    with pytest.raises(RateLimitCoolingDownError) as from_memory:
        client.get(URL)

    _write_cooldowns(tmp_path, {"version": 1, "hosts": {"example.invalid": 1055.0}})
    with pytest.raises(RateLimitCoolingDownError) as memory_over_file:
        client.get(URL)

    assert route.call_count == 1
    assert from_file.value.retry_after == pytest.approx(3900.0)
    assert from_memory.value.retry_after == pytest.approx(10.0)
    assert memory_over_file.value.retry_after == pytest.approx(10.0)


@respx.mock
def test_a_cool_down_that_cannot_be_stored_still_applies_to_its_client(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(429))
    (tmp_path / "blocker").write_text("a file, not a directory")
    client = CachedHTTPClient(
        cache_dir=tmp_path / "blocker" / "cache",
        user_agent="meshprovision/test (+d0hanzibi+t@gmail.com)",
        clock=lambda: 1000.0,
    )
    with pytest.raises(RateLimitError):
        client.get(URL)

    with pytest.raises(RateLimitCoolingDownError):
        client.get(URL)
    assert route.call_count == 1


@respx.mock
def test_a_5xx_is_never_stored_as_a_cool_down(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(503))
    with pytest.raises(HttpError):
        _make_client(tmp_path, now=[1000.0], max_retries=0).get(URL)

    assert not _rate_limit_file(tmp_path).exists()


# ---------------------------------------------------------------------------
# store=False: answers used once are never written.
# ---------------------------------------------------------------------------


@respx.mock
def test_a_response_fetched_without_store_is_never_written(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    client = _make_client(tmp_path, now=[1000.0])

    response = client.get(URL, store=False)

    assert response.json() == {"a": 1}
    assert response.from_cache is False
    assert client.stats.writes == 0
    assert not client.path_for_key(response.cache_key).exists()
    assert [p for p in (tmp_path / "cache").rglob("*") if p.is_file()] == []
    assert client.get(URL).from_cache is False
    assert route.call_count == 2
    assert client.stats.writes == 1


@respx.mock
def test_a_request_without_store_is_never_written(tmp_path: Path) -> None:
    respx.post(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    client = _make_client(tmp_path, now=[1000.0])

    response = client.request("POST", URL, store=False)

    assert response.json() == {"a": 1}
    assert client.stats.writes == 0
    assert not client.path_for_key(response.cache_key).exists()
    client.request("POST", URL)
    assert client.stats.writes == 1
    assert client.path_for_key(response.cache_key).exists()


@respx.mock
def test_a_cache_root_it_creates_is_owner_only_even_without_store(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))

    _make_client(tmp_path, now=[1000.0]).get(URL, store=False)

    assert stat.S_IMODE((tmp_path / "cache").stat().st_mode) == 0o700


@respx.mock
def test_an_existing_private_cache_root_keeps_its_mode(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache").chmod(0o755)  # mkdir's mode is cut by the umask

    _make_client(tmp_path, now=[1000.0]).get(URL)

    assert stat.S_IMODE((tmp_path / "cache").stat().st_mode) == 0o755


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership")
@respx.mock
def test_a_cache_root_others_can_write_is_refused_before_any_request(tmp_path: Path) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    root = tmp_path / "cache"
    root.mkdir()
    root.chmod(0o757)

    with pytest.raises(SettingsError, match="Refusing to use the cache directory") as exc_info:
        _make_client(tmp_path, now=[1000.0]).get(URL)

    assert route.call_count == 0
    assert exc_info.value.hint is not None
    assert f"chmod go-w {root}" in exc_info.value.hint
    assert stat.S_IMODE(root.stat().st_mode) == 0o757


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership")
@respx.mock
def test_a_cache_root_owned_by_another_user_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    uid = tmp_path.stat().st_uid
    (tmp_path / "cache").mkdir(mode=0o700)
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)

    with pytest.raises(SettingsError, match="owned by another user"):
        _make_client(tmp_path, now=[1000.0]).get(URL)


def test_a_cache_root_that_is_a_file_is_not_refused_as_untrusted(tmp_path: Path) -> None:
    """rs67 T9: nothing can be planted under a file; a write reports it, not a trust refusal."""
    root = tmp_path / "cache"
    root.write_bytes(b"not a directory")
    root.chmod(0o666)

    http_module.check_cache_root(root)

    assert root.read_bytes() == b"not a directory"


def test_a_read_only_check_leaves_a_missing_cache_root_missing(tmp_path: Path) -> None:
    """rs88 D88-2: a caller that only reads does not create the root."""
    root = tmp_path / "missing" / "cache"

    http_module.check_cache_root(root, create=False)

    assert not (tmp_path / "missing").exists()


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership")
def test_a_read_only_check_still_refuses_a_root_others_can_write(tmp_path: Path) -> None:
    root = tmp_path / "cache"
    root.mkdir()
    root.chmod(0o757)

    with pytest.raises(SettingsError, match="Refusing to use the cache directory"):
        http_module.check_cache_root(root, create=False)


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership")
def test_a_read_only_check_follows_a_link_to_a_root_others_can_write(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o757)
    root = tmp_path / "cache"
    root.symlink_to(shared)

    with pytest.raises(SettingsError, match="Refusing to use the cache directory"):
        http_module.check_cache_root(root, create=False)


def test_a_read_only_check_of_a_dangling_link_is_not_refused(tmp_path: Path) -> None:
    root = tmp_path / "cache"
    root.symlink_to(tmp_path / "nowhere")

    http_module.check_cache_root(root, create=False)

    assert root.is_symlink()
    assert not (tmp_path / "nowhere").exists()


def test_a_body_gets_ten_minutes_to_arrive() -> None:
    """rs67 T12: the whole-body deadline the module docs promise."""
    assert http_module.BODY_READ_DEADLINE_SECONDS == 600.0


def _plant_fresh_entry_elsewhere(tmp_path: Path, client: CachedHTTPClient) -> Path:
    """Cache a response, move its entry out of the cache, and return where it went."""
    with respx.mock:
        respx.get(URL).mock(return_value=httpx.Response(200, json={"planted": True}))
        response = client.get(URL)
    path = client.path_for_key(response.cache_key)
    moved = tmp_path / "elsewhere.json"
    path.replace(moved)
    return moved


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="needs O_NOFOLLOW")
@respx.mock
def test_a_symlinked_cache_entry_is_a_miss(tmp_path: Path) -> None:
    client = _make_client(tmp_path, now=[1000.0])
    planted = _plant_fresh_entry_elsewhere(tmp_path, client)
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"real": True}))
    path = client.path_for_key(cache_key("GET", URL, None))
    path.symlink_to(planted)

    response = client.get(URL)

    assert route.call_count == 1
    assert response.from_cache is False
    assert json.loads(response.content) == {"real": True}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs mkfifo")
@respx.mock
def test_a_fifo_in_place_of_a_cache_entry_is_a_miss_without_blocking(tmp_path: Path) -> None:
    client = _make_client(tmp_path, now=[1000.0])
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"real": True}))
    path = client.path_for_key(cache_key("GET", URL, None))
    path.parent.mkdir(parents=True)
    os.mkfifo(path)
    responses: list[CachedResponse] = []
    # In a thread: a regression that blocks opening the FIFO fails the test
    # instead of hanging the run.
    worker = threading.Thread(target=lambda: responses.append(client.get(URL)), daemon=True)

    worker.start()
    worker.join(timeout=10)

    assert not worker.is_alive(), "reading the FIFO entry blocked"
    assert route.call_count == 1
    assert responses[0].from_cache is False


@respx.mock
def test_an_oversized_cache_entry_is_a_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _make_client(tmp_path, now=[1000.0])
    planted = _plant_fresh_entry_elsewhere(tmp_path, client)
    path = client.path_for_key(cache_key("GET", URL, None))
    planted.replace(path)
    monkeypatch.setattr(http_module, "_MAX_ENTRY_BYTES", path.stat().st_size - 1)
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"real": True}))

    response = client.get(URL)

    assert route.call_count == 1
    assert json.loads(response.content) == {"real": True}


def test_a_call_naming_no_cap_gets_the_default_and_none_exceeds_the_ceiling() -> None:
    assert http_module.DEFAULT_RESPONSE_BYTES == 64 * 1024 * 1024
    assert http_module.MAX_RESPONSE_BYTES == 128 * 1024 * 1024
    for method in (http_module.CachedHTTPClient.get, http_module.CachedHTTPClient.request):
        default = inspect.signature(method).parameters["max_bytes"].default
        assert default == http_module.DEFAULT_RESPONSE_BYTES


class _TrickledResponse:
    """A streamed response stand-in whose chunks arrive one clock tick apart."""

    def __init__(self, chunks: int, clock: list[float]) -> None:
        self.request = httpx.Request("GET", URL)
        self._chunks = chunks
        self._clock = clock

    def iter_bytes(self) -> Iterator[bytes]:
        for _ in range(self._chunks):
            self._clock[0] += 1.0
            yield b"x"


def test_a_body_still_arriving_after_the_deadline_is_refused() -> None:
    clock = [0.0]
    response = cast("httpx.Response", _TrickledResponse(5, clock))

    with pytest.raises(http_module._ResponseTooSlowError, match="longer than 3 s"):
        http_module._read_capped(response, 100, deadline=3.0, clock=lambda: clock[0])


def test_a_body_that_arrives_by_the_deadline_is_read() -> None:
    clock = [0.0]
    response = cast("httpx.Response", _TrickledResponse(3, clock))

    assert http_module._read_capped(response, 100, deadline=3.0, clock=lambda: clock[0]) == b"xxx"


@respx.mock
def test_a_body_too_slow_to_arrive_fails_once_without_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    monkeypatch.setattr(
        http_module,
        "_read_capped",
        functools.partial(http_module._read_capped, deadline=-1.0),
    )

    with pytest.raises(HttpError, match="took longer than -1 s to arrive"):
        _make_client(tmp_path, now=[1000.0]).get(URL)

    assert route.call_count == 1


def _real_entry(tmp_path: Path) -> Path:
    path = tmp_path / "entry.json"
    path.write_bytes(b"{}")
    return path


def test_an_entry_that_is_not_a_regular_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _real_entry(tmp_path)
    real_fstat = os.fstat

    def char_device_fstat(fd: int) -> os.stat_result:
        fields = list(real_fstat(fd))
        fields[stat.ST_MODE] = stat.S_IFCHR | 0o600
        return os.stat_result(fields)

    monkeypatch.setattr(os, "fstat", char_device_fstat)

    with pytest.raises(OSError, match="not a regular file"):
        http_module._read_entry_bytes(path)


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership")
def test_an_entry_owned_by_another_user_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _real_entry(tmp_path)
    uid = path.stat().st_uid
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)

    with pytest.raises(OSError, match="owned by another user"):
        http_module._read_entry_bytes(path)


@respx.mock
def test_an_entry_of_the_largest_answer_fits_the_entry_cap(tmp_path: Path) -> None:
    """Computed from a small entry's overhead, without a 128 MiB body."""
    body = b"x" * 3000
    respx.get(URL).mock(
        return_value=httpx.Response(
            200, content=body, headers={"Content-Type": "application/json", "ETag": '"a" * 40'}
        )
    )
    client = _make_client(tmp_path, now=[1000.0])
    response = client.get(URL)
    entry_size = client.path_for_key(response.cache_key).stat().st_size
    overhead = entry_size - len(base64.b64encode(body))

    largest = -(-http_module.MAX_RESPONSE_BYTES // 3) * 4 + overhead

    assert largest <= http_module._MAX_ENTRY_BYTES


@respx.mock
def test_only_a_size_refusal_is_a_response_too_large_error(tmp_path: Path) -> None:
    respx.get(URL).mock(side_effect=httpx.ConnectError("refused"))
    client = _make_client(tmp_path, now=[0.0], max_retries=0)

    with pytest.raises(HttpError) as excinfo:
        client.get(URL)

    assert not isinstance(excinfo.value, ResponseTooLargeError)


@respx.mock
def test_a_cache_entry_is_written_owner_only_under_any_umask(tmp_path: Path) -> None:
    """As every other file under the cache root."""
    respx.get(URL).mock(return_value=httpx.Response(200, json={"a": 1}))
    client = _make_client(tmp_path, now=[0.0])
    previous = os.umask(0)
    try:
        client.get(URL)
    finally:
        os.umask(previous)

    path = client.path_for_key(cache_key("GET", URL))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("status", "accept", "answers"),
    [(299, (), True), (300, (), False), (300, (300,), True), (199, (), False)],
)
def test_only_a_2xx_status_or_an_accepted_one_answers_from_the_cache(
    status: int, accept: tuple[int, ...], answers: bool
) -> None:
    assert http_module._answers(status, accept) is answers


@respx.mock
def test_a_live_300_without_a_location_is_an_unexpected_status(tmp_path: Path) -> None:
    respx.get(URL).mock(return_value=httpx.Response(300))
    client = _make_client(tmp_path, now=[0.0])

    with pytest.raises(HttpError, match="unexpected HTTP 300") as exc_info:
        client.get(URL)

    assert exc_info.value.status_code == 300
    assert list((tmp_path / "cache").rglob("*.json")) == []


@respx.mock
@pytest.mark.parametrize("encoding", ["gzip,", "gzip, ", ", gzip"])
def test_an_empty_item_in_content_encoding_is_not_a_second_encoding(
    tmp_path: Path, encoding: str
) -> None:
    body = gzip.compress(b'{"a": 1}')
    respx.get(URL).mock(
        return_value=httpx.Response(
            200, headers={"content-encoding": encoding}, stream=_RawByteStream(body)
        )
    )
    client = _make_client(tmp_path, now=[0.0])

    assert client.get(URL).json() == {"a": 1}
