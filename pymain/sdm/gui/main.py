"""GUI 入口：创建窗口、绑定桥接层。

对应 Swift 版 App/SDMApp.swift。

用法：
    python -m sdm.gui.main
    python -m sdm.gui.main --debug    # 打开开发者工具
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from pathlib import Path
from typing import Any

from .. import paths
from ..api.client import APIClient, APIClientError
from ..api.launcher import ensure_backend_running
from ..clipboard import ClipboardMonitor
from ..console import force_utf8_stdio
from ..engine.download_engine import DownloadEngine
from ..i18n import I18n
from ..logging_setup import CAT_GUI, get_logger
from .clipboard_window import ClipboardWindowController
from .remote_bridge import RemoteBridge

log = get_logger()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="sdm", description="Super Download Manager")
    parser.add_argument("--debug", action="store_true", help="打开开发者工具并输出详细日志")
    parser.add_argument("--self-test", action="store_true", help="跑一遍无界面自检")
    parser.add_argument("--report", help="自检报告输出路径")
    # Windows 的 URL Scheme 走命令行：注册表里的
    # `shell\open\command` 是 `"<exe>" "%1"`，双击链接就是拿链接
    # 当参数启动应用。**这个位置参数必须留着**——argparse 遇到
    # 未知的位置参数会直接报错退出（退出码 2），应用连窗口都开不出来。
    parser.add_argument(
        "url",
        nargs="?",
        default="",
        help="要下载的地址（Windows URL Scheme 唤起时由系统传入）",
    )
    return parser.parse_args(argv)


def _check_applescript_dict(check, is_macos: bool) -> None:
    """自检里的「AppleScript 词典在不在」这一项。

    **词典是 macOS 专属的东西**（Apple Events + Script Editor），
    Windows 包里没有它、也不需要它。Windows CI 上查这个文件必然红
    ——红掉的不是代码，是检查项写错了地方。

    `is_macos` 单独传进来，不直接读 `sys.platform`，是为了能测：
    源码跑的时候词典就在模块旁边，非 macOS 平台上查它是查得通的，
    模拟不出「Windows 冻结包里没有词典」那个情形。
    """
    if not is_macos:
        check("AppleScript 字典", True, "非 macOS，不需要词典")
        return
    try:
        from .applescript import applescript_handler

        sdef = applescript_handler.sdef_path()
        check("AppleScript 字典", sdef.is_file(), str(sdef))
    except Exception as err:
        check("AppleScript 字典", False, str(err))


def _check_windows_install(check) -> None:
    """Windows 打包版：安装链到底有没有落盘。

    **只在 frozen 上跑。** 源码运行时 ``ensure_installed()`` 本来就什么都
    不做（不该往开发机的 PATH 里塞东西）。

    判断**不能只看函数返回的 ok**：这条链曾经整个是死代码——函数返回的一直
    是 not_bundle，界面和日志都不报错，用户只是发现终端里没有 ``sdm``。
    所以这里落到「文件真的在不在」上。
    """
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    try:
        from .bootstrap import ensure_installed, windows_install_paths

        install = ensure_installed()
        layout = windows_install_paths()
        cli = install.get("cli") or {}
        shim = Path(str(cli.get("path") or layout["shim"]))
        check(
            "命令行工具",
            bool(cli.get("ok")) and shim.is_file() and layout["cli_exe"].is_file(),
            f"shim={shim.exists()} exe={layout['cli_exe'].exists()} "
            f"in_path={cli.get('in_path')} reason={cli.get('reason')}",
        )
        daemon = install.get("daemon") or {}
        check(
            "后台服务",
            bool(daemon.get("ok")) and layout["daemon_exe"].is_file(),
            f"exe={layout['daemon_exe'].exists()} reason={daemon.get('reason')}",
        )
    except Exception as err:
        check("命令行工具", False, str(err))


def run_self_test(report_path: str | None = None) -> int:
    """无界面自检：检查依赖、路径、引擎能否起来。

    CI 用它挡住「打包出来才发现起不来」。
    """
    force_utf8_stdio()
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))

    # 依赖
    try:
        import httpx

        check("httpx", True, httpx.__version__)
    except ImportError as err:
        check("httpx", False, str(err))

    try:
        import webview  # noqa: F401

        check("pywebview", True, "已安装")
    except ImportError as err:
        check("pywebview", False, str(err))

    # 路径
    try:
        paths.ensure_dirs()
        check("配置目录", True, str(paths.config_dir()))
    except OSError as err:
        check("配置目录", False, str(err))

    # 引擎
    try:
        engine = DownloadEngine()
        check("引擎初始化", True, f"并发上限 {engine.parallelism_cap}")
    except Exception as err:
        check("引擎初始化", False, str(err))

    # 文案
    try:
        catalog = I18n("zh-Hans").catalog()
        check("文案表", len(catalog) > 100, f"{len(catalog)} 条")
    except Exception as err:
        check("文案表", False, str(err))

    # 前端资源
    try:
        assets = Path(__file__).parent / "assets"
        index = assets / "index.html"
        check("前端资源", index.exists(), str(index))
    except Exception as err:
        check("前端资源", False, str(err))

    # 通知通道
    #
    # 打包成 .app 时有 bundle identity，通知走 UNUserNotificationCenter
    # （能点通知回主窗口）；从源码跑没有，退回 osascript。
    # 两种都得能跑通——这里只探「能不能用」，不真发通知。
    try:
        from .. import notifications

        if notifications._bundle_identifier():
            detail = "UNUserNotificationCenter"
            if notifications._un_available():
                detail += "（框架缺失，已退回系统通道）"
        else:
            detail = "系统通知（无 bundle identity）"
        check("通知通道", True, detail)
    except Exception as err:
        check("通知通道", False, str(err))

    # URL scheme 接收器
    #
    # 这个模块是 F064 的实现（Apple Event 接收 URL scheme）。
    # PyInstaller 靠静态分析找模块——`from . import url_scheme` 写在
    # main() 里，静态分析能找到，但「新模块忘了加 hidden import」
    # 这种坑只有真打包才知道。自检里 import 一次，进包了就说明
    # 分析器认得它。
    try:
        from . import url_scheme

        parsed = url_scheme.parse_scheme_url(
            "superdownloadmanager://add?url=http://example.com/a.zip"
        )
        check("URL scheme", parsed == "http://example.com/a.zip", parsed or "解析失败")
    except Exception as err:
        check("URL scheme", False, str(err))

    # 这一版新加的模块（规格 §3 / §4）。
    #
    # **同样的道理：静态分析认不认得它们，只有打包后才知道。**
    # 这里 import 一次就能当场发现它没进包。
    #
    # build.py 的打包冒烟会跑这个自检（跑的是**打包后**的那个
    # 可执行文件），所以这里红 = CI 的打包步骤红。
    for label, module_path in (
        ("AppleScript 处理器", "sdm.gui.applescript.applescript_handler"),
        ("Windows 托盘", "sdm.gui.tray"),
        ("原生消息宿主", "sdm.ipc.native_host"),
        ("系统集成", "sdm.system_integration"),
    ):
        try:
            import importlib

            importlib.import_module(module_path)
            check(label, True, module_path)
        except Exception as err:
            check(label, False, f"{module_path}: {err}")

    # AppleScript 字典文件在不在。
    #
    # 打包时它被复制到 `Contents/Resources/`，源码运行时它在模块
    # 旁边。两边都要能找到——找不到就是词典没进包，Script Editor
    # 里看不到任何命令。
    _check_applescript_dict(check, sys.platform == "darwin")

    # Dock 图标策略（F148）
    #
    # 跟 URL scheme 同一个道理：这个模块是后加的，PyInstaller
    # 静态分析认不认得它，只有打包后才知道。这里 import 一次
    # 并调一次函数，进了包就说明两件事都对。
    try:
        from . import macos_status

        policy = macos_status.current_activation_policy()
        check(
            "Dock 策略",
            policy != -1 or not macos_status.available(),
            f"当前策略 {policy}，宽限 {macos_status.DOCK_HIDE_GRACE_SECONDS}s",
        )
    except Exception as err:
        check("Dock 策略", False, str(err))

    # 分类解析（F058）
    #
    # 分类名和扩展名都得能解析——这个函数在 GUI 之外没法触发，
    # 打包错了只有用户点了下载才发现。
    try:
        from ..engine.categories import DownloadCategory
        from .bridge import _resolve_category

        by_name = _resolve_category("video")
        by_ext = _resolve_category("mp4")
        check(
            "分类解析",
            by_name is DownloadCategory.VIDEO and by_ext is DownloadCategory.VIDEO,
            f"分类名 {by_name and by_name.value}，扩展名 {by_ext and by_ext.value}",
        )
    except Exception as err:
        check("分类解析", False, str(err))

    # 中英文案键一致（F076 新增的列名等）
    #
    # 漏一边的话，另一种语言下那条会显示成 key 本身。
    #
    # **直接读原始 JSON，不走 I18n.catalog()**——后者返回的是
    # 「en 打底 + 当前语言覆盖」的合并表，key 集合恒等，
    # 用它检查永远发现不了缺键。
    try:
        from ..i18n import CATALOGS, _load_catalogs

        _load_catalogs()
        zh = set(CATALOGS.get("zh-Hans") or {})
        en = set(CATALOGS.get("en") or {})
        missing = zh ^ en
        check(
            "文案键一致",
            bool(zh) and bool(en) and not missing,
            f"缺 {sorted(missing)[:5]}" if missing else f"{len(zh)} 键",
        )
    except Exception as err:
        check("文案键一致", False, str(err))

    # Windows：第一次启动要做的安装链（解包 CLI/daemon、写 shim、进 PATH、
    # 注册计划任务）。
    #
    # **只在打包版上跑。** 源码运行时 ensure_installed() 本来就什么都不做
    # （不该往开发机的 PATH 里塞东西），所以这里必须用 frozen 把它挡开。
    #
    # 而且判断**不能只看函数返回的 ok**：这条链曾经整个是死代码——函数返回
    # 的一直是 not_bundle，界面和日志都不报错，用户只是发现终端里没有 sdm。
    # 所以这里落到「文件真的在不在」上。
    _check_windows_install(check)

    ok = all(passed for _, passed, _ in checks)
    for name, passed, detail in checks:
        print(f"  {'OK  ' if passed else 'FAIL'} {name}: {detail}")

    if report_path:
        Path(report_path).write_text(
            json.dumps(
                {"ok": ok, "checks": [{"name": n, "ok": p, "detail": d} for n, p, d in checks]},
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    return 0 if ok else 1


def _install_cli_async(bridge) -> None:
    """后台线程：把 CLI 装进 PATH、注册 daemon，然后把结果推给前端。

    失败只记日志，不弹窗——启动时出点小状况不该挡住用户用软件。
    """
    try:
        from .bootstrap import ensure_installed

        result = ensure_installed()
    except Exception as err:
        log.warning(CAT_GUI, f"安装命令行工具失败: {err}")
        return

    cli = result.get("cli", {})
    daemon = result.get("daemon", {})
    if cli.get("ok"):
        log.info(CAT_GUI, f"命令行工具: {cli.get('path')}（{cli.get('reason')}）")
    elif cli.get("reason") not in ("not_bundle",):
        log.warning(CAT_GUI, f"命令行工具没装上: {cli.get('reason')} {cli.get('path', '')}")
    if daemon.get("ok"):
        log.info(CAT_GUI, f"后台守护: {daemon.get('path')}（{daemon.get('reason')}）")
    elif daemon.get("reason") not in ("not_bundle",):
        log.warning(CAT_GUI, f"后台守护没注册上: {daemon.get('reason')}")

    try:
        caller = getattr(bridge, "_call_js", None)
        if callable(caller):
            caller("onCliInstall", result)
        else:
            bridge._run_js(f"onCliInstall({json.dumps(result, ensure_ascii=False)})")
    except Exception:
        pass


#: 菜单栏控制器的强引用。
#:
#: controller 持有 NSStatusItem 和 ObjC target。局部变量出了函数就没
#: 人引用了 → Python GC 回收 → 菜单栏图标凭空消失。必须在这里按住。
_status_bar_controller = None

#: Windows 托盘控制器的强引用。同样的理由。
_tray_controller = None

#: 剪贴板监听器的强引用。
#:
#: 监听线程是**常驻**的（启动时无条件起），开关状态由它每轮自己读
#: 设置（clipboard.py 的 `_capture_enabled`）——所以任何入口把开关
#: 打开，下一轮就生效，不需要谁负责起线程。
_clipboard_monitor = None


def _start_clipboard_monitor(bridge) -> ClipboardMonitor:
    """起剪贴板监听，**无条件**。

    「开不开」不是这里决定的——监听线程每轮自己读
    `settings.capture_clipboard`（clipboard.py 的 `_capture_enabled`）。

    之前这里是 `if settings.settings.capture_clipboard: clipboard.start()`
    ——**只在启动那一刻设置已经开着的时候才起线程**。于是用户从
    设置页、或从 Windows 托盘把开关打开，设置写对了但**线程压根
    没跑**，剪贴板监控等于没有，而且没有任何报错。

    抽成函数是为了能直接测它：测试只要看「这个函数返回的监听器
    线程是不是活的」，不需要真的开窗口。
    """
    monitor = ClipboardMonitor(on_candidate=bridge.set_clipboard_candidate)
    monitor.start()
    return monitor


def _remove_resident_entries() -> None:
    """把常驻入口（菜单栏图标、托盘图标）摘掉。

    **「退出」必须显式调这个**（契约 §5.1：「退出」必须显式调用
    `StatusBarController.remove()` 把图标摘掉）。不调的话图标不是被
    摘掉，而是跟着进程一起消失——Dock 上还会闪一下半透明的残影。
    """
    global _status_bar_controller, _tray_controller
    if _status_bar_controller is not None:
        try:
            _status_bar_controller.remove()
        except Exception as err:
            log.debug(CAT_GUI, f"摘菜单栏图标失败: {err}")
        _status_bar_controller = None
    if _tray_controller is not None:
        try:
            _tray_controller.remove()
        except Exception as err:
            log.debug(CAT_GUI, f"摘托盘图标失败: {err}")
        _tray_controller = None


def _install_status_bar_on_main(bridge, window, on_quit=None, on_show=None) -> None:
    """把菜单栏图标装到主线程上。

    **NSStatusItem 必须在主线程创建。** pywebview 的 loaded 事件
    回调跑在后台线程（webview/util.py:234 在新建的 Thread 里调
    `events.loaded.set()`），直接在那边建 NSStatusItem，菜单栏里
    不会出现任何图标——实测就是「菜单栏图标没装上」。

    `AppHelper.callAfter` 把函数排到主线程的事件循环里执行，
    pywebview 自己的 `window.show()` / `window.hide()` 也是这么干的。
    """
    try:
        from PyObjCTools import AppHelper
    except ImportError:
        # 非 macOS 或者没装 PyObjCTools——直接同步装，至少逻辑走一遍。
        _install_status_bar(bridge, window, on_quit=on_quit, on_show=on_show)
        return

    def _do_install() -> None:
        try:
            _install_status_bar(bridge, window, on_quit=on_quit, on_show=on_show)
        except Exception as err:
            log.warning(CAT_GUI, f"菜单栏图标安装失败: {err}")

    AppHelper.callAfter(_do_install)


def _clipboard_capture_enabled(bridge) -> bool:
    """剪贴板监控现在开着没有。走 bridge 的设置接口，不直接读设置文件。"""
    try:
        settings = bridge.get_settings() or {}
        return bool(settings.get("capture_clipboard", False))
    except Exception:
        return False


def _install_status_bar(bridge, window, on_quit=None, on_show=None) -> None:
    """装 macOS 菜单栏图标。

    菜单项跟契约 §5.1 一一对应：状态行 / 显示主窗口 / 暂停全部 /
    继续全部 / 剪贴板监控 / 退出。

    Swift 版有（AppDelegate 手写的 NSStatusItem，MenuBarExtra 在
    macOS 26 上不可靠）。

    `on_quit` 是「退出」的回调——关窗不退出之后，菜单栏的退出要走
    它（先置「正在退出」标志位，再 destroy 窗口），否则会被
    closing 拦截挡住。

    `on_show` 是「打开主窗口」的回调——关窗后 Dock 图标会隐藏，
    从菜单栏唤回窗口时要把 Dock 图标恢复。

    装不上就当没有——菜单栏入口是加分项，不该挡住 app 启动。
    """
    from . import macos_status

    if not macos_status.available():
        return

    controller = macos_status.StatusBarController(bridge, window)
    # **必须持有强引用。** controller 持有 NSStatusItem 和 ObjC target，
    # 局部变量一退出函数就没引用了 → 被 GC 回收 → 菜单栏图标消失。
    global _status_bar_controller
    _status_bar_controller = controller

    def open_main_window() -> None:
        try:
            window.show()
            window.restore()
        except Exception as err:
            log.debug(CAT_GUI, f"唤起主窗口失败: {err}")
        # 关窗后 Dock 图标是隐藏的，唤回来就得恢复。
        if on_show is not None:
            on_show()

    def pause_all() -> None:
        """暂停全部。

        **走 bridge.pause_all()**——它内部才走引擎的暂停逻辑
        （只暂停排队中和下载中的，暂停的、完成的本来就不动）。
        """
        try:
            bridge.pause_all()
        except Exception as err:
            log.debug(CAT_GUI, f"暂停全部失败: {err}")

    def resume_all() -> None:
        """继续全部。"""
        try:
            bridge.resume_all()
        except Exception as err:
            log.debug(CAT_GUI, f"继续全部失败: {err}")

    def toggle_clipboard() -> None:
        """切换「剪贴板监控」。

        **走 bridge 的统一出口**——写的是 `settings.capture_clipboard`
        （菜单栏、托盘、设置页说的是同一件事），写完推一次
        `settings_updated`，设置页上的开关跟着变。

        监听线程是常驻的（`gui/main.py` 里无条件 `clipboard.start()`），
        开关状态由它每轮自己读——**这里不需要起线程**。
        """
        try:
            current = _clipboard_capture_enabled(bridge)
            new_value = not current
            result = bridge.set_clipboard_monitor(new_value)
            if not result.get("ok"):
                log.debug(CAT_GUI, f"切换剪贴板监控失败: {result.get('error')}")
                return
            controller.set_clipboard_checked(new_value)
        except Exception as err:
            log.debug(CAT_GUI, f"切换剪贴板监控失败: {err}")

    def quit_app() -> None:
        # **必须显式摘掉菜单栏图标。** 不摘的话图标不是被拿掉，
        # 而是跟着进程一起消失——Dock 上还会闪一下半透明的残影。
        controller.remove()
        if on_quit is not None:
            on_quit()
            return
        try:
            window.destroy()
        except Exception as err:
            log.debug(CAT_GUI, f"退出失败: {err}")

    controller.on("openMainWindow", open_main_window)
    controller.on("pauseAll", pause_all)
    controller.on("resumeAll", resume_all)
    controller.on("clipboardMonitor", toggle_clipboard)
    controller.on("quitApp", quit_app)

    if controller.install():
        log.info(CAT_GUI, "菜单栏图标已装上")
        # 勾选状态要跟设置对上一次，别让菜单显示成「没开」
        try:
            controller.set_clipboard_checked(_clipboard_capture_enabled(bridge))
        except Exception as err:
            log.debug(CAT_GUI, f"同步剪贴板勾选状态失败: {err}")
    else:
        log.warning(CAT_GUI, "菜单栏图标没装上")


def _install_tray(bridge, window, on_quit=None, on_show=None) -> None:
    """装 Windows 系统托盘图标。

    **macOS 上什么都不做**——那边有菜单栏（NSStatusItem）。
    托盘菜单跟菜单栏共用同一份规格（`macos_status.MENU_SPEC`），
    所以两边行为天然一致。

    装不上就当没有——托盘是常驻入口，不该挡住 app 启动。
    """
    from . import tray

    if not tray.available():
        return

    def show_main_window() -> None:
        try:
            window.show()
            window.restore()
        except Exception as err:
            log.debug(CAT_GUI, f"托盘唤起主窗口失败: {err}")
        if on_show is not None:
            on_show()

    def quit_app() -> None:
        if on_quit is not None:
            on_quit()
            return
        try:
            window.destroy()
        except Exception as err:
            log.debug(CAT_GUI, f"退出失败: {err}")

    controller = tray.install(bridge, on_show=show_main_window, on_quit=quit_app)
    if controller is not None:
        # **必须持有强引用。** 跟菜单栏控制器一个道理：局部变量
        # 一退出函数就被 GC，托盘图标会凭空消失。
        global _tray_controller
        _tray_controller = controller


def resolve_second_instance(instance: object, pending_url: str) -> str:
    """第二个进程该做什么。

    **这一段是决策，不该埋在 ``main`` 里。** 「已经有一个 GUI 在跑」
    的时候，第二个进程只有三条路：

    * 把窗口叫到前面来，自己退出——这是最常见的，双击 exe 的本意；
    * 主人已经不在了，接管锁，自己开窗口；
    * 主人还活着但叫不醒（界面卡死、webview 线程死了），强制接管。

    第三种最要紧：**不接管的话，这个程序就彻底打不开了。** 用户
    双击多少次都没用，只有结束任务管理器里的进程才救得回来。

    返回 ``"exit"`` 表示这个进程该结束，``"continue"`` 表示它该自己
    开窗口。

    抽出来是为了能测：这几条分支各自的条件不同，埋在 ``main`` 里
    就没有办法单独钉住任何一条。
    """
    log = get_logger()

    # **先把地址交出去。** 这个进程可能是被 URL scheme 唤起的，用户
    # 点了下载链接，指望有东西开始下。地址交不出去就退出的话，链接
    # 白点了。
    if pending_url:
        instance.hand_over_url(pending_url)

    # 再试试让它把窗口叫到前面来。
    if instance.ask_running_to_show():
        log.info(CAT_GUI, "已经有一个实例在跑，已让它把窗口叫到前面来")
        return "exit"

    # 叫不醒。可能主人还活着但界面卡死了，也可能它自己也在退出。
    # 活着的主人不给接管（两个窗口写同一份设置更糟），但这种情况下
    # 程序就彻底打不开了——所以强制接管。
    if instance.owner_alive():
        log.warning(CAT_GUI, "已运行的实例没有应答，强制接管（可能会有两个图标）")
    else:
        log.info(CAT_GUI, "已运行的实例已经不在了，接管")
    instance.take_over()
    return "continue"



def _show_backend_error(error: str) -> int:
    """后端起不来时开一个最小的说明窗口，总比「双击没反应」强。"""
    import html as _html

    import webview

    body = _html.escape(error)
    page = (
        "<html><body style='font-family:-apple-system,Segoe UI,Microsoft YaHei UI,sans-serif;"
        "padding:32px;color:#1f2328;background:#fff;'>"
        "<h2 style='margin:0 0 12px;font-size:20px;'>Super Download Manager</h2>"
        "<p style='margin:0 0 10px;'>后台服务没有启动成功，下载功能暂时不可用。</p>"
        f"<pre style='white-space:pre-wrap;background:#f6f8fa;border:1px solid #d0d7de;"
        f"border-radius:6px;padding:12px;font-size:12px;'>{body}</pre>"
        "<p style='color:#57606a;font-size:12px;'>请重新打开应用；问题持续时请查看日志文件。</p>"
        "</body></html>"
    )
    webview.create_window("Super Download Manager", html=page, width=580, height=380)
    webview.start()
    return 1


def main(argv: list[str] | None = None) -> int:
    force_utf8_stdio()
    args = parse_args(argv)

    if args.self_test:
        return run_self_test(args.report)

    # **只让一个 GUI 进程在跑。** 双击 exe 时把已开着的那个叫到前面来。
    from . import single_instance

    # URL scheme 唤起时，命令行里可能带着下载地址
    # （superdownloadmanager://add?url=...）。先剥掉 scheme 外壳。
    pending_url = ""
    try:
        from . import url_scheme

        pending_url = url_scheme.parse_scheme_url(args.url)
        if not pending_url and args.url and not args.url.lower().startswith(
            "superdownloadmanager://"
        ):
            pending_url = args.url.strip()
    except Exception as exc:
        log.debug(CAT_GUI, f"命令行地址解析失败: {exc}")

    instance = single_instance.SingleInstance()
    instance.acquire()
    if not instance.is_first and resolve_second_instance(instance, pending_url) == "exit":
        return 0

    import webview

    paths.ensure_dirs()
    logger = get_logger()
    logger.start(to_stderr=args.debug)

    # -- 后端服务（sdmd） ---------------------------------------------
    # 前后端分离：GUI 进程只做 UI 壳（窗口、托盘、目录对话框），
    # 引擎、设置、历史、计划任务、剪贴板监听都在后端进程里。
    # 后端没跑就把它拉起来。
    client = APIClient()
    backend = ensure_backend_running(client)
    if not backend.get("ok"):
        log.error(CAT_GUI, f"后端服务不可用: {backend.get('error')}")
        return _show_backend_error(str(backend.get("error") or "未知错误"))

    bridge = RemoteBridge(client)
    app_settings: dict = {}
    try:
        app_settings = client.call("get_settings") or {}
    except APIClientError as err:
        log.warning(CAT_GUI, f"读取设置失败，用默认窗口尺寸: {err}")

    launch_target = pending_url
    assets = Path(__file__).parent / "assets"
    index = assets / "index.html"

    window = webview.create_window(
        "Super Download Manager",
        url=str(index),
        js_api=bridge,
        width=int(app_settings.get("window_width") or 1180),
        height=int(app_settings.get("window_height") or 760),
        min_size=(640, 440),
        resizable=True,
        background_color="#EFF1F5",
        text_select=True,
    )

    # 剪贴板确认的独立小窗口（预创建、默认隐藏）。
    clipboard_window = ClipboardWindowController(client, assets)
    clipboard_window.create(webview)

    def _bring_window_forward() -> None:
        try:
            window.show()
            window.restore()
        except Exception as err:
            log.debug(CAT_GUI, f"叫出主窗口失败: {err}")

    quitting = False

    def _restore_dock() -> None:
        if not paths.is_macos():
            return
        from . import macos_status

        try:
            macos_status.set_dock_visible(True)
        except Exception:
            pass

    def _request_quit() -> None:
        nonlocal quitting
        if quitting:
            return
        quitting = True
        _remove_resident_entries()
        try:
            window.destroy()
        except Exception as err:
            log.debug(CAT_GUI, f"退出失败: {err}")

    def _on_shell_event(kind: str, payload: Any) -> None:
        if kind == "clipboard_candidate":
            clipboard_window.show(payload if isinstance(payload, dict) else None)
        elif kind == "clipboard_dismissed":
            clipboard_window.hide()
        elif kind == "show_window":
            _bring_window_forward()
        elif kind == "restarting":
            _request_quit()

    bridge.start_events(window, _on_shell_event)

    # 启动时同步开机自启状态（幂等）。
    try:
        result = bridge.sync_open_at_login()
        if result.get("changed"):
            log.info(CAT_GUI, f"开机自启已同步为 {result.get('enabled')}")
    except Exception as err:
        log.debug(CAT_GUI, f"同步开机自启失败: {err}")

    # Windows 系统托盘（契约 §5.2）。macOS 的正式客户端是 SwiftUI 那个；
    # 源码里跑 Python GUI 时 macOS 菜单栏在 on_loaded 里装。
    try:
        _install_tray(bridge, window, on_quit=_request_quit, on_show=_restore_dock)
    except Exception as err:
        log.debug(CAT_GUI, f"系统托盘安装跳过: {err}")

    def on_loaded() -> None:
        """页面加载完：装 CLI、菜单栏等初始化。

        初始状态由页面自己的 boot() 调 `api().bootstrap()` 取，这里
        不再推一份 `onBootstrap`——两份推的是同一份状态，重复。
        """
        threading.Thread(
            target=_install_cli_async,
            args=(bridge,),
            name="sdm-install-cli",
            daemon=True,
        ).start()
        # macOS 菜单栏图标要在主线程装（NSStatusItem 的要求）。
        _install_status_bar_on_main(bridge, window, on_quit=_request_quit, on_show=_restore_dock)
        _start_refresh_timers()
        if launch_target:
            def _add_launch_target() -> None:
                try:
                    bridge.add_url(launch_target)
                except Exception as err:
                    log.warning(CAT_GUI, f"命令行地址入队失败: {err}")

            threading.Thread(target=_add_launch_target, name="sdm-launch-url", daemon=True).start()

    def on_scheme_url(target: str) -> None:
        if not target:
            return
        log.info(CAT_GUI, f"URL scheme 收到下载请求: {target}")
        try:
            bridge.add_url(target)
        except Exception as err:
            log.warning(CAT_GUI, f"URL scheme 入队失败: {err}")

    try:
        from . import url_scheme

        url_scheme.install(on_scheme_url)
    except Exception as err:
        log.debug(CAT_GUI, f"URL scheme 注册跳过: {err}")

    try:
        from .applescript import applescript_handler

        applescript_handler.install(bridge)
    except Exception as err:
        log.debug(CAT_GUI, f"AppleScript 注册跳过: {err}")

    # -- 关窗不退出 + Dock 图标 ------------------------------------
    def on_closing() -> bool | None:
        if quitting:
            _shutdown()
            return None
        try:
            window.hide()
        except Exception as err:
            log.debug(CAT_GUI, f"隐藏窗口失败: {err}")
        _schedule_dock_hide()
        return False

    def _window_visible() -> bool:
        if not paths.is_macos():
            return False
        from . import macos_status

        try:
            return macos_status.has_visible_key_window()
        except Exception:
            return False

    def _schedule_dock_hide() -> None:
        if not paths.is_macos():
            return
        if not app_settings.get("hide_dock_when_window_closed"):
            return

        def _hide() -> None:
            if _window_visible():
                return
            from . import macos_status

            macos_status.set_dock_visible(False)

        from . import macos_status

        timer = threading.Timer(macos_status.DOCK_HIDE_GRACE_SECONDS, _hide)
        timer.daemon = True
        timer.start()

    def _shutdown() -> None:
        _remove_resident_entries()
        bridge.stop_events()
        clipboard_window.hide()

    def _refresh_status_line() -> None:
        try:
            summary = bridge.get_status_summary()
            speed = float(summary.get("speed") or 0.0)
            count = int(summary.get("active_count") or 0)
            limit = float(summary.get("limit") or 0.0)
            if _status_bar_controller is not None:
                _status_bar_controller.update_status(speed, count, limit)
            if _tray_controller is not None:
                _tray_controller.update_status(speed, count, limit)
        except Exception as err:
            log.debug(CAT_GUI, f"状态行刷新失败: {err}")

    def _refresh_dock_progress() -> None:
        if not paths.is_macos():
            return
        from . import macos_status

        if not macos_status.available():
            return
        try:
            progress = float(bridge.get_status_summary().get("progress") or 0.0)
            macos_status.set_dock_progress(progress)
        except Exception as err:
            log.debug(CAT_GUI, f"Dock 进度刷新失败: {err}")

    def _start_refresh_timers() -> None:
        from . import macos_status

        def _schedule(interval: float, func, name: str) -> None:
            def _tick() -> None:
                if quitting:
                    return
                try:
                    macos_status.run_on_main_thread(func)
                except Exception as err:
                    log.debug(CAT_GUI, f"{name} 刷新失败: {err}")
                timer = threading.Timer(interval, _tick)
                timer.daemon = True
                timer.name = name
                timer.start()

            timer = threading.Timer(interval, _tick)
            timer.daemon = True
            timer.name = name
            timer.start()

        _schedule(
            macos_status.STATUS_REFRESH_SECONDS,
            _refresh_status_line,
            "sdm-status-refresh",
        )
        _schedule(
            macos_status.DOCK_REFRESH_SECONDS,
            _refresh_dock_progress,
            "sdm-dock-refresh",
        )

    window.events.loaded += on_loaded
    window.events.closing += on_closing

    def _on_shown() -> None:
        _restore_dock()

    window.events.shown += _on_shown
    window.events.restored += _on_shown

    try:
        webview.start(debug=args.debug)
    except KeyboardInterrupt:
        pass
    finally:
        _remove_resident_entries()
        bridge.stop_events()
        clipboard_window.hide()
        try:
            instance.release()
        except Exception as err:
            log.debug(CAT_GUI, f"释放单实例锁失败: {err}")
        logger.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
