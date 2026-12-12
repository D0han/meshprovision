"""Tests for meshprovision.db.header_diff."""

from __future__ import annotations

import base64

import pytest

from meshprovision.db.header_diff import describe_header_mismatch
from meshprovision.db.schema import SHEET_SPECS

pytestmark = pytest.mark.unit


def test_missing_trailing_columns_names_them_in_the_hint() -> None:
    message, hint = describe_header_mismatch(
        sheet="Nodes", found=("a", "b", "c"), expected=("a", "b", "c", "d", "e")
    )
    assert "Missing trailing column(s): ('d', 'e')" in hint
    assert "`mesh --db-path new.ods init --yes`" in hint
    assert "generate_example_db" not in hint
    assert "3 column(s) expected" not in message  # sanity: footer uses expected's count
    assert "5 column(s) expected, 3 found." in message


def test_empty_header_is_treated_as_all_columns_missing() -> None:
    message, hint = describe_header_mismatch(sheet="Nodes", found=(), expected=("a", "b", "c"))
    assert "Missing trailing column(s): ('a', 'b', 'c')" in hint
    assert "3 column(s) expected, 0 found." in message


def test_reordered_columns_are_recognized() -> None:
    _message, hint = describe_header_mismatch(
        sheet="Nodes", found=("b", "a", "c"), expected=("a", "b", "c")
    )
    assert "wrong order" in hint


def test_single_deleted_column_names_it_and_where_to_reinsert() -> None:
    message, hint = describe_header_mismatch(
        sheet="Nodes", found=("a", "c"), expected=("a", "b", "c")
    )
    assert "'b' looks deleted" in hint
    assert "B1" in hint
    assert "B1" in message
    assert "(no cell)" in message


def test_single_inserted_column_names_it_and_where() -> None:
    message, hint = describe_header_mismatch(
        sheet="Nodes", found=("a", "x", "b"), expected=("a", "b")
    )
    assert "'x'" in hint
    assert "looks inserted" in hint
    assert "B1" in hint
    assert "notes column" in hint
    assert "schema first" not in hint
    assert "(no column)" in message


def test_single_renamed_column_names_both_sides() -> None:
    message, hint = describe_header_mismatch(
        sheet="Nodes", found=("a", "z", "c"), expected=("a", "b", "c")
    )
    assert "B1" in hint
    assert "'b'" in hint
    assert "'z'" in hint
    assert "z" in message
    assert "b" in message


def test_unrecognized_shape_gets_generic_fallback_hint() -> None:
    _message, hint = describe_header_mismatch(
        sheet="Nodes", found=("z", "y", "c"), expected=("a", "b", "c")
    )
    assert "doesn't match any of the usual edit patterns" in hint


def test_multiple_separate_changes_also_get_the_generic_fallback_hint() -> None:
    """Two independent single-column changes are not one isolated edit.

    Distinct from the single-replace-of-size-two case above: this
    produces *two* non-equal opcodes, so the diagnosis never even
    reaches the deleted/inserted/renamed checks (each of which only
    looks at a lone opcode).
    """
    _message, hint = describe_header_mismatch(
        sheet="Nodes", found=("a", "x", "c", "y", "e"), expected=("a", "b", "c", "d", "e")
    )
    assert "doesn't match any of the usual edit patterns" in hint


def test_every_hint_ends_with_rollback_instructions() -> None:
    cases = [
        (("a", "b"), ("a", "b", "c")),
        ((), ("a",)),
        (("b", "a"), ("a", "b")),
        (("a", "c"), ("a", "b", "c")),
        (("a", "x", "b"), ("a", "b")),
        (("a", "z", "c"), ("a", "b", "c")),
        (("z", "y", "c"), ("a", "b", "c")),
    ]
    for found, expected in cases:
        _message, hint = describe_header_mismatch(sheet="Nodes", found=found, expected=expected)
        assert "mesh db backup --list" in hint
        assert "mesh db restore" in hint


def test_matching_columns_collapse_to_one_summary_line() -> None:
    message, _hint = describe_header_mismatch(
        sheet="Nodes",
        found=("a", "b", "z", "d"),
        expected=("a", "b", "c", "d"),
    )
    assert "A1-B1   (2 columns match)" in message
    assert "D1      (1 column matches)" in message


def test_long_cell_values_are_truncated_in_the_table() -> None:
    long_name = "x" * 200
    message, _hint = describe_header_mismatch(sheet="Nodes", found=(long_name,), expected=("a",))
    assert long_name not in message
    assert "…" in message
    # every rendered line stays well short of the raw 200-char value
    assert all(len(line) < 120 for line in message.splitlines())


def test_message_opens_with_sheet_name_and_row_reference() -> None:
    message, _hint = describe_header_mismatch(sheet="Keys", found=("a",), expected=("a", "b"))
    assert message.startswith("Keys sheet: the header row (row 1) does not match")


# ---------------------------------------------------------------------------
# rs78 S1: a data row in row 1 must not echo a secret column's value.
# ---------------------------------------------------------------------------

_PIN = "482913"
_KEY = base64.b64encode(bytes(range(7, 39))).decode()  # a 32-byte key's shape


