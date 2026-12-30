"""IBus 引擎本体:逐键拦截 + preedit + 候选窗 + 上屏。

职责边界:
  - 只做 IBus 引擎外壳:按键分类、组串管理、候选表、commit、词库自动更新调度
  - 拼音转换引擎分层装配:pinyin_libime.ime.libime_engine(LibimePinyinEngine)
    → 纯 Python 词库引擎(PinyinEngine)→ stub(原样回显),
    惰性导入、逐层降级,任何一层缺失都不影响其他层

行为规格:
  - 字母 a-z 与 `'` 进组串;状态化垫片可用时 preedit 显示「已选汉字+剩余拼音」,
    数字选前缀词后剩余拼音继续组串(逐字选词),否则整句直出(无状态退化);
    数字 1-9 选当前页候选;Space 上屏首选 / Enter 上屏原始拼音;
    Backspace 删末字符;Esc 清空。
  - 候选窗可见时 `,` `.` `-` `=` `[` `]` 翻页;不可见时按标点逻辑处理:
    组串中先上屏当前候选再追加全角标点,非组串直接输出全角标点,
    数字后半角放行(如 3.14)。标点表照搬 fcitx5 官方 punc.mb.zh_CN
    (含 \\→、^→……_→——`→·~→～ 等);" 和空闲态的 ' 为成对引号(开/闭交替),
    组串中 ' 仍是隔音符;# $ % { } 半角直通(上游默认)。
    Page_Up/Page_Down 恒为翻页。Ctrl/Alt/Super 一律放行;开头不能是 `'`。
  - 学习:整段选词上屏前把词句写入用户语言模型 bigram 历史(即时持久化到
    ~/.local/state/pinyin-libime/user.bigram,fcitx5 同款)——逐字选过一次的
    常用语,下次同样的拼音串自动排到首选。
  - commit 后调 engine.handle_commit(pinyin, hanzi)(契约接口,stub 是 no-op)。

日志:全程 logging.INFO(组串变化、commit);所有入口都有异常兜底,
引擎进程崩溃会被 ibus-daemon 记住,这里务必稳。
"""
from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

import gi

gi.require_version("IBus", "1.0")
from gi.repository import IBus, GLib  # noqa: E402

from pinyin_libime import config  # noqa: E402  (用户首选项,容错读取)

logger = logging.getLogger(__name__)

# ----- 组件 / 引擎标识(与 packaging/ibus/pinyin-libime.xml 保持一致) -----
COMPONENT_NAME = "org.pinyinlibime.IBus"
COMPONENT_DESCRIPTION = "Intelligent Pinyin (libime engine)"
COMPONENT_VERSION = "1.1.0"
ENGINE_NAME = "pinyin-libime"
ENGINE_LONGNAME = "智能拼音"
ENGINE_DESCRIPTION = "智能拼音 —— libime 整句引擎,纯本地运行"
ENGINE_LANGUAGE = "zh"
ENGINE_LICENSE = "MIT"
ENGINE_AUTHOR = "mini-mind"
ENGINE_HOMEPAGE = "https://github.com/mini-mind/pinyin-libime"
ENGINE_LAYOUT = "us"
ENGINE_SYMBOL = "拼"
ENGINE_ICON = "pinyin-libime"  # 打包态: hicolor 主题图标名(配合 debian/install)

# ----- 行为参数 -----
DEFAULT_PAGE_SIZE = config.get_settings()["page_size"]  # 默认每页候选数(首选项可改 3..9)

# 首选项命令(GNOME 设置/ibus-setup 的齿轮拉起;找到才登记,找不到齿轮隐藏)
ENGINE_SETUP_CMD = os.path.join(
    os.path.expanduser("~"), ".local/bin/pinyin-libime-setup"
)
if not os.path.isfile(ENGINE_SETUP_CMD):
    ENGINE_SETUP_CMD = ""

