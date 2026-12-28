"""libime (fcitx5 内核) 整句引擎 —— PinyinEngine 兼容实现。

libime 是 LGPL 的 C++ 库(无稳定 C ABI),通过本仓库的 C-ABI 垫片
`libime_shim.so`(tools/build_libime_shim.sh 编译)经 ctypes 调用。

数据文件(Ubuntu apt 包):
  - 系统拼音词库: libime-data / fcitx5-chinese-data 装的 dict 二进制
  - 语言模型:     libime-data-language-model 装的 *.langmodel

与 WP1 词库引擎同接口:
    load() / convert(pinyin, limit) / handle_commit(pinyin, hanzi)
构造失败或运行库缺失时抛异常,由 ibus/engine._make_engine 决定回退。
"""
from __future__ import annotations

import ctypes
import glob
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

_BUF_SIZE = 64 * 1024

# 常见数据文件位置(Ubuntu apt 布局;环境变量可覆盖)
_DICT_CANDIDATES = [
    "/usr/share/libime/sc.dict",
    "/usr/share/libime/pinyin/dict.converted",
    "/usr/share/fcitx5/pinyin/dict.converted",
]
_LM_CANDIDATES = [
    "/usr/lib/x86_64-linux-gnu/libime/zh_CN.lm",
    "/usr/share/libime/model/zh_CN.langmodel",
]
_SHIM_CANDIDATES = [
    Path(__file__).parent / "libime_shim.so",
]


def _first_existing(candidates, env_var: str) -> str | None:
    env = os.environ.get(env_var)
    if env and Path(env).exists():
        return env
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


class LibimePinyinEngine:
    """ctypes 桥接 libime 的整句拼音引擎。"""

    def __init__(
        self,
        dict_path: str | None = None,
        lm_path: str | None = None,
        shim_path: str | None = None,
    ) -> None:
        self._dict_path = dict_path
        self._lm_path = lm_path
        self._shim_path = shim_path
        self._lib: ctypes.CDLL | None = None
        self._im: ctypes.c_void_p | None = None
        self._buf = ctypes.create_string_buffer(_BUF_SIZE)
        self._loaded = False

    # ---- PinyinEngine 兼容接口 ----

    def load(self) -> None:
        """加载垫片与数据;任何缺失都会抛异常(调用方负责回退)。"""
        shim = self._shim_path or _first_existing(
            [str(p) for p in _SHIM_CANDIDATES], "DOUBAO_IME_SHIM"
        )
        if not shim:
            raise FileNotFoundError(
                "libime_shim.so 未编译: 运行 tools/build_libime_shim.sh"
            )

        dict_path = self._dict_path or _first_existing(
            _DICT_CANDIDATES, "DOUBAO_IME_PINYIN_DICT"
        )
        if not dict_path:
            found = glob.glob("/usr/share/**/dict.converted", recursive=True)
            dict_path = found[0] if found else None
        if not dict_path:
            raise FileNotFoundError("未找到 libime 系统拼音词库 (dict)")
        lm_path = self._lm_path or _first_existing(
            _LM_CANDIDATES, "DOUBAO_IME_LM"
        )
        if not lm_path:
            found = glob.glob("/usr/share/**/*.langmodel", recursive=True)
            lm_path = found[0] if found else None
        if not lm_path:
            raise FileNotFoundError("未找到 libime 语言模型 (*.langmodel)")

        lib = ctypes.CDLL(shim)
        lib.lbi_create.restype = ctypes.c_void_p
        lib.lbi_create.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        lib.lbi_destroy.argtypes = [ctypes.c_void_p]
        lib.lbi_query.restype = ctypes.c_int
        lib.lbi_query.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
        ]

        im = lib.lbi_create(
            dict_path.encode("utf-8"), lm_path.encode("utf-8")
        )
        if not im:
            raise RuntimeError(
                f"lbi_create 失败 (dict={dict_path}, lm={lm_path})"
            )
        self._lib = lib
        self._im = ctypes.c_void_p(im)
        self._dict_path = dict_path
        self._lm_path = lm_path
        self._loaded = True
        # 拼写纠正(内置 Qwerty 相邻键档案),DOUBAO_IME_NO_CORRECTION=1 关闭
        if not os.environ.get("DOUBAO_IME_NO_CORRECTION"):
            lib.lbi_set_correction.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib.lbi_set_correction.restype = ctypes.c_int
            lib.lbi_set_correction(self._im, 1)
            logger.info("libime 拼写纠正已启用 (Qwerty)")
        logger.info(
            "libime 引擎就绪: dict=%s lm=%s", dict_path, lm_path
        )

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.load()

    def convert(self, pinyin: str, limit: int = 50) -> list[str]:
        """整句转换:返回候选列表(首选在前)。空/非法输入 → []。"""
        self._ensure_loaded()
        assert self._lib is not None and self._im is not None
        py = pinyin.strip().lower()
        # libime 只认 a-z 与分隔符 ';非法字符会让 decoder 抛异常
        if not py or any(c for c in py if not (c.isascii() and (
                c.isalpha() or c == "'"))):
            return []
        n = self._lib.lbi_query(
            self._im,
            py.encode("utf-8"),
            self._buf,
            _BUF_SIZE,
        )
        if n <= 0:
            return []
        joined = self._buf.value.decode("utf-8", "replace")
        return [c for c in joined.split("\n") if c][:limit]

    def handle_commit(self, pinyin: str, hanzi: str) -> None:
        """用户词频钩子;libime 用户词库持久化留待后续。"""

    def close(self) -> None:
        if self._lib is not None and self._im is not None:
            self._lib.lbi_destroy(self._im)
            self._im = None
            self._lib = None
            self._loaded = False
