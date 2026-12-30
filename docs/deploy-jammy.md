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
  且不要在 gedit 打开期间清空其文件(触发外部修改对话框抢焦点)。
- **重启引擎进程后 daemon 不会自动重绑输入上下文**:systemctl restart 后
  按键完全放行(engine.log 无新行),须 `ibus engine pinyin-libime` 重新激活。
- **占名让位协议**:main.py 在 request_name != 1 时退出(排队=2 立即让位)。
  注意 daemon 按 XML exec 拉起的实例和 systemd 常驻实例功能相同,谁先注册
  谁服务输入,另一方循环让位属正常(systemd 侧表现为 activating 抖动)。
  若发现按键走旧逻辑而 engine.log 无新行,优先怀疑有旧代码实例持名——
  清进程后重启 ibus-daemon(其组件注册表记得死进程)再拉起。
- **ibus-daemon 组件注册表不会热更新**:改了 /usr/share/ibus/component/ 下的
  XML 后需 `sudo ibus write-cache --system` **并重启 ibus-daemon** 才生效
  (运行时 register_component 的 setup 等字段不会被 daemon 采纳进 engine 列表)。

## 打字学习(用户语言模型)

- 整段选词上屏前调 `ctx.learn()`(垫片 `lbi_ctx_learn`,返回 selected 态,
  未整段选中不虚报),把词句写入 UserLanguageModel bigram 历史——
  **即时持久化**到 `~/.local/state/pinyin-libime/user.bigram`(KB 级),
  启动时 `lbi_user_model_load` 载回。fcitx5 同款 substrate(libime 原生)。
- 效果:词库里没有的词(如「触发词」)逐字选一次后,同拼音串下次直接首选;
  无需词库条目——句路径(触发+词)被历史加分后胜出。**首选非终身制**:
  UserLanguageModel 按使用计数(大池衰减)排序,其他候选连续选中即顶替
  (实测 提示词×1 → 提示此×2 顶替 → 提示词×2 夺回),
  语义回归见 test_learn_displacement_by_repeated_selection。
- 测试:`tests/test_libime_engine.py::test_learn_promotes_user_word`(跨实例)、
  `test_learn_requires_full_selection`、`test_learn_displacement_by_repeated_selection`。

## 标点表

照搬 fcitx5-chinese-addons `modules/punctuation/punc.mb.zh_CN`(上游 master
2026-12),取每个键的第一形态:`\ → 、`、`^ → ……`、`_ → ——`、`` ` → ·``、
`~ → ～` 等;成对引号 `" → “”`、`' → ‘’` 按键交替('在组串中仍是隔音符);
`# $ % { }` 上游默认半角直通,照搬。与上游差异(有意):- = [ ] 空闲时给
全角(上游放行半角),因它们在本引擎兼职翻页键,与主流输入法一致。

## 首选项

- 对话框:`src/pinyin_libime/setup.py`(GTK3),入口 `~/.local/bin/pinyin-libime-setup`,
  由 GNOME 设置输入源齿轮(engine XML/注册时的 `setup` 属性)、ibus-setup、
  应用列表 desktop 三路拉起;`--selftest` 冒烟(构建不弹窗)。
- 配置文件:`~/.config/pinyin-libime/settings.json`(`page_size`、`fuzzy`、
  `auto_update`),容错读取,坏值回默认。
- **热生效路径**:引擎每次组串键入前 stat 一次 mtime——`page_size` 直接生效;
  模糊音位掩码变化才注入垫片 `lbi_set_fuzzy_flags`。注意必须在**键入前**同步:
  libime 的 ctx lattice 随键入增量构建,键入后改掩码不会重排已构建前缀
  (实测 zangsan 首选变成「昂三」即此因)。
- 模糊音位定义与 libime 1.0.11 `PinyinFuzzyFlag` 锁定(tests/test_config.py
  有断言);垫片在 mask≠0 时固定携带 `Inner|InnerShort`(fcitx5 恒开的
  内部切分位),mask=0 恢复出厂全 0 位;1.1.8+ 上保留 Correction 位不抹掉。
- 词库每日自动更新受 `auto_update` 开关;`PINYIN_LIBIME_AUTO_UPDATE=0` 仍为
  硬关闭(优先级最高)。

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

## 选词语义(空格/数字)

- **空格 = 选中当前高亮候选**(默认首选;翻页后 = 当前页首项),与 rime/fcitx5
  原生行为一致(实测 librime luna_pinyin_simp 第 3 页空格同样只选页首「尽」并
  继续组串):整句候选直接上屏;前缀词/单字选中后**剩余拼音继续组串,等待后续
  选取**(候选窗刷新,preedit 显示「已选字+剩余拼音」),绝不自动拼接第一页
  首选补完整句。数字 1-9 与空格共用 `_select_index`。
- **标点键**(`_commit_stateful_best`)是唯一"自动补全整句再上屏"的入口:
  组串中按逗号/句号等,先上屏当前最佳整句再追加全角标点。
- 回归:`tests/test_ibus_engine.py`(无 bus 构造真实引擎实例;3 例覆盖首屏整句/
  非首屏前缀继续组串/非首屏整句直出;系统 python3-gi 可跑,uv 隔离无 gi 时 skip)。

## 与 Ubuntu 自带输入法对比(词库/排序)

环境:Ubuntu 22.04 自带 rime 1.7.3(luna_pinyin_simp,luna 表 33 万词)/
fcitx5-pinyin(libime 1.0.11,同本引擎内核)。用 librime C API 直接驱动
luna_pinyin_simp 做同用例对比(24 条):