# 中文标点映射(照搬 fcitx5-chinese-addons 官方 punc.mb.zh_CN 的默认形态,
# 2026-12 取自上游 master)。候选窗不可见时:组串中先上屏当前候选再追加;
# 数字后半角放行(如 3.14);英文模式不经过这里。
# 与上游的差异(有意为之):
#   - # $ % { } 上游默认半角直通(循环第二项才是全角)——照搬直通,不碍编程;
#   - , . - = [ ] 兼职候选窗翻页(见 _PUNCT_PAGE_KEYS),空闲时输出全角形态
#     (上游 - = 无条目放行半角,这里按主流输入法给全角,已记录);
#   - 上游的多次按键循环形态(如 [ → 【「『❲［[)不做,取第一形态。
_PUNCT_MAP = {
    IBus.KEY_grave: "·",          # 间隔号(上游循环第二项,主流输入法默认)
    IBus.KEY_underscore: "——",
    IBus.KEY_asciicircum: "……",
    IBus.KEY_exclam: "！",
    IBus.KEY_question: "？",
    IBus.KEY_semicolon: "；",
    IBus.KEY_colon: "：",
    IBus.KEY_backslash: "、",      # 顿号(上游官方映射)
    IBus.KEY_less: "《",
    IBus.KEY_greater: "》",
    IBus.KEY_parenleft: "（",
    IBus.KEY_parenright: "）",
    IBus.KEY_asciitilde: "～",
}
# 成对标点(官方 " → “ ”、' → ‘ ’):每次按键在开/闭之间交替。
# 注意 ' 在组串中仍是隔音符(_match_key 里先于这里判断),空闲时才是引号。
_PUNCT_PAIRED = {
    IBus.KEY_quotedbl: ("“", "”"),
    IBus.KEY_apostrophe: ("‘", "’"),
}
# 开引号 → (开, 闭),_handle_press 按 _pair_open 交替取
_PAIR_CHARS = {open_c: (open_c, close_c)
               for open_c, close_c in _PUNCT_PAIRED.values()}
# 候选窗可见时优先翻页、不可见时按标点处理的键:(全角标点, 翻页方向)
_PUNCT_PAGE_KEYS = {
    IBus.KEY_comma: ("，", "up"),
    IBus.KEY_period: ("。", "down"),
    IBus.KEY_minus: ("－", "up"),
    IBus.KEY_equal: ("＝", "down"),
    IBus.KEY_bracketleft: ("【", "up"),
    IBus.KEY_bracketright: ("】", "down"),
}
# 全角标点 → 翻页方向(_handle_press 按字符反查)
_PUNCT_PAGE_DIRS = {ch: d for ch, d in _PUNCT_PAGE_KEYS.values()}

# 模糊音热生效:进程内记录上次注入的位掩码,变了才调垫片
_last_fuzzy_mask: int | None = None


def _apply_fuzzy(engine, mask: int) -> None:
    """把模糊音位掩码注入拼音引擎(垫片/引擎不支持时静默跳过)。"""
    global _last_fuzzy_mask
    if mask == _last_fuzzy_mask:
        return
    setter = getattr(engine, "set_fuzzy_flags", None)
    if callable(setter) and setter(mask):
        _last_fuzzy_mask = mask
        logger.info("模糊音已应用: mask=%#x", mask)

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _icon_path() -> str:
    """解析引擎图标:已安装的 hicolor 图标优先,dev 环境回退仓库内 logo。"""
    try:
        hicolor = sorted(
            Path("/usr/share/icons/hicolor/128x128/apps").glob("pinyin-libime*.png")
        )
        if hicolor:
            return str(hicolor[0])
        logo = _REPO_ROOT / "src" / "pinyin_libime" / "resources" / "logo-128.png"
        if logo.is_file():
            return str(logo)
    except Exception:
        logger.exception("_icon_path 解析失败,回退主题图标名")
    return ENGINE_ICON


# ---------------------------------------------------------------------------
# 本地拼音引擎装配(冻结契约,勿改调用面)
# ---------------------------------------------------------------------------
_PYIN_ENGINE = None


def _make_stub_engine():
    class _Stub:  # 并行开发兜底:原样回显
        def load(self): pass
        def convert(self, pinyin, limit=50): return [pinyin] if pinyin else []
        def handle_commit(self, pinyin, hanzi): pass

    logger.info("本地拼音引擎不可用,使用 stub(原样回显)")
    return _Stub()


