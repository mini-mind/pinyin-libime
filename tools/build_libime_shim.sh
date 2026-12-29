#!/bin/bash
# 编译 libime C-ABI 垫片 → src/pinyin_libime/ime/libime_shim.so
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
# 部分版本的头文件用裸名 #include "libimepinyin_export.h",再放一份裸名副本
cp "$EXPORT_INC/libime/pinyin/libimepinyin_export.h" "$EXPORT_INC/"
cp "$EXPORT_INC/libime/core/libimecore_export.h" "$EXPORT_INC/"

# libime 1.0.x 的头文件还要 Boost(仅编译期,iterator 等 header-only);
# 无 libboost-dev 时用 BOOST_INC_PATH 指向 Boost 源码包解出的 boost/ 父目录
BOOST_INC=""
if [ -n "$BOOST_INC_PATH" ]; then
    BOOST_INC="-I$BOOST_INC_PATH"
fi

# 纠正 API(1.1.8+ 才有 pinyincorrectionprofile.h):有则启用纠正功能,
# 没有则垫片按 no-op 降级(能力位 lbi_capability_flags bit0=0)。
CORRECTION_DEF=""
if [ -f "$LIBIME_SRC/src/libime/pinyin/pinyincorrectionprofile.h" ]; then
    CORRECTION_DEF="-DLIBIME_SHIM_HAS_CORRECTION"
    echo ">>> 检测到纠正 API,启用 Qwerty 纠正"
else
    echo ">>> 无纠正 API (libime < 1.1.8),纠正降级为 no-op"
fi

echo ">>> 编译 libime_shim.so (LIBIME_SRC=$LIBIME_SRC)"
g++ -shared -fPIC -O2 -std=c++20 \
    -I"$LIBIME_SRC/src" -I"$EXPORT_INC" $FCITX5_INC $BOOST_INC $CORRECTION_DEF \
    src/pinyin_libime/ime/libime_shim.cpp \
    -o src/pinyin_libime/ime/libime_shim.so \
    $IME_LIBS -lFcitx5Utils
echo ">>> 完成: src/pinyin_libime/ime/libime_shim.so"
