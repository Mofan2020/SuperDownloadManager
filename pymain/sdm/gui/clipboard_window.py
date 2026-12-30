"""Windows 客户端的剪贴板确认窗口（独立的 pywebview 小窗口）。

用户的要求：监测到剪贴板里的下载链接时**弹一个新窗口**，不要在
SDM 主窗口里弹对话框。主窗口只负责显示任务列表；这个模块负责
那个 460×470 的独立确认窗。

窗口在启动时预创建（hidden），有候选时 `show()`。pywebview 的
窗口是创建时就要在主线程建好的，临时 `create_window` 在部分平台
上不可靠。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..api.client import APIClient, APIClientError
from ..logging_setup import CAT_GUI, get_logger

log = get_logger()


class ClipboardWindowBridge:
    """剪贴板窗口的 js_api 对象。"""

    def __init__(self, client: APIClient) -> None:
        self._client = client
        self._window: Any = None
        self._on_close: Any = None

    def _call(self, method: str, args: list[Any] | None = None) -> Any:
        try:
            return self._client.call(method, list(args or []))
        except APIClientError as err:
            log.debug(CAT_GUI, f"剪贴板窗口调用后端 {method} 失败: {err}")
            return {"ok": False, "error": str(err), "path": ""}

    def get_translations(self) -> dict:
        return self._call("get_translations")

    def get_candidate(self) -> dict | None:
        result = self._call("peek_clipboard_candidate")
        return result if isinstance(result, dict) else None

    def get_default_dir(self, category: str | None = None) -> dict:
        return self._call("get_default_dir", [category])

    def choose_directory(self) -> dict:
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

    def submit(
        self,
        url: str,
        category: str | None = None,
        directory: str | None = None,
        max_threads: int | None = None,
        disable_monitor: bool = False,
    ) -> dict:
        result = self._call("add_url", [url, None, category, directory, max_threads])
        if disable_monitor:
            self._call("save_settings", [{"capture_clipboard": False}])
        self._call("dismiss_clipboard_candidate")
        self._close_window()
        return result if isinstance(result, dict) else {"ok": True}

    def skip(self, disable_monitor: bool = False) -> dict:
        if disable_monitor:
            self._call("save_settings", [{"capture_clipboard": False}])
        self._call("dismiss_clipboard_candidate")
        self._close_window()
        return {"ok": True}

    def _close_window(self) -> None:
        callback = self._on_close
        if callable(callback):
            try:
                callback()
            except Exception as err:
                log.debug(CAT_GUI, f"关闭剪贴板窗口失败: {err}")


class ClipboardWindowController:
    """管理那个隐藏的确认窗口。"""

    def __init__(self, client: APIClient, assets_dir: Path) -> None:
        self._client = client
        self._assets = assets_dir
        self.bridge = ClipboardWindowBridge(client)
        self.window: Any = None

    def create(self, webview_module: Any) -> Any:
        self.bridge._on_close = self.hide
        self.window = webview_module.create_window(
            "Super Download Manager",
            url=str(self._assets / "clipboard.html"),
            js_api=self.bridge,
            width=460,
            height=470,
            min_size=(420, 440),
            resizable=False,
            on_top=True,
            hidden=True,
            background_color="#F5F6F8",
            text_select=True,
        )
        self.bridge._window = self.window
        return self.window

    def show(self, candidate: dict | None = None) -> None:
        if self.window is None:
            return
        try:
            self.window.show()
            self.window.restore()
        except Exception as err:
            log.debug(CAT_GUI, f"显示剪贴板窗口失败: {err}")
            return
        if candidate is None:
            try:
                candidate = self._client.call("peek_clipboard_candidate")
            except APIClientError:
                candidate = None
        if isinstance(candidate, dict):
            try:
                payload = json.dumps(candidate, ensure_ascii=False)
                self.window.run_js(f"window.sdmClipboardShow && window.sdmClipboardShow({payload})")
            except Exception as err:
                log.debug(CAT_GUI, f"更新剪贴板窗口失败: {err}")

    def hide(self) -> None:
        if self.window is None:
            return
        try:
            self.window.hide()
        except Exception as err:
            log.debug(CAT_GUI, f"隐藏剪贴板窗口失败: {err}")