def _make_engine():
    """按优先级构造本地引擎:libime 整句引擎 → WP1 词库引擎 → stub。

    契约:每层构造失败(模块缺失/垫片未编译/数据未装)都降级到下一层,
    引擎进程崩了会被 ibus-daemon 记住,这里宁可降级也不能崩。
    """
    try:
        from pinyin_libime.ime.libime_engine import LibimePinyinEngine

        e = LibimePinyinEngine()
        e.load()
        logger.info("本地拼音引擎: libime 整句引擎")
        return e
    except Exception as exc:
        logger.warning("libime 引擎不可用(%s),尝试 WP1 词库引擎", exc)
    try:
        from pinyin_libime.ime.engine import PinyinEngine

        e = PinyinEngine()
        logger.info("本地拼音引擎: pinyin_libime.ime.engine.PinyinEngine")
        e.load()
        return e
    except Exception:
        logger.exception("词库引擎不可用,回退 stub")
    e = _make_stub_engine()
    try:
        e.load()
    except Exception:
        logger.exception("stub load 失败(忽略)")
    return e


def _get_pinyin_engine():
    """进程内单例:词库 load 只做一次(每个 IBus 引擎实例共享)。"""
    global _PYIN_ENGINE
    if _PYIN_ENGINE is None:
        _PYIN_ENGINE = _make_engine()
    return _PYIN_ENGINE


# ---------------------------------------------------------------------------
# 用户扩展词库每日自动更新(引擎进程内置;PINYIN_LIBIME_AUTO_UPDATE=0 关闭)
#
# 启动 10 分钟后首次检查,之后每小时检查一次;距上次成功 ≥24h 才真正执行
# tools/update_dicts.py(子进程,输出追加到 update.log)。成功后热重载
# 扩展词库(槽位 1 替换,无需重启引擎进程)。任何失败只写日志,不打扰输入。
# ---------------------------------------------------------------------------

AUTO_UPDATE_INTERVAL_SEC = 24 * 3600
AUTO_UPDATE_FIRST_DELAY_SEC = 600      # 引擎启动后首次检查的延迟
AUTO_UPDATE_RECHECK_SEC = 3600         # 未到期时的复查间隔
_STATE_DIR = Path(
    os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))
) / "pinyin-libime"
UPDATE_STAMP = _STATE_DIR / "last-dict-update"
UPDATE_LOG = _STATE_DIR / "update.log"
_auto_update_scheduled = False


def _schedule_auto_update() -> None:
    """进程级调度入口(main() 调用一次)。"""
    global _auto_update_scheduled
    if _auto_update_scheduled or os.environ.get("PINYIN_LIBIME_AUTO_UPDATE") == "0":
        return
    _auto_update_scheduled = True
    GLib.timeout_add_seconds(AUTO_UPDATE_FIRST_DELAY_SEC, _auto_update_tick)


def _auto_update_tick() -> bool:
    try:
        if config.get_settings().get("auto_update", True) and (
            not UPDATE_STAMP.exists()
            or time.time() - UPDATE_STAMP.stat().st_mtime >= AUTO_UPDATE_INTERVAL_SEC
        ):
            _run_auto_update()
    except Exception:
        logger.exception("词库自动更新调度异常(静默忽略)")
    GLib.timeout_add_seconds(AUTO_UPDATE_RECHECK_SEC, _auto_update_tick)
    return False  # 原 source 为一次性,复查由上面的新 timeout 接管


def _run_auto_update() -> None:
    tool = _REPO_ROOT / "tools" / "update_dicts.py"
    if not tool.exists():
        return
    _STATE_DIR.mkdir(parents=True, exist_ok=True)
    logf = open(UPDATE_LOG, "ab", buffering=0)
    try:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        os.write(logf.fileno(), f"\n---- 词库自动更新 {stamp} ----\n".encode())
        proc = GLib.spawn_async(
            [sys.executable, str(tool)],
            cwd=str(_REPO_ROOT),
            standard_output=logf.fileno(),
            standard_error=logf.fileno(),
            flags=GLib.SpawnFlags.DO_NOT_REAP_CHILD,
        )
        logger.info("词库自动更新开始(pid=%d)", proc.pid)
        GLib.child_watch_add(GLib.PRIORITY_DEFAULT, proc.pid, _on_update_exit)
    finally:
        os.close(logf.fileno())  # 子进程持有 dup,父进程可关


