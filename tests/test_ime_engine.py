"""Tests for the WP1 local-dictionary pinyin engine."""

import statistics
import time

import pytest

from pinyin_libime.ime import PinyinEngine


@pytest.fixture(scope="module")
def engine() -> PinyinEngine:
    eng = PinyinEngine()
    eng.load()
    return eng


# ---------------------------------------------------------------- basic cases


class TestBasicConversion:
    def test_xian_top_is_not_xian_city(self, engine: PinyinEngine) -> None:
        """`xian` alone must prefer single chars (先/现/线/县...), not 西安."""
        candidates = engine.convert("xian", limit=10)
        assert candidates, "xian should produce candidates"
        assert candidates[0] != "西安"
        assert len(candidates[0]) == 1, (
            f"expected a single char first, got {candidates[:5]}"
        )

    def test_xian_an_apostrophe_prefers_xian_city(self, engine: PinyinEngine) -> None:
        assert engine.convert("xian'an", limit=5)[0] == "西安"

    def test_xi_an_apostrophe_prefers_xian_city(self, engine: PinyinEngine) -> None:
        assert engine.convert("xi'an", limit=5)[0] == "西安"

    def test_nihao_contains_nihao_early(self, engine: PinyinEngine) -> None:
        candidates = engine.convert("nihao", limit=20)
        assert candidates
        assert "你好" in candidates[:5]

    def test_chongqing_polyphone(self, engine: PinyinEngine) -> None:
        """多音字: chong+qing must surface 重庆 (not just 虫/qing chars)."""
        candidates = engine.convert("chongqing", limit=10)
        assert candidates
        assert "重庆" in candidates[:5]

    def test_conversion_non_empty(self, engine: PinyinEngine) -> None:
        for pinyin in ("jintian", "zhongguo", "beijing", "diannao", "a"):
            assert engine.convert(pinyin), f"{pinyin} should convert"

    def test_incomplete_final_syllable(self, engine: PinyinEngine) -> None:
        candidates = engine.convert("jintiandetianq", limit=10)
        assert candidates
        assert any("天" in text for text in candidates[:5])

    def test_partial_input_nih(self, engine: PinyinEngine) -> None:
        candidates = engine.convert("nih", limit=10)
        assert candidates
        assert "你好" in candidates[:3]


# ------------------------------------------------------------------ edge cases


class TestEdgeCases:
    @pytest.mark.parametrize(
        "pinyin",
        ["", "   ", "123", "hello!", "xian1", "汉字", "zzzz", "q'q'q"],
    )
    def test_invalid_input_returns_empty(self, engine: PinyinEngine, pinyin: str) -> None:
        assert engine.convert(pinyin) == []

    def test_empty_string_returns_empty(self, engine: PinyinEngine) -> None:
        assert engine.convert("") == []

    def test_limit_is_respected(self, engine: PinyinEngine) -> None:
        full = engine.convert("xian", limit=50)
        assert 10 <= len(full) <= 50  # cap respected; single syllable has ~20
        for limit in (1, 3, 7):
            got = engine.convert("xian", limit=limit)
            assert len(got) == limit
            assert got == full[:limit]  # truncation keeps ranking stable
        assert engine.convert("xian", limit=0) == []

    def test_limit_zero_and_negative(self, engine: PinyinEngine) -> None:
        assert engine.convert("nihao", limit=0) == []
        assert engine.convert("nihao", limit=-3) == []

    def test_uppercase_and_spaces_normalized(self, engine: PinyinEngine) -> None:
        assert engine.convert("  NiHao ", limit=5)[:5] == engine.convert(
            "nihao", limit=5
        )[:5]


# --------------------------------------------------------------- engine state


class TestEngineLifecycle:
    def test_load_is_idempotent(self, engine: PinyinEngine) -> None:
        before = engine.convert("nihao", limit=5)
        engine.load()
        engine.load()
        after = engine.convert("nihao", limit=5)
        assert before == after

    def test_auto_load_on_first_convert(self) -> None:
        eng = PinyinEngine()
        assert not eng.is_loaded
        assert eng.convert("nihao", limit=5)
        assert eng.is_loaded

    def test_handle_commit_is_a_safe_noop(self, engine: PinyinEngine) -> None:
        engine.handle_commit("nihao", "你好")  # must not raise (v1.1 stub)

    def test_custom_data_dir_missing_raises(self, tmp_path) -> None:
        eng = PinyinEngine(data_dir=tmp_path)
        with pytest.raises(FileNotFoundError):
            eng.convert("nihao")


# ------------------------------------------------------------------ performance


class TestPerformance:
    def test_convert_throughput_smoke(self, engine: PinyinEngine) -> None:
        """1000 conversions of a 15-char input: <30s total, median <50ms."""
        query = "jintiandetianqi"
        durations = []
        start = time.monotonic()
        for _ in range(1000):
            t0 = time.monotonic()
            engine.convert(query, limit=50)
            durations.append(time.monotonic() - t0)
        total = time.monotonic() - start
        median = statistics.median(durations)
        p99 = sorted(durations)[int(0.99 * len(durations))]
        print(
            f"\nperf: total={total:.2f}s median={median * 1000:.2f}ms "
            f"p99={p99 * 1000:.2f}ms"
        )
        assert total < 30, f"1000 converts took {total:.2f}s"
        assert median < 0.05, f"median convert {median * 1000:.2f}ms > 50ms"

    def test_load_time_under_5s(self) -> None:
        eng = PinyinEngine()
        start = time.monotonic()
        eng.load()
        elapsed = time.monotonic() - start
        print(f"\nload: {elapsed:.2f}s")
        assert elapsed < 5.0
