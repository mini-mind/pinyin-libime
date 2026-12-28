# Ubuntu 22.04(jammy)部署 runbook

参考部署:GNOME X11 + im-config(ibus),libime 1.0.11(apt)。
Ubuntu 25.10+ 按 README 标准流程即可,本文只记 jammy 差异与已踩的坑。

## 与 25.10 的差异

- **libime 1.0.11 无纠错 API**(Correction / pinyincorrectionprofile.h 是
  1.1.8+ 特性)。`build_libime_shim.sh` 按头文件存在与否自动探测:没有则以
  no-op 编译 `lbi_set_correction`,`lbi_capability_flags()` bit0=0,
  纠正测试据此跳过。头文件必须取 **tag 1.0.11**(C++ 类布局随版本变化,
  跨版本链接是未定义行为)。
- **1.0.x 头文件依赖 Boost**(iterator 等 header-only)。无 libboost-dev
  (sudo)时,`BOOST_INC_PATH` 指向 boost 源码包解压出的 boost/ 父目录:
  ```bash
  LIBIME_SRC=…/libime(tag 1.0.11) \
  BOOST_INC_PATH=…/boost_1_74_0 \
  tools/build_libime_shim.sh
  ```
- **WebKit 只有 2GTK-4.0/4.1,无 6.0**:豆包登录窗不可用,云整句未启用
  (provider=None,本地候选不受影响)。
- 数据路径不同但引擎候选路径已覆盖:`/usr/share/libime/sc.dict`、
  `/usr/lib/x86_64-linux-gnu/libime/zh_CN.lm`。

## 已踩的坑

- jammy 的 ibus-daemon 启动**只扫描 `/usr/share/ibus/component/`**,
  用户目录组件 XML 不被扫描(`IBUS_COMPONENT_PATH` 也无效)→ 组件 XML
  必须 sudo 放系统目录,再 `sudo ibus write-cache --system`。
- **ibus 地址文件名带 X display 号后缀**(`~/.config/ibus/bus/*-unix-<N>`,
  本机 :1):无 DISPLAY 的进程算不出文件名、连不上 daemon。systemd 用户
  服务要显式 `Environment=DISPLAY=:1`;D-Bus 激活拉起的 daemon 若无
  DISPLAY 会因 `--xim` 找不到 X 而退出。
- **fcitx5 会占用会话总线的 org.freedesktop.IBus / .Panel 名**,并往
  `~/.config/ibus/bus/` 写空地址文件,阻止真 ibus-daemon 启动;ibus-portal
  读到空文件会崩。切换前须停用 fcitx 自启动、清理地址文件。
- ibus 1.5.26 的 GIR 无 `IBus.Capabilite.SYNC_PROCESS_KEY`,上游 P7 探针
  的 set_capabilities 会 AttributeError(引擎本体不受影响)。

## 本机部署形态

| 项 | 位置 |
|---|---|
| 源码 | `~/src/pinyin-libime` |
| libime 1.0.11 头文件 | `~/src/libime` |
| 引擎包装器 | `~/.local/bin/doubao-input-ime`(PYTHONPATH → 源码,系统 python3,零 pip 依赖) |
| 组件 XML | `/usr/share/ibus/component/doubao-input.xml`(sudo) |
| 引擎常驻(systemd 用户服务)| `doubao-input-ime.service`(Restart=always,DISPLAY=:1);**默认停用**——标准流程由 daemon 按 XML exec 按需拉起,该服务留作应急运行时注册 |
| 登录激活 | `doubao-input-activate.service` → `~/.local/bin/doubao-input-activate`(等待引擎注册后 `ibus engine doubao-pinyin`,兜 gnome-shell 激活竞态) |

切换会话:`im-config -n ibus`;
`gsettings set org.gnome.desktop.input-sources sources "[('ibus','doubao-pinyin'), ('xkb','cn')]"`。

## 验证

```bash
# 单测(37 过,1 跳过=纠正)
uv run --with pytest --no-project pytest tests/test_ime_engine.py tests/test_libime_engine.py

# 端到端:独立总线跑 P7 探针;真机 xdotool 注入 nihao+space → 剪贴板「你好」、
# jintiandetianqi+space → 「今天的天气」
```
