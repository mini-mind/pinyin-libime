"""PinyinEngine: offline tone-less pinyin -> hanzi candidate conversion.

Design notes
------------
Input is a lowercase tone-less pinyin string, optionally containing ``'`` as a
hard syllable separator (``xian'an``).  Apostrophe-separated parts are
segmented independently (hard boundaries); within a part, a beam DP over the
legal syllable set enumerates segmentations (``xian`` -> ``[xian]`` or
``[xi, an]``).

Candidates are produced in tiers, best tier first:

1. **T1 full word covers** -- a dictionary word whose joined key equals the
   whole input's syllables (``nihao`` -> 你好).
2. **T2 partial word covers** -- a word whose key equals the joined key of a
   *prefix* of the input's syllable sequence.  This is what makes
   ``xian'an`` surface 西安 (syllables ``xi``+``an``, key ``xian``) as the
   top candidate even though no single word covers all typed syllables.
3. **T3 extensions** -- words whose key *starts with* the raw input; supports
   incomplete trailing syllables (``nih`` -> 你好).
4. **T4 character compositions** -- best char per syllable joined together
   (fallback for non-word input).

Special case: if the whole input is exactly one valid syllable (the common
``xian`` case), single characters are emitted first (先/现/线/县 ...), then
words, per IME convention.  This also guarantees 西安 (a *word* keyed
``xian`` via ``xi``+``an``) never beats single chars for bare ``xian``.

Polyphonic characters are handled naturally: a char appears under every
pronunciation in the char table, and word lookups use real pronunciation
keys, so phrases disambiguate 多音字 (``chongqing`` -> 重庆).
"""

from __future__ import annotations

import bisect
import math
import threading
from pathlib import Path

from .dict_loader import CharEntry, ImeTables, load_tables

# Search / candidate caps (kept small so convert() stays well under 50ms).
_MAX_PATHS = 64          # distinct segmentation paths per convert() call
_BEAM_WIDTH = 8          # DP states kept per position
_MAX_T3_SCAN_KEYS = 400  # prefix-scan key budget for extension candidates
_MAX_COMP_VARIANTS = 8   # character-composition variants per path

_INPUT_CHARS = set("abcdefghijklmnopqrstuvwxyz")


