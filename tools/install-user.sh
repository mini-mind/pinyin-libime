#!/usr/bin/env bash
# 智能拼音用户级安装(Ubuntu 22.04 jammy 参考,其他版本见 docs/design.md)。
# 一条龙:系统依赖 → libime/Boost 头文件 → 编译垫片 → 包装器/组件 XML → 切输入源。
# 需要交互输入 sudo 密码(装依赖与组件 XML 两步)。
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="$HOME/.local/share/pinyin-libime"
BIN_DIR="$HOME/.local/bin"

echo "== 1/6 系统依赖 =="
MISSING=()
for p in libimepinyin0 libimecore0 libime-data libime-data-language-model \
         python3-gi gir1.2-ibus-1.0 gir1.2-gtk-3.0 libfcitx5utils-dev g++ \
         ibus im-config zstd; do
    dpkg -s "$p" >/dev/null 2>&1 || MISSING+=("$p")
done
if [ ${#MISSING[@]} -gt 0 ]; then
    echo "缺: ${MISSING[*]}(sudo apt 安装)"
    sudo apt-get update -qq
    sudo apt-get install -y "${MISSING[@]}"
fi

echo "== 2/6 libime 源码头文件(与运行库同版本,ABI 才匹配) =="
LIBIME_VER="$(dpkg-query -W -f='${Version}' libimepinyin0 | cut -d- -f1)"
LIBIME_SRC="$HOME/src/libime"
if [ ! -d "$LIBIME_SRC/src/libime/pinyin" ]; then
    git clone --depth 1 --branch "$LIBIME_VER" \
        https://github.com/fcitx/libime "$LIBIME_SRC"
fi

BOOST_ROOT="$DATA_DIR/boost_1_74_0"
if [ ! -f "$BOOST_ROOT/boost/iterator/transform_iterator.hpp" ]; then
    echo "== 3/6 Boost 头文件(1.0.x 垫片编译需要,一次性约 130MB) =="
    mkdir -p "$BOOST_ROOT-dl"
    curl -sL -o "$BOOST_ROOT-dl/boost.tar.gz" \
        https://archives.boost.io/release/1.74.0/source/boost_1_74_0.tar.gz
    tar xzf "$BOOST_ROOT-dl/boost.tar.gz" -C "$BOOST_ROOT-dl" boost_1_74_0/boost
    mv "$BOOST_ROOT-dl/boost_1_74_0"/* "$BOOST_ROOT/"
    rm -rf "$BOOST_ROOT-dl" "$BOOST_ROOT-dl/boost.tar.gz"
fi

echo "== 4/6 编译垫片 =="
cd "$REPO_ROOT"
LIBIME_SRC="$LIBIME_SRC" BOOST_INC_PATH="$BOOST_ROOT" tools/build_libime_shim.sh

echo "== 5/6 包装器与组件 XML =="
mkdir -p "$DATA_DIR/dicts" "$BIN_DIR"
cat > "$BIN_DIR/pinyin-libime-ime" <<WRAPPER
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="$REPO_ROOT/src\${PYTHONPATH:+:\$PYTHONPATH}"
export PYTHONUNBUFFERED=1
export PINYIN_LIBIME_EXTRA_DICT_DIR="$DATA_DIR/dicts"
EXTRA_DICT="$DATA_DIR/extra.dict"
[ -f "\$EXTRA_DICT" ] && export PINYIN_LIBIME_EXTRA_DICT="\$EXTRA_DICT"
mkdir -p "$HOME/.local/state/pinyin-libime"
LOG="$HOME/.local/state/pinyin-libime/engine.log"
[ -f "\$LOG" ] && [ "\$(stat -c%s "\$LOG" 2>/dev/null || echo 0)" -gt 5242880 ] && : > "\$LOG"
exec python3 -m pinyin_libime "\$@"
WRAPPER
chmod +x "$BIN_DIR/pinyin-libime-ime"
# 示例用户词库(首次安装)
[ -f "$DATA_DIR/extra.dict" ] || cp docs/examples/extra-dict.txt "$DATA_DIR/extra.dict"
echo "安装组件 XML(需要 sudo)…"
sudo cp packaging/ibus/pinyin-libime.xml /usr/share/ibus/component/pinyin-libime.xml
sudo ibus write-cache --system

echo "== 常驻服务(登录即启动,词库预热,零首次延迟) =="
UNIT="$HOME/.config/systemd/user/pinyin-libime-ime.service"
mkdir -p "$(dirname "$UNIT")"
cat > "$UNIT" <<UNITF
[Unit]
Description=智能拼音 IBus 引擎 (pinyin-libime)
[Service]
Environment=DISPLAY=${DISPLAY:-:1}
Environment=XAUTHORITY=${XAUTHORITY:-/run/user/$(id -u)/gdm/Xauthority}
ExecStart=$BIN_DIR/pinyin-libime-ime
Restart=always
RestartSec=3
[Install]
WantedBy=default.target
UNITF
systemctl --user daemon-reload
systemctl --user enable --now pinyin-libime-ime.service

echo "== 6/6 切换输入源 =="
im-config -n ibus
CUR=$(gsettings get org.gnome.desktop.input-sources sources 2>/dev/null || echo "[]")
if ! echo "$CUR" | grep -q "pinyin-libime"; then
    gsettings set org.gnome.desktop.input-sources sources \
        "[('ibus', 'pinyin-libime'), ('xkb', 'cn')]"
fi

cat <<TIP

✅ 安装完成。重新登录一次(或重启 ibus-daemon)后即可打字:
   - GNOME 设置 → 键盘 → 输入源 → 选择「智能拼音」
   - Shift 单击切换中英文;候选窗开着时 ,/. 翻页,关着时输出中文标点
   - 补词:$DATA_DIR/extra.dict;词库更新:tools/update_dicts.py
TIP
