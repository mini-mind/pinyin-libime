"""用户首选项:~/.config/pinyin-libime/settings.json。

IBus 引擎与首选项对话框共用。全部读取容错(文件缺失/坏 JSON/越界值
回退默认),引擎在每次组串刷新时 stat 一次 mtime,变了才重新解析——
对话框保存后立即热生效,无需重启输入法。

模糊音位掩码对应 libime PinyinFuzzyFlag(pinyinencoder.h,1.0.11 实测):
    声母 C_CH/F_H/L_N/S_SH/Z_ZH,韵母 AN_ANG/EN_ENG/IAN_IANG/IN_ING/
    UAN_UANG/V_U/VE_UE。内部切分位 Inner/InnerShort 由垫片随模糊音
    一并携带(fcitx5 恒开),不进用户配置。
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger("pinyin_libime.config")

# libime PinyinFuzzyFlag 用户可配位(与首选项对话框的勾选项一一对应)
FUZZY_BITS: dict[str, int] = {
    "c_ch": 1 << 8,
    "f_h": 1 << 9,
    "l_n": 1 << 10,
    "s_sh": 1 << 11,
    "z_zh": 1 << 12,
    "an_ang": 1 << 2,
    "en_eng": 1 << 3,
    "ian_iang": 1 << 4,
    "in_ing": 1 << 5,
    "uan_uang": 1 << 7,
    "v_u": 1 << 1,
    "ve_ue": 1 << 13,
}

MIN_PAGE_SIZE, MAX_PAGE_SIZE = 3, 9

DEFAULTS: dict = {
    "page_size": 9,       # 候选窗每页数量(labels 1..N,N ≤ 9)
    "fuzzy": {k: False for k in FUZZY_BITS},
    "auto_update": True,  # 维基词库每日自动更新
}


def settings_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
    return Path(base) / "pinyin-libime" / "settings.json"


def fuzzy_mask(settings: dict) -> int:
    """勾选的模糊音位按位或(注入垫片 lbi_set_fuzzy_flags)。"""
    fuzzy = settings.get("fuzzy")
    if not isinstance(fuzzy, dict):
        return 0
    return sum(bit for key, on in fuzzy.items()
               if on and key in FUZZY_BITS for bit in [FUZZY_BITS[key]])


def _sanitize(raw: object) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))  # deep copy
    if not isinstance(raw, dict):
        return cfg
    try:
        cfg["page_size"] = max(MIN_PAGE_SIZE,
                               min(MAX_PAGE_SIZE, int(raw.get("page_size"))))
    except (TypeError, ValueError):
        pass
    fuzzy = raw.get("fuzzy")
    if isinstance(fuzzy, dict):
        for key in cfg["fuzzy"]:
            cfg["fuzzy"][key] = bool(fuzzy.get(key))
    cfg["auto_update"] = bool(raw.get("auto_update", cfg["auto_update"]))
    return cfg


_cache: dict | None = None
_mtime: float | None = None


def get_settings() -> dict:
    """带缓存的读取:mtime 未变直接返回缓存(每次组串刷新都会调用)。"""
    global _cache, _mtime
    path = settings_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        if _cache is None or _mtime is not None:
            # 首次读取或文件被删:回到默认值(mtime=None 让重建文件也生效)
            _cache = _sanitize(None)
            _mtime = None
        return _cache
    if _cache is None or _mtime != mtime:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("首选项文件不可读/损坏,使用默认值: %s", path)
            raw = None
        _cache = _sanitize(raw)
        _mtime = mtime
    return _cache


def save_settings(cfg: dict) -> None:
    """原子写入(对话框保存);引擎侧 stat 到新 mtime 即热生效。"""
    global _cache, _mtime
    clean = _sanitize(cfg)
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)
    _cache = clean  # 本进程缓存立即同步
    try:
        _mtime = path.stat().st_mtime
    except OSError:
        _mtime = None
