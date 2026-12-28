#!/bin/bash
# 编译 libime C-ABI 垫片 → src/doubao_input/ime/libime_shim.so
# 依赖: g++, libimepinyin0/libimecore0 (>=1.1.14, apt), libfcitx5utils-dev,
#       libfcitx5core-dev, 以及 libime 1.1.14 源码头文件 (LIBIME_SRC)。
# 用法: LIBIME_SRC=/path/to/libime tools/build_libime_shim.sh
set -e
cd "$(dirname "$0")/.."

LIBIME_SRC="${LIBIME_SRC:-$HOME/libime-src}"
if [ ! -d "$LIBIME_SRC/src/libime/pinyin" ]; then
    echo "ERROR: 未找到 libime 源码头文件 ($LIBIME_SRC)" >&2
    echo "  git clone --depth 1 --branch 1.1.14 https://github.com/fcitx/libime" >&2
    exit 1
fi

# fcitx5-utils 头文件在 Ubuntu 装到 /usr/include/Fcitx5/Utils
FCITX5_INC=""
for d in /usr/include/Fcitx5/Utils /usr/include/Fcitx5/Fcitx5Utils; do
    [ -d "$d" ] && FCITX5_INC="$FCITX5_INC -I$d"
done
if [ -z "$FCITX5_INC" ]; then
    echo "ERROR: 未找到 fcitx5-utils 头文件 (apt install libfcitx5utils-dev)" >&2
    exit 1
fi

# Ubuntu 不带 libime-dev,没有 unversioned .so 链接名 —— 直接用带版本号的库
LIBD=/usr/lib/x86_64-linux-gnu
IME_LIBS=""
for l in "$LIBD/libIMEPinyin.so.0" "$LIBD/libIMECore.so.0"; do
    if [ ! -f "$l" ]; then
        echo "ERROR: 缺少 $l (apt install libimepinyin0 libimecore0)" >&2
        exit 1
    fi
    IME_LIBS="$IME_LIBS $l"
done

# libime 的 *_export.h 是 CMake 生成物;apt 无 libime-dev,手工生成空宏版。
# 注意:GCC 15 拒绝枚举成员前缀位置的 deprecated 属性,DEPRECATED 必须为空宏。
EXPORT_INC=/tmp/libime-shim-include
mkdir -p "$EXPORT_INC/libime/pinyin" "$EXPORT_INC/libime/core"
cat > "$EXPORT_INC/libime/pinyin/libimepinyin_export.h" <<'EOF'
#ifndef LIBIMEPINYIN_EXPORT
#define LIBIMEPINYIN_EXPORT
#endif
#ifndef LIBIMEPINYIN_DEPRECATED
#define LIBIMEPINYIN_DEPRECATED
#endif
EOF
cat > "$EXPORT_INC/libime/core/libimecore_export.h" <<'EOF'
#ifndef LIBIMECORE_EXPORT
#define LIBIMECORE_EXPORT
#endif
#ifndef LIBIMECORE_DEPRECATED
#define LIBIMECORE_DEPRECATED
#endif
EOF

echo ">>> 编译 libime_shim.so (LIBIME_SRC=$LIBIME_SRC)"
g++ -shared -fPIC -O2 -std=c++20 \
    -I"$LIBIME_SRC/src" -I"$EXPORT_INC" $FCITX5_INC \
    src/doubao_input/ime/libime_shim.cpp \
    -o src/doubao_input/ime/libime_shim.so \
    $IME_LIBS -lFcitx5Utils
echo ">>> 完成: src/doubao_input/ime/libime_shim.so"
