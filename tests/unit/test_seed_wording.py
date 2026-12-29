"""How this repository writes about ``!seed``: as ``!seed ID``, and without some other words.

The words are put together here, so that this file does not hold them either.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

import pytest

pytestmark = pytest.mark.unit

_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_WORDS: Final[tuple[str, ...]] = ("fa" + "st", "sl" + "ow", "hid" + "den")
_PRESET: Final[str] = r"(?<!LONG_)(?<!MEDIUM_)(?<!SHORT_)"  # LoRa presets are no such words
_WORD: Final[str] = rf"(?<![A-Za-z]){_PRESET}(?:{'|'.join(_WORDS)})(?![A-Za-z])"
_ABOUT: Final[str] = r"(?:(?<![A-Za-z])(?:seed(?:s|ing|er)?|ota|airtime)(?![A-Za-z])|LoRaOTA)"
_NEAR_RE: Final[re.Pattern[str]] = re.compile(
    rf"{_ABOUT}[^\n]*{_WORD}|{_WORD}[^\n]*{_ABOUT}", re.IGNORECASE
)
_SUFFIXES: Final[frozenset[str]] = frozenset({".py", ".md", ".json", ".toml", ".yaml", ".yml"})


def _files() -> list[Path]:
    trees = [path for name in ("src", "tests", "docs") for path in (_ROOT / name).rglob("*")]
    found = [path for path in (*trees, *_ROOT.glob("*.md")) if path.suffix in _SUFFIXES]
    return sorted(path for path in found if path != Path(__file__).resolve())


def test_no_file_has_one_of_the_words_beside_seed() -> None:
    files = _files()
    found = [
        f"{path.relative_to(_ROOT)}:{number}"
        for path in files
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if _NEAR_RE.search(line)
    ]

    assert len(files) > 100
    assert found == []
    assert [path.name for path in files if _NEAR_RE.search(path.name)] == []


@pytest.mark.parametrize("word", _WORDS)
def test_the_scan_sees_each_word(word: str) -> None:
    assert _NEAR_RE.search(f"seed !deadbe02 sending 5/277 {word} 1%")
    assert _NEAR_RE.search(f"a {word.upper()} !seed")
    assert _NEAR_RE.search(f"seed_{word}")
    assert not _NEAR_RE.search(f"airtime on LONG_{word.upper()}")
    assert _NEAR_RE.search(f"OTA_{word.upper()} = 1")
    assert _NEAR_RE.search(f'"seed_mode": "{word}"')
    assert _NEAR_RE.search(f"{word} at 9% airtime")
    assert not _NEAR_RE.search(f"a {word} test")
