"""Windows pywebview 客户端的桥接对象：只做 UI 壳，业务全部走后端 API。

app.js 还是调 `window.pywebview.api.<method>`——这里把每个方法名
动态生成一个转发函数，走 HTTP 调到 sdmd。事件走 SSE，收到后往页面里
推 `sdmEvent(kind, payload)`（跟原来 GuiBridge 推的格式一模一样）。

只有 `choose_directory` 留在本地：它需要 pywebview 窗口的原生对话框。
"""

from __future__ import annotations

import json
import threading
from typing import Any

from ..api.client import APIClient, APIClientError
from ..api.service import API_METHODS
from ..logging_setup import CAT_GUI, get_logger

log = get_logger()

#: 后端挂了时这些方法返回空列表（页面上的 .map/.length 不会炸）。
_LIST_FALLBACKS: dict[str, list[Any]] = {
    "get_tasks": [],
    "get_history": [],
    "get_schedules": [],
    "get_site_rules": [],
    "get_logs": [],
    "get_speed_history": [],
    "get_task_chunks": [],
}


class RemoteBridge:
    """pywebview 的 js_api 对象。"""

    def __init__(self, client: APIClient | None = None) -> None:
        self._client = client or APIClient()
        self._window: Any = None
        self._stop = threading.Event()
        self._events_thread: threading.Thread | None = None
        self._shell_handler: Any = None
        self._event_forwarders: dict[str, Any] = {}
        for name in sorted(API_METHODS):
            setattr(self, name, self._make_forwarder(name))

    # -- 方法转发 ----------------------------------------------------

    def _make_forwarder(self, method: str):
        def forward(*args: Any, **kwargs: Any) -> Any:
            try:
                return self._client.call(method, list(args), kwargs or None)
            except APIClientError as err:
                log.debug(CAT_GUI, f"后端调用 {method} 失败: {err}")
                fallback = _LIST_FALLBACKS.get(method)
                if fallback is not None:
                    return list(fallback)
                return {"ok": False, "error": str(err)}

        forward.__name__ = method
        forward.__doc__ = f"转发到后端 API：{method}"
        return forward

    # -- 本地方法（要窗口） ------------------------------------------

    def call_with_timeout(self, method: str, args: list[Any] | None = None, timeout: float = 3.0) -> Any:
        """给托盘菜单这类不能久等的调用点用的短超时入口。"""
        return self._client.call(method, list(args or []), timeout=timeout)

    def choose_directory(self) -> dict:
        """打开系统目录选择框。这个必须由 GUI 进程自己做。"""
        if self._window is None:
            return {"ok": False, "error": "窗口未就绪"}
        try:
            import webview

            dialog_type = getattr(webview, "FOLDER_DIALOG", 2)
            result = self._window.create_file_dialog(dialog_type)
        except Exception as err:
            return {"ok": False, "error": str(err)}
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, list | tuple) else str(result)
        return {"ok": True, "path": path}

    # -- 事件流 ------------------------------------------------------

    def start_events(self, window: Any, shell_handler: Any = None) -> None:
        """起 SSE 线程。`shell_handler(kind, payload)` 收剪贴板/叫窗事件。"""
        self._window = window
        self._shell_handler = shell_handler
        if self._events_thread is not None:
            return
        self._stop.clear()
        self._events_thread = threading.Thread(
            target=self._client.stream_events, args=(self._on_event, self._stop),
            name="sdm-gui-events", daemon=True,
        )
        self._events_thread.start()

    def stop_events(self) -> None:
        self._stop.set()
        self._events_thread = None

    def _on_event(self, kind: str, payload: Any) -> None:
        if kind in ("clipboard_candidate", "clipboard_dismissed", "show_window"):
            handler = self._shell_handler
            if callable(handler):
                try:
                    handler(kind, payload)
                except Exception as err:
                    log.debug(CAT_GUI, f"GUI 事件处理 {kind} 失败: {err}")
            return
        if kind == "cli_install":
            self._run_js(f"onCliInstall({json.dumps(payload, ensure_ascii=False)})")
            return
        kind_json = json.dumps(kind, ensure_ascii=False)
        payload_json = json.dumps(payload, ensure_ascii=False)
        self._run_js(f"sdmEvent({kind_json},{payload_json})")

    def _run_js(self, script: str) -> None:
        window = self._window
        if window is None:
            return
        try:
            runner = getattr(window, "run_js", None)
            if runner is not None:
                runner(script)
            else:
                window.evaluate_js(script)
        except Exception as err:
            log.debug(CAT_GUI, f"往前端跑脚本失败: {err}")
