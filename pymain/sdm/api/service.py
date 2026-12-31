"""后端服务：把 GuiBridge 的全部能力变成可被远程调用的服务。

后端进程（sdmd）里只有一个 `ServiceBridge`。它跟 GUI 进程里那份
`GuiBridge` 是同一个类——差别只在于事件往哪儿发：GuiBridge 调
`window.run_js(...)`，这里改成往 `EventHub` 发布，由 SSE 连接取走。

所以老的 1000 条测试仍然测的是同一套实现；Windows pywebview 和
macOS SwiftUI 都通过 HTTP 调这些方法。
"""

from __future__ import annotations

import json
from typing import Any

from ..gui.bridge import GuiBridge
from ..logging_setup import CAT_GUI, get_logger
from .events import EventHub
from .schema import settings_schema

log = get_logger()

#: 油猴脚本里配对令牌的占位符。
USERSCRIPT_TOKEN_PLACEHOLDER = "__SDM_PAIR_TOKEN__"


def _inject_userscript_token(script: str, token: str) -> str:
    """把脚本里的配对令牌占位符换成真 token。

    token 为空（还没配过对）就原样返回——脚本里留着占位符，用户装完
    后自己从油猴菜单填令牌。
    """
    if not token:
        return script
    literal = '"' + USERSCRIPT_TOKEN_PLACEHOLDER + '"'
    return script.replace(literal, json.dumps(token))

#: 允许通过 HTTP API 调用的方法。
#:
#: 只暴露业务方法；生命周期方法（set_window / set_loop /
#: start_event_push）和需要真实窗口的方法（choose_directory）不在这里。
#: 新增 bridge 方法后记得同步这张表——漏了就是「界面上一调就
#: unknown method」。
API_METHODS: frozenset[str] = frozenset(
    {
        "add_schedule",
        "add_site_rule",
        "add_url",
        "bootstrap",
        "cancel_task",
        "check_for_update",
        "clear_completed",
        "clear_history",
        "clear_site_rules",
        "compute_checksum",
        "copy_to_clipboard",
        "create_task",
        "delete_category",
        "save_category",
        "restore_default_categories",
        "delete_file",
        "dismiss_clipboard_candidate",
        "get_app_info",
        "get_browser_capture_info",
        "get_categories",
        "get_clipboard_candidate",
        "get_dashboard_stats",
        "get_default_dir",
        "get_history",
        "get_log_file_path",
        "get_logs",
        "get_schedules",
        "get_settings",
        "get_site_rules",
        "get_speed_history",
        "get_status_summary",
        "get_task",
        "get_task_chunks",
        "get_task_detail",
        "get_task_error",
        "get_tasks",
        "get_update_state",
        "get_userscript_info",
        "ensure_bundle_installed",
        "get_translations",
        "install_browser_extension",
        "move_task",
        "notify",
        "open_browser_extension_folder",
        "open_browser_extensions_page",
        "open_file",
        "open_log_in_console",
        "open_source_url",
        "pause_all",
        "pause_task",
        "peek_clipboard_candidate",
        "probe_url",
        "relink_task",
        "remove_history_entry",
        "remove_schedule",
        "remove_site_rule",
        "remove_task",
        "request_show_window",
        "reset_pair_token",
        "resume_all",
        "resume_task",
        "retry_task",
        "reveal_in_finder",
        "save_settings",
        "save_userscript",
        "set_clipboard_candidate",
        "set_clipboard_monitor",
        "set_global_proxy",
        "set_global_speed_limit",
        "set_language",
        "set_open_at_login",
        "set_task_options",
        "set_task_proxy",
        "set_task_speed_limit",
        "start_update",
        "sync_open_at_login",
        "update_settings",
        "get_settings_schema",
    }
)


class APIError(Exception):
    """API 调用错误（方法不存在、参数不对、内部异常）。"""


