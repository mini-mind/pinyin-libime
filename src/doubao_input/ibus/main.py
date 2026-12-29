"""豆包拼音 IBus 组件入口:注册组件 → 工厂 → 主循环。

流程(冻结规格):
    IBus.init() → IBus.Bus() → IBus.Factory.new(bus.get_connection())
    → connect "create-engine" → bus.register_component(component)
    → bus.request_name(component.get_name(), 0) → Gtk.main()

用法:
    dev:   dev/ibus-dev-launch.sh(PYTHONPATH=src 直接跑本文件)
    打包:  exec 为 doubao-input-ime(后续打包做成 console script),
           组件描述文件见 packaging/ibus/doubao-input.xml
"""
from __future__ import annotations

import logging
import os
import sys

import gi

gi.require_version("IBus", "1.0")
from gi.repository import IBus, GLib  # noqa: E402

from doubao_input.ibus.engine import (  # noqa: E402
    COMPONENT_DESCRIPTION,
    COMPONENT_NAME,
    COMPONENT_VERSION,
    DoubaoPinyinEngine,
    ENGINE_AUTHOR,
    ENGINE_DESCRIPTION,
    ENGINE_HOMEPAGE,
    ENGINE_LANGUAGE,
    ENGINE_LAYOUT,
    ENGINE_LICENSE,
    ENGINE_LONGNAME,
    ENGINE_NAME,
    ENGINE_SYMBOL,
    _icon_path,
)

logger = logging.getLogger("doubao_input.ibus")


def make_cloud_provider():
    """豆包云整句 provider 工厂:复用语音链路的同一份登录凭证
    (~/.config/doubao-input/asr_params.json,与 ASR 同源)。

    返回 provider(pinyin, callback) 或 None:
      - None 时引擎退化为纯本地候选,功能不受影响;
      - convert_async 的 callback 经 GLib.idle_add 在主线程回调,
        与 engine._cloud_provider 的约定一致;
      - 每次引擎实例创建时重建(登录刷新凭证后,下个输入会话即生效)。
    """
    try:
        from doubao_input.doubao.cloud_pinyin import CloudPinyinClient
        from doubao_input.doubao.params_store import ParamsStore

        params = ParamsStore.load()
        if not params:
            logger.info("无登录凭证,云整句转换停用(本地候选不受影响)")
            return None
        client = CloudPinyinClient(params)
        logger.info("豆包云整句转换已启用")
    except Exception:
        logger.exception("云转换客户端初始化失败,退化为本地候选")
        return None

    def provider(pinyin: str, callback) -> None:
        client.convert_async(pinyin, callback)

    return provider


def build_component() -> IBus.Component:
    """构造 IBus 组件描述(与 packaging/ibus/doubao-input.xml 同一来源的元数据)。"""
    component = IBus.Component.new(
        name=COMPONENT_NAME,
        description=COMPONENT_DESCRIPTION,
        # 打包后的 console script;dev 期由 P7 生成指向 dev/ibus-dev-launch.sh 的 XML
        command_line="doubao-input-ime",
        version=COMPONENT_VERSION,
        author=ENGINE_AUTHOR,
        license=ENGINE_LICENSE,
        homepage=ENGINE_HOMEPAGE,
        textdomain="doubao-input",
    )
    # 注意:EngineDesc.new() 不收 symbol(1.5.34 实测),须用 override 构造器
    engine_desc = IBus.EngineDesc(
        name=ENGINE_NAME,
        longname=ENGINE_LONGNAME,
        description=ENGINE_DESCRIPTION,
        language=ENGINE_LANGUAGE,
        license=ENGINE_LICENSE,
        author=ENGINE_AUTHOR,
        icon=_icon_path(),  # dev 解析仓库 logo,打包态回退主题图标名 doubao-input
        layout=ENGINE_LAYOUT,
        symbol=ENGINE_SYMBOL,
    )
    component.add_engine(engine_desc)
    return component


def main(argv=None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    argv = list(sys.argv[1:] if argv is None else argv)
    logger.info("豆包拼音 IBus 引擎启动 argv=%r", argv)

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
            engine = DoubaoPinyinEngine(
                connection=factory_.get_connection(),
                object_path=object_path,
            )
            # 云整句 provider:凭证在引擎实例创建时重读,登录后新会话即生效
            engine._cloud_provider = make_cloud_provider()
            return engine
        except Exception:
            logger.exception("创建引擎实例失败")
            return None

    factory.connect("create-engine", on_create_engine)

    component = build_component()
    if not bus.register_component(component):
        logger.error("bus.register_component 失败")
        return 1
    ok = bus.request_name(component.get_name(), 0)
    logger.info("组件已注册:request_name(%s) → %r", component.get_name(), ok)

    # 用户扩展词库每日自动更新(内置;DOUBAO_IME_AUTO_UPDATE=0 关闭)
    from doubao_input.ibus.engine import _schedule_auto_update

    _schedule_auto_update()

    try:
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk  # noqa: F401

        logger.info("进入 Gtk.main()(阻塞,正常;Ctrl+C 或 ibus-daemon 退出时结束)")
        Gtk.main()
    except Exception as e:
        # GTK4 已移除 Gtk.main()(1.5.34 + GTK4 实测 AttributeError),
        # 回退 GLib.MainLoop —— 同一个 GLib 主循环,IBus 引擎只需要它
        logger.info("Gtk.main() 不可用(%s: %s),使用 GLib.MainLoop", type(e).__name__, e)
        GLib.MainLoop().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
