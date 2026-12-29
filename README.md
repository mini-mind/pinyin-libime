# 智能拼音 for Linux(pinyin-libime)

> 把 fcitx5 的整句内核装进 GNOME 自带的 IBus 框架。
> **纯本地运行,零云依赖,没有账号,不上传按键。**

`jintiandetianqi` → 今天的天气 · `gesiqizhi` → 各司其职 · `nh` → 女孩/男孩

---

## ✨ 特性

- **整句引擎** —— fcitx5 同源 libime 内核,毫秒级整句转换,离线可用
- **逐字选词** —— 选了前缀字,剩余拼音接着组串,候选窗不断流
- **智能标点** —— 组串中标点自动上屏并追加全角;数字后半角放行(`3.14`)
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
| **空格** | 上屏当前高亮候选(翻页后为当前页首项);**1-9** 选候选 |
| **回车** | 上屏原始拼音;**Esc** 清空 |
| **`,` `.`** | 候选窗开着:翻页;没开:中文标点 |
| **PageUp / PageDown** | 候选翻页 |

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
