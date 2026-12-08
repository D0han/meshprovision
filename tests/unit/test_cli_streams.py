"""``meshprovision.cli.streams``: which STDOUT encodings can write every character."""

from __future__ import annotations

import io

import pytest

from meshprovision.cli.streams import encodes_unicode, replace_unencodable

pytestmark = pytest.mark.unit


def _stream(encoding: str) -> io.TextIOWrapper:
    return io.TextIOWrapper(io.BytesIO(), encoding=encoding)


@pytest.mark.parametrize("encoding", ["utf-8", "UTF8", "utf-16", "utf-32-le", "utf_8_sig"])
def test_a_utf_encoding_writes_every_character(encoding: str) -> None:
    assert encodes_unicode(_stream(encoding))


@pytest.mark.parametrize("encoding", ["ascii", "iso-8859-2", "cp1250", "latin-1", "koi8-r"])
def test_a_legacy_encoding_does_not(encoding: str) -> None:
    """rs78 T4: only ASCII was pinned, so "anything but ascii" passed as Unicode."""
    assert not encodes_unicode(_stream(encoding))


def test_a_stream_reporting_no_encoding_counts_as_unicode() -> None:
    assert encodes_unicode(io.StringIO())


@pytest.mark.parametrize("encoding", ["iso-8859-2", "cp1250"])
def test_a_legacy_stream_prints_a_question_mark_instead_of_raising(encoding: str) -> None:
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding=encoding)

    replace_unencodable(stream)
    stream.write("Łódź \U0001f600")
    stream.flush()

    assert buffer.getvalue() == "Łódź ?".encode(encoding)
