"""P8 探针:云拼音整句转换(豆包 Web 对话接口 /samantha/chat/completion)
用法:.venv/bin/python tests/probe/P8_cloud.py
通过标准:3 个同步用例("jintiandetianqi" "nihaoshijie" "woxiangchifan")
均返回非空中文整句,convert_async 一条经 GLib 主循环 8s 内回调成功。
无凭证 → exit 1;任一转换失败 → exit 2(并打印状态码/响应片段便于诊断风控)。
"""
import sys, os, time, logging
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))
from doubao_input.doubao.params_store import ParamsStore

CASES = ["jintiandetianqi", "nihaoshijie", "woxiangchifan"]


class _LogCapture(logging.Handler):
    """收 WARNING 及以上,失败时打印诊断详情(状态码/响应片段)。"""
    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.records = []
    def emit(self, record):
        self.records.append(record)


capture = _LogCapture()


def _print_failures():
    for r in capture.records:
        print(f"  [{r.levelname}] {r.getMessage()}")


def run_sync(client, pinyin):
    capture.records.clear()
    t0 = time.monotonic()
    result = client.convert(pinyin)
    dt = (time.monotonic() - t0) * 1000
    if result is None:
        print(f"P8 FAIL  '{pinyin}' -> None  ({dt:.0f} ms)")
        _print_failures()
        return False
    print(f"P8 OK    '{pinyin}' -> '{result}'  ({dt:.0f} ms)")
    return True


def run_async(client):
    import gi
    gi.require_version("GLib", "2.0")
    from gi.repository import GLib

    state = {"done": False, "value": None}
    loop = GLib.MainLoop()

    def on_result(result):
        state["done"], state["value"] = True, result
        loop.quit()

    def on_timeout():
        loop.quit()
        return False

    capture.records.clear()
    client.convert_async(CASES[0], on_result)
    GLib.timeout_add_seconds(8, on_timeout)
    t0 = time.monotonic()
    loop.run()
    dt = (time.monotonic() - t0) * 1000
    if state["done"] and state["value"]:
        print(f"P8 OK    async '{CASES[0]}' -> '{state['value']}'  ({dt:.0f} ms)")
        return True
    print(f"P8 FAIL  async '{CASES[0]}' -> {state['value']}  ({dt:.0f} ms)")
    _print_failures()
    return False


def main():
    params = ParamsStore.load()
    if not params:
        print("请先运行 .venv/bin/python tests/probe/P5_login.py 或 ./start.sh 完成登录")
        return 1

    from doubao_input.doubao.cloud_pinyin import CloudPinyinClient
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("doubao_input.doubao.cloud_pinyin").addHandler(capture)

    client = CloudPinyinClient(params)
    print("P8: 云整句转换探针,3 个同步用例 + 1 个 convert_async 用例…")
    ok = all(run_sync(client, case) for case in CASES)
    ok = run_async(client) and ok
    print("P8 PASS" if ok else "P8 FAIL")
    return 0 if ok else 2


sys.exit(main())
