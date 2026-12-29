"""豆包拼音 IBus 组件入口:注册组件 → 工厂 → 主循环。

流程(冻结规格):
    IBus.init() → IBus.Bus() → IBus.Factory.new(bus.get_connection())
    → connect "create-engine" → bus.register_component(component)
    → bus.request_name(component.get_name(), 0) → Gtk.main()

用法:
    dev:   dev/ibus-dev-launch.sh(PYTHONPATH=src 直接跑本文件)
    打包:  exec 为 pinyin-libime-ime(后续打包做成 console script),
           组件描述文件见 packaging/ibus/pinyin-libime.xml
"""
from __future__ import annotations

import logging
import os
import sys

import gi

gi.require_version("IBus", "1.0")
from gi.repository import IBus, GLib  # noqa: E402

from pinyin_libime.ibus.engine import (  # noqa: E402
    COMPONENT_DESCRIPTION,
    COMPONENT_NAME,
    COMPONENT_VERSION,
    PinyinLibimeEngine,
    _get_pinyin_engine,
    ENGINE_AUTHOR,
    ENGINE_DESCRIPTION,
    ENGINE_HOMEPAGE,
    ENGINE_LANGUAGE,
    ENGINE_LAYOUT,
    ENGINE_LICENSE,
    ENGINE_LONGNAME,
    ENGINE_NAME,
    ENGINE_SETUP_CMD,
    ENGINE_SYMBOL,
    _icon_path,
)

logger = logging.getLogger("pinyin_libime.ibus")


def build_component() -> IBus.Component:
    """构造 IBus 组件描述(与 packaging/ibus/pinyin-libime.xml 同一来源的元数据)。"""
    component = IBus.Component.new(
        name=COMPONENT_NAME,
        description=COMPONENT_DESCRIPTION,
        # 打包后的 console script;dev 期由 P7 生成指向 dev/ibus-dev-launch.sh 的 XML
        command_line="pinyin-libime-ime",
        version=COMPONENT_VERSION,
        author=ENGINE_AUTHOR,
        license=ENGINE_LICENSE,
        homepage=ENGINE_HOMEPAGE,
        textdomain="pinyin-libime",
    )
    # 注意:EngineDesc.new() 不收 symbol(1.5.34 实测),须用 override 构造器
    engine_desc = IBus.EngineDesc(
        name=ENGINE_NAME,
        longname=ENGINE_LONGNAME,
        description=ENGINE_DESCRIPTION,
        language=ENGINE_LANGUAGE,
        license=ENGINE_LICENSE,
        author=ENGINE_AUTHOR,
        icon=_icon_path(),  # dev 解析仓库 logo,打包态回退主题图标名 pinyin-libime
        layout=ENGINE_LAYOUT,
        symbol=ENGINE_SYMBOL,
        # 首选项命令(GNOME 设置/ibus-setup 的齿轮拉起);空串=齿轮不显示
        setup=ENGINE_SETUP_CMD,
    )
    component.add_engine(engine_desc)
    return component


def main(argv=None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    argv = list(sys.argv[1:] if argv is None else argv)
    logger.info("智能拼音 IBus 引擎启动 argv=%r", argv)

    IBus.init()
    bus = IBus.Bus()
    if not bus.is_connected():
        logger.error(
            "连不上 ibus-daemon(DBUS_SESSION_BUS_ADDRESS=%r)",
            os.environ.get("DBUS_SESSION_BUS_ADDRESS"),
        )
        return 1

    factory = IBus.Factory.new(bus.get_connection())

    # create-engine 信号处理器必须返回"自带 object-path + connection"的引擎:
    # ibus 的 Factory D-Bus 应答直接读引擎的 object-path 属性(C 默认类闭包
    # 会自己构造,Python signal 路径要自己补;object-path 是 construct-only)。
    engine_counter = [0]

    def on_create_engine(factory_, engine_name):
        logger.info("create-engine: %s", engine_name)
        if engine_name != ENGINE_NAME:
            return None
        try:
            engine_counter[0] += 1
            object_path = "/org/freedesktop/IBus/Engine/%d" % engine_counter[0]
            engine = PinyinLibimeEngine(
                connection=factory_.get_connection(),
                object_path=object_path,
            )
            return engine
        except Exception:
            logger.exception("创建引擎实例失败")
            return None

    factory.connect("create-engine", on_create_engine)

    # daemon 重启时本进程必须跟着退出(systemd Restart=always 会拉起新实例,
    # daemon 也会按 XML <exec> 兜底拉起);滞留的孤儿进程只占内存还可能抢名
    loop = GLib.MainLoop()

    def _shutdown(reason: str) -> None:
        logger.info("%s", reason)
        loop.quit()

    bus.connect("disconnected", lambda _bus: _shutdown("ibus-daemon 已断开,引擎退出"))

    component = build_component()
    if not bus.register_component(component):
        logger.error("bus.register_component 失败")
        return 1
    ok = bus.request_name(component.get_name(), 0)
    logger.info("组件已注册:request_name(%s) → %r", component.get_name(), ok)
    if ok != 1:
        # 让位协议:名字被别的实例占着(排队=2 等),立即退出。
        # 常驻服务 Restart=always 会重试,持有者死后下次启动即接管;
        # daemon 按 XML <exec> 兜底拉起的实例同样遵守。
        logger.info("组件名被占,本实例让位退出")
        return 1

    # 词库预热:常驻进程启动即加载,首个输入上下文创建时零延迟
    # (失败不致命,打字时会再试;热身约 2s,日志见 engine.log)
    try:
        _get_pinyin_engine()
        logger.info("词库预热完成")
    except Exception:
        logger.exception("词库预热异常(推迟到首次打字)")

    # 用户扩展词库每日自动更新(内置;PINYIN_LIBIME_AUTO_UPDATE=0 关闭)
    from pinyin_libime.ibus.engine import _schedule_auto_update

    _schedule_auto_update()

    # GLib 主循环即可(IBus 引擎只需要它;曾尝试 Gtk.main() 再回退,但
    # GTK4 已移除 Gtk.main() 且它不受断线退出控制,统一走 MainLoop)
    logger.info("进入主循环(阻塞,正常;Ctrl+C 或 ibus-daemon 断开时结束)")
    loop.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
