"""IBus 引擎本体:逐键拦截 + preedit + 候选窗 + 上屏。

职责边界(WP2,冻结规格):
  - 只做 IBus 引擎外壳:按键分类、组串管理、候选表、commit、云整句注入点
  - 拼音转换引擎由并行工作包提供(doubao_input.ime.engine.PinyinEngine),
    惰性导入、存在即用、不存在用内置 stub(原样回显),互不阻塞
  - 云整句 provider 通过 self._cloud_provider 注入(集成阶段连线):
      provider(pinyin: str, callback: Callable[[str | None], None]) -> None
      provider 立即返回,结果(整句汉字或 None)由 provider 用 GLib.idle_add
      在 GTK 主线程回调;若回调时组串未变,把云整句插到候选表首位
      (显示文本加「云」前缀,上屏必须是无前缀的纯汉字)

行为规格:
  - 字母 a-z 与 `'` 进组串;状态化垫片可用时 preedit 显示「已选汉字+剩余拼音」,
    数字选前缀词后剩余拼音继续组串(逐字选词),否则整句直出(无状态退化);
    数字 1-9 选当前页候选;Space 上屏首选 / Enter 上屏原始拼音;
    Backspace 删末字符;Esc 清空;Page_Up/Page_Down 翻页(仅候选表可见时);
    中文标点(,。;:?!()<>)自动上屏当前候选并追加全角标点,数字后放行半角;
    Ctrl/Alt/Super 一律放行;开头不能是 `'`。
  - 组串 ≥6 字符且 ≥2 音节时,600ms GLib 防抖后调云 provider(存在才调)。
  - commit 后调 engine.handle_commit(pinyin, hanzi)(契约接口,stub 是 no-op)。

日志:全程 logging.INFO(组串变化、commit、云回调);所有入口都有异常兜底,
引擎进程崩溃会被 ibus-daemon 记住,这里务必稳。
"""
from __future__ import annotations

import logging
import os
import re
import sys
import time
from pathlib import Path

import gi

gi.require_version("IBus", "1.0")
from gi.repository import IBus, GLib  # noqa: E402

logger = logging.getLogger(__name__)

# ----- 组件 / 引擎标识(与 packaging/ibus/doubao-input.xml 保持一致) -----
COMPONENT_NAME = "com.doubao.Input.IBus"
COMPONENT_DESCRIPTION = "Intelligent Pinyin (libime engine)"
COMPONENT_VERSION = "1.1.0"
ENGINE_NAME = "doubao-pinyin"
ENGINE_LONGNAME = "智能拼音"
ENGINE_DESCRIPTION = "智能拼音 —— libime 整句引擎 + 豆包云整句转换"
ENGINE_LANGUAGE = "zh"
ENGINE_LICENSE = "MIT"
ENGINE_AUTHOR = "wurong98"
ENGINE_HOMEPAGE = "https://github.com/wurong98/doubao-input-for-linux"
ENGINE_LAYOUT = "us"
ENGINE_SYMBOL = "拼"
ENGINE_ICON = "doubao-input"  # 打包态: hicolor 主题图标名(配合 debian/install)

# ----- 行为参数 -----
PAGE_SIZE = 9            # 候选窗每页数量,labels 1..9
CLOUD_MIN_LEN = 6        # 组串至少这么长才触发云转换
CLOUD_MIN_SYLLABLES = 2  # 且至少这么多个音节
CLOUD_DEBOUNCE_MS = 600  # 云转换防抖

# 中文标点映射(IBus keyval → 全角)。组串中先上屏当前候选再追加;
# 数字后半角放行(如 3.14);英文模式不经过这里。
_PUNCT_MAP = {
    IBus.KEY_comma: "，",
    IBus.KEY_period: "。",
    IBus.KEY_semicolon: "；",
    IBus.KEY_colon: "：",
    IBus.KEY_question: "？",
    IBus.KEY_exclam: "！",
    IBus.KEY_parenleft: "（",
    IBus.KEY_parenright: "）",
    IBus.KEY_less: "《",
    IBus.KEY_greater: "》",
}

_REPO_ROOT = Path(__file__).resolve().parents[3]

# 近似音节统计:连续元音串算一个音节(nihao→i/ao 2 个,wo'ai→o/ai 2 个)。
# 只用来当云转换的触发门槛,不追求语言学精确。
_VOWEL_RUN = re.compile(r"[aeiouv]+")


