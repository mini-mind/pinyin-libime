"""智能拼音 首选项对话框(GTK3,零 pip 依赖,系统 python3-gi)。

拉起方式:
  - GNOME 设置 → 键盘 → 输入源 → 智能拼音 → 齿轮(engine XML 的 setup 属性)
  - `ibus-setup` → 输入法 → 智能拼音 → 首选项
  - 应用列表「智能拼音 首选项」(install-user.sh 写的 .desktop)
  - 命令行 `pinyin-libime-setup` / `python3 -m pinyin_libime.setup`

设置保存到 ~/.config/pinyin-libime/settings.json,运行中的引擎每次组串
刷新会 stat 到变更,立即热生效(无需重启输入法)。

`--selftest`:构建界面但不显示、300ms 后自退(自动化冒烟用,退出码 0)。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

from pinyin_libime import config  # noqa: E402

# 勾选项文案(与 config.FUZZY_BITS 一一对应,4 列 × 3 行)
FUZZY_LABELS = {
    "z_zh": "z ↔ zh",
    "c_ch": "c ↔ ch",
    "s_sh": "s ↔ sh",
    "l_n": "l ↔ n",
    "f_h": "f ↔ h",
    "an_ang": "an ↔ ang",
    "en_eng": "en ↔ eng",
    "in_ing": "in ↔ ing",
    "ian_iang": "ian ↔ iang",
    "uan_uang": "uan ↔ uang",
    "v_u": "v(ü) ↔ u",
    "ve_ue": "ve ↔ ue",
}

# 仓库内的补词示例文档(install-user.sh 部署后不存在则打开词库目录)
EXAMPLE_DOC = Path(__file__).resolve().parents[2] / "docs" / "examples" / "extra-dict.txt"


class PreferencesDialog(Gtk.Dialog):
    def __init__(self) -> None:
        super().__init__(title="智能拼音 首选项")
        self.set_resizable(False)
        self.set_border_width(12)
        self.add_button("恢复默认", 100)
        self.add_button("取消", Gtk.ResponseType.CANCEL)
        save = self.add_button("保存并应用", Gtk.ResponseType.OK)
        save.get_style_context().add_class("suggested-action")

        cfg = config.get_settings()
        box = self.get_content_area()
        box.set_spacing(10)

        # ---- 候选 ----
        frame = Gtk.Frame(label="候选")
        grid = Gtk.Grid(column_spacing=12, row_spacing=6, border_width=10)
        frame.add(grid)
        grid.attach(Gtk.Label(label="每页候选数", halign=Gtk.Align.START), 0, 0, 1, 1)
        self._page = Gtk.Adjustment.new(
            cfg["page_size"], config.MIN_PAGE_SIZE, config.MAX_PAGE_SIZE, 1, 1, 0
        )
        spin = Gtk.SpinButton(adjustment=self._page)
        spin.set_digits(0)
        grid.attach(spin, 1, 0, 1, 1)
        grid.attach(
            Gtk.Label(label="(数字键 1-9 选词,空格上屏当前高亮候选)",
                      halign=Gtk.Align.START),
            2, 0, 1, 1,
        )
        box.pack_start(frame, False, False, 0)

        # ---- 模糊音 ----
        frame = Gtk.Frame(label="模糊音(例:勾选 z↔zh 后 zangsan→张三)")
        fgrid = Gtk.Grid(column_spacing=18, row_spacing=6, border_width=10)
        frame.add(fgrid)
        self._fuzzy_checks: dict[str, Gtk.CheckButton] = {}
        for i, (key, label) in enumerate(FUZZY_LABELS.items()):
            check = Gtk.CheckButton(label=label)
            check.set_active(cfg["fuzzy"].get(key, False))
            self._fuzzy_checks[key] = check
            fgrid.attach(check, i % 4, i // 4, 1, 1)
        box.pack_start(frame, False, False, 0)

        # ---- 词库 ----
        frame = Gtk.Frame(label="词库")
        wbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, border_width=10)
        frame.add(wbox)
        self._auto_update = Gtk.CheckButton(label="每日自动更新维基词库(后台执行,失败静默)")
        self._auto_update.set_active(cfg["auto_update"])
        wbox.pack_start(self._auto_update, False, False, 0)
        row = Gtk.Box(spacing=6)
        row.pack_start(Gtk.Label(label="用户词库:", halign=Gtk.Align.START),
                       False, False, 0)
        row.pack_start(Gtk.Label(label=str(config.settings_path().parent),
                                 halign=Gtk.Align.START), True, True, 0)
        wbox.pack_start(row, False, False, 0)
        btn = Gtk.Button(label="查看补词示例(extra.dict 格式)")
        btn.connect("clicked", self._on_open_examples)
        wbox.pack_start(btn, False, False, 0)
        box.pack_start(frame, False, False, 0)

        box.pack_start(
            Gtk.Label(label="保存后立即生效,无需重启输入法。",
                      halign=Gtk.Align.START),
            False, False, 0,
        )

        self.connect("response", self._on_response)

    # ---- callbacks ----

    def _collect(self) -> dict:
        return {
            "page_size": int(self._page.get_value()),
            "fuzzy": {k: c.get_active() for k, c in self._fuzzy_checks.items()},
            "auto_update": self._auto_update.get_active(),
        }

    def _on_response(self, dialog, response: int) -> None:
        if response == Gtk.ResponseType.OK:
            config.save_settings(self._collect())
        elif response == 100:  # 恢复默认
            config.save_settings(config.DEFAULTS)
        dialog.destroy()
        Gtk.main_quit()

    def _on_open_examples(self, _btn) -> None:
        target = EXAMPLE_DOC.parent if EXAMPLE_DOC.exists() \
            else config.settings_path().parent
        subprocess.Popen(["xdg-open", str(target)])


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    dialog = PreferencesDialog()
    if "--selftest" in argv:
        # 冒烟:不弹窗,构建成功即过
        GLib.timeout_add(300, Gtk.main_quit)
        Gtk.main()
        print("setup selftest ok")
        return 0
    dialog.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
