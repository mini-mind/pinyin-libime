"""智能拼音 IBus 输入法引擎。

跑在 ibus-daemon 之下:逐键拦截 → 组串(preedit)+ 候选窗 → 上屏。

模块划分:
  - engine.py   IBus.Engine 子类(PinyinLibimeEngine)+ 本地拼音引擎分层装配
  - main.py     组件注册入口(IBus.init → Bus → Factory → 主循环)
"""
