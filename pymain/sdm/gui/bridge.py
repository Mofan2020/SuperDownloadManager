"""GUI 桥接层：Python 后端暴露给前端 JS 调用的方法。

对应 Swift 版 App/MainWindow/DownloadListStore.swift 的作用，
但在 Python 里前端是 HTML/JS，所以桥接层是 pywebview 的 api 对象。

**前端只通过这个类接触后端。** 所有方法返回 JSON 可序列化的
Python 对象；所有「主动推送」用 `_call_js()` 调前端全局函数。

命名规则：前端调 `window.pywebview.api.<方法名>()`。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .. import paths
from ..engine.categories import (
    DownloadCategory,
    DynamicCategory,
    active_category_ids,
    category_from_url,
    resolve_category_ref,
)
from ..engine.download_engine import DownloadEngine, StartSpec, TaskState
from ..engine.speed_display import format_size
from ..history_store import HistoryStore
from ..i18n import I18n, available_languages
from ..logging_setup import CAT_GUI, get_logger
from ..notifications import notify
from ..schedules import ScheduleStore
from ..settings import SettingsStore
from ..site_rules import SiteRule, SiteRuleStore
from ..system_integration import is_open_at_login_enabled, set_open_at_login
from ..system_integration import open_file as sys_open_file
from ..system_integration import open_log_in_console as sys_open_log_in_console
from ..system_integration import open_url as sys_open_url
from ..system_integration import reveal_in_finder as sys_reveal

log = get_logger()

#: 算「在下载」的状态名。跟引擎的 `TaskState.is_active` 一致
#: （queued + downloading）。`awaiting_new_link` 不算——它等的是
#: 用户换链接，不是在下载。
_ACTIVE_STATE_NAMES = frozenset({"queued", "downloading"})


def _resolve_category(name: str) -> DownloadCategory | DynamicCategory | None:
    """把一个字符串解析成分类。

    两种输入都认：
    - 分类 id：`"video"` / `"music"` / 自定义分类的 `custom-xxxx` …
    - 扩展名：`"mp4"` / `"mp3"` / `"zip"` …

    都认不出来的返回 None（调用方决定回退到按 URL 猜）。
    """
    return resolve_category_ref(name)


# pywebview 只在 GUI 环境可用，延迟导入让非 GUI 环境也能 import 本模块。
try:  # pragma: no cover — 仅 GUI 环境
    import webview
except ImportError:  # pragma: no cover
    webview = None  # type: ignore[assignment]


def _explicit_category(name: str | None) -> str | None:
    """前端传来的分类 → 只保留「用户真选了的」。

    `auto` / 空串 / 认不出来的值一律返回 None，意思是「自动」。
    分成两步是为了让「用户选了视频」和「用户没选（自动）」在
    引擎那边可区分——早先这两者都变成了「视频」，引擎按 URL 猜出来
    的正确分类就被顶掉了。
    """
    value = (name or "").strip().lower()
    if not value or value == "auto":
        return None
    resolved = _resolve_category(value)
    return resolved.value if resolved is not None else None


class GuiBridge:
    """前端可调用的所有方法。"""

    def __init__(self, engine: DownloadEngine | None = None) -> None:
        self.engine = engine or DownloadEngine()
        self.settings_store = SettingsStore.shared()
        self.site_rules = SiteRuleStore.shared()
        self.schedules = ScheduleStore()
        self.history = HistoryStore()
        self._window: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._notified: dict[str, set[str]] = {"completed": set(), "failed": set()}
        #: 上一轮 get_tasks() 时每个任务的状态。用来发现「新转终态」。
        self._last_states: dict[str, str] = {}
        self._clipboard_candidate: dict | None = None
        self._pending_dir: list[str] = []
        self._lock = threading.Lock()
        #: 推送循环是否已经起来了（契约 §3.2）。
        self._push_started = False
        #: 是否已经做过一次启动初始化（推设置、起计划任务、起推送循环）。
        #: daemon、GUI 的 on_loaded、页面自己的 boot() 都会调 bootstrap，
        #: 以前每次都把全部设置重新推给引擎；第二次起只返回状态快照。
        self._bootstrapped = False
        #: 推送循环里记的每个任务的状态指纹，用来判断「变了才推」。
        self._push_fingerprints: dict[str, str] = {}
        #: 自动更新的进度（前端轮询 get_update_state）。
        self._update_state: dict[str, Any] = {
            "stage": "idle",
            "progress": 0.0,
            "version": None,
            "error": None,
        }
        self._update_thread: threading.Thread | None = None
        #: 退出回调（main.py 注入）。自动更新装好之后调它退出当前进程。
        self.on_quit: Any = None

    # -- 生命周期 ----------------------------------------------------

    def set_window(self, window: Any) -> None:
        """挂上窗口。

        **这里绝对不能动 `_loop`。**

        早先的实现是「从当前线程推断一个正在跑的循环，推断不到就
        把 `_loop` 置成 None」。而窗口是在**主线程**里建的，主线程上
        根本没有 asyncio 循环（引擎的循环在 `sdm-engine` 线程里跑），
        `asyncio.get_running_loop()` 必然抛 RuntimeError——于是
        `set_window` 把 `set_loop()` 刚设好的引擎循环**抹成了 None**。

        后果极其隐蔽：`_loop is None` 时 `_run` / `_run_sync` 退化成
        `asyncio.run(coro)`——**一次性循环**。`engine.start()` 在这个
        一次性循环里把下载任务 `create_task` 出去，`asyncio.run` 一
        返回就拆循环，任务在跑第一行之前就被取消：任务永远躺在列表里，
        0 字节，连一个 socket 都没建过（用户 2026-10-27 报的
        「一直卡在连接中」就是它）。

        引擎循环只有一个来源：`set_loop()`。这里只管窗口。
        """
        self._window = window

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        """拿到（或建出）引擎的事件循环。

        引擎的循环**必须常驻**：下载任务是在这个循环上 create_task
        的，循环一关任务就没了。所以这里宁可自己起一个后台线程跑
        循环，也绝不能退化成 `asyncio.run` 那种一次性循环。

        正常路径下 `main()` 会先 `set_loop()`，这里只是兜底——
        万一调用方忘了设，别再把下载静默地废掉。
        """
        if self._loop is not None:
            return self._loop
        loop = asyncio.new_event_loop()
        thread = threading.Thread(
            target=loop.run_forever,
            name="sdm-engine-bridge",
            daemon=True,
        )
        thread.start()
        self._loop = loop
        log.warning(
            CAT_GUI,
            "引擎事件循环没设上，已临时新建一个——之前的下载任务可能已经失效",
        )
        return loop

    def _call_js(self, func: str, payload: Any = None) -> None:
        """调前端的全局函数。"""
        if self._window is None:
            return
        try:
            args = json.dumps(payload, ensure_ascii=False)
            self._run_js(f"{func}({args})")
        except Exception as err:
            log.debug(CAT_GUI, f"调用前端 {func} 失败: {err}")

    def _run_js(self, script: str) -> None:
        """往前端跑一段 JS。**不用 `evaluate_js`。**

        `evaluate_js` 每调一次都会往 `window._callbacks` 里塞一条
        `uuid → None`，而同步路径（不带 callback）**永远不会删它**
        ——只有异步 promise 的回调回来时才会 del。推送循环每 0.7 秒
        一次，跑两天就是 24 万多条，**只增不减**，几十 MB 白扔。

        `run_js` 走的是同一条 cocoa 通路，但**不碰 `_callbacks`**，
        也没有返回值——推送本来就不需要返回值。

        **别改回 `evaluate_js`。**
        """
        window = self._window
        if window is None:
            return
        runner = getattr(window, "run_js", None)
        if runner is None:  # 老版本 pywebview 没有 run_js
            window.evaluate_js(script)
            return
        runner(script)

    def _prune_pywebview_callbacks(self) -> int:
        """清掉 pywebview `window._callbacks` 里没人认领的记录。

        **这是兜底，不是主修法。** 主修法是推送走 `run_js`
        （见 `_run_js`）。

        但还有一条我们控制不了的路径：前端每次调后端 API，
        pywebview 的 `util.js_bridge_call` 内部也会调
        `window.evaluate_js` 把结果送回前端（util.py:264）——
        那次调用同样留下一条永不复用的记录。前端每 1.5 秒轮询
        一次任务列表，一天就是 5 万多条。

        那条记录的特征是 **value 是 None**——同步路径就是这么写的
        （`self._callbacks[unique_id] = callback`，callback 默认
        None）。异步路径存的是真正的函数，删掉会打断还没回来的
        promise 回调。

        所以：**只删 value 为 None 的**，异步的那些一根手指都不碰。

        返回删掉的条数。窗口没挂或者 pywebview 换了实现（没有
        `_callbacks` 属性）就返回 0。
        """
        window = self._window
        if window is None:
            return 0
        callbacks = getattr(window, "_callbacks", None)
        if not isinstance(callbacks, dict):
            return 0
        try:
            stale = [key for key, value in callbacks.items() if value is None]
            for key in stale:
                callbacks.pop(key, None)
        except RuntimeError:  # 别的线程正在改这个 dict
            return 0
        return len(stale)

    def _emit_event(self, kind: str, payload: Any = None) -> None:
        """按契约 §3.2 推一个事件给前端。

        前端只注册一个入口 `window.sdmEvent(kind, payload)`——
        kind 是 task_updated / task_removed / global_speed_updated /
        notice / settings_updated 之一。

        **用两个独立的 JSON 字面量拼调用**，不把参数包成数组：
        前端的签名是 `sdmEvent(kind, payload)`，包成数组的话
        kind 会变成 `["task_updated", {...}]`，前端拿到的是数组
        而不是事件类型。
        """
        if self._window is None:
            return
        try:
            kind_json = json.dumps(kind)
            payload_json = json.dumps(payload, ensure_ascii=False)
            self._run_js(f"sdmEvent({kind_json},{payload_json})")
        except Exception as err:
            # 前端没注册 sdmEvent（老页面 / 白屏）时不能把后端带崩——
            # 轮询还在，界面照样能用。
            log.debug(CAT_GUI, f"推送事件 {kind} 失败: {err}")

    def _run(self, coro) -> None:
        """把协程丢到引擎的事件循环里跑。"""
        loop = self._ensure_loop()
        asyncio.run_coroutine_threadsafe(coro, loop)

    def _apply_engine_setting(self, name: str, *args) -> None:
        """调引擎的设置方法——同步还是异步都行。

        引擎的这些方法一半同步（set_max_threads）一半异步
        （set_ignore_ssl、set_speed_limit）。**直接调用异步的那个
        只会造出一个协程对象、不 await 它**——Python 报
        "coroutine was never awaited"，设置也静默不生效。

        所以这里统一处理：拿到返回值，是协程就丢进引擎的事件循环。
        """
        method = getattr(self.engine, name, None)
        if method is None:
            return
        result = method(*args)
        if asyncio.iscoroutine(result):
            self._run(result)

    def _run_sync(self, coro, timeout: float = 20.0) -> Any:
        """跑协程并**等结果**。

        `_run` 是「发了就不管」，返回值恒为 None——但契约 §3.1 要求
        `create_task` 返回 task_id，`probe_url` 要返回探测结果。
        这两个都得等，所以另开一个同步版本。

        **死锁保护**：万一在引擎自己的事件循环里调（不该发生，但
        万一），等自己就是死锁——那种情况下只把协程丢进去，不等。

        **不能再用 `asyncio.run`。** 一次性循环会把 `engine.start()`
        里 create_task 出去的下载任务一起带走（见 `set_window` 的
        注释），任务在跑第一行之前就被取消。
        """
        loop = self._ensure_loop()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            log.warning(CAT_GUI, "在引擎事件循环里同步等待引擎——改成异步投递")
            return asyncio.ensure_future(coro)
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError as err:
            future.cancel()
            raise TimeoutError("引擎调用超时") from err

    # -- 推送通道（契约 §3.2） ----------------------------------------

    def start_event_push(self) -> None:
        """启动推送循环。

        **推送是主通道，轮询是兜底**——所以这个循环的间隔（0.7s）
        比前端的轮询（1.5s）短。前端拿到的数据永远比轮询新。

        没有事件循环时不启动：无头环境（自检、测试）里这个循环
        永远不会结束，还会占着线程。
        """
        if self._push_started or self._loop is None:
            return
        self._push_started = True
        self._run(self._push_loop())

    async def _push_loop(self) -> None:
        """把任务变化推给前端。

        **只推「变了的」任务。** 每个任务算一个指纹（进度、速度、
        状态……），指纹变了才推 task_updated。前端收到后只更新那
        一行，不重画整个列表——这是推送比轮询省事的地方。
        """
        while True:
            try:
                tasks = [t.to_dict() for t in self.engine.snapshot()]
            except Exception as err:
                log.debug(CAT_GUI, f"推送循环取任务失败: {err}")
                tasks = []

            seen: set[str] = set()
            for task in tasks:
                task_id = task.get("id") or ""
                if not task_id:
                    continue
                seen.add(task_id)
                fingerprint = self._task_fingerprint(task)
                if self._push_fingerprints.get(task_id) != fingerprint:
                    self._push_fingerprints[task_id] = fingerprint
                    self._emit_event("task_updated", task)

            for task_id in list(self._push_fingerprints):
                if task_id not in seen:
                    self._push_fingerprints.pop(task_id, None)
                    self._emit_event("task_removed", {"id": task_id})

            # 终态通知挂在推送循环上，不挂 get_tasks() 的副作用。
            # 客户端走 SSE 之后不会定时轮询 get_tasks()，挂在那边任务
            # 完成了也不会发通知。_notified 去重保证只发一次。
            self._notify_terminal(tasks)

            self._emit_event("global_speed_updated", self._global_speed_payload(tasks))

            # **顺手清一下 pywebview 的回调表。**
            #
            # 推送已经走 `run_js` 不漏了，但前端调后端 API 时，
            # pywebview 内部的 `js_bridge_call` 还是会调
            # `window.evaluate_js` —— 那条路径我们改不了，只能事后清。
            # 详见 `_prune_pywebview_callbacks`。
            self._prune_pywebview_callbacks()

            await asyncio.sleep(0.7)

    @staticmethod
    def _task_fingerprint(task: dict) -> str:
        """任务的「变了没有」指纹。

        只取会变的字段——文件名、分类这些不变的东西算进去只是
        白白让指纹变。进度和速度每轮都在变，所以它们必须在。
        """
        volatile = (
            "state",
            "bytes_done",
            "total_bytes",
            "speed_bytes_per_sec",
            "speed_limit_bytes_per_sec",
            "completed_chunks",
            "chunk_count",
            "error_message",
            "active_connections",
            "uploaded_bytes",
            "queued_position",
            # 「连接中」也要进指纹——它一变，界面上的 0 KB/s
            # 就该换成「连接中」了。不进指纹的话这一帧推不出去。
            "connecting",
            # 退避冷却的剩余秒数——冷却开始 / 结束时界面要换徽标。
            "cooldown_remaining",
        )
        return "|".join(str(task.get(key)) for key in volatile)

    def _global_speed_payload(self, tasks: list[dict]) -> dict:
        """全局速度（契约 §3.2 的 global_speed_updated）。

        **速度是所有「下载中」任务的速度之和**，不是平均——
        状态栏要显示的是「现在一共在跑多快」。
        """
        speed = 0.0
        active = 0
        for task in tasks:
            state = task.get("state")
            if state == "downloading":
                speed += float(task.get("speed_bytes_per_sec") or 0)
                active += 1
            elif state == "queued":
                active += 1
        limit = float(getattr(self.settings_store.settings, "bandwidth_bytes_per_sec", 0) or 0)
        return {
            "bytes_per_sec": round(speed, 2),
            "limit_bytes_per_sec": limit,
            "active_count": active,
        }

    # -- 启动时的初始化 ----------------------------------------------

    def bootstrap(self) -> dict:
        """前端加载完成后调用：返回初始状态。"""
        self.history.open()
        settings = self.settings_store.settings

        if self._bootstrapped:
            return self._bootstrap_snapshot(settings)

        # 把设置推给引擎
        self._apply_engine_setting("set_speed_limit", float(settings.bandwidth_bytes_per_sec))
        self._apply_engine_setting("set_max_threads", settings.threads_default)
        # 同时活跃任务数上限。**以前是死设置**——设置页能改，
        # bridge 从来没把它推给引擎，引擎一直用构造时的默认 5。
        self._apply_engine_setting(
            "set_max_concurrent_tasks", int(settings.max_concurrent_tasks)
        )
        # 固态硬盘保护（会话文件节流）。默认开。
        self._apply_engine_setting(
            "set_ssd_protection", bool(settings.ssd_protection)
        )
        # 动态分段的两个旋钮（初始连接数 / 分片上限）。
        self._apply_engine_setting(
            "set_chunk_limits",
            int(settings.initial_connections),
            int(settings.max_chunk_count),
        )
        self._apply_engine_setting("set_ignore_ssl", settings.network_ignore_ssl)
        # 全局 UA。空 = 用内置默认值。
        self._apply_engine_setting(
            "set_user_agent", getattr(settings, "network_user_agent", "") or ""
        )
        get_logger().update_settings(settings.log_settings())

        # 计划任务调度
        self.schedules.start(self._on_schedule_fire)

        # 推送通道（契约 §3.2）。启动之后前端靠它拿更新，
        # 轮询降频到 1.5s 只当兜底。
        self.start_event_push()
        self._bootstrapped = True

        return self._bootstrap_snapshot(settings)

    def _bootstrap_snapshot(self, settings: Any) -> dict:
        """bootstrap 的返回内容（启动初始化是否已做过都一样）。"""
        return {
            "app": self.get_app_info(),
            "translations": I18n(settings.locale).catalog(),
            "language": settings.locale,
            "tasks": [t.to_dict() for t in self.engine.snapshot()],
            "settings": self.get_settings(),
            "languages": available_languages(),
            "categories": active_category_ids(),
        }

    def _on_schedule_fire(self, item) -> None:
        """计划任务到点了。"""
        self._run(self.add_url(item.url))
        self._call_js("onScheduleFired", {"url": item.url})

    # -- 应用信息 ----------------------------------------------------

    def get_app_info(self) -> dict:
        from ..version import APP_DISPLAY_NAME, __version__

        return {
            "name": APP_DISPLAY_NAME,
            "version": __version__,
            "platform": "macOS" if paths.is_macos() else ("Windows" if paths.is_windows() else "Linux"),
            "download_dir": str(paths.download_dir()),
        }

    # -- 自动更新 ----------------------------------------------------

    def check_for_update(self) -> dict:
        """检查 GitHub Release 有没有新版本。

        更新通道（`stable` 只看正式版 / `pre` 包含预发布）和是否忽略
        SSL 证书错误都取设置页的值。
        """
        from .. import updater
        from ..version import __version__

        settings = self.settings_store.settings
        try:
            info = updater.check_for_update(
                channel=settings.update_channel,
                ignore_ssl=bool(settings.network_ignore_ssl),
            )
        except Exception as err:
            log.warning(CAT_GUI, f"检查更新失败: {err}")
            return {"ok": False, "error": str(err), "current": __version__}
        if info is None:
            return {"ok": True, "available": False, "current": __version__}
        return {
            "ok": True,
            "available": True,
            "current": __version__,
            "latest": info.version,
            "tag": info.tag,
            "prerelease": info.prerelease,
            "notes": info.notes,
            "url": info.html_url,
        }

    def start_update(self) -> dict:
        """开始下载并安装更新（后台线程）。前端轮询 `get_update_state`。"""
        with self._lock:
            if self._update_thread is not None and self._update_thread.is_alive():
                return {"ok": False, "error": "更新正在进行"}
            self._update_state = {
                "stage": "checking",
                "progress": 0.0,
                "version": None,
                "error": None,
            }
            self._update_thread = threading.Thread(
                target=self._run_update, name="sdm-update", daemon=True
            )
            self._update_thread.start()
        return {"ok": True}

    def get_update_state(self) -> dict:
        with self._lock:
            return dict(self._update_state)

    def _set_update_state(self, **fields: Any) -> None:
        with self._lock:
            previous_stage = self._update_state.get("stage")
            self._update_state = {**self._update_state, **fields}
            snapshot = dict(self._update_state)
        # 每个阶段/进度变化都广播，否则 GUI 只能自己轮询，点击后像没反应。
        self._emit_event("update_state", snapshot)
        if fields.get("stage") == "restarting" and previous_stage != "restarting":
            # 新版本已经就位。客户端收到这个事件后自己退出——
            # GUI 在另一个进程里，后端没法替它关窗口。
            self._emit_event("restarting", {})

    def _run_update(self) -> None:
        from .. import updater

        settings = self.settings_store.settings
        channel = settings.update_channel
        ignore_ssl = bool(settings.network_ignore_ssl)
        try:
            info = updater.check_for_update(channel=channel, ignore_ssl=ignore_ssl)
            if info is None:
                self._set_update_state(stage="up_to_date")
                return
            self._set_update_state(
                stage="downloading", version=info.version, progress=0.0
            )

            def _progress(done: int, total: int) -> None:
                percent = (done / total * 100.0) if total else 0.0
                self._set_update_state(progress=round(min(percent, 100.0), 1))

            staging = Path(tempfile.mkdtemp(prefix="sdm-update-"))
            zip_path = updater.download_update(
                info, staging, ignore_ssl=ignore_ssl, progress=_progress
            )
            self._set_update_state(stage="installing", progress=100.0)
            updater.apply_update(
                zip_path,
                relaunch=True,
                wait_pid=os.getpid(),
                result_path=paths.config_dir() / "update-result.txt",
                version=info.version,
            )
            self._set_update_state(stage="restarting")
            self._quit_after_update()
        except Exception as err:
            log.warning(CAT_GUI, f"自动更新失败: {err}")
            self._set_update_state(stage="error", error=str(err))

    def _quit_after_update(self) -> None:
        """新版本已经就位——退出当前进程（新实例由 updater 拉起）。

        远程前端（Swift / Windows 浏览器前端）是独立进程：restarting 事件
        广播完立刻 ``os._exit`` 会把事件留在队列里，GUI 收不到就不会退，
        旧窗口永远停在「正在安装更新」。所以没有进程内退出回调时先等
        一个宽限期，让 SSE 把事件送出去、GUI 走完自己的退出流程。
        """
        callback = getattr(self, "on_quit", None)
        if callable(callback):
            try:
                callback()
                return
            except Exception as err:
                log.debug(CAT_GUI, f"退出回调失败: {err}")
        delay = float(getattr(self, "RESTART_EXIT_DELAY", 2.5))
        if delay > 0:
            log.info(CAT_GUI, f"更新已安装，{delay:.1f} 秒后退出后端进程")
            time.sleep(delay)
        os._exit(0)

    # -- 任务列表 ----------------------------------------------------

    def get_tasks(self, filter: dict | None = None) -> list[dict]:
        """任务列表。

        不带分片明细——分片有 32~128 项，每 1.5s 传一次的话
        光序列化就是无谓开销。分片只在详情面板展开时单独取。

        **顺带做终态检测。** 对比上一轮的状态，发现新转终态的任务
        就发通知。Swift 版是在 DownloadListStore 里检测任务转终态
        时发通知（那边有状态变化的推送），Python 侧靠轮询的副作用
        来做——效果一样。

        `filter` 是契约 §3.1 定的：可含 `state` / `category`，
        None = 全部。前端目前自己过滤（筛选器切得快，不值得每轮
        往返一趟），但 CLI 和外部调用方按契约能用。
        """
        tasks = [task.to_dict() for task in self.engine.snapshot()]
        self._notify_terminal(tasks)
        return self._filter_tasks(tasks, filter)

    def get_status_summary(self) -> dict:
        """全局状态摘要——给菜单栏状态行和 Dock 进度用。

        **为什么不能直接用 `get_tasks()`**：那个方法把每个任务都
        `to_dict()` 一遍——任务表有 1000 条时，每秒调两次（状态行
        1.5 秒一次、Dock 进度 1 秒一次）就是每秒钟几千次字典构造，
        而这些定时器在**空闲时也在跑**。规格 §6.4 要求「空闲时
        CPU 占用接近 0」。

        这里直接读引擎的 `TaskSummary` 字段，不建字典。

        返回：
        ```python
        {"speed": 字节/秒, "active_count": 活跃任务数,
         "limit": 全局限速, "progress": 总体进度 0~1}
        ```
        """
        speed = 0.0
        active_count = 0
        done = 0
        total = 0
        for task in self.engine.snapshot():
            if task.state not in _ACTIVE_STATE_NAMES:
                continue
            active_count += 1
            speed += max(0.0, float(task.speed_bytes_per_sec or 0.0))
            # 大小未知的任务不能进分母——算进来会把总进度算错。
            size = task.total_bytes
            if size:
                total += int(size)
                done += int(task.bytes_done or 0)
        progress = min(1.0, max(0.0, done / total)) if total > 0 else 0.0
        try:
            limit = float(SettingsStore.shared().settings.bandwidth_bytes_per_sec or 0)
        except Exception:
            limit = 0.0
        return {
            "speed": speed,
            "active_count": active_count,
            "limit": limit,
            "progress": progress,
        }

    @staticmethod
    def _filter_tasks(tasks: list[dict], filter: dict | None) -> list[dict]:
        """按契约 §3.1 的 filter 过滤任务。"""
        if not filter or not isinstance(filter, dict):
            return tasks
        state = filter.get("state")
        category = filter.get("category")
        result = tasks
        if state:
            wanted = {state} if isinstance(state, str) else set(state)
            result = [t for t in result if t.get("state") in wanted]
        if category:
            wanted = {category} if isinstance(category, str) else set(category)
            result = [t for t in result if t.get("category") in wanted]
        return result

    def _notify_terminal(self, tasks: list[dict]) -> None:
        """发现新转终态的任务就发通知。

        Swift 对照：`App/MainWindow/DownloadListStore.swift:150-157`
        （postCompleteNotification / postFailureNotification）。

        **去重靠 `_notified`**——同一个任务只通知一次。任务在终态
        上待着的时候，前端会一直轮询，每次都「变化」的话用户会被
        通知轰炸。

        **开关管两类通知**：`settings.notify_on_complete` 为 False
        时完成和失败都不发（Swift `SettingsView.swift:156` 的语义）。
        """
        settings = SettingsStore.shared().settings
        if not settings.notify_on_complete:
            return

        for task in tasks:
            task_id = task.get("id") or ""
            state = task.get("state") or ""
            previous = self._last_states.get(task_id)
            self._last_states[task_id] = state
            if not task_id or previous == state:
                continue
            if state == "completed":
                self._post_notification("completed", task)
            elif state == "failed":
                self._post_notification("failed", task)

    def _post_notification(self, kind: str, task: dict) -> None:
        """发一条完成/失败通知。同一个任务只发一次。"""
        task_id = task.get("id") or ""
        done = self._notified.setdefault(kind, set())
        if task_id in done:
            return
        done.add(task_id)

        catalog = I18n(self.settings_store.settings.locale).catalog()
        title_key = "notifCompleteTitle" if kind == "completed" else "notifFailedTitle"
        title = catalog.get(title_key, "下载完成" if kind == "completed" else "下载失败")
        filename = task.get("filename") or task.get("url") or ""

        if kind == "completed":
            total = task.get("total_bytes")
            body = format_size(total) if total else ""
        else:
            body = task.get("error_message") or catalog.get("notifBodyOfUnknownError", "未知错误")

        try:
            notify(title, filename, body)
        except Exception as err:
            log.debug(CAT_GUI, f"系统通知发送失败: {err}")

        # 同时推给前端（契约 §3.2 的 notice）——窗口在前台时，
        # 用户先看到的是窗口里的提示，不是系统横幅。
        self._emit_event(
            "notice",
            {
                "level": "info" if kind == "completed" else "error",
                "message": f"{title}：{filename}" if filename else title,
            },
        )
        self._emit_event("task_terminal", {"kind": kind, "task": task})

    def get_task_chunks(self, task_id: str) -> list[dict]:
        """单个任务的分片明细。详情面板用。"""
        return self.engine.get_chunks(task_id)

    def get_task(self, task_id: str) -> dict | None:
        task = self.engine.get(task_id)
        return task.to_dict(with_chunks=True) if task else None

    # -- 契约 §3.1 的 9 个必需方法 ------------------------------------
    #
    # 名字必须一字不差，前端和 CLI 都按这张表调。旧名字保留在
    # 下面做别名（`add_url` / `update_settings` / `get_task` …）。

    def create_task(self, url: str, options: dict | None = None) -> dict:
        """新建一个下载（契约 §3.1）。

        `options` 可含：filename / save_dir / category / proxy /
        headers / chunk_count / start_when / checksum / on_complete /
        on_complete_script / referer。

        返回 `{"ok": bool, "task_id": str|None, "error": str|None}`。
        """
        url = (url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            return {"ok": False, "task_id": None, "error": "请输入有效的 http(s) 链接"}

        opts = dict(options or {})
        directory, err = self._resolve_destination(url, opts)
        if directory is None:
            return {"ok": False, "task_id": None, "error": err or "无法确定保存目录"}

        # 计划下载：不立刻建任务，交给 schedules（契约 §6 的 StartSpec
        # 里没有触发时间字段，「什么时候跑」只能由桥接层排）。
        # 到点后 `_on_schedule_fire` 会把 URL 加进队列。
        if (opts.get("start_when") or "").strip().lower() == "scheduled" and opts.get("start_at"):
            try:
                item = self.schedules.add(url, float(opts["start_at"]), opts.get("note") or "")
            except Exception as err:
                log.warning(CAT_GUI, f"计划任务创建失败: {err}")
                return {"ok": False, "task_id": None, "error": f"计划任务创建失败: {err}"}
            return {
                "ok": True,
                "task_id": None,
                "error": None,
                "scheduled": True,
                "schedule_id": item.id,
            }

        spec = self._build_start_spec(url, directory, opts)
        try:
            ids = self._run_sync(self.engine.start([spec]))
        except Exception as err:
            log.warning(CAT_GUI, f"创建下载失败: {err}")
            return {"ok": False, "task_id": None, "error": str(err)}
        task_id = ids[0] if ids else ""
        self._apply_category(task_id, opts.get("category"))
        return {"ok": True, "task_id": task_id, "error": None}

    def _apply_category(self, task_id: str, category: str | None) -> None:
        """把用户选的分类写回任务。

        **引擎是按 URL / 服务器给的文件名猜分类的**
        （`category_from_url`），但用户在新建对话框里可以手动选。
        两个分类对不上时，文件落在用户选的目录里、列表却归到另一类——
        点分类筛选找不到自己刚下的东西。

        引擎建完任务就不再动 category 了，所以这里覆盖一下是安全的。

        **「自动」不算覆盖。** 前端的分类下拉默认是「自动」，
        自动的意思就是「让引擎自己判」——早先前端把下拉框的
        第一个选项（视频）当成分类发过来，引擎判出来的正确分类
        就被顶掉了，用户加 .dmg 却在视频分类里。
        """
        if not task_id or not category:
            return
        if (category or "").strip().lower() == "auto":
            return
        resolved = _resolve_category(category)
        if resolved is None:
            return
        try:
            task = self.engine.get(task_id)
            if task is not None:
                task.category = resolved.value
        except Exception as err:
            log.debug(CAT_GUI, f"设置任务分类失败: {err}")

    def _resolve_destination(self, url: str, opts: dict) -> tuple[Path | None, str]:
        """算出这个下载落到哪个目录。

        显式给了 save_dir 就用它；否则按「自动分类」开关决定是落
        根目录还是分类子目录。

        Swift 对照：App/MainWindow/DownloadListStore.swift:367
        是 `if !classifyEnabled { return downloads }`。
        """
        save_dir = (opts.get("save_dir") or "").strip()
        if save_dir:
            directory = Path(save_dir)
        else:
            base = paths.download_dir()
            settings = self.settings_store.settings
            if not settings.classify_enabled:
                directory = base
            else:
                cat = category_from_url(url)
                if opts.get("category"):
                    # `category` 有三种来源：
                    #   - 前端传的分类名（"video" / "music" …）
                    #   - 早期 API 传的扩展名（"mp4" / "mp3" …）
                    #   - "auto"（自动）——**不是**一个分类，
                    #     意思是「让引擎自己判」
                    #
                    # Swift 对照：App/MainWindow/DownloadListStore.swift:195
                    #   `let resolvedCategory = category ?? DownloadCategory.from(url: url)`
                    # —— 直接拿分类枚举用，不查扩展名表。
                    #
                    # 三种都支持：先按分类名解析，解析不了再按扩展名查，
                    # 都解析不了就用 URL 猜的。
                    cat = _resolve_category(opts["category"]) or cat
                directory = base / cat.folder_name
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            return None, f"无法创建目录: {err}"
        return directory, ""

    def _build_start_spec(self, url: str, directory: Path, opts: dict) -> StartSpec:
        """按契约 §2.1 拼 StartSpec。

        **只填引擎真的支持的字段。** 契约里的 StartSpec 比现在的
        引擎多（headers / proxy / chunk_count_override / start_when /
        checksum_algorithm / on_complete …）。引擎那边还没跟上时，
        把不认识的字段硬塞进去会直接 TypeError，整个建任务失败——
        那还不如先不传，等引擎补齐了自动带上。

        丢掉的字段记一条日志，方便看出「这个功能还没生效」。
        """
        headers: dict[str, str] = {}
        for key, value in (opts.get("headers") or {}).items():
            name = str(key).strip()
            content = str(value).strip()
            if name and content:
                headers[name] = content

        chunk_count = opts.get("chunk_count")
        try:
            chunk_count = int(chunk_count) if chunk_count not in (None, "") else None
        except (TypeError, ValueError):
            chunk_count = None
        if chunk_count is not None and chunk_count <= 0:
            chunk_count = None

        max_threads = opts.get("max_threads")
        try:
            max_threads = int(max_threads) if max_threads not in (None, "") else None
        except (TypeError, ValueError):
            max_threads = None
        if max_threads is not None and max_threads <= 0:
            max_threads = None

        wanted = {
            "url": url,
            "destination_directory": directory,
            "filename_override": (opts.get("filename") or "").strip() or None,
            "max_threads_override": max_threads,
            "referer": (opts.get("referer") or "").strip() or None,
            "headers": headers,
            "proxy": (opts.get("proxy") or "").strip() or None,
            "chunk_count_override": chunk_count,
            # 分类：**只有用户显式选了一个具体分类才传**。
            # "auto" / 空 = 自动，交给引擎按 URL 和真实文件名判断。
            "category": _explicit_category(opts.get("category")),
            "start_when": (opts.get("start_when") or "now").strip() or "now",
            "checksum_algorithm": (opts.get("checksum") or "").strip() or None,
            "on_complete": (opts.get("on_complete") or "none").strip() or "none",
            "on_complete_script": (opts.get("on_complete_script") or ""),
        }
        supported = {f.name for f in dataclasses.fields(StartSpec)}
        dropped = [
            key
            for key, value in wanted.items()
            if key not in supported and value not in (None, "", {}, "now", "none")
        ]
        if dropped:
            log.info(CAT_GUI, f"引擎还不支持这些下载参数，先忽略: {dropped}")
        return StartSpec(**{k: v for k, v in wanted.items() if k in supported})

    def pause_task(self, task_id: str) -> dict:
        """暂停一个任务。"""
        try:
            self._run(self.engine.pause(task_id))
        except Exception as err:
            return {"ok": False, "error": str(err)}
        return {"ok": True, "error": None}

    def resume_task(self, task_id: str) -> dict:
        """继续一个任务。"""
        try:
            self._run(self.engine.resume(task_id))
        except Exception as err:
            return {"ok": False, "error": str(err)}
        return {"ok": True, "error": None}

    def cancel_task(self, task_id: str) -> dict:
        """取消一个任务（旧名字，别删）。"""
        try:
            self._run(self.engine.cancel(task_id))
        except Exception as err:
            return {"ok": False, "error": str(err)}
        return {"ok": True, "error": None}

    def remove_task(self, task_id: str, delete_file: bool = False) -> dict:
        """从列表里移除一个任务。

        `delete_file` 决定**已完成的成品**要不要一起删掉。
        默认 False——用户点「移除」多半只是不想看见了，文件还得留着。
        """
        destination = ""
        try:
            task = self.engine.get(task_id)
            destination = getattr(task, "destination", "") if task else ""
        except Exception as err:
            log.debug(CAT_GUI, f"取任务目标路径失败: {err}")
        if delete_file and destination:
            self.delete_file(destination)
        try:
            self._run(self.engine.remove(task_id))
        except Exception as err:
            return {"ok": False, "error": str(err)}
        return {"ok": True, "error": None}

    def get_task_detail(self, task_id: str) -> dict:
        """单个任务的完整详情（契约 §3.1）。

        返回 `{"task": {...}, "chunks": [...], "error": {...}|null,
        "speed_history": [...]}`。前端详情面板一次拿全，不用分四次
        往返（往返多的时候用户会看到面板一半一半地填）。
        """
        task = self.engine.get(task_id)
        return {
            "task": task.to_dict() if task else None,
            "chunks": self.get_task_chunks(task_id),
            "error": self.get_task_error(task_id),
            "speed_history": self.get_speed_history(task_id),
        }

    def set_global_speed_limit(self, kbps: int | None) -> dict:
        """设置全局限速（契约 §3.1）。

        **参数单位是 KB/s**（整数），None = 不限速。
        存进设置的是 bytes/s——存储层的单位不动，单位转换只发生
        在这个边界上（跟设置页的带宽输入框一个规矩）。
        """
        if kbps is None:
            bytes_per_sec = 0
        else:
            try:
                bytes_per_sec = max(0, int(kbps)) * 1024
            except (TypeError, ValueError):
                return {"ok": False, "error": "限速必须是整数（KB/s）"}
        try:
            self.settings_store.set("bandwidth_bytes_per_sec", bytes_per_sec)
            self._apply_engine_setting("set_speed_limit", float(bytes_per_sec))
        except Exception as err:
            return {"ok": False, "error": str(err)}
        return {"ok": True, "error": None}

    # -- 契约 §3.1 的新增方法 ----------------------------------------

    def probe_url(self, url: str, referer: str | None = None) -> dict:
        """探测 URL，给新建任务对话框用（规格 §2.2 的自动解析）。

        **探测失败不是终态**——返回 ok=False，调用方让用户改完重试，
        弹窗不关。

        `referer` 是可选的：有些站点不带 Referer 直接探测会被拒，
        探测时带上用户填的 Referer 更准。

        引擎还没实现 probe_url 时返回 ok=False + 说明，前端照样
        显示「解析失败 + 重新解析」，不让对话框崩掉。
        """
        empty = {
            "ok": False,
            "filename": None,
            "size": None,
            "final_url": None,
            "accepts_ranges": False,
            # 分类：探测成功后由引擎按真实文件名给出来（见
            # `category_for_download`），前端据此自动切换分类下拉。
            "category": None,
            "error": None,
            "error_category": None,
        }
        probe = getattr(self.engine, "probe_url", None)
        if probe is None:
            empty["error"] = "引擎还没实现 URL 探测"
            empty["error_category"] = "unknown"
            return empty
        try:
            result = self._run_sync(probe((url or "").strip(), referer or None))
        except Exception as err:
            log.debug(CAT_GUI, f"探测 URL 失败: {err}")
            empty["error"] = str(err)
            empty["error_category"] = "unknown"
            return empty
        if not isinstance(result, dict):
            return empty
        merged = dict(empty)
        merged.update(result)
        return merged

    def set_global_proxy(self, proxy: str | None) -> dict:
        """设置全局代理。None / "" = 清除。"""
        value = (proxy or "").strip()
        setter = getattr(self.engine, "set_global_proxy", None)
        if setter is None:
            return {"ok": False, "error": "引擎还没实现全局代理"}
        try:
            self._run(setter(value or None))
        except Exception as err:
            return {"ok": False, "error": str(err)}
        self.settings_store.set("proxy_url", value)
        return {"ok": True, "error": None}

    def set_task_proxy(self, task_id: str, proxy: str | None) -> dict:
        """给单个任务设代理覆盖。"""
        value = (proxy or "").strip()
        setter = getattr(self.engine, "set_task_proxy", None)
        if setter is None:
            return {"ok": False, "error": "引擎还没实现任务级代理"}
        try:
            self._run(setter(task_id, value or None))
        except Exception as err:
            return {"ok": False, "error": str(err)}
        return {"ok": True, "error": None}

    def set_task_options(self, task_id: str, options: dict | None) -> dict:
        """改任务的可选项：校验算法 / 完成后行为 / 代理。"""
        setter = getattr(self.engine, "set_task_options", None)
        if setter is None:
            return {"ok": False, "error": "引擎还没实现任务选项"}
        try:
            self._run(setter(task_id, dict(options or {})))
        except Exception as err:
            return {"ok": False, "error": str(err)}
        return {"ok": True, "error": None}

    def move_task(self, task_id: str, position: str) -> dict:
        """调整队列顺序：`top` 置顶 / `bottom` 置底。"""
        where = (position or "").strip().lower()
        if where not in ("top", "bottom"):
            return {"ok": False, "error": "位置只能是 top 或 bottom"}
        mover = getattr(self.engine, "move_task", None)
        if mover is None:
            return {"ok": False, "error": "引擎还没实现队列排序"}
        try:
            self._run(mover(task_id, where))
        except Exception as err:
            return {"ok": False, "error": str(err)}
        return {"ok": True, "error": None}

    def get_task_error(self, task_id: str) -> dict | None:
        """单个任务的错误详情。

        引擎的 `get_task_error` 还没上线时，退回任务摘要里的
        `error_message`——信息少一点，但「为什么失败」不至于空白。
        """
        getter = getattr(self.engine, "get_task_error", None)
        if getter is not None:
            try:
                return getter(task_id)
            except Exception as err:
                log.debug(CAT_GUI, f"取任务错误失败: {err}")
        task = self.engine.get(task_id)
        message = getattr(task, "error_message", None) if task else None
        if not message:
            return None
        return {
            "category": "unknown",
            "message": message,
            "detail": "",
            "retryable": False,
            "status": None,
        }

    def get_speed_history(self, task_id: str) -> list[dict]:
        """最近 60 秒的速度采样点。

        引擎还没实现时返回空列表——前端会改用自己轮询攒的曲线。
        """
        getter = getattr(self.engine, "get_speed_history", None)
        if getter is None:
            return []
        try:
            return list(getter(task_id) or [])
        except Exception as err:
            log.debug(CAT_GUI, f"取速度历史失败: {err}")
            return []

    # -- 旧名字（别名）------------------------------------------------
    #
    # 前端和 CLI 还在用这些名字，别删。

    def add_url(
        self,
        url: str,
        filename: str | None = None,
        category: str | None = None,
        save_dir: str | None = None,
        max_threads: int | None = None,
    ) -> dict:
        """添加一个下载（旧名字，等价于 create_task）。"""
        return self.create_task(
            url,
            {
                "filename": filename,
                "category": category,
                "save_dir": save_dir,
                "max_threads": max_threads,
            },
        )

    def clear_completed(self) -> dict:
        self._run(self.engine.clear_completed())
        return {"ok": True}

    def pause_all(self) -> dict:
        for task in self.engine.snapshot():
            if task.state in (TaskState.DOWNLOADING.value, TaskState.QUEUED.value):
                self._run(self.engine.pause(task.id))
        return {"ok": True}

    def resume_all(self) -> dict:
        for task in self.engine.snapshot():
            if task.state == TaskState.PAUSED.value:
                self._run(self.engine.resume(task.id))
        return {"ok": True}

    def retry_task(self, task_id: str) -> dict:
        """重试失败的任务。

        契约 §3.1：优先用引擎的 `retry_task`（从持久化进度恢复），
        引擎还没实现时退回 `resume`。
        """
        retry = getattr(self.engine, "retry_task", None)
        try:
            if retry is not None:
                self._run(retry(task_id))
            else:
                self._run(self.engine.resume(task_id))
        except Exception as err:
            return {"ok": False, "error": str(err)}
        return {"ok": True, "error": None}

    def set_task_speed_limit(self, task_id: str, bytes_per_sec: float) -> dict:
        self._run(self.engine.set_task_speed_limit(task_id, float(bytes_per_sec)))
        return {"ok": True}

    def relink_task(self, task_id: str, new_url: str) -> dict:
        """给等待新链接的任务换链接。

        **要等结果**——引擎会返回 {"decision": "unsafeReject", ...}
        这种「拒绝换链」的判断，前端靠它提示用户。用「发了就不管」的
        方式跑的话，返回值恒为 None，拒绝的提示就永远不弹。
        """
        try:
            result = self._run_sync(self.engine.relink(task_id, new_url))
        except Exception as err:
            log.warning(CAT_GUI, f"换链接失败: {err}")
            return {"decision": "error", "reason": str(err)}
        return result if isinstance(result, dict) else {"decision": "ok"}

    # -- 文件操作 ----------------------------------------------------

    def open_file(self, path: str) -> dict:
        return {"ok": sys_open_file(path)}

    def reveal_in_finder(self, path: str) -> dict:
        return {"ok": sys_reveal(path)}

    def open_source_url(self, url: str) -> dict:
        return {"ok": sys_open_url(url)}

    def copy_to_clipboard(self, text: str) -> dict:
        """把文本写到系统剪贴板。"""
        try:
            if paths.is_macos():
                subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=5)
            elif paths.is_windows():
                subprocess.run(["clip"], input=text.encode("utf-16-le"), check=True, timeout=5)
            else:
                subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode("utf-8"), check=True, timeout=5)
            return {"ok": True}
        except Exception as err:
            return {"ok": False, "error": str(err)}

    def compute_checksum(self, path: str) -> dict:
        """算 SHA-256。前端显示结果。"""
        target = Path(path)
        if not target.exists():
            return {"ok": False, "error": "文件不存在"}
        try:
            digest = hashlib.sha256()
            with open(target, "rb") as fh:
                while True:
                    block = fh.read(1024 * 1024)
                    if not block:
                        break
                    digest.update(block)
            return {"ok": True, "sha256": digest.hexdigest()}
        except OSError as err:
            return {"ok": False, "error": str(err)}

    def delete_file(self, path: str) -> dict:
        """删除已完成的文件（移到废纸篓）。"""
        target = Path(path)
        if not target.exists():
            return {"ok": True}
        try:
            if paths.is_macos():
                subprocess.run(
                    ["osascript", "-e", f'tell app "Finder" to delete POSIX file "{target}"'],
                    check=False,
                    capture_output=True,
                    timeout=10,
                )
            else:
                target.unlink()
            return {"ok": True}
        except Exception as err:
            return {"ok": False, "error": str(err)}

    # -- 设置 --------------------------------------------------------

    def get_settings(self) -> dict:
        """全部设置（契约 §3.1）。"""
        return self.settings_store.settings.to_dict()

    def save_settings(self, changes: dict) -> dict:
        """改设置并立即生效（契约 §3.1）。

        **只改传入的键**——前端只知道自己改了哪几个。

        改完之后把影响引擎的几项重新推一遍：限速、线程数、
        SSL 校验、日志级别。全局代理也一起同步（契约 §6 的
        proxy_url / proxy_scheme）。
        """
        if not isinstance(changes, dict):
            return {"ok": False, "error": "设置必须是一个对象"}
        self.settings_store.update(changes)
        settings = self.settings_store.settings
        try:
            self._apply_engine_setting("set_speed_limit", float(settings.bandwidth_bytes_per_sec))
            self._apply_engine_setting("set_max_threads", settings.threads_default)
            self._apply_engine_setting(
                "set_max_concurrent_tasks", int(settings.max_concurrent_tasks)
            )
            self._apply_engine_setting(
                "set_ssd_protection", bool(settings.ssd_protection)
            )
            # **动态分段的两个旋钮**（以前是死设置——界面能改，引擎
            # 压根不读，用户调完发现什么都没变）。
            self._apply_engine_setting(
                "set_chunk_limits",
                int(settings.initial_connections),
                int(settings.max_chunk_count),
            )
            self._apply_engine_setting("set_ignore_ssl", settings.network_ignore_ssl)
            # 全局 UA。空 = 用内置默认值（用户清空输入框就是恢复默认）。
            self._apply_engine_setting(
                "set_user_agent", getattr(settings, "network_user_agent", "") or ""
            )
            get_logger().update_settings(settings.log_settings())
            self._apply_global_proxy(settings)
        except Exception as err:
            log.warning(CAT_GUI, f"应用设置失败: {err}")
            return {"ok": False, "error": str(err)}
        payload = settings.to_dict()
        # 推给前端——别的窗口（或者同一窗口的另一个视图）得知道设置变了。
        self._emit_event("settings_updated", payload)
        return {"ok": True, "settings": payload}

    def _apply_global_proxy(self, settings) -> None:
        """把设置里的全局代理同步给引擎。

        引擎还没实现 set_global_proxy 时静默跳过——代理设置存着，
        等引擎补齐了自动生效，比现在报错强。
        """
        setter = getattr(self.engine, "set_global_proxy", None)
        if setter is None:
            return
        proxy = (getattr(settings, "proxy_url", "") or "").strip()
        if not proxy:
            return
        scheme = (getattr(settings, "proxy_scheme", "") or "http").strip()
        url = proxy if "://" in proxy else f"{scheme}://{proxy}"
        try:
            self._run(setter(url))
        except Exception as err:
            log.warning(CAT_GUI, f"设置全局代理失败: {err}")

    def update_settings(self, changes: dict) -> dict:
        """改设置（旧名字，等价于 save_settings）。"""
        return self.save_settings(changes)

    def set_language(self, language: str) -> dict:
        self.settings_store.set("locale", language)
        catalog = I18n(language).catalog()
        self._emit_event("settings_updated", self.get_settings())
        return {"ok": True, "translations": catalog}

    def set_open_at_login(self, enabled: bool) -> dict:
        result = set_open_at_login(enabled)
        self.settings_store.set("open_at_login", enabled)
        return {"ok": result}

    def get_default_dir(self, category: str | None = None, url: str | None = None) -> dict:
        """某个分类的默认保存目录。

        Swift 对照：`App/MainWindow/ClipboardConfirmView.swift` 的
        `defaultDir(for:)`——`~/Downloads/<分类文件夹名>`。

        前端要按当前分类算默认目录（分类切换时自动同步），但下载
        根目录和分类目录名是后端的事（`DownloadCategory.folder_name`
        是 Video/Music/...，不是小写的分类值）。所以后端给。

        **分类是「auto」时按 URL 猜。** 添加对话框的分类下拉默认是
        「自动」——这时候目录也得有个合理的落点：链接是 .dmg 就落
        Software，是 .mp4 就落 Video。猜不出来就回下载根目录。

        没给分类就返回下载根目录本身。
        """
        base = paths.download_dir()
        value = (category or "").strip().lower()
        if not value or value == "auto":
            if (url or "").strip():
                cat = category_from_url(url)
                return {"ok": True, "path": str(base / cat.folder_name)}
            return {"ok": True, "path": str(base)}
        resolved = _resolve_category(value)
        if resolved is None:
            return {"ok": True, "path": str(base)}
        return {"ok": True, "path": str(base / resolved.folder_name)}

    def sync_open_at_login(self) -> dict:
        """启动时同步开机自启状态。

        Swift 对照：`App/SDMApp.swift:239` 调
        `LaunchAtLogin.syncFromStorage()`，实现见
        `App/LaunchAtLogin.swift:69-74`。

        **语义是「从存储同步到系统」**：设置里说开了、系统里没开
        （用户手动删了 LaunchAgent、或换了机器），就补上；设置里
        说关了、系统里还开着，就注销掉。

        **幂等**：两边已经一致时什么都不做——不重复写 plist，
        不重复跑 launchctl。
        """
        target = bool(self.settings_store.settings.open_at_login)
        try:
            actual = is_open_at_login_enabled()
        except Exception as err:
            log.debug(CAT_GUI, f"读取开机自启状态失败: {err}")
            return {"ok": False, "error": str(err)}

        if target == actual:
            return {"ok": True, "changed": False, "enabled": target}

        try:
            set_open_at_login(target)
        except Exception as err:
            log.warning(CAT_GUI, f"同步开机自启失败: {err}")
            return {"ok": False, "error": str(err)}
        log.info(CAT_GUI, f"开机自启已同步为 {target}")
        return {"ok": True, "changed": True, "enabled": target}

    # -- 浏览器接管 --------------------------------------------------

    def get_browser_capture_info(self) -> dict:
        """浏览器接管的现状：配对 token、扩展目录、各浏览器装没装。

        设置页「浏览器接管」板块的数据源。
        """
        try:
            from ..ipc.browser_capture import capture_info

            return capture_info()
        except Exception as err:
            log.warning(CAT_GUI, f"读取浏览器接管状态失败: {err}")
            return {"ok": False, "error": str(err), "token": "", "browsers": []}

    def reset_pair_token(self) -> dict:
        """重新生成配对 token（旧 token 立刻作废）。"""
        try:
            from ..ipc.native_host import reset_pair_token

            token = reset_pair_token()
            return {"ok": True, "token": token}
        except Exception as err:
            log.warning(CAT_GUI, f"重置配对 token 失败: {err}")
            return {"ok": False, "error": str(err)}

    def install_browser_extension(self, browser_id: str) -> dict:
        """把浏览器扩展装到持久目录，保证是最新版本。

        前端「打开扩展所在位置」按钮点一下就先调这个——用户点的
        时候往往还没装过，直接开目录会打开一个空文件夹（浏览器
        直接拒绝加载），或者打开一份过期版本。

        返回 `extension_store.ensure_persisted()` 的结果：
        `{"ok", "path", "updated", "fingerprint", "message"}`。
        """
        try:
            from ..ipc.extension_store import ensure_persisted

            return ensure_persisted(browser_id)
        except Exception as err:
            log.warning(CAT_GUI, f"安装浏览器扩展失败: {err}")
            return {
                "ok": False,
                "path": "",
                "updated": False,
                "fingerprint": "",
                "message": str(err),
            }

    def get_dashboard_stats(self) -> dict:
        """仪表盘的统计。给前端画图用。

        统计口径全在 `sdm.gui.dashboard` 里（纯函数，能单测）。
        这里只负责取数据 + 兜底——取不到就返回 `{"ok": False}`，
        前端会显示「暂无数据」，不会白屏。
        """
        try:
            from .dashboard import build_dashboard

            tasks = [task.to_dict() for task in self.engine.snapshot()]
            history = [entry.to_dict() for entry in self.history.all(limit=500)]
            return build_dashboard(tasks, history)
        except Exception as err:
            log.warning(CAT_GUI, f"算仪表盘统计失败: {err}")
            return {"ok": False, "error": str(err)}

    def open_browser_extension_folder(self, browser_id: str) -> dict:
        """在文件管理器里打开某个浏览器的扩展目录。

        用户要在浏览器的「加载已解压的扩展程序」里**选这个目录**，
        所以直接把目录打开到眼前是最省事的一步。
        """
        from ..ipc.browser_capture import extension_dir

        directory = extension_dir(browser_id)
        if directory is None:
            return {"ok": False, "error": "找不到这个浏览器的扩展目录"}
        if not sys_open_file(directory):
            return {"ok": False, "error": "打不开目录"}
        return {"ok": True, "path": str(directory)}

    def open_browser_extensions_page(self, browser_id: str) -> dict:
        """打开浏览器的扩展管理页。"""
        from ..ipc.browser_capture import browser_spec

        spec = browser_spec(browser_id)
        if spec is None or not spec.extensions_url:
            return {"ok": False, "error": "这个浏览器没有扩展管理页"}
        if not sys_open_url(spec.extensions_url):
            return {"ok": False, "error": "打不开扩展管理页"}
        return {"ok": True, "url": spec.extensions_url}

    # -- 站点规则 ----------------------------------------------------

    def get_site_rules(self) -> list[dict]:
        return [rule.to_dict() for rule in self.site_rules.load()]

    def add_site_rule(
        self,
        host: str,
        referer: str = "",
        user_agent: str = "",
        cookies: str = "",
        basic_auth_user: str = "",
        basic_auth_password: str = "",
    ) -> dict:
        host = (host or "").strip().lower()
        if not host:
            return {"ok": False, "error": "主机名不能为空"}
        rule = SiteRule(
            id=str(uuid.uuid4()),
            host=host,
            referer=referer or None,
            user_agent=user_agent or None,
            cookies=cookies or None,
            basic_auth_user=basic_auth_user or None,
        )
        self.site_rules.add(rule, basic_auth_password or None)
        return {"ok": True, "rules": self.get_site_rules()}

    def remove_site_rule(self, rule_id: str) -> dict:
        self.site_rules.remove(rule_id)
        return {"ok": True, "rules": self.get_site_rules()}

    def clear_site_rules(self) -> dict:
        self.site_rules.clear_all()
        return {"ok": True, "rules": []}

    # -- 下载分类 ----------------------------------------------------

    def get_categories(self) -> list[dict]:
        from ..category_store import CategoryStore

        return CategoryStore().list_dicts()

    def save_category(self, category: dict) -> dict:
        from ..category_store import CategoryStore

        result = CategoryStore().upsert(category)
        if result.get("ok"):
            self._emit_event("categories_updated", self.get_categories())
        return result

    def delete_category(self, category_id: str) -> dict:
        from ..category_store import CategoryStore

        result = CategoryStore().delete(category_id)
        if result.get("ok"):
            self._emit_event("categories_updated", self.get_categories())
        return result

    def restore_default_categories(self) -> dict:
        from ..category_store import CategoryStore

        result = CategoryStore().restore_defaults()
        self._emit_event("categories_updated", self.get_categories())
        return result

    # -- 计划任务 ----------------------------------------------------

    def get_schedules(self) -> list[dict]:
        return [item.to_dict() for item in self.schedules.all()]

    def add_schedule(self, url: str, fire_at: float, note: str = "") -> dict:
        url = (url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            return {"ok": False, "error": "请输入有效的 http(s) 链接"}
        item = self.schedules.add(url, float(fire_at), note or "")
        return {"ok": True, "item": item.to_dict()}

    def remove_schedule(self, item_id: str) -> dict:
        self.schedules.remove(item_id)
        return {"ok": True}

    # -- 历史 --------------------------------------------------------

    def get_history(self, limit: int = 500) -> list[dict]:
        return [entry.to_dict() for entry in self.history.all(limit)]

    def clear_history(self) -> dict:
        self.history.clear_all()
        return {"ok": True}

    def remove_history_entry(self, entry_id: str) -> dict:
        self.history.remove(entry_id)
        return {"ok": True}

    # -- 日志 --------------------------------------------------------

    def get_logs(self, limit: int = 500) -> list[dict]:
        entries = get_logger().read_all()
        return [
            {
                "timestamp": entry.timestamp.isoformat(),
                "level": entry.level.name,
                "level_tag": entry.level.short_tag,
                "category": entry.category,
                "message": entry.message,
            }
            for entry in entries[:limit]
        ]

    def get_log_file_path(self) -> dict:
        return {"ok": True, "path": str(get_logger().file_path)}

    def open_log_in_console(self) -> dict:
        """在 macOS 的 Console.app 里打开日志。

        Swift 对照：`App/MainWindow/SettingsView.swift:374-384`
        用 `x-man-page://console.app/subsystem/<id>` 跳到按子系统
        过滤的视图。Python 版用 `open -a Console <日志文件>`——
        Console.app 会把打开的文件收进去，够用。
        """
        path = str(get_logger().file_path)
        ok = sys_open_log_in_console(path)
        return {"ok": ok, "path": path}

    # -- 通知 --------------------------------------------------------

    def notify(self, title: str, body: str) -> dict:
        return {"ok": notify(title, "", body)}

    # -- 剪贴板候选 --------------------------------------------------

    def set_clipboard_monitor(self, enabled: bool) -> dict:
        """开关剪贴板监控。

        **菜单栏、托盘、设置页三个入口都走这里。**

        之前三个入口各写各的：设置页走 `save_settings`，菜单栏走
        `macos_status.set_clipboard_monitor_enabled`，托盘走自己那份。
        写的是同一个设置键倒没错，但**只有设置页那条会推
        `settings_updated`**——菜单栏和托盘勾完之后，设置页上的开关
        还是老样子，用户以为没生效。

        监听线程是常驻的（见 `gui/main.py`），开关状态由它每轮自己读，
        所以这里**不需要**再去起线程——写了设置下一轮就生效。
        """
        value = bool(enabled)
        try:
            self.settings_store.set("capture_clipboard", value)
        except Exception as err:
            log.warning(CAT_GUI, f"写剪贴板监控开关失败: {err}")
            return {"ok": False, "error": str(err)}
        payload = self.settings_store.settings.to_dict()
        # 推给前端——设置页上的开关要跟着变，不然用户以为没点上。
        self._emit_event("settings_updated", payload)
        return {"ok": True, "enabled": value, "settings": payload}

    def get_clipboard_candidate(self) -> dict | None:
        """前端轮询这个，拿剪贴板里发现的下载链接。"""
        with self._lock:
            candidate = self._clipboard_candidate
            self._clipboard_candidate = None
        return candidate

    def set_clipboard_candidate(self, url: str) -> None:
        """设置剪贴板候选，等用户确认。

        **已经在下载队列里的同一个 URL 不再提示。**
        Swift 对照：`App/MainWindow/DownloadListStore.swift:416-421`。
        不去重的话，同一个链接复制一次弹一次窗——用户明明已经
        在下载了，还要再确认一遍。
        """
        if self._url_already_downloading(url):
            return

        with self._lock:
            self._clipboard_candidate = {
                "url": url,
                "category": category_from_url(url).value,
                "default_threads": self.settings_store.settings.threads_default,
            }
        self._call_js("onClipboardCandidate", self._clipboard_candidate)

    def _url_already_downloading(self, url: str) -> bool:
        """这个 URL 是不是已经在下载队列里了。"""
        from ..engine.download_engine import _is_terminal_state

        try:
            for task in self.engine.snapshot():
                if task.url == url and not _is_terminal_state(task.state):
                    return True
        except Exception as err:
            log.debug(CAT_GUI, f"检查重复下载失败: {err}")
        return False

    def dismiss_clipboard_candidate(self) -> dict:
        with self._lock:
            self._clipboard_candidate = None
        return {"ok": True}

    # -- 目录选择 ----------------------------------------------------

    def choose_directory(self) -> dict:
        """打开系统目录选择框。"""
        if self._window is None:
            return {"ok": False, "error": "窗口未就绪"}
        try:
            dialog_type = getattr(webview, "FOLDER_DIALOG", 2)
            result = self._window.create_file_dialog(dialog_type)
        except Exception as err:
            return {"ok": False, "error": str(err)}
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, list | tuple) else str(result)
        return {"ok": True, "path": path}