@pytest.mark.parametrize(
    ("found", "expected", "secret"),
    [
        pytest.param(("a", _PIN, "c"), ("a", "ble_pin", "c"), _PIN, id="pin-renamed"),
        pytest.param(("a", _PIN, "b"), ("a", "b"), _PIN, id="pin-inserted"),
        pytest.param(("a", _KEY, "c"), ("a", "key_value", "c"), _KEY, id="key-renamed"),
        pytest.param(("a", _KEY, "b"), ("a", "b"), _KEY, id="key-inserted"),
        pytest.param(
            ("x", f"{_KEY},{_KEY[::-1]}", "y"),
            ("a", "unregistered_admin_keys", "c"),
            _KEY,
            id="key-list-generic",
        ),
        pytest.param(
            ("!a1b2c3d4", "node-1", "", _PIN, "2026-01-01"),
            ("node_id", "name", "notes", "ble_pin"),
            _PIN,
            id="shifted-data-row",
        ),
        pytest.param((f"{_PIN}.0", "b"), ("a", "b"), _PIN, id="pin-read-as-number"),
        pytest.param(("a", _KEY.lower()[:20]), ("a", "b"), _KEY.lower()[:20], id="hex-like"),
    ],
)
def test_a_cell_that_may_be_a_secret_is_never_echoed(
    found: tuple[str, ...], expected: tuple[str, ...], secret: str
) -> None:
    message, hint = describe_header_mismatch(sheet="Nodes", found=found, expected=expected)

    assert secret not in message
    assert secret not in hint
    assert "characters: may be a secret value)" in message + hint


def test_column_names_and_plain_text_are_still_shown() -> None:
    message, hint = describe_header_mismatch(
        sheet="Nodes",
        found=("a", "unregistered_admin_keys_x", "c"),
        expected=("a", "b", "c"),
    )
    assert "'unregistered_admin_keys_x'" in hint
    assert "unregistered_admin_keys_x" in message

    comment = "Note: check this column before the next meeting"
    message, hint = describe_header_mismatch(
        sheet="Nodes", found=("a", comment, "b"), expected=("a", "b")
    )
    assert repr(comment) in hint
    assert comment in message
    assert "hidden" not in message + hint


@pytest.mark.parametrize(
    "name", sorted({name for spec in SHEET_SPECS.values() for name in spec.column_names()})
)
def test_every_column_name_is_shown_wherever_it_sits(name: str) -> None:
    message, hint = describe_header_mismatch(
        sheet="Nodes", found=("a", name, "c"), expected=("a", "zz", "c")
    )
    assert "hidden" not in message + hint
    assert repr(name) in hint


@pytest.mark.parametrize(
    "cell",
    [
        "123 456",
        "123-456",
        "012 345",
        "1 2 3 4 5 6",
        "PIN: 48 29 13",
        "de ad be ef",
        "DE:AD:BE:EF:01",
    ],
)
def test_a_pin_or_key_bytes_written_apart_are_hidden_too(cell: str) -> None:
    """r78 check: the digit-run rule missed a spaced or dashed PIN and spaced hex bytes."""
    message, hint = describe_header_mismatch(
        sheet="Nodes", found=("a", cell, "c"), expected=("a", "b", "c")
    )

    assert cell not in message
    assert cell not in hint
    assert f"(hidden, {len(cell)} characters" in hint


@pytest.mark.parametrize("cell", ["Ble Pin", "ab cd ef", "Rack 12, row 3"])
def test_fewer_than_four_digits_or_hex_bytes_are_still_shown(cell: str) -> None:
    _message, hint = describe_header_mismatch(
        sheet="Nodes", found=("a", cell, "c"), expected=("a", "b", "c")
    )

    assert repr(cell) in hint


# Fewer than four digits each, so only the key-token rule can hide them.
_STD_KEY = "abcdEFGHijklMNOP+/qrstUVWXyzABcdEFghIJklMNo="  # pragma: allowlist secret
_SLASH_KEY = "abcdEFGHijklMNOP/qrstUVWX"  # pragma: allowlist secret
_PLUS_KEY = "abcdEFGHijklMNOP+qrstUVWX"  # pragma: allowlist secret
_URLSAFE_KEY = "abcdEFGHijklMNOP_qrstUVWX"  # pragma: allowlist secret
_DASH_KEY = "abcdEFGH-ijklMNOPqrstUVWX"  # pragma: allowlist secret
_OTHER_KEY = "zyxwVUTSrqpoNMLKjihgFEDC"  # pragma: allowlist secret


def _hint_for(cell: str) -> str:
    _message, hint = describe_header_mismatch(
        sheet="Keys", found=("a", cell, "c"), expected=("a", "b", "c")
    )
    return hint


@pytest.mark.parametrize(
    "cell",
    [
        pytest.param(_STD_KEY, id="standard-base64"),
        pytest.param(_SLASH_KEY, id="slash"),
        pytest.param(_PLUS_KEY, id="plus"),
        pytest.param(_URLSAFE_KEY, id="urlsafe-underscore"),
        pytest.param(_DASH_KEY, id="urlsafe-dash"),
        pytest.param(f"psk {_OTHER_KEY}", id="labelled"),
        pytest.param(f"key: {_OTHER_KEY}", id="labelled-colon"),
        pytest.param(f"{_OTHER_KEY},{_URLSAFE_KEY}", id="comma-list"),
        pytest.param(f"{_OTHER_KEY};{_URLSAFE_KEY}", id="semicolon-list"),
        pytest.param("abcdEFGHijklMNOP", id="sixteen-characters"),
        pytest.param("1234", id="four-digits"),
        pytest.param("12-34", id="four-digits-apart"),
        pytest.param("de.ad.be.ef", id="hex-bytes-dotted"),
        pytest.param("de-ad-be-ef", id="hex-bytes-dashed"),
    ],
)
def test_a_key_or_pin_without_four_digits_is_hidden_by_its_shape(cell: str) -> None:
    """r79 tests: every rule of the secret check on its own, with digits ruled out."""
    hint = _hint_for(cell)

    assert cell not in hint
    assert f"(hidden, {len(cell)} characters" in hint


@pytest.mark.parametrize("cell", ["abcdEFGHijklMNO", "123", "de.ad.be"])
def test_just_below_each_threshold_is_still_shown(cell: str) -> None:
    assert repr(cell) in _hint_for(cell)