| 用例 | rime 原生(luna) | 本引擎(zhwiki+extra) |
|---|---|---|
| 大模型 | 打模型 / 打磨 / 大漠 | 大漠行 / **大模型** (第2) |
| 智能体 | 只能提 / 只能 / 智能 | 只能提 / 只能体 / 只能题 |
| 向量数据库 | 响亮数据库 / 响亮 / 向量 | 响亮数据库 / **向量数据库** (第2) |
| 微调 | 微雕 / 萎雕 / 鲔钓 | **微调** / 微雕 / 萎雕 |
| 各司其职 | 各司其职 / 个 / 各 | 各司其职 / 葛斯气质 / 格斯气质 |
| 提示词 | 提示次 / 提示 / 题诗 | 提示此 / 提示次 / **提示词** (第3) |
| 触发词 | 出发次 / 出发 / 处罚 | 触发此 / 出发此 / 出发次 |
| 你好/北京/时间/中国/推送/开箱即用 | 均正确 | 均正确 |

结论:**基础高频词两者一致**(rime 略优,如 nihao→你好/妳好 vs 本引擎 你好/你号);
**本引擎优势在扩展词覆盖**(维基百科/维基词典/新词:大模型/微调/各司其职/开箱即用
等 rime 原生没有),且叠加了打字学习(选一次即升首选,rime 的用户词典同样有)。

**把优势移植给 fcitx5-rime**:`tools/export_rime_dict.py` 把本机扩展词库导出为
Rime `.dict.yaml`(经 `import_tables` 合并进 luna_pinyin 方案,`--install` 写入
`~/.local/share/fcitx5/rime/` 并自动打方案补丁,幂等、备份已有 patch):

```bash
uv run --no-project python tools/export_rime_dict.py --install
# 或:rime_deployer --build ~/.local/share/fcitx5/rime /usr/share/rime-data ~/.local/share/fcitx5/rime/build
```

关键标定(否则会打乱 rime 原排序,均 librime 实测):
- **只导出 rime 原表没有的 (词,拼音)**(自动读 `luna_pinyin.table.txt` 跳过 35.7 万对;
  `--all` 才全量)——同名条目会覆盖原权重,实测全量导入后 `tuisong` 变「推颂」第一。
- **分档权重**:prob≥3(extra.dict)→50000;≥2.5(维基)→500;其余→100。
  实测:500 档下 大模型/智能体/向量数据库/上下文/微调 进首选或前二,而 推送 仍第一
  (推颂排第二);1000 档会让推颂抢第一,不可取。
- 验证:导出 164.8 万条增量词,rime_deployer 构建 ~8s(60MB table.bin)。

## 本机部署形态

| 项 | 位置 |
|---|---|
| 源码 | `~/src/pinyin-libime` |
| libime 1.0.11 头文件 | `~/src/libime` |
| 引擎包装器 | `~/.local/bin/pinyin-libime-ime`(PYTHONPATH → 源码,系统 python3,零 pip 依赖) |
| 组件 XML | `/usr/share/ibus/component/pinyin-libime.xml`(sudo) |
| 引擎进程 | systemd 用户服务 `pinyin-libime-ime.service` **登录即常驻**(注册即预热词库,打字零首次延迟);持有组件名后其他实例自动让位退出;daemon 亦可按 XML `<exec>` 按需拉起作为兜底 |
| 首选项 | `~/.local/bin/pinyin-libime-setup` + 应用列表 `~/.local/share/applications/pinyin-libime-setup.desktop`;配置 `~/.config/pinyin-libime/settings.json` |
| 用户扩展词库 | `~/.local/share/pinyin-libime/extra.dict`(包装器自动经 `PINYIN_LIBIME_EXTRA_DICT` 加载;格式见 `docs/examples/extra-dict.txt`) |
| 登录激活 | `pinyin-libime-activate.service` → `~/.local/bin/pinyin-libime-activate`(等待引擎注册后 `ibus engine pinyin-libime`,兜 gnome-shell 激活竞态) |

切换会话:`im-config -n ibus`;
`gsettings set org.gnome.desktop.input-sources sources "[('ibus','pinyin-libime'), ('xkb','cn')]"`。

## 验证

```bash
# 单测:uv 隔离环境(无 gi)53 过 2 跳过(纠正 + IBus 按键行为测试 skip);
# 系统 python3 -m pytest tests/ 60 过 1 跳过(含 IBus 按键行为/导出工具用例)
uv run --with pytest --no-project pytest tests/

# 真机 xdotool(独立命名窗口;重启引擎后先 ibus engine pinyin-libime 重新激活):
#   nihao+space        → 你好
#   nihao+逗号         → 你好，
#   gesiqizhi+space    → 各司其职(扩展词库)
#   jintiandetianqi + = + = + space → 只选第3页页首「仅」,剩余拼音继续组串等选
#   shi + = 或 ] 下翻 +1 → 史(第2页首项);再 - 或 [ 上翻 +1 → 是
#   空闲 \ ^ _ ~ `     → 、…… —— ～ ·(fcitx5 官方表)
#   空闲 " " 与 ' '    → “” ‘’(开/闭交替)
#   tishici 选「提示词」再打 tishici+space → 直接首选(学习生效)
#   首选项 page_size=5 → shi + = 下翻 +1 → 石(第2页从 idx5 起,热生效)
#   首选项 z↔zh 模糊音 → zangsan+space → 张三(热生效)
#   3.14               → 3.14(数字后半角放行)
```