def _on_update_exit(pid: int, status: int) -> None:
    try:
        if status != 0:
            logger.warning("词库自动更新失败 pid=%d status=%d(详见 %s)",
                           pid, status, UPDATE_LOG)
            return
        UPDATE_STAMP.touch()
        reload = getattr(_get_pinyin_engine(), "reload_extra_dicts", None)
        reloaded = reload() if callable(reload) else False
        logger.info("词库自动更新完成%s", ",扩展词库已热重载" if reloaded else "")
    except Exception:
        logger.exception("词库自动更新收尾异常(静默忽略)")


class PinyinLibimeEngine(IBus.Engine):
    """智能拼音 IBus 引擎实例(每个输入上下文一个,由 create-engine 拉起)。"""

    def __init__(self, connection, object_path: str) -> None:
        # 镜像 C 的 ibus_engine_new():engine-name / object-path / connection
        # 三个都要在构造时给。object-path 是 construct-only,post-construction
        # 设不了(1.5.34 实测),而 ibus 的 Factory D-Bus 应答直接读返回引擎的
        # object-path —— 不带会变成 NULL,CreateEngine 直接失败。
        super().__init__(connection=connection, object_path=object_path,
                         engine_name=ENGINE_NAME)
        self._pinyin: str = ""
        self._candidates: list[tuple[str, str]] = []  # (显示文本, 上屏文本)
        self._table = None                            # IBus.LookupTable
        self._table_shown: bool = False
        self._props_registered: bool = False
        self._chinese = True   # 中英模式(True=中文,Shift 单击切换)
        self._shift_down = False
        self._shift_solo = True
        self._ctx_mode = False      # 状态化组串(逐字选词)是否可用
        self._after_digit = False   # 数字后半角标点放行(如 3.14)
        self._punct_consumed = False
        self._pair_state: dict[str, bool] = {}  # 各成对标点键独立的开/闭交替
        self._page_size: int = config.get_settings()["page_size"]
        self._pinyin_engine = _get_pinyin_engine()
        _apply_fuzzy(self._pinyin_engine, config.fuzzy_mask(config.get_settings()))
        self._prop = IBus.Property.new(
            key="mode",
            type=IBus.PropType.NORMAL,
            label=IBus.Text.new_from_string(ENGINE_SYMBOL),
            icon=_icon_path(),
            tooltip=IBus.Text.new_from_string(ENGINE_LONGNAME),
            sensitive=True,
            visible=True,
            state=IBus.PropState.UNCHECKED,
        )
        logger.info("引擎实例创建(engine=%s, icon=%s)", ENGINE_NAME, self._prop.get_icon())

    # ---- lifecycle vfuncs ----

    def do_enable(self) -> None:
        logger.info("engine enable")
        self._ensure_properties()

    def do_focus_in(self) -> None:
        logger.info("focus_in")
        self._ensure_properties()

    def do_focus_out(self) -> None:
        logger.info("focus_out → 清空组串与候选表")
        self._reset()

    def do_disable(self) -> None:
        logger.info("engine disable → 清空组串与候选表")
        self._reset()

    def do_property_activate(self, prop_key, prop_state) -> None:
        logger.info("property_activate: %s (state=%s)", prop_key, prop_state)
        if prop_key == "mode":
            self._toggle_chinese_mode()

    def _toggle_chinese_mode(self) -> None:
        self._chinese = not self._chinese
        logger.info("中英模式切换 → %s", "中文" if self._chinese else "英文")
        if not self._chinese:
            self._reset()
        self._refresh_mode_prop()

    def _refresh_mode_prop(self) -> None:
        """面板属性反映当前中英模式。"""
        try:
            prop = IBus.Property.new(
                key="mode",
                type=IBus.PropType.NORMAL,
                label=IBus.Text.new_from_string("中" if self._chinese else "英"),
                icon=_icon_path(),
                tooltip=IBus.Text.new_from_string("Shift 单击或点击此项切换中英文"),
                sensitive=True,
                visible=True,
                state=IBus.PropState.UNCHECKED,
            )
            self.update_property(prop)
        except Exception:
            logger.exception("更新模式属性失败(不影响输入)")

    def _ensure_properties(self) -> None:
        try:
            if not self._props_registered:
                props = IBus.PropList.new()
                props.append(self._prop)
                self.register_properties(props)
                self._props_registered = True
            self.update_property(self._prop)
            self._refresh_mode_prop()
        except Exception:
            logger.exception("注册面板属性失败(不影响输入)")

    # ---- key handling ----

    def do_process_key_event(self, keyval, keycode, state) -> bool:
        try:
            return self._process_key_event(keyval, keycode, state)
        except Exception:
            logger.exception(
                "process_key_event 异常 keyval=%#x keycode=%#x state=%#x(放行兜底)",
                keyval, keycode, state,
            )
            return False

    def _process_key_event(self, keyval, keycode, state) -> bool:
        state = int(state)
        # Shift:记录"单击"(按下后无其他键)用于中英切换;组合键不算单击
        if keyval in (IBus.KEY_Shift_L, IBus.KEY_Shift_R):
            if state & IBus.ModifierType.RELEASE_MASK:
                was_solo = self._shift_down and self._shift_solo
                self._shift_down = False
                if was_solo:
                    self._toggle_chinese_mode()
                    return True
                return False
            self._shift_down = True
            self._shift_solo = True
            return False
        if self._shift_down:
            self._shift_solo = False
        if not self._chinese:
            return False  # 英文模式:除 Shift 切换外全部放行
        if state & (IBus.ModifierType.CONTROL_MASK
                    | IBus.ModifierType.MOD1_MASK
                    | IBus.ModifierType.SUPER_MASK):
            return False  # Ctrl/Alt/Super:一律放行
        action, ch = self._match_key(keyval)
        if action == "PASS":
            return False
        if state & IBus.ModifierType.RELEASE_MASK:
            # 按下会被消费的键,释放也吞掉,避免残缺事件泄给应用
            return self._consumed_on_press(action, ch)
        return self._handle_press(action, ch)

    def _match_key(self, keyval):
        """keyval → (action, char)。action='PASS' 表示与输入法无关,放行。"""
        if IBus.KEY_a <= keyval <= IBus.KEY_z:
            return "letter", chr(keyval)
        if IBus.KEY_A <= keyval <= IBus.KEY_Z:
            return "letter", chr(keyval).lower()  # Shift 大写字母也进组串
        if keyval == IBus.KEY_apostrophe:
            if self._pinyin:
                return "letter", "'"  # 组串中:隔音符(xi'an→西安)
            return "pair", "‘"        # 空闲:成对标点(官方 ' → ‘ ’)
        if keyval == IBus.KEY_quotedbl:
            return "pair", "“"
        if IBus.KEY_1 <= keyval <= IBus.KEY_9:
            return "digit", chr(keyval)
        if keyval == IBus.KEY_0:
            return "digit", "0"
        if keyval in (IBus.KEY_space, getattr(IBus, "KEY_KP_Space", 0xff80)):
            return "space", ""
        if keyval in (IBus.KEY_Return, getattr(IBus, "KEY_KP_Enter", 0xff0a)):
            return "enter", ""
        if keyval == IBus.KEY_BackSpace:
            return "backspace", ""
        if keyval == IBus.KEY_Escape:
            return "escape", ""
        if keyval in (IBus.KEY_Page_Up, getattr(IBus, "KEY_KP_Page_Up", 0xff9a)):
            return "page_up", ""
        if keyval in (IBus.KEY_Page_Down, getattr(IBus, "KEY_KP_Page_Down", 0xff9b)):
            return "page_down", ""
        page_key = _PUNCT_PAGE_KEYS.get(keyval)
        punct = _PUNCT_MAP.get(keyval) or (page_key[0] if page_key else None)
        if punct:
            return "punct", punct
        return "PASS", ""

    def _consumed_on_press(self, action, ch) -> bool:
        """释放事件镜像:按下会被消费的键,释放同样返回 True(吞掉)。"""
        if action == "letter":
            return not (ch == "'" and not self._pinyin)  # 开头 ' 放行
        if action == "digit":
            return self._table_shown
        if action in ("space", "enter", "backspace", "escape"):
            return bool(self._pinyin)
        if action in ("page_up", "page_down"):
            return self._table_shown
        if action in ("punct", "pair"):
            consumed = self._punct_consumed
            self._punct_consumed = False
            return consumed
        return False

    def _ctx_start_if_needed(self) -> bool:
        """进入/延续状态化组串;引擎不支持或失败返回 False(无状态退化)。"""
        if self._ctx_mode:
            return True
        try:
            self._ctx_mode = bool(self._pinyin_engine.ctx_start())
        except Exception:
            logger.exception("ctx_start 异常,退化为无状态组串")
            self._ctx_mode = False
        return self._ctx_mode

    def _ctx_stop(self) -> None:
        self._ctx_mode = False
        try:
            self._pinyin_engine.ctx_end()
        except Exception:
            pass

    def _sync_settings(self) -> None:
        """组串键入前同步首选项。模糊音必须在键入前生效——libime 的 ctx
        lattice 随键入增量构建,键入后改位掩码不会重排已构建的前缀路径。"""
        cfg = config.get_settings()
        self._page_size = cfg["page_size"]
        _apply_fuzzy(self._pinyin_engine, config.fuzzy_mask(cfg))

    def _handle_press(self, action, ch) -> bool:
        if action == "letter":
            if ch == "'" and not self._pinyin:
                return False  # 开头不能是 '
            self._sync_settings()
            self._after_digit = False
            if self._ctx_start_if_needed():
                try:
                    self._pinyin_engine.ctx_type(ch)
                except Exception:
                    logger.exception("ctx_type 异常,退化为无状态组串")
                    self._ctx_stop()
            self._pinyin += ch
            logger.info("组串: %r", self._pinyin)
            self._refresh()
            return True

        if action == "digit":
            if ch == "0":
                # 页大小 9 无第 10 候:组串中吞掉,否则放行并记数字态
                if self._table_shown:
                    return True
                self._after_digit = True
                return False
            if not self._table_shown:
                self._after_digit = True
                return False  # 候选表不可见:数字放行
            self._pick_digit(int(ch))
            return True

        if action == "space":
            if not self._pinyin:
                return False
            if not self._candidates:
                self._commit(self._pinyin, self._pinyin)  # 无候选:原始拼音
                return True
            # 空格 = 选中当前高亮候选(默认首选;翻页后为当前页首项)。
            # 整句候选直接上屏;前缀词/单字选中后剩余拼音继续组串等待
            # 后续选取,不再自动拼接第一页首选补完整句。
            self._select_index(self._current_index())
            return True

        if action == "enter":
            if not self._pinyin:
                return False
            self._commit(self._pinyin, self._pinyin)  # 原始拼音
            return True

        if action == "backspace":
            if not self._pinyin:
                return False
            self._after_digit = False
            if self._ctx_mode:
                try:
                    self._pinyin_engine.ctx_backspace()
                except Exception:
                    logger.exception("ctx_backspace 异常,退化为无状态组串")
                    self._ctx_stop()
            self._pinyin = self._pinyin[:-1]
            logger.info("组串: %r (backspace)", self._pinyin)
            self._refresh()
            return True

        if action == "escape":
            if not self._pinyin:
                return False
            logger.info("Esc → 清空组串")
            self._reset()
            return True

        if action == "pair":
            # 成对标点(" → “ ”、' → ‘ ’):各自开/闭交替;组串中先上屏当前最佳
            open_c, close_c = _PAIR_CHARS[ch]
            opening = self._pair_state.get(ch, True)
            out = open_c if opening else close_c
            self._pair_state[ch] = not opening
            if self._pinyin:
                if self._ctx_mode:
                    self._commit_stateful_best()
                elif self._candidates:
                    self._commit(self._candidates[0][1], self._pinyin)
                else:
                    self._commit(self._pinyin, self._pinyin)
            elif self._after_digit:
                return False  # 数字后半角场景(如 3'5")放行
            self.commit_text(IBus.Text.new_from_string(out))
            self._after_digit = False
            self._punct_consumed = True
            logger.info("成对标点: %r(下次→%s)", out, "开" if not opening else "闭")
            return True

        if action == "punct":
            if self._table_shown and self._table is not None \
                    and ch in _PUNCT_PAGE_DIRS:
                # 候选窗可见:逗号/句号/减号等号方括号优先翻页,标点退居其次
                if _PUNCT_PAGE_DIRS[ch] == "up":
                    self._table.page_up()
                else:
                    self._table.page_down()
                logger.info("标点键翻页: %r (%s)", ch, _PUNCT_PAGE_DIRS[ch])
                self.update_lookup_table(self._table, True)
                self._punct_consumed = True
                return True
            if self._pinyin:
                # 组串中:先上屏当前最佳(已选+剩余首选),再追加全角标点
                if self._ctx_mode:
                    self._commit_stateful_best()
                elif self._candidates:
                    self._commit(self._candidates[0][1], self._pinyin)
                else:
                    self._commit(self._pinyin, self._pinyin)
                self.commit_text(IBus.Text.new_from_string(ch))
                self._after_digit = False
                self._punct_consumed = True
                logger.info("标点跟随上屏: %r", ch)
                return True
            if self._after_digit:
                return False  # 数字后半角场景(如 3.14)放行
            self.commit_text(IBus.Text.new_from_string(ch))
            self._after_digit = False
            self._punct_consumed = True
            logger.info("中文标点: %r", ch)
            return True

        if action in ("page_up", "page_down"):
            if not self._table_shown or self._table is None:
                return False  # 候选表不可见:翻页键放行
            if action == "page_up":
                self._table.page_up()
            else:
                self._table.page_down()
            logger.info("%s → 光标 pos=%d", action, self._table.get_cursor_pos())
            self.update_lookup_table(self._table, True)
            return True

        return False

    def _commit_stateful_best(self, idx: int = 0) -> None:
        """标点跟随上屏专用:选 idx 处候选后,把剩余拼音按首选自动补完整句
        一次性上屏。空格/数字选词走 _select_index,绝不自动拼接剩余首选。"""
        eng = self._pinyin_engine
        try:
            first = True
            for _ in range(16):
                if not eng.ctx_candidates(limit=1):
                    break
                eng.ctx_select(idx if first else 0)
                first = False
                if eng.ctx_is_selected():
                    self._learn_selected(eng)
                    self._commit(eng.ctx_selected_sentence(), self._pinyin)
                    return
        except Exception:
            logger.exception("状态化整句上屏异常")
        self._commit(self._pinyin, self._pinyin)  # 兜底:原始拼音

    def _learn_selected(self, eng) -> None:
        """整段选中、上屏前调用:把词句写进用户语言模型 bigram 历史。

        这是"常用语排第一"的正解(fcitx5 同款):逐字选过一次的词句,
        下次同样的拼音串会被历史加分直接排到首位。失败只记日志。
        """
        try:
            if eng.learn():
                logger.info("学习: %r", eng.ctx_selected_sentence())
        except Exception:
            logger.exception("学习异常(忽略,不影响上屏)")

    def _current_index(self) -> int:
        """当前高亮候选的全局下标:默认 0(首选),翻页后跟随当前页。"""
        if self._table is None:
            return 0
        pos = self._table.get_cursor_pos()
        return pos if pos < len(self._candidates) else 0

    def _pick_digit(self, n: int) -> None:
        """选当前页第 n 个候选(候选表可见时才进来)。"""
        page = self._table.get_cursor_pos() // self._page_size if self._table else 0
        index = page * self._page_size + (n - 1)
        if index >= len(self._candidates):
            logger.info("数字 %d: 当前页无此候选(index=%d 共%d个),忽略",
                        n, index, len(self._candidates))
            return
        self._select_index(index)

    def _select_index(self, index: int) -> None:
        """选中候选表全局下标 index(空格/数字共用)。

        整句候选选中后学习并上屏;前缀词/单字选中后剩余拼音继续组串
        (候选窗刷新,等待后续选取),不自动拼接剩余首选。
        无状态降级路径选完后直接上屏该候选文本。
        """
        if index < 0 or index >= len(self._candidates):
            return
        if self._ctx_mode:
            eng = self._pinyin_engine
            try:
                eng.ctx_select(index)
                if eng.ctx_is_selected():
                    self._learn_selected(eng)
                    self._commit(eng.ctx_selected_sentence(), self._pinyin)
                else:
                    self._refresh()  # 选中前缀词:候选窗继续给剩余拼音
                return
            except Exception:
                logger.exception("状态化选词异常,退化为无状态")
                self._ctx_stop()
        _display, text = self._candidates[index]
        logger.info("选中候选 %d → %r", index, text)
        self._commit(text, self._pinyin)

    # ---- composition refresh ----

    def _refresh(self) -> None:
        """组串变化后的统一刷新:preedit + 本地候选。"""
        if not self._pinyin:
            self._reset()
            return
        # 每页候选数热生效(一次 stat,mtime 变了才重新解析);
        # 模糊音在键入前同步(见 _sync_settings),这里不重复
        self._page_size = config.get_settings()["page_size"]
        preedit = self._pinyin
        if self._ctx_mode:
            try:
                preedit = self._pinyin_engine.ctx_preedit() or self._pinyin
            except Exception:
                pass
        self._update_preedit(preedit)
        self._rebuild_candidates()

    def _update_preedit(self, text: str) -> None:
        text_obj = IBus.Text.new_from_string(text)
        # 1.5.34 的 append_attribute 签名是 (type, value, start, end),
        # 不再是旧式的 IBus.Attribute 对象(实测)
        text_obj.append_attribute(IBus.AttrType.UNDERLINE,
                                  IBus.AttrUnderline.SINGLE, 0, len(text))
        self.update_preedit_text(text_obj, len(text), True)

    def _rebuild_candidates(self) -> None:
        py = self._pinyin
        cands: list[tuple[str, str]] = []
        try:
            if self._ctx_mode:
                local = self._pinyin_engine.ctx_candidates(limit=50) or []
            else:
                local = self._pinyin_engine.convert(py, limit=50) or []
        except Exception:
            logger.exception("本地 convert 异常(忽略,继续空候选)")
            local = []
        logger.info("rebuild: py=%r local=%d", py, len(local))
        seen: set[str] = set()
        for item in local:
            text = str(item)
            if not text or text in seen:
                continue
            seen.add(text)
            cands.append((text, text))
        self._candidates = cands  # ← 状态里必须存,数字选词/Space首选都读它

        table = IBus.LookupTable.new(self._page_size, 0, True, False)
        for label in "123456789":
            table.append_label(IBus.Text.new_from_string(label))
        for display, _text in cands:
            table.append_candidate(IBus.Text.new_from_string(display))
        self._table = table

        if cands:
            self.update_lookup_table(table, True)
            self._table_shown = True
            logger.info("候选表: %s", [d for d, _t in cands[:self._page_size]])
        else:
            self.hide_lookup_table()
            self._table_shown = False

    def _commit(self, hanzi: str, pinyin: str) -> None:
        logger.info("commit: pinyin=%r hanzi=%r", pinyin, hanzi)
        self.commit_text(IBus.Text.new_from_string(hanzi))
        self._reset()
        try:
            self._pinyin_engine.handle_commit(pinyin, hanzi)
        except Exception:
            logger.exception("handle_commit 异常(忽略,不影响上屏)")

    def _reset(self) -> None:
        if self._pinyin or self._candidates or self._table_shown:
            logger.info("reset: 清空组串 %r", self._pinyin)
        self._pinyin = ""
        self._candidates = []
        self._table = None
        self._table_shown = False
        self._after_digit = False
        self._ctx_stop()
        try:
            self.hide_preedit_text()
        except Exception:
            pass
        try:
            self.hide_lookup_table()
        except Exception:
            pass
