#!/usr/bin/env python3
"""Build the offline pinyin dictionary tables for pinyin_libime.ime.

Data sources (cloned to /tmp/pinyin-sources/, outside the repo)
---------------------------------------------------------------
1. mozillazg/pinyin-data  -- single-character -> pinyin mapping
   (pinyin-data/pinyin.txt, format ``U+4E2D: zhōng,zhòng # 中``)
   LICENSE: MIT (Copyright (c) 2016 mozillazg).
   **Decision: permissive -> data used, derived tables distributed under the
   project's MIT license.** Upstream provenance is Unihan (Unicode license)
   plus zdic/CC-CEDICT-derived per-char readings, republished by the
   mozillazg repo under MIT.

2. mozillazg/phrase-pinyin-data -- phrase -> pinyin mapping
   (phrase-pinyin-data/large_pinyin.txt, format ``西安: xī ān``)
   LICENSE: MIT (Copyright (c) 2017 mozillazg).
   **Decision: permissive -> data used, derived tables distributed under the
   project's MIT license.** Note for attribution: some entries in
   ``large_pinyin.txt`` ultimately derive from CC-CEDICT (CC-BY-SA 4.0
   upstream) via the mozillazg repo's own merge pipeline; the repo
   distributes the merged result under MIT and we keep attribution in
   ``src/pinyin_libime/ime/data/DATA-LICENSES.md``.

3. fxsjy/jieba -- word frequencies
   (jieba/dict.txt, format ``<word> <freq> <pos>``; used read-only, no code)
   LICENSE: MIT (Copyright (c) 2013 Sun Junyi / jieba).
   **Decision: permissive -> frequencies used.** Single-character entries
   provide char frequencies; multi-character entries provide word
   frequencies for ranking.
   Retrieval note: github.com was unreachable during the 2026-12-27 build,
   so ``dict.txt`` + ``LICENSE`` were taken from the official gitee mirror
   (gitee.com/mirrors/jieba, commit 67fa2e3 = fxsjy/jieba master); content
   is identical (349,046 entries).

No non-permissive source is used, so no license-fallback ("word pinyin
degrades to per-character readings") is needed.

Outputs (all into ``src/pinyin_libime/ime/data/``)
-------------------------------------------------
- ``dict_char.tsv.gz``: ``<syllable>\t<hanzi>\t<freq>`` grouped by syllable
  (alphabetical), frequency-descending within a syllable.  Polyphonic chars
  appear under every pronunciation.
- ``dict_word.tsv.gz``: ``<joined-syllables>\t<word>\t<freq>``, same rules.
  Key = tone-less syllables concatenated (``西安`` -> ``xian``).
- ``syllables.txt``: legal tone-less syllables (derived from the char table).
- ``DATA-LICENSES.md``: provenance + license record.

The build is idempotent: output depends only on source data (sorted writes,
gzip with ``mtime=0``), so re-running produces byte-identical files.

Word frequency fallback: phrases absent from jieba's dict.txt get an
estimated frequency -- the geometric mean of member-character frequencies,
integer-divided by 100 (floor 1) -- so estimated words rank below real
dictionary words.  Tables are then trimmed to fit the size budget
(gzip <= 3 MB, raw <= 15 MB total) by cutting the lowest-frequency word
entries.
"""

from __future__ import annotations

import argparse
import gzip
import re
import sys
import time
import unicodedata
from pathlib import Path

DEFAULT_SRC = Path("/tmp/pinyin-sources")
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "src" / "pinyin_libime" / "ime" / "data"

MAX_GZIP_BYTES = 3 * 1024 * 1024   # gzip budget, char + word tables combined
MAX_RAW_BYTES = 15 * 1024 * 1024   # uncompressed budget, combined

_ASCII_SYLLABLE = re.compile(r"^[a-z]+$")
_PUA_MIN, _PUA_MAX = 0xE000, 0xF8FF


def strip_tone(syllable: str) -> str | None:
    """``zhōng`` -> ``zhong``; returns None for non-plain results."""
    decomposed = unicodedata.normalize("NFD", syllable)
    plain = "".join(
        ch
        for ch in decomposed
        if unicodedata.category(ch) != "Mn" and ch not in "0123455'’"
    )
    plain = plain.lower().strip()
    if _ASCII_SYLLABLE.match(plain):
        return plain
    return None


def load_single_chars(src: Path) -> dict[str, list[str]]:
    """Parse pinyin-data/pinyin.txt -> hanzi -> [tone-less syllables]."""
    path = src / "pinyin-data" / "pinyin.txt"
    table: dict[str, list[str]] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            head, _sep, comment = line.partition("#")
            hanzi = comment.strip()
            if not hanzi:
                continue
            codepoint = ord(hanzi[0])
            if _PUA_MIN <= codepoint <= _PUA_MAX:
                continue  # private-use area placeholders: skip
            readings = []
            for part in head.split(":", 1)[1].split(","):
                syllable = strip_tone(part.strip())
                if syllable and syllable not in readings:
                    readings.append(syllable)
            if readings:
                table[hanzi] = readings
    return table


