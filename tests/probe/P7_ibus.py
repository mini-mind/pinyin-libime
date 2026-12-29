"""P7 探针:把 豆包拼音 以 dev 组件形式注册进运行中的 ibus-daemon 并验证。

流程:
  1. 生成 dev 组件 XML(exec=dev/ibus-dev-launch.sh)→
     ~/.local/share/ibus/component/pinyin-libime-dev.xml
  2. 若 ibus 有 write-cache 命令则执行,然后 ibus list-engine 验证出现 pinyin-libime
  3. 后台起 dev launcher 进程,ibus engine pinyin-libime 激活(捕获错误),
     再 ibus engine 查询当前引擎
  4. 用 IBus.InputContext 走一遍按键序列,端到端验证 preedit/候选/commit
     (stub 引擎 = 原样回显:nihao+Space 应 commit 出 "nihao")
  5. 清理:杀掉后台进程,恢复原引擎,打印手动测试指引

注意:
  - 会短暂把当前会话输入引擎切到 pinyin-libime,结束时自动切回原值
  - 不会改 gsettings 输入源,不会重启 ibus-daemon;
    若 list-engine 一直看不到,只报告现象,不 restart
用法:python3 tests/probe/P7_ibus.py
"""
import os
import signal
import subprocess
import sys
import time

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEV_LAUNCHER = os.path.join(REPO, "dev", "ibus-dev-launch.sh")
LOGO = os.path.join(REPO, "src", "pinyin_libime", "resources", "logo-128.png")
COMPONENT_DIR = os.path.expanduser("~/.local/share/ibus/component")
DEV_XML = os.path.join(COMPONENT_DIR, "pinyin-libime-dev.xml")
ENGINE = "pinyin-libime"
LAUNCHER_LOG = "/tmp/pinyin-libime-dev-launcher.log"

XML_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<!-- P7 dev 组件(exec 指向仓库内 dev launcher;正式打包见 packaging/ibus/pinyin-libime.xml) -->
<component>
    <name>org.pinyinlibime.IBus</name>
    <description>Doubao Pinyin Input Component (dev)</description>
    <exec>{exec_path}</exec>
    <version>dev</version>
    <author>wurong98</author>
    <license>MIT</license>
    <homepage>https://github.com/wurong98/pinyin-libime-for-linux</homepage>
    <textdomain>pinyin-libime</textdomain>
    <engines>
        <engine>
            <name>pinyin-libime</name>
            <language>zh</language>
            <license>MIT</license>
            <author>wurong98</author>
            <layout>us</layout>
            <longname>豆包拼音</longname>
            <description>豆包拼音 —— 本地词库 + 云整句转换(dev)</description>
            <icon>{icon}</icon>
            <symbol>豆</symbol>
        </engine>
    </engines>
