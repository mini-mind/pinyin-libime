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
- **残留引擎进程会占用组件名**:runtime 注册过的组件被 daemon 记住;旧引擎
  进程没死时,新实例 `request_name` 返回 2(排队)——表现为按键走了旧逻辑、
  新代码"不生效"。换代码后重启引擎时,先 `pgrep -f "^python3 -m pinyin_libime$"`
  清干净,必要时重启 ibus-daemon。
- **候选窗不渲染(排障)**:候选窗由面板渲染——GNOME 会话里由 gnome-shell
  认领 `org.freedesktop.IBus.Panel`。若反复重启 daemon 后候选框消失,
  查 `gdbus call --session --dest org.freedesktop.DBus --object-path
  /org/freedesktop/DBus --method org.freedesktop.DBus.GetNameOwner
  org.freedesktop.IBus.Panel`:无拥有者 = gnome-shell 面板绑定卡死,
  注销重登一次即可;应急可在启动 daemon 时去掉 `--panel disable`,
  用 ibus 自带的经典面板(ibus-ui-gtk3)兜底。
- **真机 xdotool 验证务必用独立命名窗口**(`gedit --new-window 独占文件` +
  `xdotool search --name 窗口名`),`--class` 搜索会抓到用户正在用的窗口。

## 词库扩展与常规更新

系统词库 sc.dict 由 OpenGram 网页语料词频转换而来,双字词强、成语覆盖有缺口
(实测抽查 20 个常用成语缺 8 个,如 各司其职/亡羊补牢/水滴石穿)。

- 更新工具:`uv run --no-project python tools/update_dicts.py [--source zhwiktionary] [--prob 2.5]`
  - 词源:fcitx5-pinyin-zhwiki 的维基百科/维基词典/网络流行语(月更,
    CC-BY-SA;代码 Unlicense)。取 .dict.yaml 文本版转换——其二进制 .dict
    是新版 libime 格式(zstd、版本 2),与 jammy 的 1.0.11 运行库不兼容。
  - 转换过滤:词全汉字、音节命中严格音节表
    (`syllables_strict.txt`,由 syllables.txt 经垫片实测裁剪——
    一行坏词会让 libime 整个词库加载失败,fail-closed)。
  - 概率:沿用官方标度 log10(频次/100),yaml 无频次统一给 2.5;
    0 等于最低优先级,词面进库也排不上。
- 引擎侧:词库目录(默认 `~/.local/share/pinyin-libime/dicts/`)下多个
  .txt 与单文件 `PINYIN_LIBIME_EXTRA_DICT` **合并为单槽加载**——多槽位同时
  挂载在 libime 1.0.11 上有候选相互干扰,实测合并单槽无此问题。
- 手工补词:`~/.local/share/pinyin-libime/extra.dict`(常用词给概率 3)。
- **内置每日自动更新**:引擎进程启动 10 分钟后首次检查、之后每小时复查,
  距上次成功 ≥24h 才执行 `tools/update_dicts.py`,成功后**进程内热重载**
  (无需重启引擎)。失败静默追加 `~/.local/state/pinyin-libime/update.log`;
  `PINYIN_LIBIME_AUTO_UPDATE=0` 关闭。
- 引擎日志:`~/.local/state/pinyin-libime/engine.log`(包装器持久化,
  超 5MB 自动清空)。**排查打字异常先看这里**——daemon 拉起的引擎
  stdio 直通 /dev/null,没有这层重定向崩溃将完全不可见。
- 更新后热重载生效;若怀疑引擎进程本身异常,按上法清理后重启 ibus-daemon。
- 默认词源全量安装(zhwiki+zhwiktionary+web-slang,合并约 170 万词条)。
  实测:合并+加载 ~2s;引擎稳态 RSS ~205MB;加载瞬时峰值 ~1GB。
  维基百科词条加入后,常规技术词(如 tuisong→推送)首选即正确。

## 本机部署形态

| 项 | 位置 |
|---|---|
| 源码 | `~/src/pinyin-libime` |
| libime 1.0.11 头文件 | `~/src/libime` |
| 引擎包装器 | `~/.local/bin/pinyin-libime-ime`(PYTHONPATH → 源码,系统 python3,零 pip 依赖) |
| 组件 XML | `/usr/share/ibus/component/pinyin-libime.xml`(sudo) |
| 引擎进程 | systemd 用户服务 `pinyin-libime-ime.service` **登录即常驻**(词库在会话开始时预热,打字零首次延迟);持有组件名后其他实例自动让位退出;daemon 亦可按 XML `<exec>` 按需拉起作为兜底 |
| 用户扩展词库 | `~/.local/share/pinyin-libime/extra.dict`(包装器自动经 `PINYIN_LIBIME_EXTRA_DICT` 加载;格式见 `docs/examples/extra-dict.txt`) |
| 登录激活 | `pinyin-libime-activate.service` → `~/.local/bin/pinyin-libime-activate`(等待引擎注册后 `ibus engine pinyin-libime`,兜 gnome-shell 激活竞态) |

切换会话:`im-config -n ibus`;
`gsettings set org.gnome.desktop.input-sources sources "[('ibus','pinyin-libime'), ('xkb','cn')]"`。

## 验证

```bash
# 单测(41 过,1 跳过=纠正;含逐字选词/混合预编辑/扩展词库用例)
uv run --with pytest --no-project pytest tests/test_ime_engine.py tests/test_libime_engine.py

# 真机 xdotool(独立命名窗口):
#   nihao+space        → 你好
#   nihao+逗号         → 你好，
#   gesiqizhi+space    → 各司其职(扩展词库)
#   gesiqizhi 翻页选「各」+space → 各…(剩余拼音继续组串,候选窗不断流)
#   3.14               → 3.14(数字后半角放行)
```
