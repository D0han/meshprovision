"""Tests for meshprovision.db.ods."""

from __future__ import annotations

import errno
import io
import os
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from odf import load as odf_load
from odf import opendocument
from odf import table as odf_table
from odf.opendocument import OpenDocumentText
from odf.text import P

from meshprovision.crypto.keys import encode_key
from meshprovision.db import backups, ods, ods_read, ods_write, schema
from meshprovision.db.keys import KeyRecord
from meshprovision.db.known_good import KnownGoodProvenance, known_good_info, known_good_status
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyOrigin, ManagementMode
from meshprovision.errors import (
    AtomicWriteError,
    DbConcurrentModificationError,
    DbIntegrityError,
    DbReadError,
    DbValidationError,
    DuplicateNodeError,
    SchemaError,
)
from tests.conftest import new_database, rezip_ods
from tests.unit.conftest import (
    add_ods_sheet,
    append_ods_cells,
    edit_ods_cell,
    libreoffice_round_trip,
)

pytestmark = pytest.mark.unit


def _sample_records(keypair) -> tuple[NodeRecord, KeyRecord, KeyRecord]:
    node = NodeRecord(
        node_id="deadbe01",
        short_name="MT00",
        long_name="Meshtastic MT00",
        hw_model="RAK4631",
        main_chipset="nRF52840",
        firmware_type="vanilla",
        firmware_version="2.7.11",
        gps_lat=52.2297,
        gps_lon=21.0122,
        gps_alt=100,
        first_added_ts=datetime(2026, 1, 1, tzinfo=UTC),
        last_updated_ts=datetime(2026, 2, 1, tzinfo=UTC),
        authorized_admin_keys=(),
        notes="a note",
        role="CLIENT",
        region="EU_868",
        ble_pin="012345",
    )
    pub, priv = KeyRecord.for_keypair(
        "deadbe01", keypair, origin=KeyOrigin.CAPTURED, created_ts=datetime(2026, 1, 1, tzinfo=UTC)
    )
    return node, pub, priv


# ---------------------------------------------------------------------------
# Round-trip.
# ---------------------------------------------------------------------------


