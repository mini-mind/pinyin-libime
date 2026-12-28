"""独立登录入口:打开 WebKitGTK 登录窗,凭证存盘后自动退出。

用法:`doubao-input-login`(云整句转换需要豆包登录凭证;本地 libime
整句引擎不需要登录)。
"""
from __future__ import annotations

import logging

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib  # noqa: E402  # type: ignore

from doubao_input.doubao.app_state import AppState, LoginStatus  # noqa: E402
from doubao_input.doubao.login_window import LoginWindow  # noqa: E402
from doubao_input.doubao.params_store import ParamsStore  # noqa: E402

logger = logging.getLogger(__name__)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    app_state = AppState()
    app_state.login_status = LoginStatus.NOT_LOGGED_IN
    lw = LoginWindow(app_state)

    def _on_status_change(status: str, nickname: str | None) -> None:
        if status != "loggedIn":
            return
        logger.info("登录成功(%s),提取凭证…", nickname)

        def _extract() -> bool:
            lw.extract_params_async(_on_params)
            return False

        GLib.timeout_add(800, _extract)

    def _on_params(params) -> None:
        if params:
            ParamsStore.save(params)
            logger.info("凭证已保存,退出")
        else:
            logger.warning("凭证提取失败,退出")
        GLib.idle_add(_quit)

    def _quit() -> bool:
        loop.quit()
        return False

    lw._on_login_status_change = _on_status_change
    lw.show()

    loop = GLib.MainLoop()
    loop.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
