"""config.py(用户首选项)测试:纯 Python,无环境依赖。"""
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from pinyin_libime import config  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_cache(tmp_path, monkeypatch):
    """隔离:配置写进临时目录,模块缓存每次清空。"""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(config, "_cache", None)
    monkeypatch.setattr(config, "_mtime", None)
    yield


def test_defaults_when_missing():
    cfg = config.get_settings()
    assert cfg == config.DEFAULTS
    assert config.fuzzy_mask(cfg) == 0
    assert config.settings_path().name == "settings.json"


def test_save_then_get_roundtrip():
    cfg = dict(config.DEFAULTS)
    cfg["page_size"] = 5
    cfg["fuzzy"] = {**config.DEFAULTS["fuzzy"], "z_zh": True, "l_n": True}
    cfg["auto_update"] = False
    config.save_settings(cfg)

    config._cache = None  # 模拟另一进程(引擎)读盘
    loaded = config.get_settings()
    assert loaded["page_size"] == 5
    assert loaded["fuzzy"]["z_zh"] and loaded["fuzzy"]["l_n"]
    assert not loaded["fuzzy"]["c_ch"]
    assert loaded["auto_update"] is False
    assert config.fuzzy_mask(loaded) == config.FUZZY_BITS["z_zh"] | config.FUZZY_BITS["l_n"]


def test_sanitize_out_of_range_page_size():
    cfg = config._sanitize({"page_size": 99})
    assert cfg["page_size"] == config.MAX_PAGE_SIZE
    assert config._sanitize({"page_size": 0})["page_size"] == config.MIN_PAGE_SIZE
    assert config._sanitize({"page_size": "abc"})["page_size"] == config.DEFAULTS["page_size"]


def test_sanitize_bad_json(tmp_path):
    path = config.settings_path()
    path.parent.mkdir(parents=True)
    path.write_text("{oops", encoding="utf-8")
    assert config.get_settings() == config.DEFAULTS


def test_fuzzy_mask_ignores_unknown_keys():
    raw = {"fuzzy": {"z_zh": True, "bogus": True}}
    assert config.fuzzy_mask(config._sanitize(raw)) == config.FUZZY_BITS["z_zh"]


def test_fuzzy_bits_match_libime_enum():
    # libime 1.0.11 pinyinencoder.h 的位定义锁定(改版必须同步这里与垫片)
    assert config.FUZZY_BITS["z_zh"] == 1 << 12
    assert config.FUZZY_BITS["an_ang"] == 1 << 2
    assert config.FUZZY_BITS["v_u"] == 1 << 1
    assert max(config.FUZZY_BITS.values()) == 1 << 13


def test_save_is_atomic_and_valid_json():
    config.save_settings(config.DEFAULTS)
    path = config.settings_path()
    assert not list(path.parent.glob("*.tmp"))
    assert json.loads(path.read_text(encoding="utf-8"))["page_size"] == 9
