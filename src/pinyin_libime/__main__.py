"""入口:`python -m pinyin_libime` = IBus 拼音引擎(通常由 ibus-daemon 拉起)。

独立入口:
    pinyin-libime-ime   — 同上(IBus 组件 exec)
    pinyin-libime-login — 打开豆包登录窗,凭证存盘后退出(云整句用)
"""
from __future__ import annotations

import logging
import sys

from pinyin_libime.ibus.main import main as _engine_main


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return _engine_main(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
