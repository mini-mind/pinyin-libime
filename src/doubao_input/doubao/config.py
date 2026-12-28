"""智能拼音(pinyin-libime)配置常量。

只保留拼音链路所需:IBus 数据路径、豆包 Web 凭证/云整句参数、超时。
"""

import os
from pathlib import Path

# --- 豆包 Web 凭证与云整句 ---

FIXED_QUERY_PARAMS = {
    "version_code": "20800",
    "language": "zh",
    "device_platform": "web",
    "aid": "497858",
    "real_aid": "497858",
    "pkg_type": "release_version",
    "pc_version": "3.12.3",
    "region": "CN",
    "sys_region": "CN",
    "samantha_web": "1",
    "use-olympus-account": "1",
}

ORIGIN = "https://www.doubao.com"
LOGIN_URL = "https://www.doubao.com/chat"

# --- 路径 ---

CONFIG_DIR_NAME = "doubao-input"
PARAMS_FILE = "asr_params.json"


def get_config_dir() -> Path:
    """凭证目录:$XDG_CONFIG_HOME/doubao-input(与历史版本兼容)。"""
    config_home = os.environ.get(
        "XDG_CONFIG_HOME", str(Path.home() / ".config")
    )
    app_dir = Path(config_home) / CONFIG_DIR_NAME
    app_dir.mkdir(parents=True, exist_ok=True)
    return app_dir


def get_params_path() -> Path:
    """豆包 Web 登录凭证 JSON 路径。"""
    return get_config_dir() / PARAMS_FILE


# --- 超时 ---

AUTH_EXPIRY_DELAY = 2.0  # seconds before resetting after auth error

# --- User-Agent for WebView ---

WEBVIEW_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
