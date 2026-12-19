"""GUI 入口：创建窗口、绑定桥接层。

对应 Swift 版 App/SDMApp.swift。

用法：
    python -m sdm.gui.main
    python -m sdm.gui.main --debug    # 打开开发者工具
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
from pathlib import Path

from .. import paths
from ..clipboard import ClipboardMonitor
from ..console import force_utf8_stdio
from ..engine.download_engine import DownloadEngine
from ..i18n import I18n
from ..ipc.dispatch_server import DispatchServer
from ..logging_setup import CAT_GUI, get_logger
from ..settings import SettingsStore
from .bridge import GuiBridge
from .ipc_host import GUIIPCServer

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
        bridge._call_js("onCliInstall", result)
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
            current = bool(SettingsStore.shared().settings.capture_clipboard)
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
            controller.set_clipboard_checked(
                bool(SettingsStore.shared().settings.capture_clipboard)
            )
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


def main(argv: list[str] | None = None) -> int:
    force_utf8_stdio()
    args = parse_args(argv)

    if args.self_test:
        return run_self_test(args.report)

    # **只让一个 GUI 进程在跑。**
    #
    # 双击 exe 的时候，用户要的是「把开着的那一个叫到前面来」，不是
    # 「再开一个」。开了第二个会多一个托盘图标、多一份引擎和任务表，
    # 而且关掉一个另一个还在。
    #
    # 这一段必须早于窗口创建——判断完了才知道该不该开窗口。
    from . import single_instance

    # URL scheme 唤起时，命令行里可能带着一个下载地址
    # （superdownloadmanager://add?url=...）。这个要先拿出来，
    # 下面交给已经运行的实例时会用到。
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
    # 已经有一个在跑的时候，这一段的判断抽到 resolve_second_instance 里，
    # 好让每一条分支都能单独测。
    if not instance.is_first and resolve_second_instance(instance, pending_url) == "exit":
        return 0

    import webview

    paths.ensure_dirs()
    logger = get_logger()
    logger.start(to_stderr=args.debug)

    settings = SettingsStore.shared()
    engine = DownloadEngine()
    bridge = GuiBridge(engine)

    # 通知：权限申请 + delegate + 点击回窗口。
    #
    # Swift 版在 AppDelegate 里做这三件事（App/SDMApp.swift:255-281），
    # 顺序也一样：先装 delegate，再申请权限。
    #
    # 全部要等窗口创建出来才能完成——点击通知要把主窗口拉到
    # 前面，没窗口就无从谈起。所以放在 window 创建之后。

    # 引擎跑在自己的事件循环里——GUI 主线程被 webview 占着，
    # 引擎不能挤在同一个循环里。
    engine_loop = asyncio.new_event_loop()
    engine_thread = threading.Thread(
        target=engine_loop.run_forever,
        name="sdm-engine",
        daemon=True,
    )
    engine_thread.start()
    # **set_loop 要放在 set_window 之后。**
    #
    # 引擎循环是整个下载的生命线：任务是在这个循环上 create_task 的，
    # 循环一关任务就没了。历史上 `set_window()` 会顺手把 `_loop` 猜成
    # 「当前线程的循环」，主线程上没循环 → 猜成 None → 把这里设好的
    # 引擎循环抹掉了。桥接层已经改成不再碰 `_loop`，这里再把顺序摆正，
    # 两边都不留坑。

    # 扩展 dispatch 服务
    dispatch = DispatchServer(
        on_add=lambda url, filename, referer: bridge._run(
            bridge.add_url(url, filename=filename)
        )
    )
    try:
        dispatch.start()
    except OSError as err:
        log.warning(CAT_GUI, f"扩展 dispatch 服务启动失败（浏览器接管不可用）: {err}")

    # GUI 托管的命令行端点。
    #
    # **跟 daemon 的端点不是一回事。** daemon 有自己的引擎，GUI 也
    # 有自己的引擎——两个进程两份任务表。命令行加的任务进了 daemon
    # 的话，GUI 的列表里根本看不到，用户会以为命令没生效。
    #
    # GUI 自己开一个端点，CLI 优先连它：任务直接进 GUI 这个引擎，
    # 界面立刻可见。GUI 没跑的时候 CLI 退回 daemon。
    #
    # **绑不上不挡启动**——端口被占之类的问题只影响命令行可见性，
    # 不影响 GUI 本身。GUIIPCServer 自己吞这个异常。
    gui_ipc = GUIIPCServer(engine, engine_loop)
    gui_ipc.start()

    # 剪贴板监听
    #
    # **无条件起线程。** 「开不开」由监听线程自己每轮读设置决定
    # （clipboard.py 的 `_capture_enabled`）。之前是「启动时设置
    # 已经是开的才起线程」——于是用户从设置页、或 Windows 托盘把
    # 开关打开，设置写对了但**线程压根没跑**，剪贴板监控等于没有。
    clipboard = _start_clipboard_monitor(bridge)
    global _clipboard_monitor
    _clipboard_monitor = clipboard

    # Windows URL Scheme：系统把链接当命令行参数传进来。
    #
    # **要在这里就剥掉 scheme 外壳**——传进来的是完整的
    # `superdownloadmanager://add?url=http://...`，直接入队的话引擎
    # 会把这一整串当成下载地址。
    launch_target = ""
    if args.url:
        from . import url_scheme

        launch_target = url_scheme.parse_scheme_url(args.url)
        if not launch_target:
            # 不是本应用的 scheme 串，但可能就是一个普通的下载链接
            # （用户手动 `sdm.exe https://...`）。那种直接用。
            launch_target = args.url.strip()
        log.info(CAT_GUI, f"命令行收到下载地址: {launch_target}")

    assets = Path(__file__).parent / "assets"
    index = assets / "index.html"

    window = webview.create_window(
        "Super Download Manager",
        url=str(index),
        js_api=bridge,
        width=settings.settings.window_width,
        height=settings.settings.window_height,
        min_size=(640, 440),
        resizable=True,
        background_color="#EEF1F6",
        text_select=True,
    )
    bridge.set_window(window)
    # 引擎循环交给桥接层——**必须在 set_window 之后**（见上面的说明）。
    bridge.set_loop(engine_loop)

    # 「把窗口叫到前面来」的回调。第二个进程（双击 exe 来的）通过
    # IPC 端点发 showWindow，走这里把主窗口拉到前面——它自己不开
    # 第二个窗口，托盘里也就不会出现两个图标。
    #
    # **装在窗口创建之后**：回调要操作窗口，窗口还不存在时装了也没用。
    def _bring_window_forward() -> None:
        try:
            window.show()
            window.restore()
        except Exception as err:
            log.debug(CAT_GUI, f"叫出主窗口失败: {err}")

    try:
        gui_ipc.set_show_window_handler(_bring_window_forward)
    except Exception as err:
        log.debug(CAT_GUI, f"装上叫出窗口的回调失败: {err}")

    # 启动时同步开机自启状态。
    #
    # Swift 对照：App/SDMApp.swift:239 调
    # `LaunchAtLogin.syncFromStorage()`，实现见
    # App/LaunchAtLogin.swift:69-74。
    #
    # **幂等**：设置里说开了、系统里实际状态不一致才动手。已一致
    # 就不重复写 plist、不重复跑 launchctl。
    #
    # 失败不影响启动——开机自启是加分项。
    try:
        result = bridge.sync_open_at_login()
        if result.get("changed"):
            log.info(CAT_GUI, f"开机自启已同步为 {result.get('enabled')}")
    except Exception as err:
        log.debug(CAT_GUI, f"同步开机自启失败: {err}")

    # 通知接线（对应 Swift 版 App/SDMApp.swift 的 setupNotifications）。
    #
    # 三件事，顺序跟 Swift 版一致：
    #   1. 装 delegate——前台也弹横幅（v1.0.7 曾静默吞掉），
    #      点通知把主窗口拉到前面。
    #   2. 申请权限——在启动时就申请，不等窗口 onAppear。
    #
    # 都失败了也不影响启动——通知是锦上添花。
    def _setup_notifications() -> None:
        from .. import notifications

        try:
            if notifications.install_delegate():
                log.info(CAT_GUI, "通知 delegate 已装上")
            else:
                log.info(CAT_GUI, "当前环境无 bundle identity，通知走系统兜底通道")
        except Exception as err:
            log.debug(CAT_GUI, f"通知 delegate 安装失败: {err}")

        try:
            notifications.request_permission()
        except Exception as err:
            log.debug(CAT_GUI, f"通知权限申请失败: {err}")

        # 点通知 → 把主窗口拉到前面。
        #
        # Swift 版是 NSApp.activate + makeKeyAndOrderFront。
        # pywebview 的 show() 内部就是这两步（platforms/cocoa.py:
        # makeKeyAndOrderFront_ + activateIgnoringOtherApps_），
        # 所以直接用 show()。
        def bring_main_window_forward() -> None:
            try:
                window.show()
                window.restore()
            except Exception as err:
                log.debug(CAT_GUI, f"通知点击后唤起主窗口失败: {err}")

        notifications.set_click_handler(bring_main_window_forward)

    _setup_notifications()

    # -- 状态行 / Dock 进度 的周期刷新 -------------------------------
    #
    # **状态行 1.5 秒一次、Dock 进度 1 秒一次**（契约 §5.1）。不是
    # 每帧——每帧刷会把菜单栏点得一顿一顿的。
    #
    # 两个刷新都走 `bridge.get_status_summary()`——它直接读引擎的
    # 任务快照字段，不给每个任务建字典。跟 GUI 看到的是同一份
    # 任务状态，菜单栏上的数字不会跟主窗口对不上；而 1 秒一次、
    # 几百个任务时也不会白烧 CPU（规格 §6.4）。

    def _refresh_status_line() -> None:
        """刷新菜单栏状态行 / 托盘状态行。"""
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
        """刷新 Dock 图标上的总体下载进度。

        **没有活跃任务时 fraction 是 0**，`set_dock_progress(0)` 会把
        Dock 图标恢复成默认的样子（契约 §4.4）。

        用 `get_status_summary()` 而不是 `get_tasks()`——后者会给
        每个任务建一个字典，1 秒一次、任务表有几百条时是白烧 CPU
        （规格 §6.4 要求空闲时 CPU 接近 0）。
        """
        from . import macos_status

        if not macos_status.available():
            return
        try:
            progress = float(bridge.get_status_summary().get("progress") or 0.0)
            macos_status.set_dock_progress(progress)
        except Exception as err:
            log.debug(CAT_GUI, f"Dock 进度刷新失败: {err}")

    def _start_refresh_timers() -> None:
        """起两个周期刷新。

        **AppKit 的改动要放主线程**——NSMenuItem 改标题、NSDockTile
        画图都不是线程安全的，所以回调体用
        `macos_status.run_on_main_thread()` 包一层。
        """
        from . import macos_status

        def _schedule(interval: float, func, name: str) -> None:
            def _tick() -> None:
                if quitting:
                    return
                try:
                    macos_status.run_on_main_thread(func)
                except Exception as err:
                    log.debug(CAT_GUI, f"{name} 刷新失败: {err}")
                # **跑完再排下一个**，不是 while + sleep：
                # sleep 的写法在回调卡住时整个周期就乱掉了。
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

    def on_loaded() -> None:
        """页面加载完：把初始状态推给前端。"""
        state = bridge.bootstrap()
        # **走 bridge 的 `_run_js`**：`evaluate_js` 会往 pywebview 的
        # `_callbacks` 里塞一条永不回收的记录（见 bridge._run_js 的
        # 注释）。这里虽然只跑一次，但同一个坑没必要踩。
        bridge._run_js(f"onBootstrap({json.dumps(state, ensure_ascii=False)})")
        # 首次启动把 CLI 装进 PATH、注册 daemon。放后台线程里做——
        # launchctl 那几步要读写系统目录，不能挡着窗口起不来。
        threading.Thread(
            target=_install_cli_async,
            args=(bridge,),
            name="sdm-install-cli",
            daemon=True,
        ).start()
        # 菜单栏图标必须在主线程装（NSStatusItem 的要求）。
        #
        # **on_loaded 跑在后台线程**——pywebview 的
        # webview/util.py:234 是在新建的 Thread 里调
        # `events.loaded.set()`，所以这里不是主线程。
        # NSStatusItem 建在后台线程上，菜单栏里根本不会出现图标。
        #
        # AppHelper.callAfter 是 pywebview 自己用的那套（window.show()
        # / hide() 都靠它），它会把函数排到主线程执行。
        _install_status_bar_on_main(bridge, window, on_quit=_request_quit, on_show=_restore_dock)
        # 状态行 / Dock 进度的周期刷新。
        _start_refresh_timers()
        # Windows URL Scheme 唤起时带进来的地址，在这里入队。
        #
        # **必须等页面加载完**：前端还没 bootstrap 完就插一条任务，
        # 任务会出现在列表里但用户看不到它的行刷新。
        if launch_target:
            try:
                bridge._run(bridge.add_url(launch_target))
            except Exception as err:
                log.warning(CAT_GUI, f"命令行地址入队失败: {err}")

    def on_scheme_url(target: str) -> None:
        """系统送来一个 `superdownloadmanager://` URL。

        目标地址已经剥掉 scheme 外壳了（`url_scheme.parse_scheme_url`
        干的）。这里直接入队下载。

        Swift 版这块是死的——它实现了 handleURLEvent 但没在
        Info.plist 注册 scheme，系统不会送 URL 过来（台账 R-13）。
        Python 版注册了（build.py 写 CFBundleURLTypes），
        接收靠 NSAppleEventManager。
        """
        if not target:
            return
        log.info(CAT_GUI, f"URL scheme 收到下载请求: {target}")
        try:
            bridge._run(bridge.add_url(target))
        except Exception as err:
            log.warning(CAT_GUI, f"URL scheme 入队失败: {err}")

    # 注册 URL scheme 接收器。
    #
    # 非 macOS 返回 False（Windows 那边靠注册表 + 启动参数，
    # 不走 Apple Event）。注册失败也不影响启动。
    try:
        from . import url_scheme

        url_scheme.install(on_scheme_url)
    except Exception as err:
        log.debug(CAT_GUI, f"URL scheme 注册跳过: {err}")

    # 注册 AppleScript 命令（契约 §5.3）。
    #
    # **跟 URL scheme 挨着装**——两个都是 Apple Event 入口。
    #
    # 命令走的是**同一个 bridge**，不绕过引擎状态机：
    # bridge.add_url / pause_all / resume_all 内部才会排队、限速、
    # 走并发上限。
    try:
        from .applescript import applescript_handler

        applescript_handler.install(bridge)
    except Exception as err:
        log.debug(CAT_GUI, f"AppleScript 注册跳过: {err}")

    # -- 关窗不退出 + Dock 图标 ------------------------------------
    #
    # Swift 对照：App/SDMApp.swift:283-289 的
    # `applicationShouldTerminateAfterLastWindowClosed` 返回 false，
    # 关窗后应用继续在菜单栏活着。
    #
    # pywebview 这边靠 closing handler **返回 False** 取消关闭。
    # 源码依据（不是猜的）：
    #   webview/window.py:163  → Event(self, True)，should_lock=True
    #   webview/event.py:53-63 → should_lock 时 handler 同步执行，
    #                            返回值收进 return_values，
    #                            set() 返回 `len(false_values) != 0`
    #   webview/platforms/cocoa.py:1315-1317
    #                          → should_cancel 为真就返回
    #                            Foundation.NO（取消关闭）
    #
    # 注意 handler 的返回值必须是 `False` 本身——返回 None 不算取消。
    quitting = False

    def on_closing() -> bool | None:
        """关窗时拦住，让应用继续在菜单栏活着。

        返回 False = 取消这次关闭。
        """
        if quitting:
            # 正在退出（菜单栏的「退出」）：不拦。
            _shutdown()
            return None

        try:
            window.hide()
        except Exception as err:
            log.debug(CAT_GUI, f"隐藏窗口失败: {err}")

        # 关窗后按设置隐藏 Dock 图标。
        _schedule_dock_hide()
        # 返回 False = 取消关闭，应用继续活着。
        return False

    def _shutdown() -> None:
        """真正退出前的清理。"""
        # **常驻入口要显式摘掉。** 菜单栏图标 / 托盘图标不摘的话，
        # 它们是跟着进程一起消失的——Dock 上还会闪一下半透明的残影。
        _remove_resident_entries()
        clipboard.stop()
        dispatch.stop()
        gui_ipc.stop()
        try:
            engine_loop.call_soon_threadsafe(engine_loop.stop)
        except RuntimeError:
            pass

    def _schedule_dock_hide() -> None:
        """关窗后延迟切 Dock 策略。

        Swift 对照：App/SDMApp.swift:444-541 —— **0.15 秒宽限**，
        避免 cmd-W 再点托盘时 Dock 图标闪一下。

        延迟期间如果窗口又变可见了（用户很快点了托盘），就不切。
        """
        if not settings.settings.hide_dock_when_window_closed:
            return

        def _hide() -> None:
            # 宽限期里窗口回来了 → 不切。
            if _window_visible():
                return
            from . import macos_status

            macos_status.set_dock_visible(False)

        from . import macos_status

        timer = threading.Timer(macos_status.DOCK_HIDE_GRACE_SECONDS, _hide)
        timer.daemon = True
        timer.start()

    def _window_visible() -> bool:
        """窗口现在可见吗（用来判断宽限期里有没有被唤回来）。"""
        from . import macos_status

        try:
            return macos_status.has_visible_key_window()
        except Exception:
            return False

    def _restore_dock() -> None:
        """窗口回到前台时把 Dock 图标恢复。

        Swift 对照：App/SDMApp.swift 的 updateDockVisibility
        ——任一窗口变 key 立刻切回 .regular。
        """
        from . import macos_status

        macos_status.set_dock_visible(True)

    # 菜单栏的「退出」要先置标志位，否则会被 closing 拦下来。
    def _request_quit() -> None:
        # **nonlocal，不是 global。**
        # quitting 定义在 main() 里，是 main() 的局部变量。写 global
        # 的话 Python 会去找模块级的 quitting——找不到就新建一个，
        # main() 里那个永远还是 False。结果：菜单栏点「退出」→
        # destroy() → closing 触发 → on_closing 看到 quitting 还是
        # False → 返回 False 取消关闭 → 程序退不出去，卡死。
        nonlocal quitting
        quitting = True
        # **显式摘掉常驻入口。** 契约 §5.1：「退出」必须显式调用
        # StatusBarController.remove() 把图标摘掉。不摘的话图标不是
        # 被拿掉，而是跟着进程一起消失——Dock 上还会闪一下残影。
        _remove_resident_entries()
        try:
            window.destroy()
        except Exception as err:
            log.debug(CAT_GUI, f"退出失败: {err}")

    # Windows 系统托盘（契约 §5.2）。
    #
    # **macOS 上是空操作**——那边有菜单栏。托盘菜单跟菜单栏共用同一份
    # 规格（macos_status.MENU_SPEC），所以两边行为一致。
    #
    # **装在 `_request_quit` / `_restore_dock` 之后**：这两个是要传进去
    # 的回调，得先有定义（不然这里就是 NameError）。
    try:
        _install_tray(bridge, window, on_quit=_request_quit, on_show=_restore_dock)
    except Exception as err:
        log.debug(CAT_GUI, f"系统托盘安装跳过: {err}")

    # 自动更新装好之后由更新线程调 `bridge.on_quit` 退出进程。
    # **macOS 上销毁窗口必须回到主线程**（更新在后台线程里跑），
    # 所以套一层 macos_status 的调度器。
    def _quit_from_update_thread() -> None:
        if paths.is_macos():
            try:
                from . import macos_status

                macos_status.run_on_main_thread(_request_quit)
                return
            except Exception as err:
                log.debug(CAT_GUI, f"主线程调度失败，直接退出: {err}")
        _request_quit()

    bridge.on_quit = _quit_from_update_thread

    window.events.loaded += on_loaded
    window.events.closing += on_closing

    # 窗口被唤回时恢复 Dock 图标。
    #
    # pywebview 没有「窗口变 key」事件，shown / restored 是最接近的
    # 信号（窗口显示或从最小化恢复）。菜单栏的「打开主窗口」走
    # window.show() + restore()，也会触发 restored。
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
        clipboard.stop()
        dispatch.stop()
        gui_ipc.stop()
        try:
            engine_loop.call_soon_threadsafe(engine_loop.stop)
        except RuntimeError:
            pass
        # **锁要还回去。** 不还的话下次双击会被挡住，而锁里的进程
        # 号很快会被别的进程复用，判定就乱了（见 single_instance）。
        try:
            instance.release()
        except Exception as err:
            log.debug(CAT_GUI, f"释放单实例锁失败: {err}")
        logger.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
