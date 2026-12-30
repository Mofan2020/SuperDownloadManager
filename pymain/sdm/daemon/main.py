"""守护进程：后端服务。跑引擎、HTTP API、IPC、浏览器派单、剪贴板监听。

Windows pywebview 客户端与 macOS SwiftUI 客户端都连它；CLI 也连它。

用法：
    SDM_DAEMON=1 python -m sdm.daemon.main

**必须显式设置 `SDM_DAEMON=1` 才进守护模式。** 这个二进制是
「后台服务」，不是给人手动敲的——用户误敲了应该得到一句提示
然后干净退出，而不是前台挂着一个不起眼的进程占着 socket。
Swift 版 Daemon/main.swift:17-26 是同样的守卫：环境变量不是
"1" 就往 stderr 打一行提示然后 exit 0。
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys

from .. import paths
from ..api.server import APIHTTPServer
from ..api.service import ServiceBridge
from ..clipboard import ClipboardMonitor
from ..console import force_utf8_stdio
from ..engine.download_engine import DownloadEngine
from ..ipc.dispatch_server import AddRequest, DispatchServer
from ..ipc.dispatcher import Dispatcher
from ..ipc.server import AsyncSocketServer
from ..logging_setup import CAT_IPC, get_logger

log = get_logger()

#: 进守护模式的环境变量。值必须正好是 "1"。
DAEMON_ENV_VAR = "SDM_DAEMON"

DAEMON_HINT = (
    "[sdmd] 这个程序是后台守护进程，不要直接运行。"
    "请通过 LaunchAgent / 计划任务启动，或设置 SDM_DAEMON=1。"
)


def daemon_mode_enabled() -> bool:
    """环境变量 SDM_DAEMON 等于 "1" 才进守护模式。

    别的值（"0"、"true"、空串）都不算——守卫要么放行要么拦住，
    半吊子的解析会让人猜「到底哪个值管用」。
    """
    return os.environ.get(DAEMON_ENV_VAR) == "1"


def _dispatch_adder(service: ServiceBridge):
    """把浏览器派单（扩展/油猴脚本）接到 service.create_task。"""

    def handle(request: AddRequest):
        headers = dict(request.headers or {})
        if request.cookie:
            headers.setdefault("Cookie", request.cookie)
        if request.user_agent:
            headers.setdefault("User-Agent", request.user_agent)
        opts: dict = {
            "filename": request.filename,
            "referer": request.referer,
            "headers": headers,
        }
        return service.create_task(request.url, opts)

    return handle


class BackendRuntime:
    """后端各组件的生命周期（方便测试单独起停 / 选择不启某些组件）。"""

    def __init__(self, service: ServiceBridge, engine: DownloadEngine) -> None:
        self.service = service
        self.engine = engine
        self.api = APIHTTPServer(service)
        self.dispatch: DispatchServer | None = None
        self.clipboard: ClipboardMonitor | None = None
        self.ipc: AsyncSocketServer | None = None
        self.dispatcher: Dispatcher | None = None

    def start_sync_services(self) -> None:
        """起不需要事件循环的组件：HTTP API、派单、剪贴板。"""
        self.api.start()

        try:
            self.dispatch = DispatchServer(
                on_add_full=_dispatch_adder(self.service),
                token_provider=self._pair_token,
            )
            self.dispatch.start()
        except OSError as err:
            log.warning(CAT_IPC, f"扩展 dispatch 服务启动失败（端口被占？）: {err}")
            self.dispatch = None

        self.clipboard = ClipboardMonitor(on_candidate=self.service.set_clipboard_candidate)
        self.clipboard.start()

    @staticmethod
    def _pair_token() -> str:
        try:
            from ..ipc import native_host

            return native_host.load_pair_token()
        except Exception:
            return ""

    async def start_ipc(self) -> None:
        self.dispatcher = Dispatcher(self.engine)
        self.dispatcher.on_show_window = self.service.request_show_window
        self.ipc = AsyncSocketServer(handler=self.dispatcher.handle)
        await self.ipc.start()

    async def stop(self) -> None:
        if self.ipc is not None:
            await self.ipc.stop()
        if self.clipboard is not None:
            self.clipboard.stop()
        if self.dispatch is not None:
            self.dispatch.stop()
        self.api.stop()


async def run() -> int:
    paths.ensure_dirs()
    engine = DownloadEngine()
    service = ServiceBridge(engine)
    loop = asyncio.get_running_loop()
    service.set_loop(loop)
    # bootstrap 在别的线程里跑：它内部用 run_coroutine_threadsafe 调引擎，
    # 在自己那个循环线程里同步等会被死锁保护拦下来（发了就不管）。
    await asyncio.to_thread(service.bootstrap)

    runtime = BackendRuntime(service, engine)
    try:
        runtime.start_sync_services()
        await runtime.start_ipc()
    except OSError as err:
        print(f"[sdmd] 启动失败: {err}", file=sys.stderr)
        await runtime.stop()
        await engine.aclose()
        return 1

    endpoint = runtime.api.base_url
    ipc_endpoint = (
        f"127.0.0.1:{runtime.ipc.port}"
        if paths.is_windows()
        else (runtime.ipc.path if runtime.ipc else "未启动")
    )
    print(f"[sdmd] 监听中: {endpoint}（IPC {ipc_endpoint}）", flush=True)
    log.info(CAT_IPC, f"守护进程启动，API {endpoint}")

    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            # Windows 不支持 add_signal_handler
            pass

    try:
        await stop.wait()
    finally:
        await runtime.stop()
        await engine.aclose()
        log.info(CAT_IPC, "守护进程已停止")
    return 0


def main() -> int:
    # Windows 控制台默认是 GBK，日志里的中文路径会抛
    # UnicodeEncodeError，daemon 直接起不来
    force_utf8_stdio()
    if not daemon_mode_enabled():
        # 提示走 stderr，退出码 0——这不是错误，是「用法不对」。
        # Swift 版也是 exit(0)（Daemon/main.swift:21）。
        print(DAEMON_HINT, file=sys.stderr)
        return 0
    try:
        return asyncio.run(run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