def test_round_trip_write_then_read(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    loaded = ods.load_database(path)
    assert loaded.warnings == ()
    assert len(loaded.nodes) == 1
    round_tripped_node = NodeRecord.from_row(loaded.nodes[0])
    assert round_tripped_node == node

    assert len(loaded.keys) == 2
    round_tripped_keys = {r["key_ref"]: KeyRecord.from_row(r) for r in loaded.keys}
    assert round_tripped_keys[pub.key_ref] == pub
    assert round_tripped_keys[priv.key_ref] == priv


@pytest.mark.parametrize("mode", [ManagementMode.TEMPLATE, ManagementMode.OBSERVED])
def test_round_trip_management_mode(tmp_path: Path, keypair, mode: ManagementMode) -> None:
    node, pub, priv = _sample_records(keypair)
    node = node.with_updates(management=mode)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    loaded = ods.load_database(path)
    assert loaded.warnings == ()
    round_tripped_node = NodeRecord.from_row(loaded.nodes[0])
    assert round_tripped_node == node
    assert round_tripped_node.management is mode


def test_round_trip_archived_at(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    archived_ts = datetime(2026, 3, 1, tzinfo=UTC)
    node = node.with_updates(archived_at=archived_ts)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    loaded = ods.load_database(path)
    assert loaded.warnings == ()
    round_tripped_node = NodeRecord.from_row(loaded.nodes[0])
    assert round_tripped_node == node
    assert round_tripped_node.archived_at == archived_ts
    assert round_tripped_node.is_archived is True


def test_round_trip_archived_at_empty_cell_is_not_archived(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    loaded = ods.load_database(path)
    round_tripped_node = NodeRecord.from_row(loaded.nodes[0])
    assert round_tripped_node.archived_at is None
    assert round_tripped_node.is_archived is False


def test_round_trip_unregistered_admin_keys(tmp_path: Path, keypair, keypair_factory) -> None:
    other = keypair_factory()
    unregistered = (encode_key(keypair.public), encode_key(other.public))
    node, pub, priv = _sample_records(keypair)
    node = node.with_updates(unregistered_admin_keys=unregistered)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    loaded = ods.load_database(path)
    assert loaded.warnings == ()
    round_tripped_node = NodeRecord.from_row(loaded.nodes[0])
    assert round_tripped_node == node
    assert round_tripped_node.unregistered_admin_key_materials() == (
        keypair.public,
        other.public,
    )


def test_sheet_spec_column_unknown_name_raises_schema_error() -> None:
    with pytest.raises(SchemaError):
        schema.NODES_SHEET_SPEC.column("not_a_real_column")


def test_sheet_spec_column_index_unknown_name_raises_schema_error() -> None:
    with pytest.raises(SchemaError):
        schema.NODES_SHEET_SPEC.column_index("not_a_real_column")


def test_recompute_key_ref_returns_empty_string_for_an_unknown_key_type() -> None:
    row = {"owner_node_id": "deadbe01", "key_type": "not_a_real_key_type"}
    assert schema._recompute_key_ref(row) == ""


def test_structural_assertions_formulas_validations_freeze(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    raw = ods_read.read_raw(path)
    assert raw.sheets["Nodes"].header == schema.NODES_SHEET_SPEC.column_names()
    assert raw.sheets["Keys"].header == schema.KEYS_SHEET_SPEC.column_names()

    nodes_row = raw.sheets["Nodes"].rows[0]
    for col in ("private_key_ref", "public_key_ref", "channel_psk_ref"):
        idx = schema.NODES_SHEET_SPEC.column_index(col)
        cell = nodes_row[idx]
        expected_formula = schema.formula_for(schema.NODES_SHEET_SPEC, col, 2)
        assert cell.formula == expected_formula
        source_values = {
            c.name: nodes_row[i].text for i, c in enumerate(schema.NODES_SHEET_SPEC.columns)
        }
        recomputed = schema.recompute_derived(schema.NODES_SHEET_SPEC, source_values)
        assert cell.text == recomputed[col]

    keys_row_idx = 0
    keys_row = raw.sheets["Keys"].rows[keys_row_idx]
    key_ref_idx = schema.KEYS_SHEET_SPEC.column_index("key_ref")
    assert "IF(" in (keys_row[key_ref_idx].formula or "")

    with zipfile.ZipFile(path) as zf:
        content = zf.read("content.xml").decode("utf-8")
        settings = zf.read("settings.xml").decode("utf-8")
        styles = zf.read("styles.xml").decode("utf-8")

    assert "table:content-validation" in content
    for name in ("mp_role", "mp_region", "mp_hw_model", "mp_firmware_type", "mp_key_type"):
        assert name in content
    assert "cell-content-is-in-list(" in content
    assert '"CLIENT"' in content

    assert "ooo:view-settings" in settings
    assert 'name="Nodes"' in settings
    assert 'name="Keys"' in settings
    assert "VerticalSplitMode" in settings and ">2<" in settings
    assert "VerticalSplitPosition" in settings and ">1<" in settings

    assert "MPTextFormat" in styles
    # MPText/MPHeader are deterministically emitted as common cell styles
    # (write_database's _add_common_styles adds them to doc.styles, i.e.
    # styles.xml); they also appear in content.xml, but only as references
    # by name (e.g. default-cell-style-name), not as the style definition.
    assert "MPText" in styles
    assert "MPHeader" in styles
    assert "default-cell-style-name" in content
    assert "MPText" in content


def test_both_cell_styles_force_text_through_the_text_data_style(tmp_path: Path) -> None:
    """Round 75 T8: without data-style-name a typed "0001" becomes the number 1."""
    path = tmp_path / "db.ods"
    ods_write.create_empty(path)

    with zipfile.ZipFile(path) as zf:
        styles = zf.read("styles.xml").decode("utf-8")

    for name in (ods_write.TEXT_CELL_STYLE_NAME, ods_write.HEADER_CELL_STYLE_NAME):
        start = styles.index(f'style:name="{name}"')
        tag = styles[styles.rindex("<", 0, start) : styles.index(">", start)]
        assert f'style:data-style-name="{ods_write.TEXT_DATA_STYLE_NAME}"' in tag, tag


# ---------------------------------------------------------------------------
# Operator hand-edit.
# ---------------------------------------------------------------------------


def test_operator_hand_edit_is_read_back_exactly(tmp_path: Path, keypair, request) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    edit_ods_cell(path, "Nodes", "notes", 2, "operator edited note")
    edit_ods_cell(path, "Nodes", "short_name", 2, "NEW1")

    loaded = ods.load_database(path)
    assert loaded.warnings == ()
    row = loaded.nodes[0]
    assert row["notes"] == "operator edited note"
    assert row["short_name"] == "NEW1"
    assert row["main_chipset"] == "nRF52840"


# ---------------------------------------------------------------------------
# Stale-cached-formula tests.
# ---------------------------------------------------------------------------


def test_stale_cached_formula_private_key_ref(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    edit_ods_cell(path, "Nodes", "private_key_ref", 2, "WRONG_ref")

    loaded = ods.load_database(path)
    assert len(loaded.warnings) == 1
    warning = loaded.warnings[0]
    assert warning.sheet == "Nodes"
    assert warning.cell == "Nodes.O2"
    assert warning.column == "private_key_ref"
    assert warning.cached == "WRONG_ref"
    assert warning.recomputed == "deadbe01_priv"
    msg = warning.message()
    assert "WRONG_ref" in msg
    assert "deadbe01_priv" in msg

    assert loaded.nodes[0]["private_key_ref"] == "deadbe01_priv"  # pragma: allowlist secret


def test_stale_cached_formula_keys_key_ref(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    edit_ods_cell(path, "Keys", "key_ref", 2, "totally_wrong_ref")

    loaded = ods.load_database(path)
    assert len(loaded.warnings) == 1
    assert loaded.warnings[0].sheet == "Keys"
    assert loaded.warnings[0].column == "key_ref"
    # Keys rows are sorted by key_ref (see meshprovision.db.sorting), so
    # look up by value rather than assuming a position.
    key_refs = {row["key_ref"] for row in loaded.keys}
    assert pub.key_ref in key_refs


def test_stale_cached_formula_main_chipset(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    edit_ods_cell(path, "Nodes", "main_chipset", 2, "bogus")

    loaded = ods.load_database(path)
    assert len(loaded.warnings) == 1
    assert loaded.warnings[0].column == "main_chipset"
    assert loaded.nodes[0]["main_chipset"] == "nRF52840"


# ---------------------------------------------------------------------------
# Type-coercion guard.
# ---------------------------------------------------------------------------


def test_hex_node_id_looking_like_scientific_notation_survives(tmp_path: Path, keypair) -> None:
    node = NodeRecord(node_id="12345e78")
    pub, priv = KeyRecord.for_keypair("12345e78", keypair, origin=KeyOrigin.CAPTURED)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    loaded = ods.load_database(path)
    assert loaded.nodes[0]["node_id"] == "12345e78"


def test_coerced_text_cell_warns_instead_of_raising(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    edit_ods_cell(path, "Nodes", "notes", 2, "1234", value_type="float")

    loaded = ods.load_database(path)
    assert len(loaded.warnings) == 1
    warning = loaded.warnings[0]
    assert warning.kind == "coerced_cell"
    assert warning.sheet == "Nodes"
    assert warning.column == "notes"
    assert "notes" in warning.message()
    assert loaded.nodes[0]["notes"] == "1234"


def test_coerced_identity_column_still_raises_db_validation_error(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "node_id", 2, "not-hex-zzz", value_type="float")

    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.sheet == "Nodes"
    assert exc_info.value.column == "node_id"


def test_blank_trailing_row_with_coerced_cell_produces_no_warnings(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    blank_row = {col.name: "" for col in schema.SHEET_SPECS["Nodes"].columns}
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path,
        nodes=[node.to_row(), blank_row],
        keys=[pub.to_row(), priv.to_row()],
        backup=False,
    )

    # Rows are always sorted (see meshprovision.db.sorting): blank_row's
    # empty long_name/short_name sorts before node's "Meshtastic MT00", so
    # it lands on physical row 2, not row 3.
    edit_ods_cell(path, "Nodes", "notes", 2, "", value_type="float")

    loaded = ods.load_database(path)
    assert loaded.warnings == ()
    assert len(loaded.nodes) == 1


# ---------------------------------------------------------------------------
# LibreOffice round trip.
#
# LibreOffice Calc is a documented, supported way to hand-edit the
# database (docs/database.md: "Run `mesh db verify` after every
# hand-edit"), so a plain "open, resize a column, save" must not corrupt
# or break the file. It does two things this project's own writer never
# does: drops
# a plain cell's cached ``office:string-value``, and -- on any cell
# carrying an ``office:annotation`` (every header cell has one, holding
# its column description) -- reorders that annotation ahead of the
# cell's own text and adds a ``<dc:date>`` child to it.
# ---------------------------------------------------------------------------


def test_libreoffice_saved_header_still_loads(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    before = ods.load_database(path)

    libreoffice_round_trip(path)

    after = ods.load_database(path)
    assert after.nodes == before.nodes
    assert after.keys == before.keys
    assert after.warnings == ()


def test_libreoffice_comment_on_data_cell_does_not_leak_into_its_value(
    tmp_path: Path, keypair
) -> None:
    """A comment an operator adds to a *data* cell must not corrupt that cell's value.

    Before the fix, ``_extract_cell``'s fallback path recursed into the
    whole cell -- comment included -- so this indistinguishable from the
    header bug on a data cell would silently prepend the comment text to
    the cell's value instead of erroring or warning.
    """
    from odf import office as odf_office
    from odf import opendocument
    from odf import table as odf_table
    from odf import text as odf_text

    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    doc = opendocument.load(str(path))
    nodes_table = next(
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Nodes"
    )
    notes_index = schema.NODES_SHEET_SPEC.column_index("notes")
    data_row = nodes_table.getElementsByType(odf_table.TableRow)[1]
    cell = data_row.getElementsByType(odf_table.TableCell)[notes_index]
    cell.removeAttribute("stringvalue")
    annotation = odf_office.Annotation()
    annotation.addElement(odf_text.P(text="operator comment, not data"))
    cell.insertBefore(annotation, cell.firstChild)
    with path.open("wb") as fh:
        doc.write(fh)

    loaded = ods.load_database(path)
    assert loaded.nodes[0]["notes"] == "a note"


def test_libreoffice_multi_paragraph_cell_reads_back_with_newline(tmp_path: Path, keypair) -> None:
    from odf import opendocument
    from odf import table as odf_table
    from odf import text as odf_text

    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    doc = opendocument.load(str(path))
    nodes_table = next(
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Nodes"
    )
    notes_index = schema.NODES_SHEET_SPEC.column_index("notes")
    data_row = nodes_table.getElementsByType(odf_table.TableRow)[1]
    cell = data_row.getElementsByType(odf_table.TableCell)[notes_index]
    cell.removeAttribute("stringvalue")
    for child in list(cell.childNodes):
        cell.removeChild(child)
    cell.addElement(odf_text.P(text="line one"))
    cell.addElement(odf_text.P(text="line two"))
    with path.open("wb") as fh:
        doc.write(fh)

    loaded = ods.load_database(path)
    assert loaded.nodes[0]["notes"] == "line one\nline two"


def test_string_value_fast_path_still_preferred_for_non_text_columns(
    tmp_path: Path, keypair
) -> None:
    """A non-``TEXT``-kind cell's cached ``office:string-value`` still wins.

    Guards against a regression that makes every cell take the slower
    paragraph-extraction path unconditionally -- which would be wrong
    for a formula-bearing column (it would read the formula's *cached
    result*, not its source text). ``role`` (``ColumnKind.ENUM``, no
    formula) stands in for "any non-``TEXT`` column" here; a genuine
    formula column (``key_ref``) can't be used for this because
    ``_apply_recompute`` unconditionally overwrites it regardless of
    which of the two representations ``_row_values`` picked, so it
    wouldn't actually exercise this preference either way.
    """
    from odf import opendocument
    from odf import table as odf_table
    from odf import text as odf_text

    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    doc = opendocument.load(str(path))
    nodes_table = next(
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Nodes"
    )
    role_index = schema.NODES_SHEET_SPEC.column_index("role")
    data_row = nodes_table.getElementsByType(odf_table.TableRow)[1]
    cell = data_row.getElementsByType(odf_table.TableCell)[role_index]
    cell.setAttribute("stringvalue", "CLIENT")
    for child in list(cell.childNodes):
        cell.removeChild(child)
    cell.addElement(odf_text.P(text="ROUTER"))
    with path.open("wb") as fh:
        doc.write(fh)

    loaded = ods.load_database(path)
    assert loaded.nodes[0]["role"] == "CLIENT"


def test_text_column_prefers_paragraph_text_over_cached_string_value(
    tmp_path: Path, keypair
) -> None:
    """Regression test for Round 35's db-sheets review, Finding 2.

    A ``TEXT``-kind column (never formula-bearing) must prefer the
    cell's own paragraph text over the cached ``office:string-value``:
    the latter silently loses a literal tab character to XML
    attribute-value normalization (turned into a space on the next
    parse), which the paragraph's own ``text:tab`` run does not suffer.
    """
    from odf import opendocument
    from odf import table as odf_table
    from odf import text as odf_text

    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    doc = opendocument.load(str(path))
    nodes_table = next(
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Nodes"
    )
    notes_index = schema.NODES_SHEET_SPEC.column_index("notes")
    data_row = nodes_table.getElementsByType(odf_table.TableRow)[1]
    cell = data_row.getElementsByType(odf_table.TableCell)[notes_index]
    cell.setAttribute("stringvalue", "line1\twith tab")
    for child in list(cell.childNodes):
        cell.removeChild(child)
    cell.addElement(odf_text.P(text="line1\twith tab"))
    with path.open("wb") as fh:
        doc.write(fh)

    # Sanity: confirm re-parsing the file with odfpy's own XML parser is
    # what loses the tab from the cached attribute (XML 1.0's mandatory
    # attribute-value normalization converts a literal, unescaped tab in
    # an attribute value to a space at parse time -- the raw file on disk
    # still holds the real tab byte; it is the next read that corrupts
    # it), confirming this is a real, parser-level hazard and not an
    # artifact of how the test constructed the file.
    reparsed = opendocument.load(str(path))
    reparsed_table = next(
        t
        for t in reparsed.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Nodes"
    )
    reparsed_cell = reparsed_table.getElementsByType(odf_table.TableRow)[1].getElementsByType(
        odf_table.TableCell
    )[notes_index]
    assert reparsed_cell.getAttribute("stringvalue") == "line1 with tab"  # normalized, corrupted

    loaded = ods.load_database(path)
    assert loaded.nodes[0]["notes"] == "line1\twith tab"


# ---------------------------------------------------------------------------
# Validation errors on load.
# ---------------------------------------------------------------------------


def _write_raw_row(
    tmp_path: Path, keypair, node_overrides: dict, key_overrides: dict | None = None
) -> Path:
    node = NodeRecord(node_id="deadbe01")
    row = node.to_row()
    row.update(node_overrides)
    pub, priv = KeyRecord.for_keypair("deadbe01", keypair, origin=KeyOrigin.CAPTURED)
    key_rows = [pub.to_row(), priv.to_row()]
    if key_overrides:
        key_rows[0].update(key_overrides)
    path = tmp_path / "db.ods"
    ods_write.write_database(path, nodes=[row], keys=key_rows, backup=False)
    return path


def test_invalid_role_raises_db_validation_error(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "role", 2, "NOT_A_ROLE")
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.sheet == "Nodes"
    assert exc_info.value.column == "role"


@pytest.mark.parametrize(
    ("column", "bad_value"),
    [("management", "BOGUS"), ("firmware_type", "BOGUS"), ("key_type", "BOGUS")],
)
def test_invalid_literal_allowed_enum_raises_db_validation_error(
    tmp_path: Path, keypair, column: str, bad_value: str
) -> None:
    """Reject an unrecognized value in a literal-``allowed``-set ENUM column.

    ``cell_validation._validate_enum``'s ``spec.allowed`` (non-``enum_table``)
    branch, used by ``management``/``firmware_type``/``key_type``, must
    reject an unrecognized value exactly like the ``enum_table`` branch
    already tested by ``test_invalid_role_raises_db_validation_error`` does.
    """
    path = _write_raw_row(tmp_path, keypair, {})
    sheet = "Keys" if column == "key_type" else "Nodes"
    edit_ods_cell(path, sheet, column, 2, bad_value)
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.sheet == sheet
    assert exc_info.value.column == column


def test_gps_lat_below_min_range_raises(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "gps_lat", 2, "-95")
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.column == "gps_lat"


def test_non_numeric_int_column_raises(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "gps_alt", 2, "not-a-number")
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.column == "gps_alt"


def test_load_reports_an_overlong_int_cell_as_a_validation_error(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "gps_alt", 2, "9" * 400)
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.column == "gps_alt"


def test_non_numeric_float_column_raises(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "gps_lat", 2, "not-a-number")
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.column == "gps_lat"


def test_non_finite_float_column_raises(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "gps_lat", 2, "nan")
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.column == "gps_lat"


def test_malformed_timestamp_raises(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "first_added_ts", 2, "not-a-date")
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.column == "first_added_ts"


def test_invalid_ref_inside_key_ref_list_raises(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "authorized_admin_keys", 2, "ADMIN1_pub;not a valid ref!")
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.column == "authorized_admin_keys"


def test_invalid_key_inside_unregistered_admin_keys_raises_without_leaking(
    tmp_path: Path, keypair
) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "unregistered_admin_keys", 2, "not-valid-base64!!!")
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.column == "unregistered_admin_keys"
    assert exc_info.value.value is None
    assert "not-valid-base64" not in str(exc_info.value)


def test_invalid_base64_key_value_raises_without_leaking(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Keys", "key_value", 2, "not-valid-base64!!!")
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.value is None
    assert "not-valid-base64" not in str(exc_info.value)


def test_five_digit_ble_pin_raises_without_value(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "ble_pin", 2, "12345")
    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.value is None


@pytest.mark.parametrize("column", ["key_ref", "owner_node_id", "key_type", "key_value"])
def test_missing_required_key_column_raises(tmp_path: Path, keypair, column: str) -> None:
    pub, priv = KeyRecord.for_keypair("deadbe01", keypair, origin=KeyOrigin.CAPTURED)
    row = pub.to_row()
    row[column] = ""
    node = NodeRecord(node_id="deadbe01")
    path = tmp_path / "db.ods"
    ods_write.write_database(path, nodes=[node.to_row()], keys=[row, priv.to_row()], backup=False)
    with pytest.raises(DbValidationError):
        ods.load_database(path)


def test_out_of_range_gps_lat_raises(tmp_path: Path, keypair) -> None:
    path = _write_raw_row(tmp_path, keypair, {})
    edit_ods_cell(path, "Nodes", "gps_lat", 2, "95")
    with pytest.raises(DbValidationError):
        ods.load_database(path)


# ---------------------------------------------------------------------------
# Structure errors.
# ---------------------------------------------------------------------------


def test_duplicate_node_id_raises(tmp_path: Path, keypair) -> None:
    node1 = NodeRecord(node_id="deadbe01", short_name="AAAA")
    node2 = NodeRecord(node_id="deadbe01", short_name="BBBB")
    path = tmp_path / "db.ods"
    ods_write.write_database(path, nodes=[node1.to_row(), node2.to_row()], keys=[], backup=False)
    with pytest.raises(DuplicateNodeError):
        ods.load_database(path)


def _set_row_repeat(path: Path, sheet: str, ods_row: int, repeat: int) -> None:
    """Hand-set ``table:number-rows-repeated`` on one physical row element.

    Simulates the layout LibreOffice writes for consecutive *identical*
    rows (for example a copy-pasted Nodes row): a single
    ``table:table-row`` element covering ``repeat`` logical rows, rather
    than ``repeat`` separate elements.

    Args:
        path: Path to the ``.ods`` file to edit in place.
        sheet: The sheet name.
        ods_row: 1-based *physical* row-element index, header counted as
            row 1 -- unaffected by any other row's repeat count, since
            this indexes ``getElementsByType(TableRow)`` directly.
        repeat: The ``table:number-rows-repeated`` count to set.
    """
    from odf import opendocument
    from odf import table as odf_table

    doc = opendocument.load(str(path))
    table_elem = next(
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == sheet
    )
    row_elems = table_elem.getElementsByType(odf_table.TableRow)
    row_elems[ods_row - 1].setAttribute("numberrowsrepeated", str(repeat))
    with path.open("wb") as fh:
        doc.write(fh)


def test_repeated_non_blank_row_triggers_duplicate_node_id_error(tmp_path: Path, keypair) -> None:
    """A single Nodes row element with ``numberrowsrepeated=2`` must expand to two rows.

    Regression test for Round 37 aspect 1 finding #4: `_read_sheet` used
    to force ``count = 1`` for any non-blank row regardless of its
    ``table:number-rows-repeated`` attribute, so a row LibreOffice wrote
    once but marked as covering two identical logical rows (the layout
    Calc produces for a copy-pasted row) silently collapsed to a single
    row on load -- the duplicate ``node_id`` never reached
    `_check_unique_node_ids`.

    CARE consequence (per the Round 37 consistency check): a file that
    loaded cleanly before this fix, because it happened to contain an
    identical duplicate row encoded this way, now fails to load with a
    `DuplicateNodeError`. That is the correct outcome -- consistent with
    how a non-identical duplicate row already behaves -- but is a
    behavior change worth calling out, and is called out in this
    fix's commit message.
    """
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    _set_row_repeat(path, "Nodes", ods_row=2, repeat=2)

    with pytest.raises(DuplicateNodeError):
        ods.load_database(path)


def test_repeated_non_blank_row_keeps_later_row_numbers_accurate(tmp_path: Path, keypair) -> None:
    """A repeated non-blank row must not misnumber a later row's validation error.

    Regression test for Round 37 aspect 1 finding #4: `_load_sheet_rows`
    increments its ``ods_row`` counter once per entry in
    ``SheetData.rows``, so under the old bug (repeated non-blank rows
    always collapsed to one entry) every row after a repeated row was
    reported ``repeat - 1`` rows too early. With row A's element marked
    ``numberrowsrepeated=3`` and row B invalid, the correct ODS row
    for B's error is ``first_data_row + 3`` (A occupies rows 2-4, B is
    row 5); the pre-fix behavior cited ``first_data_row + 1`` (row 3)
    instead.
    """
    node_a = NodeRecord(node_id="deadbe01", short_name="AAAA")
    node_b = NodeRecord(node_id="deadbe02", short_name="BBBB")
    path = tmp_path / "db.ods"
    ods_write.write_database(path, nodes=[node_a.to_row(), node_b.to_row()], keys=[], backup=False)

    edit_ods_cell(path, "Nodes", "role", 3, "NOT_A_ROLE")
    _set_row_repeat(path, "Nodes", ods_row=2, repeat=3)

    with pytest.raises(DbValidationError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.row == 5


def test_duplicate_key_ref_raises(tmp_path: Path, keypair) -> None:
    pub, _priv = KeyRecord.for_keypair("deadbe01", keypair, origin=KeyOrigin.CAPTURED)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path,
        nodes=[NodeRecord(node_id="deadbe01").to_row()],
        keys=[pub.to_row(), pub.to_row()],
        backup=False,
    )
    with pytest.raises(DbIntegrityError):
        ods.load_database(path)


def test_check_header_hint_names_missing_trailing_column(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    edit_ods_cell(path, "Nodes", "archived_at", 1, "")

    with pytest.raises(SchemaError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.hint is not None
    assert "archived_at" in exc_info.value.hint


def test_check_header_hint_names_renamed_column(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    edit_ods_cell(path, "Nodes", "role", 1, "not_a_real_column")

    with pytest.raises(SchemaError) as exc_info:
        ods.load_database(path)
    assert exc_info.value.hint is not None
    assert "role" in exc_info.value.hint
    assert "not_a_real_column" in exc_info.value.hint


def test_check_header_reports_both_sheets_when_both_are_mangled(tmp_path: Path, keypair) -> None:
    """A file with two broken headers is diagnosed in one run, not one-at-a-time."""
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    edit_ods_cell(path, "Nodes", "role", 1, "not_a_real_column")
    edit_ods_cell(path, "Keys", "key_type", 1, "also_not_real")

    with pytest.raises(SchemaError) as exc_info:
        ods.load_database(path)
    message = str(exc_info.value)
    assert "Nodes sheet" in message
    assert "Keys sheet" in message
    assert exc_info.value.hint is not None
    assert "Nodes:" in exc_info.value.hint
    assert "Keys:" in exc_info.value.hint


def _drop_trailing_keys_cells(path: Path) -> None:
    """Remove the last cell from every ``Keys`` sheet row, header included.

    Simulates a genuine pre-``origin``-column file: unlike
    :func:`tests.unit.conftest.edit_ods_cell`, which only blanks a
    cell's text, this removes the cell element entirely, so
    ``_row_values`` falls off the end of ``cells`` for every data row --
    exactly what an ``.ods`` written before the ``origin`` column existed
    looks like on disk.

    Args:
        path: Path to the ``.ods`` file to edit in place.
    """
    from odf import opendocument
    from odf import table as odf_table

    doc = opendocument.load(str(path))
    table_elem = next(
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Keys"
    )
    for row in table_elem.getElementsByType(odf_table.TableRow):
        cells = row.getElementsByType(odf_table.TableCell)
        if cells:
            row.removeChild(cells[-1])
    with path.open("wb") as fh:
        doc.write(fh)


def test_legacy_keys_sheet_without_origin_column_loads_with_origin_none(
    tmp_path: Path, keypair
) -> None:
    """A ``Keys`` sheet written before the ``origin`` column existed still loads.

    ``origin`` is the sheet's one ``legacy_optional`` column:
    ``_check_header`` tolerates a header missing it entirely (see
    :func:`~meshprovision.db.ods._tolerated_headers`), and a data row
    with no corresponding cell reads back as an empty string, which
    :meth:`~meshprovision.db.keys.KeyRecord.from_row` parses to
    ``origin=None`` -- "unknown," never guessed -- the same as any other
    row whose provenance was never recorded. The first save afterwards
    migrates the file: the writer always emits the full current header.
    """
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    _drop_trailing_keys_cells(path)

    db = ods.OdsDatabase(path)
    db.load()
    keys_rows = db.rows("Keys")
    assert len(keys_rows) == 2
    records = [KeyRecord.from_row(row) for row in keys_rows]
    assert all(record.origin is None for record in records)

    ods_write.write_database(path, nodes=db.rows("Nodes"), keys=db.rows("Keys"), backup=False)
    migrated = ods_read.read_raw(path)
    assert migrated.sheets["Keys"].header[-1] == "origin"


def test_check_headers_skips_a_sheet_missing_entirely() -> None:
    """``_check_headers`` tolerates a missing sheet rather than raising a bare ``KeyError``.

    Defensive: ``load_database`` always confirms both sheets are present
    before calling this, so the branch is unreachable through the public
    API today -- covered directly here so it stays correct if that
    ordering ever changes.
    """
    raw = ods_read.DatabaseData(
        path=Path("unused"),
        sheets={
            "Nodes": ods_read.SheetData(
                name="Nodes", header=schema.NODES_SHEET_SPEC.column_names(), rows=()
            )
        },
    )
    ods._check_headers(raw)  # Keys sheet absent entirely; must not raise.


def test_file_missing_keys_sheet_raises_schema_error(tmp_path: Path) -> None:
    from odf import opendocument as odf_opendocument
    from odf import table as odf_table

    doc = odf_opendocument.OpenDocumentSpreadsheet()
    doc.spreadsheet.addElement(odf_table.Table(name="Nodes"))
    path = tmp_path / "broken.ods"
    with path.open("wb") as fh:
        doc.write(fh)

    with pytest.raises(SchemaError):
        ods.load_database(path)


def test_read_raw_on_text_file_raises_schema_error(tmp_path: Path) -> None:
    path = tmp_path / "notods.txt"
    path.write_text("hello world")
    with pytest.raises(SchemaError):
        ods_read.read_raw(path)


# ---------------------------------------------------------------------------
# OdsDatabase session.
# ---------------------------------------------------------------------------


def test_ods_database_load_loaded_rows(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    db = ods.OdsDatabase(path)
    assert db.loaded is False
    db.load()
    assert db.loaded is True
    assert len(db.rows("Nodes")) == 1


def test_ods_database_rows_bogus_sheet_raises(tmp_path: Path) -> None:
    ods_write.create_empty(tmp_path / "db.ods")
    db = ods.OdsDatabase(tmp_path / "db.ods")
    with pytest.raises(SchemaError):
        db.rows("Bogus")


def test_ods_database_save_no_op_when_not_dirty(tmp_path: Path) -> None:
    path = tmp_path / "db.ods"
    db = new_database(path)
    mtime_before = path.stat().st_mtime_ns
    db.save()
    assert path.stat().st_mtime_ns == mtime_before


def test_ods_database_save_creates_one_timestamped_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A save also refreshes the known-good copy, so *.ods now yields two files.

    That second file is the single, stable known-good safety copy (see
    ``known_good.refresh_known_good``) -- distinguished here by its
    name never matching the timestamped-backup glob, not by count.
    """
    monkeypatch.chdir(tmp_path)
    path = Path("nodes_db.ods")
    db = new_database(path)
    db.replace("Nodes", [NodeRecord(node_id="deadbe01").to_row()])
    assert db.dirty() is True
    db.save()
    assert db.dirty() is False

    backups_dir = backups.backup_dir_for(path)
    assert backups_dir.is_dir()
    timestamped = list(backups_dir.glob(f"{path.stem}-*{path.suffix}"))
    assert len(timestamped) == 1

    known_good = known_good_info(path)
    assert known_good is not None
    assert known_good.path == backups_dir / f"{path.stem}.known-good{path.suffix}"


def test_ods_database_context_manager_unlocks_on_exit(tmp_path: Path) -> None:
    """`__enter__`/`__exit__` -- the documented context-manager protocol -- must actually work.

    No internal caller uses `OdsDatabase` as a context manager
    (`CliContext.open_database` builds its own wrapper for CLI-specific
    lock timing), but it's `__all__`-exported public API and was
    completely untested.
    """
    path = tmp_path / "db.ods"
    ods_write.create_empty(path)
    db = ods.OdsDatabase(path)
    db.lock()

    with db as entered:
        assert entered is db
        assert db._lock_cm is not None

    assert db._lock_cm is None


def test_ods_database_lock_is_idempotent(tmp_path: Path) -> None:
    """Calling `lock()` twice on the same instance must not raise or double-acquire."""
    path = tmp_path / "db.ods"
    ods_write.create_empty(path)
    db = ods.OdsDatabase(path)
    db.lock()
    db.lock()

    assert db._lock_cm is not None
    db.unlock()


# ---------------------------------------------------------------------------
# save() refuses a concurrent external edit (C38-1).
# ---------------------------------------------------------------------------


def test_ods_database_save_raises_on_concurrent_external_edit(tmp_path: Path) -> None:
    """A genuine external content change between `load()` and `save()` is refused.

    Simulates another process (e.g. LibreOffice, with the file open and
    saved) rewriting the database after this session's own `create()`
    (which loads it) but before this session's `save()`. The file on
    disk must be left exactly as the external writer left it -- not
    clobbered -- and no backup is taken, since the write never happens.
    """
    path = tmp_path / "db.ods"
    db = new_database(path)
    db.replace("Nodes", [NodeRecord(node_id="deadbe01").to_row()])

    external = ods_write.write_database(
        path, nodes=[NodeRecord(node_id="ffff0002").to_row()], keys=[], backup=False
    )

    with pytest.raises(DbConcurrentModificationError) as exc_info:
        db.save()

    assert path.read_bytes() == external.data
    assert exc_info.value.path == str(path)
    assert exc_info.value.hint is not None
    assert "LibreOffice" in exc_info.value.hint
    # No *timestamped* backup is taken -- the refused write never reaches
    # ods_write.write_database. The known-good safety copy a *load*
    # independently refreshes (see known_good.refresh_known_good) lives
    # under a different, non-timestamped name and is not what this
    # guards against -- list_backups only ever matches the former.
    assert backups.list_backups(path) == ()


def test_ods_database_save_raises_on_an_in_place_rewrite_keeping_the_inode(
    tmp_path: Path,
) -> None:
    """An editor that rewrites the file in place keeps its inode: that is still an edit.

    The inode alone cannot tell this apart from no change at all; the
    mtime and size (then the content hash) must.
    """
    path = tmp_path / "db.ods"
    db = new_database(path)
    db.replace("Nodes", [NodeRecord(node_id="deadbe01").to_row()])
    other = ods_write.write_database(
        tmp_path / "other.ods",
        nodes=[NodeRecord(node_id="ffff0002").to_row(), NodeRecord(node_id="ffff0003").to_row()],
        keys=[],
        backup=False,
    )
    inode = path.stat().st_ino

    path.write_bytes(other.data)

    assert path.stat().st_ino == inode
    with pytest.raises(DbConcurrentModificationError):
        db.save()
    assert path.read_bytes() == other.data


def test_ods_database_save_succeeds_after_a_touch_only_external_change(tmp_path: Path) -> None:
    """A bare `touch` (same content, new mtime) between `load()` and `save()` is not a conflict."""
    path = tmp_path / "db.ods"
    db = new_database(path)
    db.replace("Nodes", [NodeRecord(node_id="deadbe01").to_row()])

    stat_before = path.stat()
    os.utime(path, (stat_before.st_atime + 10, stat_before.st_mtime + 10))
    assert path.stat().st_mtime_ns != stat_before.st_mtime_ns

    db.save()

    assert db.dirty() is False
    loaded = ods.load_database(path)
    assert len(loaded.nodes) == 1
    assert loaded.nodes[0]["node_id"] == "deadbe01"


def test_ods_database_two_saves_in_one_session_both_succeed(tmp_path: Path) -> None:
    """A session calling `save()` twice must not have its own second save refused.

    Mirrors ``persist_result`` (``provisioning/persist.py``) followed by
    ``capture_proven_private_key``'s own ``db.db.save()``
    (``cli/provision.py``) -- a single session legitimately saves twice
    in one run, and the second save must not be a false-positive
    conflict against the first save's own write.
    """
    path = tmp_path / "db.ods"
    db = new_database(path)

    db.replace("Nodes", [NodeRecord(node_id="deadbe01").to_row()])
    db.save()
    assert db.dirty() is False

    db.replace(
        "Nodes",
        [NodeRecord(node_id="deadbe01").to_row(), NodeRecord(node_id="ffff0002").to_row()],
    )
    db.save()  # must not raise DbConcurrentModificationError

    loaded = ods.load_database(path)
    assert {row["node_id"] for row in loaded.nodes} == {"deadbe01", "ffff0002"}


def test_ods_database_save_succeeds_after_identical_content_replace_with_new_inode(
    tmp_path: Path,
) -> None:
    """A new inode with byte-identical content is not a conflict.

    Some external tools rewrite a file in place via their own
    temp-then-rename, landing a new inode (and a new mtime) at the same
    path without actually changing its bytes. That must not be mistaken
    for a genuine edit: the content hash still matches.
    """
    path = tmp_path / "db.ods"
    db = new_database(path)
    db.replace("Nodes", [NodeRecord(node_id="deadbe01").to_row()])

    original_bytes = path.read_bytes()
    replacement = path.with_name(f".{path.name}.replacement-tmp")
    replacement.write_bytes(original_bytes)
    replacement.replace(path)

    db.save()  # must not raise despite the new inode/mtime

    assert db.dirty() is False
    loaded = ods.load_database(path)
    assert len(loaded.nodes) == 1
    assert loaded.nodes[0]["node_id"] == "deadbe01"


# ---------------------------------------------------------------------------
# save() also refreshes the known-good copy (C38-2).
# ---------------------------------------------------------------------------


def test_ods_database_save_refreshes_known_good_copy(tmp_path: Path) -> None:
    """After `save()`, the known-good copy matches the just-saved bytes, verified.

    Regression for Round 38 Batch 23: `save()` used to leave the
    known-good copy untouched -- only `load_database`/`load()` refreshed
    it -- so it reflected whatever content the last *load* saw, not the
    content this `save()` just wrote.
    """
    path = tmp_path / "db.ods"
    db = new_database(path)
    db.replace("Nodes", [NodeRecord(node_id="deadbe01").to_row()])
    db.save()

    known_good = known_good_info(path)
    assert known_good is not None
    assert known_good.path.read_bytes() == path.read_bytes()

    status = known_good_status(path)
    assert status is not None
    assert status.provenance is KnownGoodProvenance.VERIFIED


@pytest.mark.parametrize(
    ("notes", "expected"),
    [
        ("a\rb", "a\nb"),
        ("a\r\nb", "a\nb"),
        ("a\x0bb", "a\ufffdb"),
        ("a\x00b", "a\ufffdb"),
        ("a\x7fb", "a\ufffdb"),
        ("a\ufffeb", "a\ufffdb"),
        ("a\U0001fffeb", "a\ufffdb"),
        ("a\tb\nc", "a\tb\nc"),
        ("a\x85b", "a\x85b"),
    ],
    ids=["cr", "crlf", "vt", "nul", "del", "u-fffe", "plane-1-nonchar", "tab-lf", "nel"],
)
def test_text_with_control_characters_saves_loadable_and_reads_back_stable(
    tmp_path: Path, notes: str, expected: str
) -> None:
    r"""A carriage return used to make save() write a content.xml no parser loads.

    odfpy writes ``\r`` as ``&#12;``; the value now reaches the file as
    ``\n``, and every character odfpy turns into U+FFFD is U+FFFD on both
    the write and the load side, so a second save and load change nothing.
    """
    path = tmp_path / "db.ods"
    db = new_database(path)
    db.replace("Nodes", [NodeRecord(node_id="00000001", short_name="S", notes=notes).to_row()])
    db.save()

    reloaded = ods.OdsDatabase(path)
    reloaded.load()
    assert reloaded.rows("Nodes")[0]["notes"] == expected
    assert known_good_info(path) is not None

    reloaded.replace("Nodes", reloaded.rows("Nodes"))
    reloaded.save()
    again = ods.OdsDatabase(path)
    again.load()
    assert again.rows("Nodes")[0]["notes"] == expected


def test_save_refuses_content_that_would_not_load_and_keeps_the_file(tmp_path: Path) -> None:
    """save() validates the serialized bytes before backing up or replacing anything."""
    path = tmp_path / "db.ods"
    db = new_database(path)
    db.replace("Nodes", [NodeRecord(node_id="deadbe01").to_row()])
    db.save()
    good = path.read_bytes()
    backups_before = backups.list_backups(path)
    duplicate = NodeRecord(node_id="deadbe01", short_name="X").to_row()
    db.replace("Nodes", [*db.rows("Nodes"), duplicate])

    with pytest.raises(AtomicWriteError, match="would not load back") as exc_info:
        db.save()

    assert isinstance(exc_info.value.__cause__, DuplicateNodeError)
    assert path.read_bytes() == good
    assert backups.list_backups(path) == backups_before


def test_ods_database_load_after_save_takes_known_good_fast_path(tmp_path: Path) -> None:
    """The load right after a `save()` finds the known-good copy already current.

    Since `save()` now refreshes the copy itself, the next `load()` --
    which independently refreshes it too -- has nothing left to do and
    takes `refresh_known_good`'s cheap stat-only fast path, leaving the
    copy's own mtime/inode untouched.
    """
    path = tmp_path / "db.ods"
    db = new_database(path)
    db.replace("Nodes", [NodeRecord(node_id="deadbe01").to_row()])
    db.save()

    known_good = known_good_info(path)
    assert known_good is not None
    known_good_ino = known_good.path.stat().st_ino
    known_good_mtime_ns = known_good.path.stat().st_mtime_ns

    ods.load_database(path)

    known_good_after = known_good_info(path)
    assert known_good_after is not None
    assert known_good_after.path.stat().st_ino == known_good_ino
    assert known_good_after.path.stat().st_mtime_ns == known_good_mtime_ns


def test_ods_database_save_succeeds_even_if_known_good_refresh_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `refresh_known_good` failure must never make `save()` itself fail.

    The write already landed on disk by the time the known-good refresh
    runs; a problem refreshing the safety copy (full disk, permissions)
    must not roll that back or propagate out of `save()`.
    `refresh_known_good` itself promises to never raise (it swallows
    ``OSError``/``AtomicWriteError`` internally), so this monkeypatches
    it to raise ``AtomicWriteError`` directly -- a defense-in-depth check
    of `save()`'s own catch, not a scenario `refresh_known_good` can
    actually produce.
    """
    path = tmp_path / "db.ods"
    db = new_database(path)
    db.replace("Nodes", [NodeRecord(node_id="deadbe01").to_row()])

    def raising_refresh(*args: Any, **kwargs: Any) -> None:
        raise AtomicWriteError("simulated known-good refresh failure", path=str(path))

    monkeypatch.setattr(ods, "refresh_known_good", raising_refresh)

    db.save()  # must not raise

    assert db.dirty() is False
    monkeypatch.undo()  # verifying via load_database() must not hit our fake raise too
    loaded = ods.load_database(path)
    assert len(loaded.nodes) == 1
    assert loaded.nodes[0]["node_id"] == "deadbe01"


def _blank_run_row_elements(encoding: str) -> list[Any]:
    """Build the odfpy ``table:table-row`` element(s) for one blank-run encoding.

    Args:
        encoding: One of the layouts a real Calc edit (or a hand-crafted
            file) can use to encode a run of blank rows -- either many
            separate row elements, or one element with a
            ``table:number-rows-repeated`` count.

    Returns:
        The row element(s) to splice into the sheet.
    """
    from odf import table as odf_table

    if encoding == "separate_65":
        return [odf_table.TableRow() for _ in range(ods_read.MAX_BLANK_ROWS + 1)]
    if encoding == "separate_64":
        return [odf_table.TableRow() for _ in range(ods_read.MAX_BLANK_ROWS)]
    if encoding == "single_64":
        return [odf_table.TableRow(numberrowsrepeated=ods_read.MAX_BLANK_ROWS)]
    if encoding == "single_65":
        return [odf_table.TableRow(numberrowsrepeated=ods_read.MAX_BLANK_ROWS + 1)]
    if encoding == "single_1024":
        return [odf_table.TableRow(numberrowsrepeated=ods_read.MAX_ROW_REPEAT)]
    if encoding == "single_2000":
        return [odf_table.TableRow(numberrowsrepeated=2000)]
    if encoding == "single_1048000":
        return [odf_table.TableRow(numberrowsrepeated=1048000)]
    if encoding == "separate_3_then_single_2000":
        return [odf_table.TableRow() for _ in range(3)] + [
            odf_table.TableRow(numberrowsrepeated=2000)
        ]
    raise ValueError(f"unknown blank-run encoding: {encoding!r}")


def _write_nodes_with_blank_run(
    path: Path,
    *,
    node: NodeRecord,
    trailing_node: NodeRecord | None,
    pub: KeyRecord,
    priv: KeyRecord,
    encoding: str,
) -> None:
    """Write a ``Nodes`` sheet shaped: one real row, a blank run, an optional real row below.

    ``write_database`` always sorts rows on write (see
    ``meshprovision.db.sorting``), so this places ``node``'s row and, if
    given, ``trailing_node``'s row via the normal writer first --
    ``trailing_node``'s ``node_id`` sorts after ``node``'s, so the write
    order matches the on-disk order -- then splices the blank run
    directly via odfpy between them (or after ``node``'s row, when there
    is no trailing row), the same technique real hand-editing or a
    LibreOffice save can produce.

    Args:
        path: Path to write the ``.ods`` file to.
        node: The row that stays above the blank run.
        trailing_node: The row that stays below the blank run, or
            ``None`` for no real data below it.
        pub: The node's public :class:`KeyRecord`.
        priv: The node's private :class:`KeyRecord`.
        encoding: See :func:`_blank_run_row_elements`.
    """
    from odf import opendocument
    from odf import table as odf_table

    nodes = [node.to_row()]
    if trailing_node is not None:
        nodes.append(trailing_node.to_row())
    ods_write.write_database(path, nodes=nodes, keys=[pub.to_row(), priv.to_row()], backup=False)

    doc = opendocument.load(str(path))
    nodes_table = next(
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Nodes"
    )
    row_elems = nodes_table.getElementsByType(odf_table.TableRow)
    insert_before = row_elems[2] if trailing_node is not None else None
    for blank_row in _blank_run_row_elements(encoding):
        if insert_before is not None:
            nodes_table.insertBefore(blank_row, insert_before)
        else:
            nodes_table.addElement(blank_row)
    with path.open("wb") as fh:
        doc.write(fh)


@pytest.mark.parametrize("data_below", [True, False])
@pytest.mark.parametrize(
    "encoding", ["separate_65", "single_65", "single_1024", "single_2000", "single_1048000"]
)
def test_read_raw_blank_run_layouts(
    tmp_path: Path, keypair, encoding: str, data_below: bool
) -> None:
    """A blank-row run longer than MAX_BLANK_ROWS must never silently drop real data below it.

    Regression test for Round 37 aspect 1 finding #3: a blank run
    encoded as a *single* ``table:table-row`` element whose
    ``table:number-rows-repeated`` exceeds :data:`ods_read.MAX_ROW_REPEAT`
    (the giant-trailing-filler heuristic) used to ``break`` out of
    ``_read_sheet`` immediately, without ever checking whether real data
    still followed -- unlike the accumulation path
    (``consecutive_blank > MAX_BLANK_ROWS``), which always ran that
    check. Any ordinary Calc edit that leaves such a gap (typing or
    pasting far below the existing data) silently truncated everything
    below it on load, and the next save then permanently deleted those
    rows, private keys included.

    This matrix covers every layout Calc can produce for a blank-row
    gap -- many separate row elements, and a single repeated element at
    a range of counts spanning both sides of ``MAX_ROW_REPEAT`` up to
    LibreOffice's own real trailing-filler count -- crossed with whether
    real data follows the gap. Replaces the narrower Round 35 regression
    tests for the accumulation path, which this matrix's
    ``separate_65``/``single_65`` ids subsume.
    """
    node, pub, priv = _sample_records(keypair)
    trailing_node = node.with_updates(node_id="ffff0002") if data_below else None
    path = tmp_path / "db.ods"
    _write_nodes_with_blank_run(
        path, node=node, trailing_node=trailing_node, pub=pub, priv=priv, encoding=encoding
    )

    if data_below:
        with pytest.raises(DbIntegrityError, match="Nodes sheet has a run of more than"):
            ods_read.read_raw(path)
        return

    raw = ods_read.read_raw(path)
    node_id_idx = schema.NODES_SHEET_SPEC.column_index("node_id")
    assert raw.sheets["Nodes"].rows[0][node_id_idx].text == node.node_id


@pytest.mark.parametrize(
    "encoding",
    [
        "separate_65",
        "single_65",
        "single_1024",
        "single_2000",
        "separate_3_then_single_2000",
    ],
)
def test_read_raw_blank_run_error_names_the_row_where_the_gap_starts(
    tmp_path: Path, keypair, encoding: str
) -> None:
    """The gap error points at the first blank row (row 3), not MAX_BLANK_ROWS rows past it."""
    node, pub, priv = _sample_records(keypair)
    trailing_node = node.with_updates(node_id="ffff0002")
    path = tmp_path / "db.ods"
    _write_nodes_with_blank_run(
        path, node=node, trailing_node=trailing_node, pub=pub, priv=priv, encoding=encoding
    )

    with pytest.raises(DbIntegrityError, match="blank rows starting at row 3,") as excinfo:
        ods_read.read_raw(path)

    assert excinfo.value.cell == "Nodes.A3"


def test_read_raw_blank_run_error_names_the_start_of_the_long_gap_not_an_earlier_short_one(
    tmp_path: Path, keypair
) -> None:
    """A short blank run that real data ended does not move the start of the next gap."""
    from odf import opendocument
    from odf import table as odf_table

    node, pub, priv = _sample_records(keypair)
    middle = node.with_updates(node_id="ffff0002")
    last = node.with_updates(node_id="ffff0003")
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path,
        nodes=[node.to_row(), middle.to_row(), last.to_row()],
        keys=[pub.to_row(), priv.to_row()],
        backup=False,
    )
    doc = opendocument.load(str(path))
    nodes_table = next(
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Nodes"
    )
    row_elems = nodes_table.getElementsByType(odf_table.TableRow)
    for _ in range(3):  # rows 3-5, then middle at row 6
        nodes_table.insertBefore(odf_table.TableRow(), row_elems[2])
    for _ in range(ods_read.MAX_BLANK_ROWS + 1):  # from row 7, then last
        nodes_table.insertBefore(odf_table.TableRow(), row_elems[3])
    with path.open("wb") as fh:
        doc.write(fh)

    with pytest.raises(DbIntegrityError) as excinfo:
        ods_read.read_raw(path)

    assert excinfo.value.cell == "Nodes.A7"


@pytest.mark.parametrize("encoding", ["separate_64", "single_64"])
def test_read_raw_blank_run_at_exactly_max_blank_rows_reads_cleanly(
    tmp_path: Path, keypair, encoding: str
) -> None:
    """A blank run of exactly MAX_BLANK_ROWS, with data below, must not raise.

    Boundary control for the matrix above: the accumulation guard is
    ``consecutive_blank > MAX_BLANK_ROWS``, so a run of exactly
    ``MAX_BLANK_ROWS`` rows must stay tolerated (threshold is ``>``, not
    ``>=``) and both real rows must still be read.
    """
    node, pub, priv = _sample_records(keypair)
    trailing_node = node.with_updates(node_id="ffff0002")
    path = tmp_path / "db.ods"
    _write_nodes_with_blank_run(
        path, node=node, trailing_node=trailing_node, pub=pub, priv=priv, encoding=encoding
    )

    raw = ods_read.read_raw(path)

    node_id_idx = schema.NODES_SHEET_SPEC.column_index("node_id")
    assert raw.sheets["Nodes"].rows[0][node_id_idx].text == node.node_id
    assert raw.sheets["Nodes"].rows[-1][node_id_idx].text == trailing_node.node_id


def _row(*texts: str, repeat: int = 1) -> Any:
    """Build an in-memory ``table:table-row`` with one text cell per entry of ``texts``.

    Args:
        *texts: Each cell's paragraph text, in column order.
        repeat: The row's ``table:number-rows-repeated`` count.

    Returns:
        The odfpy ``TableRow`` element.
    """
    from odf import table as odf_table

    row = odf_table.TableRow(numberrowsrepeated=repeat) if repeat > 1 else odf_table.TableRow()
    for text in texts:
        cell = odf_table.TableCell()
        cell.addElement(P(text=text))
        row.addElement(cell)
    return row


def _read_nodes_sheet(*rows: Any) -> ods_read.SheetData:
    """Read a ``Nodes`` table built in memory from a ``node_id`` header row plus ``rows``."""
    from odf import table as odf_table

    table_elem = odf_table.Table(name="Nodes")
    table_elem.addElement(_row("node_id"))
    for row in rows:
        table_elem.addElement(row)
    return ods_read._read_sheet("Nodes", table_elem)


def test_blank_runs_separated_by_data_do_not_add_up_to_a_gap() -> None:
    half = ods_read.MAX_BLANK_ROWS // 2 + 1

    sheet = _read_nodes_sheet(
        _row("a"), _row("", repeat=half), _row("b"), _row("", repeat=half), _row("c")
    )

    assert [cells[0].text for cells in sheet.rows if cells[0].text] == ["a", "b", "c"]


def test_a_whitespace_only_row_counts_as_blank() -> None:
    sheet = _read_nodes_sheet(_row("a"), _row("   ", repeat=ods_read.MAX_BLANK_ROWS + 1))

    assert len(sheet.rows) == 1 + ods_read.MAX_BLANK_ROWS


def test_a_whitespace_only_row_below_a_long_blank_run_is_not_data_below_it() -> None:
    sheet = _read_nodes_sheet(_row("a"), _row("", repeat=ods_read.MAX_BLANK_ROWS + 1), _row("   "))

    assert len(sheet.rows) == 1 + ods_read.MAX_BLANK_ROWS


@pytest.mark.parametrize("covered", [False, True], ids=["table_cell", "covered_cell"])
def test_a_huge_column_repeat_is_capped_at_max_columns(covered: bool) -> None:
    """A tiny file must not expand one repeated cell into an unbounded row.

    100_000 rather than a realistic attack count keeps an uncapped
    mutant's failure fast.
    """
    from odf import table as odf_table

    cell_type = odf_table.CoveredTableCell if covered else odf_table.TableCell
    row = odf_table.TableRow()
    row.addElement(cell_type(numbercolumnsrepeated=100_000))

    assert len(ods_read._read_row_cells(row)) == ods_read.MAX_COLUMNS


# ---------------------------------------------------------------------------
# Known-good refresh is built from the validated bytes, not a later read.
# ---------------------------------------------------------------------------


def test_load_database_known_good_reflects_validated_bytes_not_a_later_write(
    tmp_path: Path, keypair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for Round 37 aspect 3 Batch 2.

    ``load_database`` used to call ``refresh_known_good(path)`` *after*
    validation succeeded, which re-opened ``path`` from disk a second
    time. No lock is held during a read-only load, so a write landing in
    that window -- for example a concurrent ``db restore``, which writes
    first and validates second by design -- could publish unvalidated
    bytes as the "known-good" safety copy. Reading the file exactly once
    (``ods_read.read_db_file``) and threading those bytes through both
    validation and the refresh closes the window. This monkeypatches the
    last integrity check to race such a write in immediately behind it.
    """
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    validated_bytes = path.read_bytes()

    real_check = ods._check_unique_key_refs

    def racing_check(keys: Any) -> None:
        real_check(keys)
        racer_tmp = path.with_name(f".{path.name}.racer-tmp")
        racer_tmp.write_bytes(b"not an ods")
        racer_tmp.replace(path)

    monkeypatch.setattr(ods, "_check_unique_key_refs", racing_check)

    loaded = ods.load_database(path)
    assert len(loaded.nodes) == 1  # read from the pre-race bytes, not the racer's

    known_good = known_good_info(path)
    assert known_good is not None
    assert known_good.path.read_bytes() == validated_bytes
    assert known_good.path.stat().st_mode & 0o777 == 0o600
    assert list(known_good.path.parent.glob(".*known-good*.tmp-*")) == []

    # The known-good copy is itself a valid, loadable database.
    ods.load_database(known_good.path)

    status = known_good_status(path)
    assert status is not None
    assert status.provenance is KnownGoodProvenance.VERIFIED


def test_load_database_known_good_fast_path_leaves_an_unchanged_copy_untouched(
    tmp_path: Path, keypair
) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )

    ods.load_database(path)
    first = known_good_info(path)
    assert first is not None
    first_ino = first.path.stat().st_ino

    ods.load_database(path)
    second = known_good_info(path)

    assert second is not None
    assert second.path.stat().st_ino == first_ino
    assert second.path.stat().st_mtime_ns == path.stat().st_mtime_ns


def test_load_database_stale_reader_does_not_revert_known_good_after_concurrent_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for Round 39 aspect 3 (C39-1).

    A read-only ``load_database`` takes no lock. If a locked
    load-modify-save lands while it is still validating the old bytes,
    the save refreshes the known-good copy first; the stale reader's own
    refresh, running afterwards, used to put the copy back to the
    pre-save version, so ``mesh db restore --known-good`` would then
    silently drop the save. The writer is run synchronously from inside
    the reader's last integrity check, so the interleaving is exact
    without threads or sleeps.
    """
    path = tmp_path / "db.ods"
    with new_database(path) as db:
        db.replace("Nodes", [NodeRecord(node_id="deadbe01").to_row()])
        db.save()

    real_check = ods._check_unique_key_refs
    writer_ran = False

    def writer_lands_mid_validation(keys: Any) -> None:
        nonlocal writer_ran
        real_check(keys)
        if writer_ran:
            return
        writer_ran = True
        with ods.OdsDatabase(path) as writer:
            writer.lock()
            writer.load()
            writer.replace(
                "Nodes", [*writer.rows("Nodes"), NodeRecord(node_id="deadbe02").to_row()]
            )
            writer.save()

    monkeypatch.setattr(ods, "_check_unique_key_refs", writer_lands_mid_validation)

    stale = ods.load_database(path)

    assert writer_ran
    assert len(stale.nodes) == 1  # the reader really did validate the pre-save bytes
    known_good = known_good_info(path)
    assert known_good is not None
    assert known_good.path.read_bytes() == path.read_bytes()
    assert len(ods.load_database(known_good.path).nodes) == 2
    status = known_good_status(path)
    assert status is not None
    assert status.provenance is KnownGoodProvenance.VERIFIED


def test_load_database_unreadable_file_raises_db_read_error(tmp_path: Path, keypair) -> None:
    if os.getuid() == 0:
        pytest.skip("root bypasses file permission checks")
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    path.chmod(0o000)
    try:
        with pytest.raises(DbReadError, match="Could not read") as exc_info:
            ods.load_database(path)
    finally:
        path.chmod(0o644)
    assert "not a readable ODF spreadsheet" not in str(exc_info.value)
    assert exc_info.value.hint is not None
    assert "permissions" in exc_info.value.hint


# ---------------------------------------------------------------------------
# A file damaged outside meshprovision: odfpy prints some parse failures and
# swallows them, so read_raw checks the file itself first.
# ---------------------------------------------------------------------------

_MANIFEST = "META-INF/manifest.xml"


def _cut_in_key_value(parts: dict[str, bytes], secret: bytes) -> dict[str, bytes | None]:
    content = parts["content.xml"]
    return {"content.xml": content[: content.index(secret) + len(secret) // 2]}


def _cut_after_keys_header(parts: dict[str, bytes], secret: bytes) -> dict[str, bytes | None]:
    content = parts["content.xml"]
    keys_sheet = content.index(b'table:name="Keys"')
    end = content.index(b"</table:table-row>", keys_sheet) + len(b"</table:table-row>")
    return {"content.xml": content[:end]}


def _halve(part: str) -> Callable[[dict[str, bytes], bytes], dict[str, bytes | None]]:
    def change(parts: dict[str, bytes], secret: bytes) -> dict[str, bytes | None]:
        return {part: parts[part][: len(parts[part]) // 2]}

    return change


def _unbound_prefix(parts: dict[str, bytes], secret: bytes) -> dict[str, bytes | None]:
    # Well-formed XML, but `foo:` is never declared: only a namespace-aware
    # parse fails. The preflight parses with namespaces on (to find text:s
    # under any prefix), so it is refused there, before odfpy prints.
    content = parts["content.xml"]
    keys_sheet = content.index(b'table:name="Keys"')
    row = content.index(b"<table:table-row", keys_sheet)
    return {"content.xml": content[:row] + b"<foo:bar/>" + content[row:]}


def _entity_declaration(parts: dict[str, bytes], secret: bytes) -> dict[str, bytes | None]:
    content = parts["content.xml"]
    root = content.index(b"<office:document-content")
    doctype = b'<!DOCTYPE office:document-content [<!ENTITY e "boom">]>'
    return {"content.xml": content[:root] + doctype + content[root:]}


def _no_content_member(parts: dict[str, bytes], secret: bytes) -> dict[str, bytes | None]:
    return {"content.xml": None}


def _content_not_in_manifest(parts: dict[str, bytes], secret: bytes) -> dict[str, bytes | None]:
    entry = (
        b'<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
    )
    assert entry in parts[_MANIFEST]
    return {_MANIFEST: parts[_MANIFEST].replace(entry, b"")}


def _encrypted(parts: dict[str, bytes], secret: bytes) -> dict[str, bytes | None]:
    # The manifest shape LibreOffice writes for "Save with password".
    entry = (
        b'<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
    )
    encrypted_entry = (
        b'<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml">'
        b'<manifest:encryption-data manifest:checksum-type="SHA1/1K" manifest:checksum="AAAA">'
        b'<manifest:algorithm manifest:algorithm-name="Blowfish CFB" '
        b'manifest:initialisation-vector="AAAA"/></manifest:encryption-data>'
        b"</manifest:file-entry>"
    )
    return {_MANIFEST: parts[_MANIFEST].replace(entry, encrypted_entry)}


def _nested_too_deep(parts: dict[str, bytes], _secret: bytes) -> dict[str, bytes | None]:
    depth = ods_read.MAX_XML_DEPTH + 1
    nest = b"<text:span>" * depth + b"</text:span>" * depth
    return {
        "content.xml": parts["content.xml"].replace(
            b"</office:spreadsheet>", nest + b"</office:spreadsheet>", 1
        )
    }


_DAMAGE: dict[str, tuple[Callable[[dict[str, bytes], bytes], dict[str, bytes | None]], str]] = {
    "content_cut_in_a_key_value": (_cut_in_key_value, "content.xml is not well-formed XML"),
    "content_cut_after_keys_header": (_cut_after_keys_header, "content.xml is not well-formed XML"),
    "styles_truncated": (_halve("styles.xml"), "styles.xml is not well-formed XML"),
    "meta_truncated": (_halve("meta.xml"), "meta.xml is not well-formed XML"),
    "settings_truncated": (_halve("settings.xml"), "settings.xml is not well-formed XML"),
    "manifest_truncated": (_halve(_MANIFEST), f"{_MANIFEST} is not well-formed XML"),
    "unbound_prefix": (_unbound_prefix, "content.xml is not well-formed XML at line"),
    "entity_declaration": (_entity_declaration, "content.xml uses a forbidden XML construct"),
    "no_content_member": (_no_content_member, "it has no content.xml"),
    "content_not_in_manifest": (_content_not_in_manifest, "it has no content.xml"),
    "encrypted": (_encrypted, "is password-protected"),
    "content_nested_too_deep": (_nested_too_deep, "content.xml nests elements more than 256"),
}


@pytest.fixture
def db_with_private_key(tmp_path: Path, keypair) -> tuple[bytes, bytes]:
    """A real database file holding one private key, and that key's base64 text."""
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    return path.read_bytes(), priv.key_value.get_secret_value().encode()


def _assert_refused_quietly(
    data: bytes, secret: bytes, fragment: str, capsys: pytest.CaptureFixture[str]
) -> SchemaError:
    source = Path("damaged.ods")
    with pytest.raises(SchemaError) as exc_info:
        ods.parse_database(data, source=source)
    error = exc_info.value
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert error.exit_code == 4
    assert str(source) in error.message
    assert fragment in error.message
    # Boolean form: a failing assert must not print the key material itself.
    leaked = secret.decode() in f"{error.message}\n{error.hint}\n{error!s}"
    assert not leaked
    return error


@pytest.mark.parametrize("damage", list(_DAMAGE), ids=list(_DAMAGE))
def test_read_raw_refuses_a_damaged_file_without_printing_it(
    damage: str, db_with_private_key: tuple[bytes, bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    data, secret = db_with_private_key
    change, fragment = _DAMAGE[damage]
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}

    error = _assert_refused_quietly(
        rezip_ods(data, change(parts, secret)), secret, fragment, capsys
    )

    assert error.hint


def _corrupt_deflate_stream(data: bytes, info: zipfile.ZipInfo) -> bytes:
    # Local file header: 30 fixed bytes, then the name and extra field.
    name_len = int.from_bytes(data[info.header_offset + 26 : info.header_offset + 28], "little")
    extra_len = int.from_bytes(data[info.header_offset + 28 : info.header_offset + 30], "little")
    start = info.header_offset + 30 + name_len + extra_len
    # 0b111: final block, block type 3 -- reserved, always "invalid block type".
    return data[:start] + b"\x07" + data[start + 1 :]


def _corrupt_crc(data: bytes, info: zipfile.ZipInfo) -> bytes:
    # The central directory's CRC-32 (offset 16 of the entry) is what zipfile checks.
    name = info.filename.encode()
    entry = data.index(b"PK\x01\x02")
    while data[entry + 46 : entry + 46 + len(name)] != name:
        entry = data.index(b"PK\x01\x02", entry + 1)
    crc = (info.CRC ^ 0xFFFFFFFF).to_bytes(4, "little")
    return data[: entry + 16] + crc + data[entry + 20 :]


@pytest.mark.parametrize(
    "corrupt",
    [_corrupt_deflate_stream, _corrupt_crc],
    ids=["deflate_stream_zlib_error", "crc_mismatch_bad_zip_file"],
)
def test_read_raw_refuses_a_corrupt_compressed_part(
    corrupt: Callable[[bytes, zipfile.ZipInfo], bytes],
    db_with_private_key: tuple[bytes, bytes],
    capsys: pytest.CaptureFixture[str],
) -> None:
    data, secret = db_with_private_key
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info = archive.getinfo("content.xml")
    assert info.compress_type == zipfile.ZIP_DEFLATED

    _assert_refused_quietly(
        corrupt(data, info), secret, "content.xml could not be decompressed", capsys
    )


def test_read_raw_refuses_a_file_that_unpacks_past_the_cap(
    monkeypatch: pytest.MonkeyPatch,
    db_with_private_key: tuple[bytes, bytes],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(ods_read, "MAX_UNPACKED_BYTES", 1024 * 1024)
    data, secret = db_with_private_key
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        content = archive.read("content.xml")
    # 2 MiB of whitespace deflates to a few KB: a small zip bomb.
    padded = content.replace(
        b"</office:spreadsheet>", b" " * (2 * 1024 * 1024) + b"</office:spreadsheet>", 1
    )
    bomb = rezip_ods(data, {"content.xml": padded})
    assert len(bomb) < 64 * 1024

    _assert_refused_quietly(bomb, secret, "more than the 1 MiB a database can hold", capsys)


@pytest.mark.parametrize("slack", [0, -1], ids=["at_the_cap", "one_byte_under_it"])
def test_unpacked_size_cap_boundary(
    monkeypatch: pytest.MonkeyPatch, db_with_private_key: tuple[bytes, bytes], slack: int
) -> None:
    data, _secret = db_with_private_key
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        unpacked = sum(info.file_size for info in archive.infolist())
    monkeypatch.setattr(ods_read, "MAX_UNPACKED_BYTES", unpacked + slack)

    if slack:
        with pytest.raises(SchemaError, match=f"it would unpack to {unpacked} bytes"):
            ods_read.read_raw(Path("db.ods"), data=data)
    else:
        assert "Nodes" in ods_read.read_raw(Path("db.ods"), data=data).sheets


def test_a_member_that_inflates_past_its_declared_size_is_refused(
    db_with_private_key: tuple[bytes, bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    # The cap trusts the central directory's sizes: zipfile stops reading a
    # member there and fails its CRC check, so a lying size cannot inflate.
    data, secret = db_with_private_key
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        content = archive.read("content.xml")
    padded = content.replace(
        b"</office:spreadsheet>", b" " * (2 * 1024 * 1024) + b"</office:spreadsheet>", 1
    )
    bomb = bytearray(rezip_ods(data, {"content.xml": padded}))
    entry = bomb.index(b"PK\x01\x02")
    while bomb[entry + 46 : entry + 46 + len(b"content.xml")] != b"content.xml":
        entry = bomb.index(b"PK\x01\x02", entry + 1)
    bomb[entry + 24 : entry + 28] = len(content).to_bytes(4, "little")

    _assert_refused_quietly(bytes(bomb), secret, "content.xml could not be decompressed", capsys)


def test_preflight_reads_members_in_bounded_pieces(
    monkeypatch: pytest.MonkeyPatch, db_with_private_key: tuple[bytes, bytes]
) -> None:
    # Round 74 S1: read whole, a member declaring 100 bytes inflated
    # completely (hundreds of MB) before zipfile cut it off at its CRC check.
    data, _secret = db_with_private_key
    sizes: list[int] = []
    real_read = zipfile.ZipExtFile.read

    def spy(self: zipfile.ZipExtFile, n: int = -1) -> bytes:
        sizes.append(n)
        return real_read(self, n)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", spy)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        ods_read._preflight(Path("db.ods"), archive)

    assert sizes
    assert set(sizes) == {ods_read._READ_CHUNK}


def test_read_raw_refuses_a_member_with_another_compression_method(
    db_with_private_key: tuple[bytes, bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    data, secret = db_with_private_key
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            member = source.read(info.filename)
            if info.filename == "styles.xml":
                info.compress_type = zipfile.ZIP_BZIP2
            target.writestr(info, member)

    _assert_refused_quietly(
        out.getvalue(), secret, "styles.xml uses zip compression method 12", capsys
    )


def _content_with_spaces(data: bytes, runs: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        content = archive.read("content.xml")
    keys_sheet = content.index(b'table:name="Keys"')
    row = content.index(b"<table:table-row", keys_sheet)
    cell = f"<table:table-row><table:table-cell><text:p>{runs}</text:p></table:table-cell>"
    return rezip_ods(
        data, {"content.xml": content[:row] + cell.encode() + b"</table:table-row>" + content[row:]}
    )


@pytest.mark.parametrize(
    "runs",
    [
        f'<text:s text:c="{ods_read.MAX_SPACE_RUN + 1}"/>',
        '<text:s text:c="50000000"/>',
        '<text:s text:c="many"/>',
        f'<text:s text:c="{ods_read.MAX_SPACE_RUN}"/>'
        * (ods_read.MAX_DOCUMENT_SPACES // ods_read.MAX_SPACE_RUN + 1),
    ],
    ids=["one_run_past_the_cap", "millions", "not_a_number", "runs_past_the_total"],
)
def test_read_raw_refuses_an_oversized_run_of_spaces(
    runs: str, db_with_private_key: tuple[bytes, bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    # Round 74 S2: odfpy expands <text:s text:c="N"/> to N spaces in memory.
    data, secret = db_with_private_key

    _assert_refused_quietly(
        _content_with_spaces(data, runs), secret, "content.xml has a text:s run of spaces", capsys
    )


def test_a_run_of_spaces_at_the_cap_reads_under_any_prefix(
    db_with_private_key: tuple[bytes, bytes],
) -> None:
    data, _secret = db_with_private_key
    at_cap = _content_with_spaces(data, f'<text:s text:c="{ods_read.MAX_SPACE_RUN}"/>')
    assert "Keys" in ods_read.read_raw(Path("db.ods"), data=at_cap).sheets

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        content = archive.read("content.xml")
    other_prefix = content.replace(
        b"<office:document-content ",
        b'<office:document-content xmlns:t2="urn:oasis:names:tc:opendocument:xmlns:text:1.0" ',
        1,
    )
    keys_sheet = other_prefix.index(b'table:name="Keys"')
    row = other_prefix.index(b"<table:table-row", keys_sheet)
    big = f'<table:table-row><table:table-cell><text:p><t2:s t2:c="{ods_read.MAX_SPACE_RUN + 1}"/>'
    bomb = other_prefix[:row] + big.encode() + b"</text:p></table:table-cell></table:table-row>"
    with pytest.raises(SchemaError, match="text:s run of spaces"):
        ods_read.read_raw(
            Path("db.ods"), data=rezip_ods(data, {"content.xml": bomb + other_prefix[row:]})
        )


@pytest.mark.parametrize("extra", [0, 1], ids=["at_the_limit", "one_past_it"])
def test_xml_depth_guard_boundary(extra: int) -> None:
    depth = ods_read.MAX_XML_DEPTH + extra
    xml_bytes = b"<a>" * depth + b"</a>" * depth

    if extra:
        with pytest.raises(SchemaError, match="nests elements more than 256 levels deep"):
            ods_read._check_well_formed(Path("db.ods"), "content.xml", xml_bytes)
    else:
        ods_read._check_well_formed(Path("db.ods"), "content.xml", xml_bytes)


def test_read_raw_refuses_xml_nested_past_the_interpreter_stack(
    db_with_private_key: tuple[bytes, bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    # Deep enough that odfpy's recursive tree walk would raise RecursionError.
    data, secret = db_with_private_key
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        content = archive.read("content.xml")
    nest = b"<text:span>" * 5000 + b"</text:span>" * 5000
    deep = rezip_ods(
        data,
        {"content.xml": content.replace(b"</table:table>", nest + b"</table:table>", 1)},
    )

    _assert_refused_quietly(deep, secret, "content.xml nests elements more than", capsys)


def test_read_raw_refuses_a_text_document(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = OpenDocumentText()
    document.text.addElement(P(text="not a spreadsheet"))
    path = tmp_path / "letter.odt"
    document.save(str(path))

    _assert_refused_quietly(path.read_bytes(), b"-", "it is not a spreadsheet document", capsys)


def test_odfpy_print_sites_raise_instead_of_printing(capsys: pytest.CaptureFixture[str]) -> None:
    """Pins the guard on both odfpy print sites (opendocument.py and load.py)."""
    for module in (opendocument, odf_load):
        assert module.print is ods_read._refuse_odfpy_print
        with pytest.raises(ods_read._OdfpyPrintedError) as exc_info:
            module.print("====== SAX FAILED TO PARSE ==========\n", "<secret-part/>")
        assert "secret-part" not in str(exc_info.value)
        assert exc_info.value.args == ()
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# Content a save would delete: an extra sheet, a cell past the last column.
# ---------------------------------------------------------------------------


def _written_sample(tmp_path: Path, keypair) -> Path:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    return path


def _extra_content(loaded: ods.LoadedDatabase) -> list[ods.IntegrityWarning]:
    return [w for w in loaded.warnings if w.kind == ods.IntegrityWarningKind.EXTRA_CONTENT]


def test_extra_sheet_with_content_loads_with_a_warning_naming_it(tmp_path: Path, keypair) -> None:
    path = _written_sample(tmp_path, keypair)
    add_ods_sheet(path, "Inventory", [["item", "count"], ["antenna", "4"]])

    loaded = ods.load_database(path)

    assert len(loaded.nodes) == 1
    [warning] = _extra_content(loaded)
    assert warning.sheet == "Inventory"
    assert warning.cell == "Inventory.A1"
    assert "sheet 'Inventory', 4 cell(s)" in warning.message()
    assert "would delete it" in warning.message()


def test_cell_right_of_the_last_column_loads_with_a_warning_naming_it(
    tmp_path: Path, keypair
) -> None:
    path = _written_sample(tmp_path, keypair)
    # A blank cell first, so the content sits one column further right.
    append_ods_cells(path, "Keys", 3, ["", "spare in drawer 2"])

    loaded = ods.load_database(path)

    [warning] = _extra_content(loaded)
    letter = schema.column_letter(len(schema.KEYS_SHEET_SPEC.columns) + 1)
    assert warning.cell == f"Keys.{letter}3"
    assert "the Keys sheet right of its last column, 1 cell(s)" in warning.message()


def test_empty_extra_sheet_and_blank_trailing_cells_are_not_extra_content(
    tmp_path: Path, keypair
) -> None:
    path = _written_sample(tmp_path, keypair)
    add_ods_sheet(path, "Sheet3", [["", ""], ["", " "]])
    append_ods_cells(path, "Nodes", 2, ["", "  "])

    loaded = ods.load_database(path)

    assert _extra_content(loaded) == []


def test_shipped_example_and_its_libreoffice_save_hold_no_extra_content(tmp_path: Path) -> None:
    example = Path(__file__).resolve().parents[2] / "data" / "nodes_db.example.ods"
    copy = tmp_path / "example.ods"
    copy.write_bytes(example.read_bytes())

    # Loaded from the copy: a load refreshes a known-good copy next to the file.
    assert _extra_content(ods.load_database(copy)) == []
    libreoffice_round_trip(copy)
    assert _extra_content(ods.load_database(copy)) == []


def test_write_session_refuses_extra_content_before_any_change(tmp_path: Path, keypair) -> None:
    path = _written_sample(tmp_path, keypair)
    add_ods_sheet(path, "Inventory", [["antenna"]])
    before = path.read_bytes()
    db = ods.OdsDatabase(path)
    db.load()

    with pytest.raises(DbIntegrityError, match=r"Inventory\.A1") as excinfo:
        db.refuse_if_save_would_delete_content()

    assert excinfo.value.hint is not None
    assert "another file" in excinfo.value.hint
    assert path.read_bytes() == before


def test_write_session_over_a_clean_database_is_not_refused(tmp_path: Path, keypair) -> None:
    db = ods.OdsDatabase(_written_sample(tmp_path, keypair))
    db.load()

    db.refuse_if_save_would_delete_content()


@pytest.mark.parametrize("err", [errno.ENOSPC, errno.EROFS])
def test_a_full_or_read_only_disk_during_save_is_an_atomic_write_error(
    tmp_path: Path, keypair, monkeypatch: pytest.MonkeyPatch, err: int
) -> None:
    """rs71 E3: the database error (exit 4), not a bare OSError (exit 1); the file is intact."""
    path = _written_sample(tmp_path, keypair)
    before = path.read_bytes()
    db = ods.OdsDatabase(path, backup_dir=tmp_path / "backups")
    db.load()
    db.replace(schema.NODES_SHEET, ())
    real_write_bytes = Path.write_bytes

    def _fail_on_temp(self: Path, data: bytes) -> int:
        if ".tmp-" in self.name:
            raise OSError(err, os.strerror(err), str(self))
        return real_write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", _fail_on_temp)

    with pytest.raises(AtomicWriteError, match=os.strerror(err)):
        db.save()

    monkeypatch.undo()
    assert path.read_bytes() == before
    assert not [p for p in tmp_path.iterdir() if ".tmp-" in p.name]


def _edit_table(path: Path, sheet: str, edit: Callable[[Any], None]) -> None:
    doc = opendocument.load(str(path))
    tables = doc.spreadsheet.getElementsByType(odf_table.Table)
    edit(next(t for t in tables if t.getAttribute("name") == sheet))
    with path.open("wb") as fh:
        doc.write(fh)


def _text_cell(text: str) -> Any:
    cell = odf_table.TableCell(valuetype="string", stringvalue=text)
    cell.addElement(P(text=text))
    return cell


def test_a_value_past_the_read_column_cap_is_still_extra_content(tmp_path: Path, keypair) -> None:
    """rs71 C1: rows are read to 256 columns, but a save deletes column 300 too."""
    path = _written_sample(tmp_path, keypair)

    def _far_right(table: Any) -> None:
        row = table.getElementsByType(odf_table.TableRow)[1]
        row.addElement(odf_table.TableCell(numbercolumnsrepeated=300))
        row.addElement(_text_cell("far right"))

    _edit_table(path, "Nodes", _far_right)

    [warning] = _extra_content(ods.load_database(path))
    letter = schema.column_letter(len(schema.NODES_SHEET_SPEC.columns) + 300)
    assert warning.cell == f"Nodes.{letter}2"


@pytest.mark.parametrize("blank_rows", [80, 10**9])
def test_an_extra_sheet_with_a_long_blank_gap_loads_and_is_flagged(
    tmp_path: Path, keypair, blank_rows: int
) -> None:
    """rs71 C2: the Nodes/Keys blank-gap refusal does not apply to a sheet mesh never keeps."""
    path = _written_sample(tmp_path, keypair)
    add_ods_sheet(path, "Inventory", [["item"]])

    def _gap_then_value(table: Any) -> None:
        gap = odf_table.TableRow(numberrowsrepeated=blank_rows)
        gap.addElement(odf_table.TableCell(numbercolumnsrepeated=1024))
        table.addElement(gap)
        last = odf_table.TableRow()
        last.addElement(_text_cell("antenna"))
        table.addElement(last)

    _edit_table(path, "Inventory", _gap_then_value)

    loaded = ods.load_database(path)

    assert len(loaded.nodes) == 1
    [warning] = _extra_content(loaded)
    assert warning.cell == "Inventory.A1"
    assert "2 cell(s)" in warning.message()


def test_the_nodes_sheet_blank_gap_rule_is_unchanged(tmp_path: Path, keypair) -> None:
    path = _written_sample(tmp_path, keypair)

    def _gap_then_row(table: Any) -> None:
        gap = odf_table.TableRow(numberrowsrepeated=80)
        gap.addElement(odf_table.TableCell(numbercolumnsrepeated=10))
        table.addElement(gap)
        last = odf_table.TableRow()
        last.addElement(_text_cell("deadbe02"))
        table.addElement(last)

    _edit_table(path, "Nodes", _gap_then_row)

    with pytest.raises(DbIntegrityError, match="consecutive blank rows"):
        ods.load_database(path)


def _nodes_columns_from(name: str) -> int:
    """How many ``Nodes`` columns there are from ``name`` to the last one."""
    return len(schema.NODES_SHEET_SPEC.columns) - schema.NODES_SHEET_SPEC.column_index(name)


def _drop_trailing_nodes_cells(path: Path, *, first: str = "device_id") -> None:
    """Remove ``first`` and every later column: a ``Nodes`` sheet from before ``first``."""
    count = _nodes_columns_from(first)
    doc = opendocument.load(str(path))
    table_elem = next(
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Nodes"
    )
    for row in table_elem.getElementsByType(odf_table.TableRow):
        for cell in row.getElementsByType(odf_table.TableCell)[-count:]:
            row.removeChild(cell)
    with path.open("wb") as fh:
        doc.write(fh)


def test_legacy_nodes_sheet_without_device_id_loads_and_the_next_save_adds_it(
    tmp_path: Path, keypair
) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    _drop_trailing_nodes_cells(path)
    assert ods_read.read_raw(path).sheets["Nodes"].header[-1] == "archived_at"

    db = ods.OdsDatabase(path)
    db.load()
    (row,) = db.rows("Nodes")
    assert NodeRecord.from_row(row).device_id == ""

    updated = NodeRecord.from_row(row).with_updates(device_id="AB" * 16)
    ods_write.write_database(path, nodes=[updated.to_row()], keys=db.rows("Keys"), backup=False)
    reread = ods.OdsDatabase(path)
    reread.load()
    assert ods_read.read_raw(path).sheets["Nodes"].header[-1] == "watch"
    assert NodeRecord.from_row(reread.rows("Nodes")[0]).device_id == "ab" * 16


def _legacy_db_with_operator_column(
    tmp_path: Path, keypair, *, title: str, value: str, slot: str = "device_id"
) -> Path:
    """A database from before column ``slot``, whose operator added one in its place."""
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    _drop_trailing_nodes_cells(path, first=slot)
    doc = opendocument.load(str(path))
    table_elem = next(
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Nodes"
    )
    header, first = table_elem.getElementsByType(odf_table.TableRow)[:2]
    if title:
        header.addElement(_text_cell(title))
    first.addElement(_text_cell(value))
    with path.open("wb") as fh:
        doc.write(fh)
    return path


_DEVICE_ID_SLOT = f"Nodes.{schema.column_letter(schema.NODES_SHEET_SPEC.column_index('device_id'))}"


@pytest.mark.parametrize(
    ("title", "value", "first_cell"),
    [
        ("", "beef", f"{_DEVICE_ID_SLOT}2"),
        ("", "drawer 2", f"{_DEVICE_ID_SLOT}2"),
        ("spare", "drawer 2", f"{_DEVICE_ID_SLOT}1"),
    ],
    ids=["untitled-hex", "untitled-text", "titled"],
)
def test_an_operator_column_in_device_id_s_slot_of_a_legacy_sheet_is_extra_content(
    tmp_path: Path, keypair, title: str, value: str, first_cell: str
) -> None:
    """check2 #1: as on master, never read as device_id, never a load failure."""
    path = _legacy_db_with_operator_column(tmp_path, keypair, title=title, value=value)

    db = ods.OdsDatabase(path)
    db.load()

    (row,) = db.rows("Nodes")
    assert NodeRecord.from_row(row).device_id == ""
    extra = [w for w in db.warnings if w.kind == ods.IntegrityWarningKind.EXTRA_CONTENT]
    assert [w.cell for w in extra] == [first_cell]
    with pytest.raises(DbIntegrityError) as excinfo:
        db.refuse_if_save_would_delete_content()
    assert "--discard-extra-content" in (excinfo.value.hint or "")


def test_a_discarding_save_of_a_legacy_sheet_drops_the_operator_column(
    tmp_path: Path, keypair
) -> None:
    path = _legacy_db_with_operator_column(tmp_path, keypair, title="spare", value="beef")
    db = ods.OdsDatabase(path)
    db.load()
    record = NodeRecord.from_row(db.rows("Nodes")[0]).with_updates(notes="kept")
    db.replace("Nodes", [record.to_row()])
    db.save()

    reread = ods.OdsDatabase(path)
    reread.load()
    assert reread.warnings == ()
    assert ods_read.read_raw(path).sheets["Nodes"].header[-1] == "watch"
    saved = NodeRecord.from_row(reread.rows("Nodes")[0])
    assert (saved.device_id, saved.notes) == ("", "kept")


def test_a_header_with_device_id_reads_the_column(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path,
        nodes=[node.with_updates(device_id="be" * 16).to_row()],
        keys=[pub.to_row(), priv.to_row()],
        backup=False,
    )

    db = ods.OdsDatabase(path)
    db.load()

    assert NodeRecord.from_row(db.rows("Nodes")[0]).device_id == "be" * 16
    assert db.warnings == ()


def test_a_hand_edited_device_id_that_is_not_hex_is_refused_on_load(
    tmp_path: Path, keypair
) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    edit_ods_cell(path, "Nodes", "device_id", 2, "not-hex")

    with pytest.raises(DbValidationError, match="not a valid device id") as exc_info:
        ods.OdsDatabase(path).load()

    assert exc_info.value.column == "device_id"


def test_an_all_zero_device_id_cell_reads_as_unknown(tmp_path: Path, keypair) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    ods_write.write_database(
        path, nodes=[node.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    edit_ods_cell(path, "Nodes", "device_id", 2, "00" * 16)

    db = ods.OdsDatabase(path)
    db.load()

    assert NodeRecord.from_row(db.rows("Nodes")[0]).device_id == ""


# ---------------------------------------------------------------------------
# Nodes.build_env, bootloader_version, lora_ota
# ---------------------------------------------------------------------------

_BUILD_COLUMNS = ("build_env", "bootloader_version", "lora_ota")


def _build_cells(row) -> tuple[str, ...]:
    return tuple(row[name] for name in _BUILD_COLUMNS)


def test_the_build_columns_follow_device_id_in_their_shipped_order() -> None:
    """The order can never change: a header is matched by position."""
    names = schema.NODES_SHEET_SPEC.column_names()

    assert names[names.index("device_id") + 1 :][:3] == _BUILD_COLUMNS
    for name in _BUILD_COLUMNS:
        spec = schema.NODES_SHEET_SPEC.column(name)
        assert spec.legacy_optional and spec.appended_after_extra_content
        assert not spec.secret and not spec.required


@pytest.mark.parametrize("first", _BUILD_COLUMNS)
def test_a_nodes_sheet_from_before_a_build_column_loads_and_gains_it(
    tmp_path: Path, keypair, first: str
) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    record = node.with_updates(device_id="be" * 16)
    ods_write.write_database(
        path, nodes=[record.to_row()], keys=[pub.to_row(), priv.to_row()], backup=False
    )
    _drop_trailing_nodes_cells(path, first=first)
    db = ods.OdsDatabase(path)
    db.load()
    assert db.warnings == ()
    (row,) = db.rows("Nodes")
    assert _build_cells(row) == ("", "", "")

    updated = NodeRecord.from_row(row).with_updates(
        build_env="rak4631-tiny-router", bootloader_version="0.9.2"
    )
    db.replace("Nodes", [updated.to_row()])
    db.save()

    sheet = ods_read.read_raw(path).sheets["Nodes"]
    assert sheet.header[-1] == "watch"
    # The cell itself: a load would recompute an empty one, but LibreOffice shows it.
    index = schema.NODES_SHEET_SPEC.column_index("lora_ota")
    assert sheet.rows[0][index].text == "node"
    reread = ods.OdsDatabase(path)
    reread.load()
    assert reread.warnings == ()
    (saved,) = reread.rows("Nodes")
    assert _build_cells(saved) == ("rak4631-tiny-router", "0.9.2", "node")
    assert saved["device_id"] == "be" * 16


@pytest.mark.parametrize(("title", "row_number"), [("", 2), ("shelf", 1)])
def test_an_operator_column_in_build_env_s_slot_stays_extra_content(
    tmp_path: Path, keypair, title: str, row_number: int
) -> None:
    path = _legacy_db_with_operator_column(
        tmp_path, keypair, title=title, value="rak4631", slot="build_env"
    )

    db = ods.OdsDatabase(path)
    db.load()

    (row,) = db.rows("Nodes")
    assert _build_cells(row) == ("", "", "")
    letter = schema.NODES_SHEET_SPEC.letter("build_env")
    assert [(w.kind, w.cell) for w in db.warnings] == [
        (ods.IntegrityWarningKind.EXTRA_CONTENT, f"Nodes.{letter}{row_number}")
    ]
    with pytest.raises(DbIntegrityError):
        db.refuse_if_save_would_delete_content()


@pytest.mark.parametrize(
    ("build_env", "typed", "expected"),
    [("rak4631", "node", "none"), ("", "hub", ""), ("rak4631", "later-mesh-value", "none")],
)
def test_a_typed_lora_ota_cell_is_replaced_with_a_warning_never_a_load_failure(
    tmp_path: Path, keypair, build_env: str, typed: str, expected: str
) -> None:
    node, pub, priv = _sample_records(keypair)
    path = tmp_path / "db.ods"
    row = {**node.with_updates(build_env=build_env).to_row(), "lora_ota": typed}
    ods_write.write_database(path, nodes=[row], keys=[pub.to_row(), priv.to_row()], backup=False)
    edit_ods_cell(path, "Nodes", "lora_ota", 2, typed)

    db = ods.OdsDatabase(path)
    db.load()

    assert db.rows("Nodes")[0]["lora_ota"] == expected
    assert [(w.column, w.cached, w.recomputed) for w in db.warnings] == [
        ("lora_ota", typed, expected)
    ]
    assert f"recomputed value {expected!r};" in db.warnings[0].message()