</component>
"""


def run(cmd, timeout=15):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return None


def step(idx, name, ok, detail=""):
    tag = "PASS" if ok else "FAIL"
    line = f"P7 {tag}  [{idx}] {name}"
    if detail:
        line += f" —— {detail}"
    print(line)
    return ok


def session_env():
    env = dict(os.environ)
    if not env.get("DBUS_SESSION_BUS_ADDRESS"):
        xrd = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        if os.path.exists(os.path.join(xrd, "bus")):
            env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={xrd}/bus"
    return env


def main():
    ok_all = True
    results = []
    proc = None
    logf = None
    orig_engine = ""
    ctx = None

    # ---- [1] dev 组件 XML ----
    try:
        if os.path.isfile(DEV_LAUNCHER):
            os.chmod(DEV_LAUNCHER, 0o755)
        os.makedirs(COMPONENT_DIR, exist_ok=True)
        icon = LOGO if os.path.isfile(LOGO) else "pinyin-libime"
        with open(DEV_XML, "w", encoding="utf-8") as f:
            f.write(XML_TEMPLATE.format(exec_path=DEV_LAUNCHER, icon=icon))
        ok1 = os.path.isfile(DEV_XML)
        results.append(step(1, f"dev 组件 XML 写入 {DEV_XML}", ok1,
                            f"exec={DEV_LAUNCHER} icon={icon}"))
        ok_all = ok_all and ok1
    except Exception as e:
        results.append(step(1, "dev 组件 XML 写入", False, repr(e)))
        return 1

    # ---- [2] write-cache + list-engine ----
    wc = run(["ibus", "write-cache"])
    if wc is None:
        wc_detail = "ibus CLI 不可用"
    elif wc.returncode == 0:
        wc_detail = "ok"
    else:
        wc_detail = f"rc={wc.returncode} {wc.stderr.strip()[:120]}"
    seen = False
    attempts = 0
    for attempts in range(1, 10):  # 给 daemon 的目录监听一点时间
        le = run(["ibus", "list-engine"])
        if le is not None and ENGINE in (le.stdout or ""):
            seen = True
            break
        time.sleep(1.0)
    detail2 = f"write-cache: {wc_detail}; list-engine 重试 {attempts} 次"
    if not seen:
        detail2 += (";现象:list-engine 始终看不到 pinyin-libime。已查证 ibus 源码:"
                    "ListEngines 只返回 daemon 启动时扫描组件 XML 建好的注册表,"
                    "运行中经 RegisterComponent 注册的引擎进 register_engine_list"
                    "(可以直接激活),但不进 list-engine 列表;不重启 ibus-daemon,"
                    "仅报告。重新登录(或重启 ibus-daemon)后 list-engine 与 GNOME "
                    "设置的输入源列表就会出现 豆包拼音")
    results.append(step(2, f"ibus list-engine 出现 {ENGINE}", seen, detail2))
    ok_all = ok_all and seen

    # ---- [3] 后台起 dev launcher ----
    try:
        logf = open(LAUNCHER_LOG, "w", encoding="utf-8")
        proc = subprocess.Popen(
            [DEV_LAUNCHER],
            stdout=logf, stderr=subprocess.STDOUT,
            env=session_env(), start_new_session=True,
        )
        time.sleep(2.0)
        alive = proc.poll() is None
        tail = ""
        if not alive:
            with open(LAUNCHER_LOG, encoding="utf-8", errors="replace") as f:
                tail = f.read()[-400:]
        results.append(step(3, "dev launcher 后台启动", alive,
                            f"日志={LAUNCHER_LOG}" + (f"; {tail}" if tail else "")))
        ok_all = ok_all and alive
    except Exception as e:
        results.append(step(3, "dev launcher 后台启动", False, repr(e)))
        return 1

    # ---- [4] 记录原引擎 → 激活 → 查询 ----
    orig = run(["ibus", "engine"])
    if orig is not None and orig.returncode == 0:
        orig_engine = (orig.stdout or "").strip()
    print(f"P7 INFO  原引擎={orig_engine or '(未知)'}(结束时切回)")

    act = run(["ibus", "engine", ENGINE])
    act_detail = ""
    if act is None:
        ok4a = False
        act_detail = "ibus CLI 不可用"
    else:
        ok4a = act.returncode == 0
        act_detail = (act.stderr or act.stdout or "").strip()[:200] or "rc=0"
    results.append(step("4a", f"ibus engine {ENGINE} 激活", ok4a, act_detail))
    ok_all = ok_all and ok4a

    time.sleep(3.0)  # 等 daemon 与引擎进程完成握手
    cur = run(["ibus", "engine"])
    cur_name = (cur.stdout or "").strip() if cur is not None else ""
    ok4b = cur_name == ENGINE
    results.append(step("4b", "当前引擎已是 pinyin-libime", ok4b, f"当前={cur_name or '(空)'}"))
    ok_all = ok_all and ok4b

    # ---- [5] InputContext 端到端按键验证 ----
    ok5, detail5 = False, ""
    try:
        import gi
        gi.require_version("IBus", "1.0")
        from gi.repository import IBus, GLib  # noqa: E402

        IBus.init()
        bus = IBus.Bus()
        ctx = bus.create_input_context("pinyin-libime-p7")
        assert ctx is not None, "create_input_context 返回 None"

        state = {"commits": [], "preedit": False, "last_table": None}
        ctx.connect("commit-text", lambda ic, text: state["commits"].append(text.get_text()))
        ctx.connect("update-preedit-text", lambda ic, text, cursor, visible:
                    state.__setitem__("preedit", bool(visible) and bool(text.get_text())))
        ctx.connect("update-lookup-table", lambda ic, table, visible:
                    state.__setitem__("last_table", table if visible else None))
        try:
            ctx.set_engine(ENGINE)  # 保险:上下文直接绑定引擎(不影响全局)
        except Exception:
            pass
        try:
            # 注意拼写:ibus 历史上就叫 Capabilite(少了 y)。
            # daemon 只给带 IBUS_CAP_FOCUS 的上下文记 has_focus,没有它
            # ProcessKeyEvent 会被直接回 False(_ic_process_key_event)
            ctx.set_capabilities(
                IBus.Capabilite.PREEDIT_TEXT
                | IBus.Capabilite.AUXILIARY_TEXT
                | IBus.Capabilite.LOOKUP_TABLE
                | IBus.Capabilite.FOCUS
                | IBus.Capabilite.SYNC_PROCESS_KEY
            )
        except Exception as e:
            print("P7 INFO  set_capabilities 失败:", repr(e))
        ctx.focus_in()

        def pump(seconds):
            deadline = time.monotonic() + seconds
            mc = GLib.MainContext.default()
            while time.monotonic() < deadline:
                mc.iteration(False)
                time.sleep(0.01)

        pump(0.5)

        def press(keyval, st=0):
            return bool(ctx.process_key_event(keyval, 0, st))

        def first_candidate():
            """当前候选表首位(引擎内容无关断言:stub 回显或真引擎汉字都成立)。"""
            t = state["last_table"]
            if t is None:
                return None
            try:
                c = t.get_candidate(0)
                return c.get_text() if c else None
            except Exception:
                return None

        KEY = IBus
        # 无组串时的边界:逗号/句点/空格/回车 应放行,开头的 ' 放行
        passthrough_ok = (not press(KEY.KEY_comma) and not press(KEY.KEY_period)
                          and not press(KEY.KEY_space) and not press(KEY.KEY_Return)
                          and not press(KEY.KEY_apostrophe))
        pump(0.2)
        n_commits0 = len(state["commits"])

        # T1: n i + 数字1 → commit = 候选表第 1 个候选
        t1 = press(KEY.KEY_n) and press(KEY.KEY_i)
        pump(0.3)
        expect1 = first_candidate()
        t1 = t1 and press(KEY.KEY_1)
        pump(0.3)
        t1_ok = (t1 and expect1 is not None and len(state["commits"]) == n_commits0 + 1
                 and state["commits"][-1] == expect1)

        # T2: nihao + Space → commit 首选
        t2 = all(press(k) for k in (KEY.KEY_n, KEY.KEY_i, KEY.KEY_h, KEY.KEY_a, KEY.KEY_o))
        pump(0.3)
        expect2 = first_candidate()
        t2 = t2 and press(KEY.KEY_space)
        pump(0.3)
        t2_ok = (t2 and expect2 is not None
                 and state["commits"][-1] == expect2)

        # T3: n i + Backspace → 组串 "n";Esc 清空(不产生 commit)
        t3 = press(KEY.KEY_n) and press(KEY.KEY_i)
        pump(0.2)
        t3 = t3 and press(KEY.KEY_BackSpace)
        pump(0.2)
        esc_ok = press(KEY.KEY_Escape)
        pump(0.2)
        n_commits3 = len(state["commits"])
        # T4: zhang + Enter → commit 原始拼音(规格固定,与字典无关)
        t4 = all(press(k) for k in (KEY.KEY_z, KEY.KEY_h, KEY.KEY_a, KEY.KEY_n, KEY.KEY_g))
        pump(0.3)
        t4 = t4 and press(KEY.KEY_Return)
        pump(0.3)
        t4_ok = (t4 and len(state["commits"]) == n_commits3 + 1
                 and state["commits"][-1] == "zhang")

        ok5 = (passthrough_ok and t1_ok and t2_ok and t3 and esc_ok and t4_ok
               and state["preedit"] and state["last_table"] is not None)
        detail5 = (f"放行={passthrough_ok} T1={t1_ok}(期望首位={expect1!r} 实际={state['commits'][n_commits0:n_commits0+1]!r}) "
                   f"T2={t2_ok}(期望首选={expect2!r}) T3={t3} Esc={esc_ok} "
                   f"T4={t4_ok}(原始拼音 zhang) "
                   f"commits={state['commits']!r} "
                   f"preedit_seen={state['preedit']} table_last={state['last_table'] is not None}")
        try:
            ctx.focus_out()
        except Exception:
            pass
    except Exception as e:
        detail5 = f"端到端测试异常:{e!r}"
    results.append(step(5, "InputContext 按键端到端(preedit/候选/commit)", ok5, detail5))
    ok_all = ok_all and ok5

    # ---- [6] 清理:恢复原引擎、杀后台进程 ----
    ok6 = True
    detail6 = []
    try:
        if ctx is not None:
            ctx.focus_out()
    except Exception:
        pass
    try:
        if orig_engine and orig_engine != ENGINE:
            rb = run(["ibus", "engine", orig_engine])
            ok6 = ok6 and rb is not None and rb.returncode == 0
            detail6.append(f"恢复原引擎 {orig_engine} "
                           + ("ok" if ok6 else "失败,请手动 ibus engine " + orig_engine))
        if proc is not None and proc.poll() is None:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                proc.wait(timeout=5)
            detail6.append("dev launcher 已停止")
        if logf:
            logf.close()
    except Exception as e:
        ok6 = False
        detail6.append(repr(e))
    results.append(step(6, "清理(恢复原引擎 + 杀后台进程)", ok6, "; ".join(detail6)))
    ok_all = ok_all and ok6

    # ---- 汇总 + 手动测试指引 ----
    print()
    print("P7 结果汇总:", " / ".join(
        f"[{i}] {'PASS' if r else 'FAIL'}" for i, r in zip(
            ["1", "2", "3", "4a", "4b", "5", "6"], results)))
    print()
    print("手动测试指引(dev 组件 XML 保留在 ~/.local/share/ibus/component/):")
    print("  1. 立即可试:终端执行 ibus engine pinyin-libime;要让 GNOME 设置的"
          "输入源列表出现 豆包拼音,需重新登录(或重启 ibus-daemon,daemon 启动时才扫用户组件目录)")
    print("  2. 打开 gedit,把输入源切到 豆包拼音(Super+Space 或 GNOME 顶栏)")
    print("  3. 输入字母(如 nihao)看 preedit 下划线与候选表;数字 1-9 选词;Space 上屏")
    print("  4. Esc 清空、Backspace 删字、,. 与 PageUp/Down 翻页;Ctrl/Alt/Super 组合键放行")
    print("  5. dev launcher 日志:" + LAUNCHER_LOG)
    print("  6. 收尾:rm " + DEV_XML + " 后跑 ibus write-cache")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
