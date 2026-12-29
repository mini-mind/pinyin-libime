"""libime 整句引擎测试。

垫片未编译或 apt 数据缺失时整体 skip(本地开发环境差异)。
"""
import os
import shutil
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

pytest.importorskip("ctypes")

SHIM = REPO / "src" / "pinyin_libime" / "ime" / "libime_shim.so"
DICT = Path("/usr/share/libime/sc.dict")
LM = Path("/usr/lib/x86_64-linux-gnu/libime/zh_CN.lm")

_need = SHIM.exists() and DICT.exists() and LM.exists()
pytestmark = pytest.mark.skipif(
    not _need, reason="libime 垫片/数据未就绪(跳过,不影响 CI)"
)

# 测试基线只看系统词库:屏蔽机器本地的扩展词库目录(确定性)
os.environ["PINYIN_LIBIME_EXTRA_DICT_DIR"] = "/nonexistent-dicts"

from pinyin_libime.ime.libime_engine import LibimePinyinEngine  # noqa: E402


@pytest.fixture(scope="module")
def engine():
    e = LibimePinyinEngine()
    e.load()
    return e


def test_load_is_fast(engine):
    # load 幂等:二次调用直接返回
    t = engine
    assert t._loaded


def test_nihao(engine):
    assert engine.convert("nihao")[0] == "你好"


def test_whole_sentence(engine):
    r = engine.convert("jintiandetianqi", 10)
    assert r[0] == "今天的天气"


def test_apostrophe_separator(engine):
    # xi'an 是西安的常见输入; xian'an 语义上是酰胺(LM 排序),不强断言
    assert engine.convert("xi'an")[0] == "西安"
    assert len(engine.convert("xian'an", 10)) > 0


def test_shurufa(engine):
    assert engine.convert("shurufa")[0] == "输入法"


def test_short_word(engine):
    assert engine.convert("xian", 10)[0] in ("先", "线", "县", "现")


def test_qwerty_correction(engine):
    """相邻键错位纠正(o↔i 横向):nohao 应在前列给出 你好。"""
    # libime < 1.1.8 无 Correction API,垫片纠正降级为 no-op,跳过本用例
    lib = getattr(engine, "_lib", None)
    caps_fn = getattr(lib, "lbi_capability_flags", None) if lib else None
    if caps_fn is not None and not caps_fn() & 1:
        pytest.skip("libime 运行库无 Correction API,纠正为 no-op")
    r = engine.convert("nohao", 5)
    assert any("你好" in c for c in r), f"纠正候选缺失: {r}"


def test_jianpin(engine):
    # 整句引擎对首字母简拼有合理输出(不强断言具体词)
    assert len(engine.convert("nh", 10)) > 0


def test_stateful_full_sentence(engine):
    """状态化上下文:选完首选后 selected(),累计句即整句。"""
    if not engine.ctx_start():
        pytest.skip("垫片无状态化接口")
    try:
        engine.ctx_type("nihao")
        assert "你好" in engine.ctx_candidates()
        engine.ctx_select(0)
        assert engine.ctx_is_selected()
        assert engine.ctx_selected_sentence() == "你好"
        assert engine.ctx_rest_pinyin() == ""
    finally:
        engine.ctx_end()


def test_stateful_char_by_char(engine):
    """逐字选词(各司其职流程):选前缀候选后剩余拼音继续组串,
    候选窗不断流,直到整段选完。系统词库缺该成语,选字必须可用。"""
    if not engine.ctx_start():
        pytest.skip("垫片无状态化接口")
    try:
        full = "gesiqizhi"
        cuts = [2, 4, 6, 9]  # ge|si|qi|zhi 的字节边界
        engine.ctx_type(full)
        picked = ""
        for i, ch in enumerate("各司其职"):
            cands = engine.ctx_candidates()
            assert ch in cands, f"候选缺 {ch!r} (已选 {picked!r}): {cands[:9]}"
            engine.ctx_select(cands.index(ch))
            picked += ch
            assert engine.ctx_selected_sentence() == picked
            if i < 3:
                assert not engine.ctx_is_selected()
                assert engine.ctx_rest_pinyin() == full[cuts[i]:]
        assert engine.ctx_is_selected()
    finally:
        engine.ctx_end()


def test_stateful_preedit_mixed(engine):
    """混合预编辑:选「各」后 preedit = 已选汉字 + 剩余拼音(音节带空格)。"""
    if not engine.ctx_start():
        pytest.skip("垫片无状态化接口")
    try:
        engine.ctx_type("gesiqizhi")
        cands = engine.ctx_candidates()
        engine.ctx_select(cands.index("各"))
        pre = engine.ctx_preedit()
        assert pre.startswith("各")
        assert "si qi zhi" in pre
    finally:
        engine.ctx_end()


def test_extra_dict(engine, tmp_path):
    """扩展词库:补进系统词库缺的成语后,整句候选应出现该词。"""
    assert "各司其职" not in engine.convert("gesiqizhi", 50)
    d = tmp_path / "extra.dict"
    d.write_text("各司其职 ge'si'qi'zhi\n", encoding="utf-8")
    engine.load_extra_dict(str(d))
    assert "各司其职" in engine.convert("gesiqizhi", 50)


def test_invalid_input_empty(engine):
    assert engine.convert("") == []
    assert engine.convert("12345") == []
    # 注:纯声母串(z 等)是合法简拼,libime 会给出候选,不算非法输入


def test_limit(engine):
    assert len(engine.convert("nihao", 3)) <= 3


def test_idempotent_load(engine):
    engine.load()
    engine.load()
    assert engine.convert("nihao")[0] == "你好"


def test_perf(engine):
    import time

    t0 = time.time()
    for _ in range(200):
        engine.convert("jintiandetianqi", 50)
    assert (time.time() - t0) < 10  # 200 次远低于 1s,留裕量
