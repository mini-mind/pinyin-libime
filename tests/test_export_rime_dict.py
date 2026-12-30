"""tools/export_rime_dict.py 的纯 Python 测试(无 librime 依赖)。"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "tools"))

import export_rime_dict as ex  # noqa: E402


def test_parse_entry():
    assert ex.parse_entry("触发词 chu'fa'ci 3") == ("触发词", ["chu", "fa", "ci"], 3.0)
    assert ex.parse_entry("大模型 da'mo'xing") == ("大模型", ["da", "mo", "xing"], 2.0)
    assert ex.parse_entry("bad") is None


def test_tier_weight():
    assert ex.tier_weight(3.0) == 50000
    assert ex.tier_weight(2.5) == 500
    assert ex.tier_weight(2.0) == 100


def test_incremental_skips_existing_and_single_chars(tmp_path):
    existing = {("你好", "ni hao")}
    entries = {
        ("你好", "ni hao"): 2.0,     # rime 已有 → 跳过
        ("你", "ni"): 2.0,           # 单字 → 跳过
        ("大模型", "da mo xing"): 2.0,
    }
    out = tmp_path / "x.dict.yaml"
    n = ex.write_rime_dict(entries, out, "pinyin_libime", existing=existing)
    text = out.read_text(encoding="utf-8")
    assert n == 1
    assert "大模型\tda mo xing\t100" in text
    assert "你好" not in text


def test_collect_merges_max_prob_and_filters_syllables(tmp_path):
    a = tmp_path / "a.txt"
    a.write_text("大模型 da'mo'xing 2.0\n坏词 zzz'qq 3.0\n", encoding="utf-8")
    b = tmp_path / "b.txt"
    b.write_text("大模型 da'mo'xing 2.5\n", encoding="utf-8")
    got = ex.collect([a, b], {"da", "mo", "xing"})
    assert got[("大模型", "da mo xing")] == 2.5
    assert ("坏词", "zzz qq") not in got
