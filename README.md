# 智能拼音 for Linux(pinyin-libime)

> 把 fcitx5 的整句内核装进 GNOME 自带的 IBus 框架。
> **纯本地运行,零云依赖,没有账号,不上传按键。**

`jintiandetianqi` → 今天的天气 · `gesiqizhi` → 各司其职 · `nh` → 女孩/男孩

---

## ✨ 特性

- **整句引擎** —— fcitx5 同源 libime 内核,毫秒级整句转换,离线可用
- **逐字选词** —— 选了前缀字,剩余拼音接着组串,候选窗不断流
- **越用越顺手** —— 选过的词句自动学习(fcitx5 同款 bigram 历史),下次同拼音串直接首选,即时持久化
- **首选项** —— GNOME 设置输入源齿轮直达:每页候选数、模糊音(z↔zh、an↔ang 等 12 组)、词库开关,保存即热生效
- **官方标点** —— 照搬 fcitx5 官方 zh_CN 标点表(`\`→、`^`→……`_`→——`` ` ``→·,成对引号开闭交替)
- **词库自更新** —— 内置每日增量拉取维基百科/维基词典新词,进程内热重载
- **用户词库** —— 一行一个词,往文本文件里加就能用
- **降级链** —— libime → 纯 Python 词库 → stub,任何一层缺失都不崩

## 🍱 开箱即用(Ubuntu 22.04 参考)

```bash
sudo apt install libimepinyin0 libimecore0 libime-data \
                 libime-data-language-model python3-gi gir1.2-ibus-1.0 g++
git clone --depth 1 --branch 1.0.11 https://github.com/fcitx/libime /tmp/libime
./tools/install-user.sh          # 编垫片 + 装组件 + 切输入源一条龙
```

详细步骤、原理与踩坑记录见 [`docs/deploy-jammy.md`](docs/deploy-jammy.md)。

## ⌨️ 键位

| 按键 | 行为 |
|---|---|
| `a-z` / `'` | 输入拼音(`'` 为硬分隔,如 `xi'an`→西安) |
| **Shift 单击** | 中/英切换(英文模式全键直通) |
| **空格** | 选中当前高亮候选(默认首选;翻页后为当前页首项)。整句候选直接上屏;前缀词/单字选中后剩余拼音继续组串,等待后续选取;**1-9** 选词 |
| **回车** | 上屏原始拼音;**Esc** 清空 |
| **`,` `.` `-` `=` `[` `]`** | 候选窗开着:翻页;没开:中文标点 |
| **`\` `^` `_` `~` `` ` ``** | 、…… —— ～ ·(fcitx5 官方表) |
| **`"` 与 `'`** | 成对引号 " " ' ',按键开/闭交替(`'` 在组串中仍是隔音符) |
| **`#` `$` `%` `{` `}`** | 半角直通(fcitx5 默认,不碍写代码) |
| **PageUp / PageDown** | 候选翻页 |

## 🧠 越用越顺手

整段选词上屏时自动把词句写进用户语言模型 bigram 历史(即时落盘
`~/.local/state/pinyin-libime/user.bigram`)。词库里没有的新词(比如「触发词」)
逐字选过一次,下次同样的拼音串就直接首选——无需手工补词。
首选不是终身制:按使用计数与新旧衰减排序,其他候选后来连续选中就会顶替,
再连选又能夺回——谁用得多、用得近,谁排前面。

## ⚙️ 首选项

GNOME 设置 → 键盘 → 输入源 → 智能拼音 → 齿轮(或应用列表「智能拼音 首选项」,
或 `ibus-setup`)。候选数、模糊音、词库开关,保存后**立即热生效**,
配置存于 `~/.config/pinyin-libime/settings.json`。

勾选 z↔zh 后 `zangsan` → 张三;c↔ch、s↔sh、l↔n、f↔h、an↔ang 等 12 组同理。

## 🧱 结构

```
src/pinyin_libime/
├── ibus/            IBus 引擎(键位/组串/候选/上屏)+ 组件注册
├── ime/             libime 整句引擎(ctypes+垫片)+ 词库引擎兜底
tests/               引擎单元测试 + IBus 端到端探针
tools/               垫片编译、词库构建、词库更新
packaging/           IBus 组件描述 XML
```

## 📄 许可证

MIT — 见 [`LICENSE`](LICENSE)。libime 运行库为 LGPL(apt 分发);
维基词库数据遵循 CC-BY-SA(每次更新自动注明来源)。
