"""豆包拼音 IBus 输入法引擎(WP2)。

跑在 ibus-daemon 之下:逐键拦截 → 组串(preedit)+ 候选窗 → 上屏。

模块划分:
  - engine.py   IBus.Engine 子类 + 本地拼音引擎惰性装配(冻结契约)
  - main.py     组件注册入口(IBus.init → Bus → Factory → Gtk.main)
  - dev 启动用 dev/ibus-dev-launch.sh,打包用 packaging/ibus/doubao-input.xml

与并行工作包的冻结契约见 engine.py 顶部的 _make_engine() 与
DoubaoPinyinEngine._cloud_provider 注入点说明。
"""