def _icon_path() -> str:
    """解析引擎图标:已安装的 hicolor 图标优先,dev 环境回退仓库内 logo。"""
    try:
        hicolor = sorted(
            Path("/usr/share/icons/hicolor/128x128/apps").glob("doubao-input*.png")
        )
        if hicolor:
            return str(hicolor[0])
        logo = _REPO_ROOT / "src" / "doubao_input" / "resources" / "logo-128.png"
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
        from doubao_input.ime.libime_engine import LibimePinyinEngine

        e = LibimePinyinEngine()
        e.load()
        logger.info("本地拼音引擎: libime 整句引擎")
        return e
    except Exception as exc:
        logger.warning("libime 引擎不可用(%s),尝试 WP1 词库引擎", exc)
    try:
        from doubao_input.ime.engine import PinyinEngine

        e = PinyinEngine()
        logger.info("本地拼音引擎: doubao_input.ime.engine.PinyinEngine")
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
# 用户扩展词库每日自动更新(引擎进程内置;DOUBAO_IME_AUTO_UPDATE=0 关闭)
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
) / "doubao-input"
UPDATE_STAMP = _STATE_DIR / "last-dict-update"
UPDATE_LOG = _STATE_DIR / "update.log"
_auto_update_scheduled = False


def _schedule_auto_update() -> None:
    """进程级调度入口(main() 调用一次)。"""
    global _auto_update_scheduled
    if _auto_update_scheduled or os.environ.get("DOUBAO_IME_AUTO_UPDATE") == "0":
        return
    _auto_update_scheduled = True
    GLib.timeout_add_seconds(AUTO_UPDATE_FIRST_DELAY_SEC, _auto_update_tick)