class ServiceBridge(GuiBridge):
    """无界面的后端服务桥。"""

    def __init__(self, engine: Any = None, hub: EventHub | None = None) -> None:
        super().__init__(engine)
        self.hub = hub or EventHub()

    # -- 事件出口 ----------------------------------------------------

    def _emit_event(self, kind: str, payload: Any = None) -> None:
        """GuiBridge 的推送到这里变成 EventHub 事件。"""
        self.hub.publish(kind, payload)

    def _call_js(self, func: str, payload: Any = None) -> None:
        """`_call_js("onClipboardCandidate", ...)` 这类调用转成事件。

        老的 pywebview 前端直接用 `window.onClipboardCandidate(...)`；
        新的事件流统一走 kind。
        """
        mapping = {
            "onClipboardCandidate": "clipboard_candidate",
            "onScheduleFired": "schedule_fired",
            "onCliInstall": "cli_install",
        }
        self.hub.publish(mapping.get(func, func), payload)

    # -- 对外扩展方法 ------------------------------------------------

    def peek_clipboard_candidate(self) -> dict | None:
        """看一眼当前候选（不清掉）。剪贴板确认窗口用它。"""
        with self._lock:
            candidate = self._clipboard_candidate
        return dict(candidate) if candidate else None

    def dismiss_clipboard_candidate(self) -> dict:
        result = super().dismiss_clipboard_candidate()
        self.hub.publish("clipboard_dismissed", {})
        return result

    def ensure_bundle_installed(self) -> dict:
        """首次运行打包版时把 CLI 软链、daemon LaunchAgent 和原生宿主装好。

        源码运行或后端不在 .app 里时 `bundle_resources()` 返回 None，
        这个方法直接报 not_bundle，不碰用户系统。
        """
        from ..gui.bootstrap import ensure_installed

        return ensure_installed()

    def request_show_window(self) -> dict:
        """请前端把主窗口叫到前面来。

        后端自己没有窗口，只能广播事件；有客户端连着时返回 shown=True。
        """
        shown = self.hub.subscriber_count > 0
        self.hub.publish("show_window", {})
        return {"ok": True, "shown": shown}

    def get_settings_schema(self) -> dict:
        return settings_schema()

    def event_snapshot(self) -> dict:
        """SSE 新连接的首帧快照：客户端断线重连后不用先轮到下一拍。"""
        try:
            tasks = [t.to_dict() for t in self.engine.snapshot()]
        except Exception as err:
            log.debug(CAT_GUI, f"快照取任务失败: {err}")
            tasks = []
        try:
            settings = self.get_settings()
        except Exception as err:
            log.debug(CAT_GUI, f"快照取设置失败: {err}")
            settings = {}
        with self._lock:
            candidate = dict(self._clipboard_candidate) if self._clipboard_candidate else None
        try:
            global_speed = self._global_speed_payload(tasks)
        except Exception:
            global_speed = {"bytes_per_sec": 0.0, "limit_bytes_per_sec": 0.0, "active_count": 0}
        try:
            app_info = self.get_app_info()
        except Exception:
            app_info = {}
        return {
            "app": app_info,
            "tasks": tasks,
            "settings": settings,
            "global_speed": global_speed,
            "clipboard_candidate": candidate,
            "update_state": self.get_update_state(),
        }

    def get_translations(self, locale: str = "") -> dict:
        """当前语言下的全部文案（剪贴板小窗口等独立页面用）。

        `locale` 可显式指定语言（Swift 客户端界面固定中文，读取 schema 文案时传
        `zh-Hans`）；留空沿用设置里的语言。
        """
        from ..i18n import I18n

        chosen = locale or self.settings_store.settings.locale
        return {"locale": chosen, "translations": I18n(chosen).catalog()}

    def get_userscript_info(self) -> dict:
        """油猴脚本的路径、内容与配对信息。

        `script` 里已经把当前配对令牌填进去（占位符替换），复制或另存
        出去就能直接装；`token` 单独给出来给界面显示。
        """
        from ..ipc import browser_capture, native_host
        from ..version import DISPATCH_PORT

        root = browser_capture.extension_root()
        path = (root / "userscript" / "sdm-capture.user.js") if root else None
        script = ""
        available = bool(path and path.is_file())
        if available and path is not None:
            try:
                script = path.read_text(encoding="utf-8")
            except OSError as err:
                log.warning(CAT_GUI, f"读取油猴脚本失败: {err}")
                available = False
        token = ""
        try:
            token = native_host.load_pair_token()
        except Exception as err:
            log.debug(CAT_GUI, f"读取配对 token 失败: {err}")
        if available:
            script = _inject_userscript_token(script, token)
        return {
            "ok": True,
            "available": available,
            "path": str(path) if path else "",
            "filename": "sdm-capture.user.js",
            "script": script,
            "token": token,
            "port": DISPATCH_PORT,
        }

    def save_userscript(self, directory: str | None = None) -> dict:
        """把油猴脚本另存到用户指定目录（给「保存脚本文件」按钮用）。"""
        info = self.get_userscript_info()
        if not info.get("available"):
            return {"ok": False, "error": "找不到油猴脚本文件"}
        target_dir = (directory or "").strip()
        if not target_dir:
            return {"ok": False, "error": "缺少目标目录"}
        from pathlib import Path

        try:
            dest = Path(target_dir).expanduser() / info["filename"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(info["script"], encoding="utf-8")
        except OSError as err:
            return {"ok": False, "error": str(err)}
        return {"ok": True, "path": str(dest)}

    # -- 分发 --------------------------------------------------------

    def call_api_method(self, method: str, args: list[Any] | None = None, kwargs: dict[str, Any] | None = None) -> Any:
        if method not in API_METHODS:
            raise APIError(f"unknown method '{method}'")
        fn = getattr(self, method, None)
        if not callable(fn):
            raise APIError(f"method '{method}' is not callable")
        return fn(*(args or []), **(kwargs or {}))
