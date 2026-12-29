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
            [str(p) for p in _SHIM_CANDIDATES], "PINYIN_LIBIME_SHIM"
        )
        if not shim:
            raise FileNotFoundError(
                "libime_shim.so 未编译: 运行 tools/build_libime_shim.sh"
            )

        dict_path = self._dict_path or _first_existing(
            _DICT_CANDIDATES, "PINYIN_LIBIME_PINYIN_DICT"
        )
        if not dict_path:
            found = glob.glob("/usr/share/**/dict.converted", recursive=True)
            dict_path = found[0] if found else None
        if not dict_path:
            raise FileNotFoundError("未找到 libime 系统拼音词库 (dict)")
        lm_path = self._lm_path or _first_existing(
            _LM_CANDIDATES, "PINYIN_LIBIME_LM"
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
        self._ctx = None
        self._loaded = True
        # 拼写纠正(内置 Qwerty 相邻键档案),PINYIN_LIBIME_NO_CORRECTION=1 关闭
        if not os.environ.get("PINYIN_LIBIME_NO_CORRECTION"):
            lib.lbi_set_correction.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib.lbi_set_correction.restype = ctypes.c_int
            lib.lbi_set_correction(self._im, 1)
            logger.info("libime 拼写纠正已启用 (Qwerty)")
        # 用户扩展词库:单文件 PINYIN_LIBIME_EXTRA_DICT + 词库目录
        # (默认 ~/.local/share/pinyin-libime/dicts)。合并为一个文件走单槽加载
        # ——多槽位同时挂载在 libime 1.0.11 上有候选相互干扰的问题。
        self.reload_extra_dicts()
        self._setup_ctx_bindings()
        # 用户语言模型历史(打字学习成果,fcitx5 user bigram 同款)
        self._user_model_path = os.environ.get(
            "PINYIN_LIBIME_USER_MODEL",
            str(Path.home() / ".local/state/pinyin-libime/user.bigram"),
        )
        self.load_user_model(self._user_model_path)
        logger.info(
            "libime 引擎就绪: dict=%s lm=%s user_model=%s",
            dict_path, lm_path, self._user_model_path,
        )

    def _extra_dict_files(self) -> list[Path]:
        files: list[Path] = []
        extra = os.environ.get("PINYIN_LIBIME_EXTRA_DICT")
        if extra and Path(extra).exists():
            files.append(Path(extra))
        extra_dir = os.environ.get(
            "PINYIN_LIBIME_EXTRA_DICT_DIR",
            str(Path.home() / ".local/share/pinyin-libime/dicts"),
        )
        extra_dir_path = Path(extra_dir)
        if extra_dir_path.is_dir():
            files += sorted(
                p for p in extra_dir_path.glob("*")
                if p.suffix.lower() in (".dict", ".txt")
                and not p.name.startswith(".")
            )
        return files

    def reload_extra_dicts(self) -> bool:
        """重算合并并热重载扩展词库(槽位 1)。自动更新完成后调用,
        无需重启引擎进程。返回是否加载。"""
        self._ensure_loaded()
        files = self._extra_dict_files()
        if not files:
            return False
        try:
            merged = self._merge_extra_dicts(files, files[-1].parent)
            self.load_extra_dict(str(merged), idx=1)
            return True
        except Exception as exc:
            logger.warning("扩展词库合并/加载失败: %s", exc)
            return False

    @staticmethod
    def _merge_extra_dicts(files: list[Path], dest_dir: Path) -> Path:
        """把多个词库文件合并成一个:同词同拼音保留最高概率。"""
        dest_dir.mkdir(parents=True, exist_ok=True)
        merged: dict[tuple[str, str], float] = {}
        order: dict[tuple[str, str], str] = {}
        for f in files:
            try:
                for line in f.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    tokens = line.split()
                    if len(tokens) < 2:
                        continue
                    key = (tokens[0], tokens[1])
                    prob = float(tokens[2]) if len(tokens) > 2 else 0.0
                    if key not in merged or prob > merged[key]:
                        merged[key] = prob
                        order[key] = line
            except Exception as exc:
                logger.warning("扩展词库读取失败 %s: %s", f, exc)
        dest = dest_dir / ".merged.txt"
        with open(dest, "w", encoding="utf-8") as fout:
            fout.write("\n".join(order.values()) + "\n")
        logger.info(
            "扩展词库合并:%d 个文件 → %d 词条 (%s)", len(files), len(order), dest
        )
        return dest

    def _setup_ctx_bindings(self) -> None:
        """状态化上下文接口的 ctypes 绑定;垫片过旧(无符号)则保持不可用。"""
        lib = self._lib
        sig = {
            "lbi_ctx_new": (ctypes.c_void_p, [ctypes.c_void_p]),
            "lbi_ctx_free": (None, [ctypes.c_void_p]),
            "lbi_ctx_type": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_char_p]),
            "lbi_ctx_backspace": (ctypes.c_int, [ctypes.c_void_p]),
            "lbi_ctx_clear": (None, [ctypes.c_void_p]),
            "lbi_ctx_candidates": (
                ctypes.c_int,
                [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int],
            ),
            "lbi_ctx_select": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_int]),
            "lbi_ctx_selected": (ctypes.c_int, [ctypes.c_void_p]),
            "lbi_ctx_learn": (ctypes.c_int, [ctypes.c_void_p]),
            "lbi_user_model_load": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_char_p]),
            "lbi_user_model_save": (ctypes.c_int, [ctypes.c_void_p, ctypes.c_char_p]),
            "lbi_ctx_selected_sentence": (
                ctypes.c_int,
                [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int],
            ),
            "lbi_ctx_preedit": (
                ctypes.c_int,
                [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int],
            ),
            "lbi_ctx_rest_pinyin": (
                ctypes.c_int,
                [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int],
            ),
        }
        for name, (restype, argtypes) in sig.items():
            fn = getattr(lib, name, None)
            if fn is None:
                return
            fn.restype = restype
            fn.argtypes = argtypes
        self._ctx = None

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
        """用户词频钩子;学习走 learn() → 用户语言模型历史(learn 后即持久化)。"""

    def learn(self) -> bool:
        """整段选中后把已选词句写入用户语言模型历史(下次同拼音串首选)。

        仅状态化路径有效(ctx 处于 selected 态);垫片过旧返回 False。
        """
        if self._lib is None or self._ctx is None:
            return False
        fn = getattr(self._lib, "lbi_ctx_learn", None)
        if fn is None:
            return False
        if fn.argtypes is None:
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = ctypes.c_int
        try:
            r = fn(self._ctx)
            if r == 1:  # 垫片:1=已学习(selected),0=未整段选中(libime no-op)
                # 学习即持久化(人工打字频率,文件 KB 级,进程被杀也不丢)
                self.save_user_model()
                return True
            return False
        except Exception:
            logger.exception("ctx_learn 异常(忽略)")
            return False

    def load_user_model(self, path: str) -> bool:
        """载入用户语言模型历史(文件缺失不算错误)。"""
        if self._lib is None or self._im is None:
            return False
        fn = getattr(self._lib, "lbi_user_model_load", None)
        if fn is None:
            return False
        if fn.argtypes is None:
            fn.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            fn.restype = ctypes.c_int
        try:
            ok = fn(self._im, str(path).encode("utf-8")) == 0
            if ok and Path(path).exists():
                logger.info("用户语言模型历史已载入: %s", path)
            return ok
        except Exception:
            logger.exception("user_model_load 异常(忽略)")
            return False

    def save_user_model(self, path: str | None = None) -> bool:
        """持久化用户语言模型历史(每次学习后调用;文件 KB 级)。"""
        if self._lib is None or self._im is None:
            return False
        path = path or self._user_model_path
        fn = getattr(self._lib, "lbi_user_model_save", None)
        if fn is None:
            return False
        if fn.argtypes is None:
            fn.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            fn.restype = ctypes.c_int
        try:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            return fn(self._im, str(p).encode("utf-8")) == 0
        except Exception:
            logger.exception("user_model_save 异常(忽略)")
            return False

    def set_fuzzy_flags(self, mask: int) -> bool:
        """注入用户模糊音位(libime PinyinFuzzyFlag 位或,见 config.py)。

        垫片过旧(无 lbi_set_fuzzy_flags 符号)返回 False,调用方静默跳过。
        """
        if self._lib is None or self._im is None:
            return False
        fn = getattr(self._lib, "lbi_set_fuzzy_flags", None)
        if fn is None:
            logger.info("垫片无模糊音接口(过旧),忽略 mask=%#x", mask)
            return False
        if fn.argtypes is None:
            fn.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            fn.restype = ctypes.c_int
        try:
            return fn(self._im, int(mask)) == 0
        except Exception:
            logger.exception("set_fuzzy_flags 异常(忽略)")
            return False

    def load_extra_dict(self, path: str, idx: int = 1) -> None:
        """加载用户扩展词库:文本(.txt,「汉字 拼音'拼音 [概率]」)或
        libime 二进制(.dict,如社区 zhwiki 词库)。失败抛 RuntimeError。"""
        self._ensure_loaded()
        fn = getattr(self._lib, "lbi_load_extra_dict_at", None) or getattr(
            self._lib, "lbi_load_extra_dict", None
        )
        if fn is None or self._im is None:
            raise RuntimeError("垫片无扩展词库接口")
        if fn is getattr(self._lib, "lbi_load_extra_dict_at", None):
            fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p]
            ok = fn(self._im, int(idx), str(path).encode("utf-8")) == 0
        else:
            fn.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            ok = fn(self._im, str(path).encode("utf-8")) == 0
        if not ok:
            raise RuntimeError(f"扩展词库加载失败: {path}")
        logger.info("扩展词库已加载[%d]: %s", idx, path)

    # ---- 状态化上下文(v2 逐字选词):垫片过旧时 ctx_start 返回 False ----

    def ctx_start(self) -> bool:
        """开一个新的状态化组串上下文;可用返回 True。"""
        self._ensure_loaded()
        self.ctx_end()
        if not hasattr(self._lib, "lbi_ctx_new"):
            return False
        ctx = self._lib.lbi_ctx_new(self._im)
        if not ctx:
            return False
        self._ctx = ctypes.c_void_p(ctx)
        return True

    def ctx_end(self) -> None:
        if getattr(self, "_ctx", None) is not None:
            try:
                self._lib.lbi_ctx_free(self._ctx)
            except Exception:
                pass
            self._ctx = None

    def _ctx_call(self, name: str, *args) -> int:
        fn = getattr(self._lib, name, None)
        if fn is None or self._ctx is None:
            raise RuntimeError("状态化上下文不可用")
        rc = fn(self._ctx, *args)
        if rc != 0:
            raise RuntimeError(f"{name} 失败 rc={rc}")
        return rc

    def ctx_type(self, s: str) -> None:
        self._ctx_call("lbi_ctx_type", s.encode("utf-8"))

    def ctx_backspace(self) -> None:
        self._ctx_call("lbi_ctx_backspace")

    def ctx_reset(self) -> None:
        if self._ctx is not None:
            try:
                self._lib.lbi_ctx_clear(self._ctx)
            except Exception:
                pass

    def ctx_candidates(self, limit: int = 50) -> list[str]:
        self._ensure_loaded()
        if self._ctx is None or not hasattr(self._lib, "lbi_ctx_candidates"):
            return []
        buf = ctypes.create_string_buffer(_BUF_SIZE)
        self._lib.lbi_ctx_candidates(self._ctx, buf, _BUF_SIZE)
        joined = buf.value.decode("utf-8", "replace")
        return [c for c in joined.split("\n") if c][:limit]

    def ctx_select(self, idx: int) -> None:
        self._ctx_call("lbi_ctx_select", int(idx))

    def ctx_is_selected(self) -> bool:
        fn = getattr(self._lib, "lbi_ctx_selected", None)
        if fn is None or self._ctx is None:
            return False
        return fn(self._ctx) == 1

    def ctx_selected_sentence(self) -> str:
        buf = ctypes.create_string_buffer(_BUF_SIZE)
        self._lib.lbi_ctx_selected_sentence(self._ctx, buf, _BUF_SIZE)
        return buf.value.decode("utf-8", "replace")

    def ctx_preedit(self) -> str:
        """混合预编辑:已选汉字 + 剩余拼音(如「各司qizhi」)。"""
        buf = ctypes.create_string_buffer(_BUF_SIZE)
        self._lib.lbi_ctx_preedit(self._ctx, buf, _BUF_SIZE)
        return buf.value.decode("utf-8", "replace")

    def ctx_rest_pinyin(self) -> str:
        buf = ctypes.create_string_buffer(_BUF_SIZE)
        self._lib.lbi_ctx_rest_pinyin(self._ctx, buf, _BUF_SIZE)
        return buf.value.decode("utf-8", "replace")

    def close(self) -> None:
        self.ctx_end()
        if self._lib is not None and self._im is not None:
            self._lib.lbi_destroy(self._im)
            self._im = None
            self._lib = None
            self._loaded = False
