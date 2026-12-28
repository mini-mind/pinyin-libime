"""登录态(供登录窗与凭证流程使用)。

Mirrors AppState.swift 的登录部分;语音时代的录音状态已随语音链路移除。
"""

from __future__ import annotations

from enum import Enum

from gi.repository import GObject


class LoginStatus(Enum):
    CHECKING = "checking"
    LOGGED_IN = "logged_in"
    NOT_LOGGED_IN = "not_logged_in"


class AppState(GObject.Object):
    """可观察的登录状态。"""

    __gsignals__ = {
        "login-status-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "error-message-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self) -> None:
        super().__init__()
        self._login_status = LoginStatus.CHECKING
        self._error_message: str | None = None

    @property
    def login_status(self) -> LoginStatus:
        return self._login_status

    @login_status.setter
    def login_status(self, value: LoginStatus) -> None:
        if value != self._login_status:
            self._login_status = value
            self.emit("login-status-changed", value.value)

    @property
    def error_message(self) -> str | None:
        return self._error_message

    @error_message.setter
    def error_message(self, value: str | None) -> None:
        if value != self._error_message:
            self._error_message = value
            self.emit("error-message-changed", value or "")
