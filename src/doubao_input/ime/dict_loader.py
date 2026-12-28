"""Loaders for the packaged pinyin dictionary tables (dict_char / dict_word).

Data files are gzip-compressed TSVs produced by ``tools/build_dict.py``:

- ``dict_char.tsv.gz``: one line per entry ``<syllable>\t<hanzi>\t<frequency>``.
  Syllable groups are contiguous and frequency-sorted descending.  Polyphonic
  characters appear under every one of their pronunciations.
- ``dict_word.tsv.gz``: one line per entry ``<joined-syllables>\t<word>\t<frequency>``.
  Key is the tone-less syllable sequence concatenated with no separator
  (e.g. ``nihao``).  Entries within a key are frequency-sorted descending.
- ``syllables.txt``: one legal tone-less syllable per line.

The in-memory representation is kept deliberately simple (plain dicts of
lists), so a full load is a couple of dict/list constructions; ranking during
``convert()`` never mutates the tables.
"""

from __future__ import annotations

import gzip
from dataclasses import dataclass, field
from pathlib import Path

CHAR_DICT_FILENAME = "dict_char.tsv.gz"
WORD_DICT_FILENAME = "dict_word.tsv.gz"
SYLLABLES_FILENAME = "syllables.txt"

# A frequency bucket never returns more entries than this when queried; keeps
# pathological keys (or over-broad prefix scans) from producing huge lists.
_MAX_PER_BUCKET = 1000


@dataclass
class CharEntry:
    """One (hanzi, frequency) pair under a single syllable."""

    hanzi: str
    freq: int


@dataclass
class ImeTables:
    """Everything the engine needs at query time."""

    char_table: dict[str, list[CharEntry]] = field(default_factory=dict)
    word_table: dict[str, list[CharEntry]] = field(default_factory=dict)
    syllables: frozenset[str] = frozenset()
    # Sorted list of word keys, used with bisect for prefix scans.
    sorted_word_keys: list[str] = field(default_factory=list)
    # Longest syllable length seen (Chinese syllables are 1..6 ascii letters).
    max_syllable_len: int = 6
    entry_count: int = 0

    def finalize(self) -> None:
        """Recompute derived fields after tables were (re)built."""
        # Syllables come from char pronunciations only -- word keys are
        # multi-syllable concatenations and must never enter the DP syllable
        # set (they would shadow real segmentations).
        self.syllables = frozenset(self.char_table)
        self.sorted_word_keys = sorted(self.word_table)
        self.max_syllable_len = max((len(s) for s in self.syllables), default=6)
        self.entry_count = (
            sum(len(v) for v in self.char_table.values())
            + sum(len(v) for v in self.word_table.values())
        )


def _open(path: Path):
    return gzip.open(path, "rt", encoding="utf-8")


def _parse_entry_file(path: Path) -> dict[str, list[CharEntry]]:
    table: dict[str, list[CharEntry]] = {}
    with _open(path) as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line:
                continue
            parts = line.split("\t")
            if len(parts) != 3:
                continue  # tolerate malformed trailing lines
            key, value, freq_text = parts
            try:
                freq = int(freq_text)
            except ValueError:
                continue
            bucket = table.get(key)
            if bucket is None:
                table[key] = [CharEntry(value, freq)]
            elif len(bucket) < _MAX_PER_BUCKET:
                bucket.append(CharEntry(value, freq))
    return table


def load_syllables(data_dir: Path) -> frozenset[str]:
    """Return the set of legal tone-less syllables."""
    with open(data_dir / SYLLABLES_FILENAME, "r", encoding="utf-8") as fh:
        return frozenset(line.strip() for line in fh if line.strip())


def load_tables(data_dir: Path) -> ImeTables:
    """Load char/word tables + syllable list from ``data_dir``.

    Raises ``FileNotFoundError`` if the data files are missing.
    """
    data_dir = Path(data_dir)
    tables = ImeTables()
    tables.char_table = _parse_entry_file(data_dir / CHAR_DICT_FILENAME)
    tables.word_table = _parse_entry_file(data_dir / WORD_DICT_FILENAME)
    tables.syllables = load_syllables(data_dir)
    tables.finalize()
    return tables
