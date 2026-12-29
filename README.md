# 智能拼音 for Linux(pinyin-libime)

> GNOME / Wayland 下的 IBus 拼音输入法:**libime 整句引擎**(fcitx5 内核)
> + **豆包官方云整句转换**(可选)+ **Shift 中英切换** + **错位纠正**。

`jintiandetianqi` → 今天的天气(本地毫秒级);长句停顿 600ms 叠加豆包
「云」整句候选(可选,登录一次);`nohao` → 你好(相邻键纠错);
`nh` → 女孩/男孩(简拼)。

---

## ✨ 特性

- **libime 整句引擎** —— fcitx5 输入引擎核心(LGPL,运行库走 apt),经
  C-ABI 垫片 + ctypes 接入;语言模型来自 `libime-data-language-model`。
  兼容 libime 1.0.11+(如 Ubuntu 22.04)。
- **逐字选词** —— 状态化 libime 上下文:前缀候选(单字/短词)选中后
  剩余拼音继续组串,候选窗不断流;preedit 显示「已选汉字+剩余拼音」。
- **中文标点** —— 组串中标点自动上屏当前候选并追加全角(`,。;:?!()<>`);
  数字后半角放行(如 `3.14`);PageUp/PageDown 翻页。
- **用户扩展词库 + 每日自动更新** —— `DOUBAO_IME_EXTRA_DICT`(单文件)或
  词库目录 `~/.local/share/doubao-input/dicts/`(多个 .txt 自动合并)。
  文本格式「汉字 拼音'拼音 [概率]」,见 `docs/examples/extra-dict.txt`。
  引擎内置每日更新:每 24h 调 `tools/update_dicts.py` 拉取维基百科/
  维基词典/网络流行语词源(fcitx5-pinyin-zhwiki,月更)并**热重载**,
  失败静默(`DOUBAO_IME_AUTO_UPDATE=0` 关闭)。
- **错位纠正** —— 内置 Qwerty 相邻键纠正档案(`nohao`→你好);需
  libime ≥ 1.1.8,旧运行库按能力位自动关闭。
- **Shift 中英切换** —— 单击 Shift 切换;英文模式全键直通;面板显示当前模式。
- **豆包云整句(可选)** —— 复用豆包网页登录凭证调官方接口,
  「云」候选插首位;未登录时本地引擎照常可用。
- **降级链** —— libime 垫片缺失 → 纯 Python 词库引擎(开源数据,MIT)→
  stub,任何一层缺失都不影响其他层。
- **GNOME 原生集成** —— 候选窗/preedit 由 GNOME Shell 渲染,Super+Space 切换。

## 📦 安装(新机器)

```bash
sudo apt install ./pinyin-libime_1.0.0_all.deb
# GNOME 设置 → 键盘 → 输入源 → 添加「智能拼音」(描述含 libime 的那个)
# 云整句(可选):doubao-input-login 登录豆包
```

## 🛠️ 从源码

```bash
# 1. 系统依赖
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-webkit-6.0 \
                 gir1.2-ibus-1.0 libgtk-4-1 libwebkitgtk-6.0-4 \
                 libimepinyin0 libimecore0 libime-data \
                 libime-data-language-model libfcitx5utils-dev \
                 g++ python3-venv

# 2. libime 源码头文件(tag 与 apt 运行库同版本,ABI 才匹配)
git clone --depth 1 --branch 1.1.14 https://github.com/fcitx/libime /tmp/libime

# 3. venv + 编译垫片(纠正 API 按头文件自动探测:1.1.8+ 启用,旧版降级)
python3 -m venv --system-site-packages .venv
LIBIME_SRC=/tmp/libime tools/build_libime_shim.sh

# 4. 运行(ibus-daemon 按需拉起,也可手动):
PYTHONPATH=src python3 -m doubao_input
# 登录(云整句可选):
PYTHONPATH=src python3 -m doubao_input.login_app
```

> **Ubuntu 22.04(jammy,libime 1.0.11)**:垫片头文件还需要 Boost
> (`BOOST_INC_PATH=…` 指向 boost 源码包解压目录);纠错自动关闭;
> 登录窗因缺 WebKitGTK 6.0 不可用。完整差异与部署步骤见
> [`docs/deploy-jammy.md`](docs/deploy-jammy.md)。

## ⌨️ 键位

| 按键 | 行为 |
|---|---|
| `a-z` / `'` | 输入拼音(`'` 为硬分隔,如 `xi'an`→西安) |
| **Shift 单击** | 中/英切换(英文模式全键直通) |
| **空格** | 上屏首选;**1-9** 选候选(选中前缀词后继续组串) |
| **回车** | 上屏原始拼音;**Esc** 清空 |
| `,` `.` `;` `:` `?` `!` `(` `)` `<` `>` | 中文标点:组串中先上屏当前候选再追加全角 |
| **PageUp / PageDown** | 候选翻页 |

## 🧱 结构

```
src/doubao_input/
├── ibus/            IBus 引擎(键位/候选/提交)+ 组件注册入口
├── ime/             libime 引擎(ctypes+垫片)+ 纯 Python 词库引擎兜底
├── doubao/          云整句客户端 + 凭证存储 + WebKitGTK 登录窗
├── login_app.py     独立登录入口(doubao-input-login)
tests/               引擎单元测试 + 探针(P7 IBus 注册 / P8 云转换)
tools/               垫片编译脚本 + 词库构建脚本
packaging/ibus/      IBus 组件描述 XML
```

## 📄 许可证

MIT — 见 [`LICENSE`](LICENSE)。libime 运行库为 LGPL(apt 分发,不随包捆绑);
拼音兜底词库数据来自 pinyin-data / phrase-pinyin-data / jieba(均 MIT)。