def _auto_update_tick() -> bool:
    try:
        if not UPDATE_STAMP.exists() or (
            time.time() - UPDATE_STAMP.stat().st_mtime >= AUTO_UPDATE_INTERVAL_SEC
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


class DoubaoPinyinEngine(IBus.Engine):
    """豆包拼音 IBus 引擎实例(每个输入上下文一个,由 create-engine 拉起)。"""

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
        # 云整句注入点(集成阶段连线):provider(pinyin, callback) 立即返回,
        # 结果经 GLib.idle_add 回调 callback(hanzi_or_None)。
        self._cloud_provider = None
        self._cloud_request_pinyin: str = ""  # 在途请求对应的组串
        self._cloud_done_pinyin: str = ""     # 已收到结果(含空结果)的组串,防重复请求
        self._cloud_text: str = ""            # 当前组串对应的云整句
        self._cloud_pinyin: str = ""
        self._cloud_timeout_id = None
        self._props_registered: bool = False
        self._chinese = True   # 中英模式(True=中文,Shift 单击切换)
        self._shift_down = False
        self._shift_solo = True
        self._ctx_mode = False      # 状态化组串(逐字选词)是否可用
        self._after_digit = False   # 数字后半角标点放行(如 3.14)
        self._punct_consumed = False
        self._rest = ""             # 当前未选拼音(云转换查询键)
        self._pinyin_engine = _get_pinyin_engine()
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
            return "letter", "'"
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
        punct = _PUNCT_MAP.get(keyval)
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
        if action == "punct":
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

    def _handle_press(self, action, ch) -> bool:
        if action == "letter":
            if ch == "'" and not self._pinyin:
                return False  # 开头不能是 '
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
            if self._ctx_mode:
                self._commit_stateful_best()
                return True
            if self._candidates:
                self._commit(self._candidates[0][1], self._pinyin)  # 首选
            else:
                self._commit(self._pinyin, self._pinyin)            # 原始拼音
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

        if action == "punct":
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

    def _commit_stateful_best(self) -> None:
        """状态化路径:反复取剩余首选直到整段选完,一次性上屏累计汉字。"""
        eng = self._pinyin_engine
        try:
            for _ in range(16):
                if not eng.ctx_candidates(limit=1):
                    break
                eng.ctx_select(0)
                if eng.ctx_is_selected():
                    self._commit(eng.ctx_selected_sentence(), self._pinyin)
                    return
        except Exception:
            logger.exception("状态化整句上屏异常")
        self._commit(self._pinyin, self._pinyin)  # 兜底:原始拼音

    def _pick_digit(self, n: int) -> None:
        """选当前页第 n 个候选(候选表可见时才进来)。前缀词选中后剩余拼音
        继续组串(候选框保持),整段选完才上屏。"""
        page = self._table.get_cursor_pos() // PAGE_SIZE if self._table else 0
        index = page * PAGE_SIZE + (n - 1)
        if index >= len(self._candidates):
            logger.info("数字 %d: 当前页无此候选(index=%d 共%d个),忽略",
                        n, index, len(self._candidates))
            return
        if self._ctx_mode:
            eng = self._pinyin_engine
            try:
                eng.ctx_select(index)
                if eng.ctx_is_selected():
                    self._commit(eng.ctx_selected_sentence(), self._pinyin)
                else:
                    self._refresh()  # 选中前缀词:候选窗继续给剩余拼音
                return
            except Exception:
                logger.exception("状态化选词异常,退化为无状态")
                self._ctx_stop()
        _display, text = self._candidates[index]
        logger.info("数字选词 %d → %r", n, text)
        self._commit(text, self._pinyin)

    # ---- composition refresh ----

    def _refresh(self) -> None:
        """组串变化后的统一刷新:preedit + 本地候选 + 云防抖。"""
        if not self._pinyin:
            self._reset()
            return
        rest = self._pinyin
        if self._ctx_mode:
            try:
                rest = self._pinyin_engine.ctx_rest_pinyin() or self._pinyin
            except Exception:
                self._ctx_stop()
        self._rest = rest
        preedit = self._pinyin
        if self._ctx_mode:
            try:
                preedit = self._pinyin_engine.ctx_preedit() or self._pinyin
            except Exception:
                pass
        self._update_preedit(preedit)
        self._rebuild_candidates()
        self._arm_cloud()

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
        logger.info("rebuild: py=%r rest=%r local=%d", py, self._rest, len(local))
        seen: set[str] = set()
        for item in local:
            text = str(item)
            if not text or text in seen:
                continue
            seen.add(text)
            cands.append((text, text))
        # 云整句(且仍对应当前剩余拼音)插在首位,显示加「云」前缀,上屏用纯汉字
        if self._cloud_text and self._cloud_pinyin == self._rest:
            cands.insert(0, ("云 " + self._cloud_text, self._cloud_text))
        self._candidates = cands  # ← 状态里必须存,数字选词/Space首选都读它

        table = IBus.LookupTable.new(PAGE_SIZE, 0, True, False)
        for label in "123456789":
            table.append_label(IBus.Text.new_from_string(label))
        for display, _text in cands:
            table.append_candidate(IBus.Text.new_from_string(display))
        self._table = table

        if cands:
            self.update_lookup_table(table, True)
            self._table_shown = True
            logger.info("候选表: %s", [d for d, _t in cands[:PAGE_SIZE]])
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
        self._rest = ""
        self._ctx_stop()
        self._cloud_text = ""
        self._cloud_pinyin = ""
        self._cloud_request_pinyin = ""
        self._cloud_done_pinyin = ""
        if self._cloud_timeout_id is not None:
            try:
                GLib.source_remove(self._cloud_timeout_id)
            except Exception:
                pass
            self._cloud_timeout_id = None
        try:
            self.hide_preedit_text()
        except Exception:
            pass
        try:
            self.hide_lookup_table()
        except Exception:
            pass

    # ---- cloud sentence (provider injection point) ----

    def _arm_cloud(self) -> None:
        """组串更新后:满足长度/音节门槛则(重)排 600ms 防抖云转换。"""
        if self._cloud_timeout_id is not None:
            try:
                GLib.source_remove(self._cloud_timeout_id)
            except Exception:
                pass
            self._cloud_timeout_id = None
        if self._cloud_provider is None:
            return
        py = self._rest
        if not py or self._cloud_done_pinyin == py:
            return  # 本组串已请求过(含空结果),不重复请求
        if len(py) < CLOUD_MIN_LEN or len(_VOWEL_RUN.findall(py)) < CLOUD_MIN_SYLLABLES:
            return
        self._cloud_timeout_id = GLib.timeout_add(CLOUD_DEBOUNCE_MS, self._fire_cloud)

    def _fire_cloud(self) -> bool:
        self._cloud_timeout_id = None
        py = self._rest
        if self._cloud_provider is None or not py:
            return False
        logger.info("云转换: 请求 pinyin=%r", py)
        self._cloud_request_pinyin = py
        try:
            self._cloud_provider(py, self._on_cloud_result)
        except Exception:
            logger.exception("云 provider 调用异常(忽略)")
        return False  # 单次防抖,不重复

    def _on_cloud_result(self, hanzi) -> None:
        """provider 约定:结果已由 GLib.idle_add 派回 GTK 主线程。"""
        try:
            py = self._cloud_request_pinyin
            if py and py == self._rest:
                self._cloud_done_pinyin = py  # 本组串不再重复请求
            if not hanzi:
                logger.info("云转换: 无结果 pinyin=%r", py)
                return
            if py != self._rest:
                logger.info("云转换: 组串已变化,丢弃 pinyin=%r(当前 %r)", py, self._rest)
                return
            self._cloud_text = str(hanzi)
            self._cloud_pinyin = py
            logger.info("云转换: 整句到达 pinyin=%r hanzi=%r", py, hanzi)
            self._refresh()  # 重建候选,云句插入首位
        except Exception:
            logger.exception("云回调处理异常(忽略)")