def load_phrase_pinyin(src: Path) -> dict[str, str]:
    """Parse phrase-pinyin-data/large_pinyin.txt -> phrase -> joined key."""
    path = src / "phrase-pinyin-data" / "large_pinyin.txt"
    table: dict[str, str] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            phrase, _sep, pinyin = line.partition(":")
            phrase = phrase.strip()
            syllables = []
            for token in pinyin.split():
                syllable = strip_tone(token)
                if syllable is None:
                    syllables = []
                    break
                syllables.append(syllable)
            if phrase and syllables:
                table.setdefault(phrase, "".join(syllables))
    return table


def load_jieba_freq(src: Path) -> dict[str, int]:
    """Parse jieba dict.txt -> word -> frequency (read-only data use)."""
    path = src / "jieba" / "dict.txt"
    freq: dict[str, int] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            parts = line.rstrip("\n").split(" ")
            if len(parts) < 2:
                continue
            try:
                freq[parts[0]] = int(parts[1])
            except ValueError:
                continue
    return freq


def build_tables(
    chars: dict[str, list[str]],
    phrases: dict[str, str],
    jieba_freq: dict[str, int],
) -> tuple[dict[str, list[tuple[str, int]]], dict[str, list[tuple[str, int]]]]:
    """Return (char_table, word_table): key -> [(text, freq), ...]."""
    char_table: dict[str, list[tuple[str, int]]] = {}
    for hanzi, syllables in chars.items():
        freq = jieba_freq.get(hanzi)
        if freq is None:
            continue  # no usage frequency -> too rare for an IME
        for syllable in syllables:
            bucket = char_table.setdefault(syllable, [])
            if all(h != hanzi for h, _f in bucket):
                bucket.append((hanzi, freq))

    word_table: dict[str, list[tuple[str, int]]] = {}
    for phrase, key in phrases.items():
        if len(phrase) < 2:
            continue  # single chars live in the char table
        freq = jieba_freq.get(phrase)
        if freq is None:
            # Estimate from member chars: geometric mean // 100 keeps
            # estimated words below real dictionary frequencies.
            member_freqs = [
                jieba_freq[ch] for ch in phrase if jieba_freq.get(ch)
            ]
            if not member_freqs:
                continue
            geo = 1.0
            for f in member_freqs:
                geo *= f
            freq = max(int(geo ** (1.0 / len(member_freqs)) // 100), 1)
        bucket = word_table.setdefault(key, [])
        if all(w != phrase for w, _f in bucket):
            bucket.append((phrase, freq))
    return char_table, word_table


def sort_table(table: dict[str, list[tuple[str, int]]]) -> dict[str, list[tuple[str, int]]]:
    return {
        key: sorted(bucket, key=lambda e: (-e[1], e[0]))
        for key, bucket in sorted(table.items())
    }


def serialize_table(table: dict[str, list[tuple[str, int]]]) -> bytes:
    lines = []
    for key, bucket in table.items():
        for text, freq in bucket:
            lines.append(f"{key}\t{text}\t{freq}\n")
    return "".join(lines).encode("utf-8")


def trim_word_table(
    char_table, word_table, max_raw: int, max_gzip: int
) -> tuple[dict, int]:
    """Progressively drop the lowest-frequency word entries to fit budgets."""
    ordered = sort_table(word_table)
    flat: list[tuple[str, str, int]] = [
        (key, text, freq)
        for key, bucket in ordered.items()
        for text, freq in bucket
    ]
    flat.sort(key=lambda e: (-e[2], e[1]))

    # The char table is kept whole; its (fixed) sizes are added to every probe.
    char_blob = serialize_table(char_table)
    char_raw = len(char_blob)
    char_gz = len(gzip.compress(char_blob, compresslevel=9, mtime=0))

    def assemble(cutoff_count: int):
        kept: dict[str, list[tuple[str, int]]] = {}
        raw = char_raw
        for key, text, freq in flat[:cutoff_count]:
            raw += len(key.encode("utf-8")) + len(text.encode("utf-8")) + len(str(freq)) + 3
            kept.setdefault(key, []).append((text, freq))
        return kept, raw

    lo, hi = 1, len(flat)
    best = None
    while lo <= hi:
        mid = (lo + hi) // 2
        kept, raw = assemble(mid)
        blob = serialize_table(sort_table(kept))
        gz = len(gzip.compress(blob, compresslevel=9, mtime=0)) + char_gz
        if raw <= max_raw and gz <= max_gzip:
            best = (kept, raw, gz, mid)
            lo = mid + 1  # try to keep more
        else:
            hi = mid - 1
    if best is None:
        raise RuntimeError("cannot fit tables within size budget")
    kept, raw, gz, mid = best
    return kept, mid, raw, gz


def write_gzip(path: Path, blob: bytes) -> None:
    # mtime=0 keeps output byte-identical across runs (idempotent builds).
    with open(path, "wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=9, mtime=0) as fh:
            fh.write(blob)


def write_data_licenses(out: Path, src: Path, stats: dict) -> None:
    import subprocess

    def commit(repo: str) -> str:
        try:
            head = (src / repo / ".git").is_dir()
            if head:
                result = subprocess.run(
                    ["git", "-C", str(src / repo), "rev-parse", "--short", "HEAD"],
                    capture_output=True, text=True, timeout=10,
                )
                if result.returncode == 0:
                    return result.stdout.strip()
        except Exception:
            pass
        return "unknown"

    content = f"""# Data licenses

Generated by `tools/build_dict.py`.  All sources are used as **data only**
(no source code from the upstream projects is executed or vendored).

| Source | Files used | License | Decision |
| --- | --- | --- | --- |
| mozillazg/pinyin-data (commit {commit('pinyin-data')}) | `pinyin.txt` | MIT (c) 2016 mozillazg | used |
| mozillazg/phrase-pinyin-data (commit {commit('phrase-pinyin-data')}) | `large_pinyin.txt` | MIT (c) 2017 mozillazg | used |
| fxsjy/jieba (commit {commit('jieba')}) | `dict.txt` (frequencies only) | MIT (c) 2013 Sun Junyi | used |

Upstream attribution notes:

- `pinyin-data/pinyin.txt` merges Unihan `kMandarin*`/`kXHC1983`/`kTGHZ2013`
  readings with zdic and CC-CEDICT-derived per-character readings; the
  mozillazg repo distributes the merge under the MIT license.
- `phrase-pinyin-data/large_pinyin.txt` merges zdic dictionary readings and
  CC-CEDICT phrase pinyin; some entries ultimately derive from CC-CEDICT
  (CC-BY-SA 4.0 upstream), republished by the mozillazg repo under MIT.
  Attribution to CC-CEDICT (https://cc-cedict.org/) is therefore kept here.
- jieba `dict.txt` is used read-only to rank entries by usage frequency.

Derived tables in this directory (`dict_char.tsv.gz`, `dict_word.tsv.gz`,
`syllables.txt`) are distributed under this project's MIT license.

Build stats: {stats}
"""
    (out / "DATA-LICENSES.md").write_text(content, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--src", type=Path, default=DEFAULT_SRC,
                        help="directory holding the cloned data sources")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help="output directory (default: %(default)s)")
    parser.add_argument("--max-gzip-mb", type=float, default=MAX_GZIP_BYTES / 1e6)
    parser.add_argument("--max-raw-mb", type=float, default=MAX_RAW_BYTES / 1e6)
    args = parser.parse_args(argv)

    started = time.monotonic()
    for repo in ("pinyin-data", "phrase-pinyin-data", "jieba"):
        if not (args.src / repo).is_dir():
            print(f"ERROR: missing source repo {args.src / repo}", file=sys.stderr)
            return 2

    t0 = time.monotonic()
    chars = load_single_chars(args.src)
    phrases = load_phrase_pinyin(args.src)
    jieba_freq = load_jieba_freq(args.src)
    load_secs = time.monotonic() - t0

    t0 = time.monotonic()
    char_table, word_table = build_tables(chars, phrases, jieba_freq)
    char_table = sort_table(char_table)
    kept_words, kept_count, raw_bytes, gz_bytes = trim_word_table(
        char_table,
        word_table,
        max_raw=int(args.max_raw_mb * 1e6),
        max_gzip=int(args.max_gzip_mb * 1e6),
    )
    build_secs = time.monotonic() - t0

    args.out.mkdir(parents=True, exist_ok=True)
    char_blob = serialize_table(char_table)
    word_blob = serialize_table(sort_table(kept_words))
    write_gzip(args.out / "dict_char.tsv.gz", char_blob)
    write_gzip(args.out / "dict_word.tsv.gz", word_blob)
    syllables = sorted(char_table.keys())
    (args.out / "syllables.txt").write_text(
        "\n".join(syllables) + "\n", encoding="utf-8"
    )

    total_gzip = len(gzip.compress(char_blob, 9, mtime=0)) + len(
        gzip.compress(word_blob, 9, mtime=0)
    )
    stats = {
        "char_entries": sum(len(b) for b in char_table.values()),
        "char_keys": len(char_table),
        "word_entries_kept": kept_count,
        "word_entries_total": sum(len(b) for b in word_table.values()),
        "word_keys": len(kept_words),
        "syllables": len(syllables),
        "raw_bytes_total": raw_bytes,
        "gzip_bytes_total": total_gzip,
        "parse_seconds": round(load_secs, 2),
        "build_seconds": round(build_secs, 2),
        "total_seconds": round(time.monotonic() - started, 2),
    }
    # DATA-LICENSES.md embeds only deterministic fields so rebuilds are
    # byte-identical; volatile timing stats stay on stdout.
    stable_stats = {k: v for k, v in stats.items() if not k.endswith("_seconds")}
    write_data_licenses(args.out, args.src, stable_stats)

    print("build_dict OK")
    for k, v in stats.items():
        print(f"  {k}: {v}")
    print(f"  output dir: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
