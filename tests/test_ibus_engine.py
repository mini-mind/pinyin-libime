"""IBus 引擎按键行为测试(空格选当前页首项 / 前缀词继续组串)。

依赖系统 python3-gi(uv 隔离环境无 gi 时整体 skip)。
"""
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

pytest.importorskip("gi")
pytest.importorskip("ctypes")

SHIM = REPO / "src" / "pinyin_libime" / "ime" / "libime_shim.so"
DICT = Path("/usr/share/libime/sc.dict")
LM = Path("/usr/lib/x86_64-linux-gnu/libime/zh_CN.lm")
if not (SHIM.exists() and DICT.exists() and LM.exists()):
    pytest.skip("libime 垫片/数据未就绪", allow_module_level=True)


class _EngineHarness:
    """用真实 libime 引擎构造无 bus 的 IBus 引擎实例,记录上屏文本。"""

    def __init__(self, tmp_path, monkeypatch=None):
        env = monkeypatch.setenv if monkeypatch else None
        import gi

        gi.require_version("IBus", "1.0")
        from gi.repository import IBus

        IBus.init()
        from pinyin_libime.ibus import engine as engine_mod
        from pinyin_libime.ibus.engine import PinyinLibimeEngine

        if env:
            env("PINYIN_LIBIME_EXTRA_DICT_DIR", "/nonexistent-dicts")
            env("PINYIN_LIBIME_USER_MODEL", str(tmp_path / "user.bigram"))
            monkeypatch.delenv("PINYIN_LIBIME_EXTRA_DICT", raising=False)
        else:
            os.environ["PINYIN_LIBIME_EXTRA_DICT_DIR"] = "/nonexistent-dicts"
            os.environ["PINYIN_LIBIME_USER_MODEL"] = str(tmp_path / "user.bigram")
            os.environ.pop("PINYIN_LIBIME_EXTRA_DICT", None)
        # 进程级单例(含学习历史)按测试隔离:重置后重新加载干净引擎
        engine_mod._PYIN_ENGINE = None
        self.engine = PinyinLibimeEngine(
            connection=None, object_path="/org/freedesktop/IBus/Engine/99"
        )
        self.commits: list[str] = []

        def _commit_text(text):
            self.commits.append(text.get_text())

        eng = self.engine
        eng.commit_text = _commit_text
        eng.update_preedit_text = lambda *a, **k: None
        eng.show_lookup_table = lambda *a, **k: None
        eng.hide_lookup_table = lambda *a, **k: None
        eng.update_lookup_table = lambda *a, **k: None
        eng.update_property = lambda *a, **k: None
        eng.register_properties = lambda *a, **k: None

    def type(self, pinyin: str) -> None:
        for ch in pinyin:
            assert self.engine._handle_press("letter", ch)

    def key(self, action: str, ch: str = "") -> bool:
        return self.engine._handle_press(action, ch)


@pytest.fixture
def harness(tmp_path, monkeypatch):
    h = _EngineHarness(tmp_path, monkeypatch)
    yield h
    engine_mod = sys.modules.get("pinyin_libime.ibus.engine")
    if engine_mod is not None:
        engine_mod._PYIN_ENGINE = None


def test_space_on_first_page_commits_sentence(harness):
    harness.type("jintiandetianqi")
    assert harness.engine._candidates[0][1] == "今天的天气"
    assert harness.key("space") is True
    assert harness.commits == ["今天的天气"]


def test_space_on_non_first_page_selects_page_first_and_waits(harness):
    """翻到第 3 页按空格:只选当前页首项(前缀/单字),剩余拼音继续组串,
    不自动拼接第一页首选补完整句。"""
    harness.type("jintiandetianqi")
    assert harness.key("punct", "＝")  # page_down
    assert harness.key("punct", "＝")
    pos = harness.engine._table.get_cursor_pos()
    assert pos == 18
    chosen = harness.engine._candidates[pos][1]
    assert chosen == "仅"
    assert harness.key("space") is True
    # 没有上屏(未整段选中);preedit 保留已选字 + 剩余拼音
    assert harness.commits == []
    assert harness.engine._pinyin_engine.ctx_is_selected() is False
    assert harness.engine._pinyin_engine.ctx_preedit() == "仅tian de tian qi"
    # 剩余拼音仍有候选,等待后续选取
    assert harness.engine._candidates
    assert harness.engine._candidates[0][1] in ("天的天气", "甜的天气", "田的天气")
    assert harness.engine._table.get_cursor_pos() == 0
    # 继续选剩余部分才上屏
    assert harness.key("digit", "4") is True
    assert harness.commits == ["仅填的天气"]


def test_space_non_first_page_full_sentence_commits(harness):
    """翻页后页首若仍是整句候选,空格直接上屏该整句(不额外补全)。"""
    harness.type("jintiandetianqi")
    assert harness.key("punct", "＝")  # page 2
    pos = harness.engine._table.get_cursor_pos()
    chosen = harness.engine._candidates[pos][1]
    assert chosen == "今天的天期"
    assert harness.key("space") is True
    assert harness.commits == [chosen]
