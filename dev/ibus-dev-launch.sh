#!/usr/bin/env bash
# 开发期 launcher:以仓库源码直接运行 豆包拼音 IBus 引擎组件。
# tests/probe/P7_ibus.py 生成的 dev 组件 XML(~/.local/share/ibus/component/
# doubao-input-dev.xml)把 <exec> 指向本脚本,ibus-daemon 需要时自行拉起;
# 也可以手动后台跑:./dev/ibus-dev-launch.sh
set -e

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# 从无会话环境(ssh / 脚本)启动时,兜底指向 systemd user bus,
# 否则 IBus.Bus() 连不上 ibus-daemon
if [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ] && [ -n "${XDG_RUNTIME_DIR:-}" ] \
   && [ -S "$XDG_RUNTIME_DIR/bus" ]; then
    export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
fi

export PYTHONPATH="$REPO_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

exec python3 src/doubao_input/ibus/main.py "$@"