class PinyinEngine:
    """Offline pinyin -> hanzi candidate engine (thread-safe after load)."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self._data_dir = (
            Path(data_dir)
            if data_dir is not None
            else Path(__file__).resolve().parent / "data"
        )
        self._lock = threading.RLock()
        self._tables: ImeTables | None = None

    # ------------------------------------------------------------------ load

    def load(self) -> None:
        """Load dictionary tables. Idempotent and thread-safe."""
        with self._lock:
            if self._tables is not None:
                return
            self._tables = load_tables(self._data_dir)

    def _ensure_loaded(self) -> ImeTables:
        tables = self._tables
        if tables is None:
            self.load()
            tables = self._tables
        assert tables is not None  # narrow for type checkers
        return tables

    @property
    def is_loaded(self) -> bool:
        return self._tables is not None

    # --------------------------------------------------------------- convert

    def convert(self, pinyin: str, limit: int = 50) -> list[str]:
        """Convert a tone-less pinyin string to ranked hanzi candidates.

        ``pinyin`` may contain ``'`` as hard syllable separators.  Returns up
        to ``limit`` candidates, best first; empty/invalid input yields ``[]``.
        """
        if limit <= 0:
            return []
        raw = pinyin.strip().lower().replace("v", "u")  # lv/nv style input
        if not raw or not set(raw) <= _INPUT_CHARS | {"'"}:
            return []

        tables = self._ensure_loaded()
        segments = [seg for seg in raw.split("'") if seg]
        if not segments:
            return []

        with self._lock:
            paths = self._enumerate_paths(tables, segments)
            return self._rank_candidates(tables, raw, paths, limit)

    # ----------------------------------------------------------- segmentation

    def _enumerate_paths(
        self, tables: ImeTables, segments: list[str]
    ) -> list[tuple[str, bool, float, tuple[str, ...]]]:
        """Beam-DP segment every apostrophe part into legal syllables.

        Returns up to ``_MAX_PATHS`` tuples ``(joined_key, complete, score,
        syllables)`` sorted by score desc.  ``joined_key`` is the covered
        syllables concatenated; ``complete`` is False when a trailing
        fragment could not be parsed into syllables (only possible in the
        last part), e.g. ``nih`` -> joined ``ni``.

        States are keyed by the syllable tuple (not the joined string) so
        that alternative segmentations of the same string -- ``xian`` as
        ``[xian]`` vs ``[xi, an]`` -- all survive for downstream word and
        composition lookups.
        """
        syllables = tables.syllables
        max_len = tables.max_syllable_len
        char_table = tables.char_table

        def syllable_weight(syl: str) -> float:
            bucket = char_table.get(syl)
            return math.log(bucket[0].freq) if bucket else 0.0

        # NOTE: path score is the MEAN of per-syllable log frequencies, not
        # the sum -- a sum would let paths padded with frequent one-letter
        # syllables (a/n/e from chars like 啊/嗯) outscore the true reading.

        carry: dict[tuple[str, ...], float] = {(): 0.0}
        final_states: dict[tuple[str, ...], float] = {(): 0.0}
        final_complete: set[tuple[str, ...]] = {()}
        last_index = len(segments) - 1

        for part_index, part in enumerate(segments):
            is_last = part_index == last_index
            part_len = len(part)
            # positions -> syllable-tuple -> score
            positions: dict[int, dict[tuple[str, ...], float]] = {0: dict(carry)}

            for pos in range(part_len):
                slot = positions.get(pos)
                if not slot:
                    continue
                for syls, score in slot.items():
                    for length in range(1, min(max_len, part_len - pos) + 1):
                        piece = part[pos : pos + length]
                        if piece not in syllables:
                            continue
                        new_syls = syls + (piece,)
                        # mean-of-log-frequencies scoring (see NOTE above)
                        n = len(new_syls)
                        new_score = (score * len(syls) + syllable_weight(piece)) / n
                        bucket = positions.setdefault(pos + length, {})
                        prev = bucket.get(new_syls)
                        if prev is None or prev < new_score:
                            bucket[new_syls] = new_score
                if len(slot) > _BEAM_WIDTH:
                    kept = sorted(slot.items(), key=lambda kv: kv[1], reverse=True)
                    positions[pos] = dict(kept[:_BEAM_WIDTH])

            complete_final = positions.get(part_len, {})
            final_states = complete_final
            final_complete = set(complete_final)

            if is_last:
                # Promote states stuck mid-part (incomplete trailing
                # fragment, e.g. "nih") to the part-final position.
                promoted: dict[tuple[str, ...], float] = {}
                for pos, slot in positions.items():
                    if pos == part_len:
                        continue
                    leftover = part[pos:]
                    if leftover in syllables:
                        continue  # transitions already cover/extend this
                    for syls, score in slot.items():
                        prev = promoted.get(syls)
                        if prev is None or prev < score - 1.0:
                            promoted[syls] = score - 1.0
                for syls, score in promoted.items():
                    if syls not in final_states:
                        final_states[syls] = score
                if not final_states:
                    return []
            elif not complete_final:
                # An interior part must be fully segmentable.
                return []

            # Beam prune the carry into the next part / final result.
            if len(final_states) > _BEAM_WIDTH:
                kept = sorted(
                    final_states.items(), key=lambda kv: kv[1], reverse=True
                )[:_BEAM_WIDTH]
                final_states = dict(kept)
                final_complete = {
                    syls for syls in final_complete if syls in final_states
                }
            carry = final_states

        flat: list[tuple[str, bool, float, tuple[str, ...]]] = [
            ("".join(syls), syls in final_complete, score, syls)
            for syls, score in final_states.items()
        ]
        flat.sort(key=lambda t: t[2], reverse=True)
        return flat[:_MAX_PATHS]

    # ------------------------------------------------------------- candidates

    def _rank_candidates(
        self,
        tables: ImeTables,
        raw: str,
        paths: list[tuple[str, bool, float, tuple[str, ...]]],
        limit: int,
    ) -> list[str]:
        """Build the tiered candidate list; return up to ``limit`` strings."""
        word_table = tables.word_table
        char_table = tables.char_table
        single_syllable_input = raw in tables.syllables

        # text -> (score, tier); best (tier, -score) wins on dedupe.
        best: dict[str, tuple[float, int]] = {}

        def offer(text: str, score: float, tier: int) -> None:
            prev = best.get(text)
            if prev is None or (tier, -score) < (prev[1], -prev[0]):
                best[text] = (score, tier)

        seen_word_keys: set[str] = set()

        # Tier 1: real dictionary words -- full covers AND syllable-prefix
        # covers share one tier, ranked by frequency.  (Merging matters for
        # inputs like "xian'an": the full cover 酰胺 (freq 175) must not
        # outrank the prefix cover 西安 (freq 2576).)
        # Incomplete-tail paths contribute their covered syllable sequence:
        # e.g. "jintiandetianq" parses (incompletely) as jin+tian+de+tian,
        # whose prefix "jintian" must still surface 今天.
        for joined, _complete, _score, syls in paths:
            if not syls:
                continue
            covered_joined = "".join(syls)
            candidates_keys = [covered_joined]
            covered = 0
            for syl in syls[:-1]:  # proper prefixes only
                covered += len(syl)
                candidates_keys.append(covered_joined[:covered])
            for key in candidates_keys:
                if key in seen_word_keys:
                    continue
                seen_word_keys.add(key)
                for entry in word_table.get(key, ()):
                    offer(entry.hanzi, float(entry.freq), 1)

        # Tier 2: extensions -- words whose key starts with the raw input
        # (incomplete final syllable support, e.g. "nih" -> 你好).  Only
        # meaningful when the input does NOT end at a syllable boundary;
        # otherwise keys like "xiang..." would pollute the input "xian".
        if not any(complete for _j, complete, _s, _sy in paths):
            keys = tables.sorted_word_keys
            idx = bisect.bisect_left(keys, raw)
            scanned = 0
            t3: list[CharEntry] = []
            while idx < len(keys) and keys[idx].startswith(raw):
                t3.extend(word_table[keys[idx]])
                scanned += 1
                if scanned >= _MAX_T3_SCAN_KEYS or len(t3) >= 2000:
                    break
                idx += 1
            t3.sort(key=lambda e: e.freq, reverse=True)
            for entry in t3[:limit]:
                offer(entry.hanzi, float(entry.freq), 2)

        # Tier 3: character compositions (best char per syllable + variants).
        offered_comps = 0
        for _joined, _complete, _score, syls in paths:
            if not syls:
                continue
            if any(syl not in char_table for syl in syls):
                continue
            offered_comps += self._offer_compositions(char_table, syls, offer)
            if offered_comps >= 64:
                break

        # Ranking: single-syllable inputs emit single chars first (IME
        # convention); otherwise tier order (words, extensions, compositions).
        def sort_key(item: tuple[str, tuple[float, int]]) -> tuple:
            text, (score, tier) = item
            if single_syllable_input and tier == 3 and len(text) == 1:
                tier = 0
            return (tier, -score, text)

        ranked = sorted(best.items(), key=sort_key)
        return [text for text, _score in ranked[:limit]]

    # ------------------------------------------------------------ composition

    def _offer_compositions(
        self,
        char_table: dict[str, list[CharEntry]],
        syls: tuple[str, ...],
        offer,
    ) -> int:
        """Offer joined-character fallback strings for a syllable sequence."""
        buckets = [char_table[s] for s in syls]
        if any(not bucket for bucket in buckets):
            return 0

        def geo_mean(ops: list[CharEntry]) -> float:
            return math.exp(
                sum(math.log(max(b.freq, 1)) for b in ops) / len(ops)
            )

        primary = [bucket[0].hanzi for bucket in buckets]
        offer("".join(primary), geo_mean([b[0] for b in buckets]), 3)
        made = 1
        for i, bucket in enumerate(buckets):
            for alt_char in bucket[1:3]:
                if made >= _MAX_COMP_VARIANTS:
                    return made
                variant = list(primary)
                variant[i] = alt_char.hanzi
                alt = [alt_char if j == i else b[0] for j, b in enumerate(buckets)]
                offer("".join(variant), geo_mean(alt), 3)
                made += 1
        return made

    # ---------------------------------------------------------------- commit

    def handle_commit(self, pinyin: str, hanzi: str) -> None:
        """User word-frequency memory hook (v1.1: not implemented yet)."""
        # TODO(v1.1): persist (pinyin, hanzi) pairs to a user dictionary file
        # and boost the committed candidate's frequency on next load.
        pass
