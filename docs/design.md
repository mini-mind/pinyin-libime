# 智能拼音(pinyin-libime)设计文档

> 状态:v1.0.0 已实现
> 目标平台:Ubuntu 25.10+ / GNOME / Wayland / IBus

## 1. 目标与范围

GNOME/Wayland 下的拼音输入法:本地整句引擎(libime)+ 可选的豆包官方
云整句转换。前身项目 pinyin-libime-for-linux(语音输入)不包含在本仓库。

非目标:语音输入、语音离线模型、软键盘。

## 2. 架构

```
ibus-daemon ─组件XML─► pinyin-libime-ime 进程
  └─ IBusEngine:逐键拦截(a-z/'/Space/1-9/Enter/Esc/Backspace/,.)
      ├─ 本地引擎(三选一,自动降级):
      │    1. LibimePinyinEngine — ctypes→C垫片→libime(fcitx5 内核)
      │       整句合成 + Qwerty 相邻键纠正 + 语言模型(zh_CN.lm)
      │    2. PinyinEngine — 纯 Python 词库引擎(开源数据,DP 音节切分)
      │    3. Stub — 原样回显
      ├─ 云整句注入点:provider(pinyin, callback)
      │    └─ CloudPinyinClient — 复用豆包网页登录凭证,调官方 Web
      │       对话接口(SSE);「云」候选插首位,600ms 防抖
      └─ Shift 单击 = 中英切换(英文模式全键直通)
```

## 3. 关键决策

| 决策 | 理由 |
|---|---|
| IBus 引擎而非自研 evdev 拦截 | 逐键拦截/preedit/候选窗/焦点安全由框架承担,GNOME 原生集成 |
| libime 经 C-ABI 垫片接入 | libime 无稳定 C ABI(C++ 类);~80 行垫片暴露 create/query,ctypes 调用 |
| 纠正 = Qwerty 档案 + FuzzyFlag::Correction(按头文件探测,≥1.1.8 才启用) | 官方测试同款用法;能力位 `lbi_capability_flags` 暴露,旧运行库自动降级关闭 |
| 纠正候选带距离罚分参与排序 | libime 设计使然:合法解析优先,纠正兜底 |
| 凭证与云复用豆包网页登录 | WebKitGTK 登录窗抓 cookie/凭证;与官方服务同源 |
| 降级链 libime→词库→stub | 任何一层缺失不崩;引擎进程崩了会被 ibus-daemon 记住 |

## 4. 探针(延续 probe-first)

| 编号 | 目标 | 状态 |
|---|---|---|
| P7 `tests/probe/P7_ibus.py` | 组件注册 + 经真实 IBus 总线逐键验证 | 全 PASS |
| P8 `tests/probe/P8_cloud.py` | 云整句转换(需登录) | 客户端离线测试全过;live 待登录 |
| P5 `tests/probe/P5_login.py` | WebKitGTK 登录抓凭证 | 复用 |
| 引擎单测 | libime 整句/纠正/性能 + 词库切分 | 38 用例 |

## 5. 打包

- apt 运行时依赖:`libimepinyin0 libimecore0 libime-data libime-data-language-model`
  (垫片在构建期编译,`LIBIME_SRC` 指向与运行库同版本的源码 checkout;
  缺则跳过并运行期降级)
- 垫片头文件匹配:apt 无 libime-dev,源码 checkout + 手工生成
  `*_export.h` 空宏(GCC15 拒绝枚举成员位置的 deprecated 属性,必须为空);
  1.0.x 头文件还需 Boost(`BOOST_INC_PATH`),纠正 API 缺失时按
  `lbi_capability_flags` 降级,jammy 部署细节见 `docs/deploy-jammy.md`
- IBus 组件 XML → `/usr/share/ibus/component/`;postinst 刷新 `ibus write-cache`

## 6. 已知限制与后续

- `list-engine` 只显示 daemon 启动时扫描的组件;运行时注册的引擎可直接激活,
  注销重登后进列表
- 云整句依赖豆包网页凭证与官方接口稳定性;失效静默降级本地
- libime < 1.1.8 无相邻键纠正(能力位自动关闭,候选不受影响)
- jammy(ibus 1.5.26)部署的差异与已踩坑集中在 `docs/deploy-jammy.md`
- 后续:用户词频记忆(handle_commit 已留钩子)、双拼、火山方舟备选通道
