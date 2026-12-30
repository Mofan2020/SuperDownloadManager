#!/usr/bin/env python3
"""打包脚本：macOS 出 .app + .dmg，Windows 出 .exe。

用法：
    python scripts/build.py              # 当前平台
    python scripts/build.py --mac        # 强制 macOS
    python scripts/build.py --windows    # 强制 Windows（在 mac 上只能交叉到部分）
    python scripts/build.py --all        # 两个都试

产物：
    dist/macos/SuperDownloadManager.app
    dist/macos/SuperDownloadManager.dmg
    dist/windows/SuperDownloadManager.exe
"""

from __future__ import annotations

import argparse
import os
import platform as _platform
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
APP_NAME = "SuperDownloadManager"
BUNDLE_ID = "com.skyc8266.superdownloadmanager"
VERSION_FILE = ROOT / "sdm" / "version.py"


def run(cmd: list[str], **kw) -> int:
    print(f"$ {' '.join(cmd)}", flush=True)
    # 子进程（PyInstaller）也要用 UTF-8 输出。
    #
    # Windows 上子进程默认用 locale 编码（GBK）写 stdout，父进程
    # 按 UTF-8 解就会乱码。PYTHONIOENCODING 是子进程读得懂的
    # 环境变量，PyInstaller 是 Python 程序，会认。
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    kw.setdefault("env", env)
    return subprocess.call(cmd, **kw)


def read_version() -> tuple[str, int]:
    """从 version.py 里读版本号。

    打包时不能 import sdm（会拖进 pywebview 等依赖），
    所以用文本解析。
    """
    text = VERSION_FILE.read_text(encoding="utf-8")
    version = build = "0.0.0"
    for line in text.splitlines():
        line = line.strip()
        # version.py 里是 `__version__ = "2.0.1"`，不是 `VERSION = ...`
        if line.startswith("__version__"):
            version = line.split("=", 1)[1].strip().strip('"').strip("'")
        elif line.startswith("BUILD_NUMBER"):
            build = line.split("=", 1)[1].strip()
    return version, int(build or 0)


def ensure_pyinstaller() -> bool:
    try:
        import PyInstaller  # noqa: F401
        return True
    except ImportError:
        print("PyInstaller 未安装，尝试安装……")
        return run([sys.executable, "-m", "pip", "install", "pyinstaller"]) == 0


#: PyInstaller 的 --add-data 分隔符。Windows 用 ";"，其他平台用 ":"。
#: 用错的话 Windows 上会把整个参数当成源路径，直接报「找不到文件」退出。
SEP = ";" if sys.platform == "win32" else ":"


#: 各目标的额外依赖。
#:
#: CLI 只需要 IPC 客户端，不碰 pywebview 也不碰 httpx。把这些
#: 精简掉，onefile 的体积差一个量级——onefile 每次启动都要解包到
#: 临时目录，体积直接决定启动时间。
GUI_EXTRA_IMPORTS = [
    # pywebview 的后端是动态导入的，静态分析发现不了
    "webview.platforms.cocoa",
    "webview.platforms.edgechromium",
    "webview.platforms.gtk",
    "webview.platforms.winforms",
    "webview.platforms.mshtml",
    "webview.platforms.qt",
    "sdm.gui",
]

DAEMON_EXTRA_IMPORTS = [
    "sdm.daemon.main",
]

CLI_EXTRA_IMPORTS = [
    "sdm.cli.sdmdm",
]

# macOS GUI 专用的隐藏导入。
#
# UserNotifications 的 PyObjC 绑定是可选依赖（requirements.txt 里
# 用环境标记限制只在 macOS 装）。PyInstaller 靠静态分析找不到它
# ——notifications.py 里是 `import UserNotifications` 包在
# try/except ImportError 里，分析器会跳过。不显式声明的话打包
# 出来的 .app 里没有这个模块，通知会静默退回 osascript 通道，
# 少了「点通知回主窗口」。
#
# 只给 macOS GUI 加：daemon 和 CLI 不发通知。
MACOS_GUI_EXTRA_IMPORTS = [
    "UserNotifications",
]


def common_args(
    name: str = APP_NAME,
    windowed: bool = True,
    extra_imports: list[str] | None = None,
    with_gui_assets: bool = True,
    onefile: bool = False,
    extra_data: list[tuple[str, str]] | None = None,
) -> list[str]:
    """两个平台共用的 PyInstaller 参数。

    `extra_imports` 控制要带哪些隐藏导入，`with_gui_assets` 控制
    要不要打前端资源和 i18n。CLI 两者都不需要。

    `extra_data` 是额外的 (源路径, 包内目标目录) 对。Windows 上
    GUI 是 onefile 单文件，装不下第二份 Python 运行时，所以 CLI
    和 daemon 以 zip 形式塞进去，首次运行时再解出来。
    """
    args = [
        "--noconfirm",
        "--clean",
        "--name", name,
        "--distpath", str(DIST / platform_dir()),
        "--workpath", str(ROOT / "build" / platform_dir()),
        "--specpath", str(ROOT / "build"),
    ]
    for module in extra_imports or []:
        args.extend(["--hidden-import", module])

    if with_gui_assets:
        # httpx 的 certifi 根证书
        args.extend(["--collect-data", "certifi"])
        # i18n 文案
        args.extend(["--add-data", f"{ROOT / 'sdm' / 'i18n'}{SEP}sdm/i18n"])
        # 前端资源
        args.extend(["--add-data", f"{ROOT / 'sdm' / 'gui' / 'assets'}{SEP}sdm/gui/assets"])

    # 应用图标。
    #
    # 不传 --icon 的话 PyInstaller 会用它自己那个默认图标，用户在
    # 访达和 Dock 里看到的是一把扳手。
    #
    # macOS 要 .icns，Windows 要 .ico，平台不一样不能混用——传错
    # 格式 PyInstaller 会直接报错退出。
    if windowed:
        icon = ROOT / "resources" / (
            "AppIcon.icns" if platform_dir() == "macos" else "AppIcon.ico"
        )
        if icon.is_file():
            args.extend(["--icon", str(icon)])

    for src, dest in extra_data or []:
        args.extend(["--add-data", f"{src}{SEP}{dest}"])

    # 控制台模式。GUI 用 --windowed（不该有黑框），CLI / daemon
    # 用 --console（要看到输出和 traceback）。
    args.append("--windowed" if windowed else "--console")

    if onefile:
        args.append("--onefile")
    return args


def platform_dir() -> str:
    return "macos" if sys.platform == "darwin" else "windows" if sys.platform == "win32" else "linux"


#: 各可执行文件的入口：(产物名, 模块, 入口函数名, 是否隐藏控制台)
#
# GUI 是主程序；CLI 和 daemon 是配套工具。macOS 上它们是
# `python -m sdm.cli.sdmdm` 这样的模块调用，Windows 上没有
# 那种习惯，得打成独立的可执行文件。模块名保留 sdmdm（改名会跟
# 包名 sdm 撞），对外的命令名是 sdm。
#
# 入口函数名逐个写明：CLI 导出的是 `run()` 不是 `main()`，
# 写错的话打包能过，运行起来才报 ImportError。
#: 各可执行文件的入口。
#:
#: (产物名, 模块, 入口函数名, 隐藏导入, 是否带 GUI 资源, 是否 onefile)
#:
#: GUI 是主程序。CLI 和 daemon 是配套工具：macOS 上它们是
#: `python -m sdm.cli.sdmdm` 这样的模块调用，Windows 上没有那种
#: 习惯，得打成独立的可执行文件。模块名保留 sdmdm（改名会跟包名
#: sdm 撞），对外的命令名是 sdm。
#:
#: CLI 不带 GUI 资源也不带 pywebview，体积小一个量级。
#:
#: 全部用 onedir，不用 onefile。onefile 每次启动都要把整个包解到
#: 临时目录再重签名：实测 8.6 MB 的 CLI 要 5.9 秒，onedir 只要
#: 0.7 秒。命令行工具让人随手敲一下等几秒是不能接受的。
#: onedir 的产物是一个目录：可执行文件在顶层，依赖在同级的
#: _internal/ 里。
TARGETS: list[tuple[str, str, str, list[str], bool, bool]] = [
    ("SuperDownloadManager", "sdm.gui.main", "main", GUI_EXTRA_IMPORTS, True, False),
    ("sdm", "sdm.cli.sdmdm", "run", CLI_EXTRA_IMPORTS, False, False),
    ("sdmd", "sdm.daemon.main", "main", DAEMON_EXTRA_IMPORTS, True, False),
    # 浏览器原生消息宿主（规格 §3.1）。浏览器按清单里的 path 拉起
    # 它，通过 stdio 收发 JSON 帧。
    #
    # **必须是独立可执行文件**——浏览器拉起的是清单里写死的那个
    # 路径，不能是 GUI 自己。GUI 每次接管一个下载就得起一个宿主
    # 进程出来，所以它得是个小东西（不带 GUI 资源）。
    ("sdmd-native-host", "sdm.ipc.native_host", "main", DAEMON_EXTRA_IMPORTS, False, False),
]

#: 辅助产物在 .app 的 Resources/ 下各自待的目录名。
#:
#: 目录名要避开 sdm / sdmd：PyInstaller 给 GUI 打的 .app 里
#: 已经有 Resources/sdm 软链（指向 ../Resources/sdm），同名会
#: 撞上，变成自指软链。
MACOS_HELPER_DIRS = {
    "sdm": "sdm-cli",
    "sdmd": "sdmd-daemon",
    "sdmd-native-host": "native-host",
}

#: macOS 上辅助程序共享 GUI 的 Python runtime 时用的软链目标。
#:
#: PyInstaller 给 GUI 打的 .app 里，onedir 的 runtime 落在
#: Contents/Frameworks（纯数据文件落在 Contents/Resources，两边
#: 互相软链）。辅助程序放在 Contents/Resources/<目录>/ 下，它
#: 自己的 bootloader 找的是「可执行文件同级的 _internal/」。
#:
#: 所以给辅助程序的 _internal 建一个指向 ../../Frameworks 的**相对**
#: 软链就行——GUI + CLI + daemon + native host 共用同一份 runtime。
#: 原来三份各带完整 runtime，.app 有 162MB；共享后约 42MB。
#:
#: 必须用相对路径：.app 会被拷进 /Applications、塞进 DMG、换机器
#: 都得继续能用，绝对路径一换地方就断。
SHARED_RUNTIME_TARGET = "../../Frameworks"

#: Windows 上辅助程序共享 runtime 用的目录名。
#:
#: Windows 没有软链（建目录软链要管理员权限），所以改成一个
#: 目录里放三个 exe + 一份合并后的 _internal，打成**一个** zip。
#: GUI 的 onefile 里就只剩两份 runtime（它自己那份 + 这一份），
#: 原来是四份。
WINDOWS_RUNTIME_DIR = "sdm-runtime"


def build_entrypoint(name: str, module: str, func: str) -> Path:
    """生成入口脚本。

    PyInstaller 需要一个顶层脚本，不能直接指向包内的模块
    （那样 collect 子模块行为不可控）。
    """
    entry = ROOT / "build" / f"run_{name}.py"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(
        "import sys\n"
        f"from {module} import {func}\n"
        "if __name__ == '__main__':\n"
        f"    sys.exit({func}())\n",
        encoding="utf-8",
    )
    return entry


def _merge_runtime_dirs(sources: list[Path], dest: Path) -> list[str]:
    """把多个 onedir 产物的 _internal/ 合并成一份。

    Windows 上没有目录软链可用（建软链要管理员权限），所以走
    「合并」的路子：三个 helper 的 _internal 合到同一个目录，
    三个 exe 也放这个目录里，一份 runtime 服务三个程序。

    合并规则：先到的先占位，后面只补缺的文件。同名文件内容
    不一致时记下来（base_library.zip 的 zip 时间戳不同就会
    触发，内容其实一样，不用管）。
    """
    dest.mkdir(parents=True, exist_ok=True)
    conflicts: list[str] = []
    for source in sources:
        if not source.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(source):
            for filename in filenames:
                src = Path(dirpath) / filename
                rel = src.relative_to(source)
                target = dest / rel
                if target.exists():
                    if target.stat().st_size != src.stat().st_size:
                        conflicts.append(str(rel))
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
    return conflicts


def _verify_shared_runtime(app: Path, helper_runtimes: list[tuple[str, Path]]) -> bool:
    """检查 GUI 的 runtime 是否覆盖辅助程序需要的全部文件。

    macOS 上辅助程序的 _internal/ 是指向 Contents/Frameworks/ 的
    软链，四份程序共用一份 Python runtime。共享的前提是 GUI 的
    runtime 里已经有 helper 需要的每个文件——现在成立，但以后有人
    给 CLI 加了个 GUI 用不到的依赖，软链就会在运行时才炸
    （ModuleNotFoundError / dlopen 失败）。这里在打包阶段就查
    出来，缺文件直接让构建失败。

    查两样：
    - 文件：helper 的 _internal 里每个文件，Frameworks 下都得有
      对应路径（软链会跟着解，算存在）。
    - 模块：helper 的 base_library.zip 里的模块，Frameworks 的
      base_library.zip（跟过去是 Resources/base_library.zip）
      必须全都有。
    """
    frameworks = app / "Contents" / "Frameworks"
    ok = True
    for name, internal in helper_runtimes:
        if not internal.is_dir():
            print(f"共享 runtime 校验：{name} 没有 _internal 目录，跳过")
            continue
        missing: list[str] = []
        for dirpath, _dirnames, filenames in os.walk(internal, followlinks=False):
            for filename in filenames:
                path = Path(dirpath) / filename
                rel = path.relative_to(internal)
                if not (frameworks / rel).exists():
                    missing.append(str(rel))
        if missing:
            ok = False
            print(f"共享 runtime 缺 {len(missing)} 个文件（{name} 的 _internal）：")
            for item in missing[:20]:
                print(f"    {item}")
            if len(missing) > 20:
                print(f"    …… 还有 {len(missing) - 20} 个")
            continue
        print(f"共享 runtime 覆盖检查通过：{name}")

        # base_library.zip 的模块集合也要覆盖。
        helper_zip = internal / "base_library.zip"
        shared_zip = frameworks / "base_library.zip"
        if helper_zip.is_file() and shared_zip.is_file():
            import zipfile

            with zipfile.ZipFile(helper_zip) as zf:
                need = {item.filename for item in zf.infolist()}
            with zipfile.ZipFile(shared_zip) as zf:
                have = {item.filename for item in zf.infolist()}
            lack = sorted(need - have)
            if lack:
                ok = False
                print(f"共享 runtime 的 base_library.zip 缺 {len(lack)} 个模块（{name}）：")
                for item in lack[:20]:
                    print(f"    {item}")
    return ok


def _verify_helper_runtime(shared_internal: Path, helper_runtimes: list[tuple[str, Path]]) -> bool:
    """检查共享 runtime 是否覆盖每个辅助程序自己的 `_internal`。

    macOS .app 里的 CLI / native host 只带可执行文件，`_internal` 是指向
    sdmd-daemon/_internal 的相对软链。任何只在一个 helper 里出现的模块
    或动态库，如果没被打进 sdmd 的 runtime，运行到那一步才会炸。这里在
    打包阶段查文件清单和 base_library.zip 的模块集合。
    """
    ok = True
    if not shared_internal.is_dir():
        print(f"共享 runtime 不存在：{shared_internal}")
        return False
    import zipfile

    for name, internal in helper_runtimes:
        if not internal.is_dir():
            print(f"共享 runtime 校验：{name} 没有 _internal，跳过")
            continue
        missing: list[str] = []
        for dirpath, _dirnames, filenames in os.walk(internal, followlinks=False):
            for filename in filenames:
                rel = (Path(dirpath) / filename).relative_to(internal)
                if not (shared_internal / rel).exists():
                    missing.append(str(rel))
        if missing:
            ok = False
            print(f"共享 runtime 缺 {len(missing)} 个文件（{name} 的 _internal）：")
            for item in missing[:20]:
                print(f"    {item}")
            continue
        helper_zip = internal / "base_library.zip"
        shared_zip = shared_internal / "base_library.zip"
        if helper_zip.is_file() and shared_zip.is_file():
            with zipfile.ZipFile(helper_zip) as zf:
                need = {item.filename for item in zf.infolist()}
            with zipfile.ZipFile(shared_zip) as zf:
                have = {item.filename for item in zf.infolist()}
            lack = sorted(need - have)
            if lack:
                ok = False
                print(f"共享 runtime 的 base_library.zip 缺 {len(lack)} 个模块（{name}）：")
                for item in lack[:20]:
                    print(f"    {item}")
                continue
        print(f"共享 runtime 覆盖检查通过：{name}")
    return ok


def _smoke_test_swift(app: Path) -> bool:
    """打包后的 Swift 应用里 CLI 能启动、不崩。"""
    cli = app / "Contents" / "Resources" / "sdm-cli" / "sdm"
    if not cli.is_file():
        print(f"  冒烟：找不到 {cli}")
        return False
    started = time.monotonic()
    result = subprocess.run(
        [str(cli), "ping"],
        capture_output=True,
        errors="replace",
        text=True,
        timeout=120,
    )
    elapsed = time.monotonic() - started
    combined = result.stdout + result.stderr
    if "Traceback" in combined:
        print("  冒烟：sdm 启动就崩了")
        print(combined[-1500:])
        return False
    if elapsed > 5.0:
        print(f"  冒烟：sdm 启动 {elapsed:.1f}s，太慢")
        return False
    print(f"  冒烟：sdm 能启动并正常报错（exit {result.returncode}，{elapsed:.2f}s）")
    daemon = app / "Contents" / "Resources" / "sdmd-daemon" / "sdmd"
    if not daemon.is_file():
        print(f"  冒烟：找不到 {daemon}")
        return False
    print(f"  冒烟：daemon helper 在位（{daemon.stat().st_size} bytes）")
    return True


def build_macos() -> bool:
    """macOS：PyInstaller 打三个 Python helper，Xcode 打 SwiftUI 客户端。"""
    if sys.platform != "darwin":
        print("跳过 macOS 打包：当前不是 macOS")
        return False
    if not ensure_pyinstaller():
        return False
    xcodegen = shutil.which("xcodegen")
    if not xcodegen:
        print("缺少 xcodegen（brew install xcodegen）")
        return False

    version, build = read_version()
    t0 = time.time()

    # 1. 三个 Python helper。sdmd 的 runtime 当共享 runtime 用，所以给它
    #    把其他 helper 需要的隐藏导入也一起收进去。
    for name, module, func, imports, with_assets, _onefile in TARGETS[1:]:
        if name == "sdmd":
            merged = [*imports, *CLI_EXTRA_IMPORTS, *GUI_EXTRA_IMPORTS, *MACOS_GUI_EXTRA_IMPORTS]
            imports = list(dict.fromkeys(merged))
        entry = build_entrypoint(name, module, func)
        args = [
            sys.executable, "-m", "PyInstaller",
            *common_args(name, False, imports, with_assets, False),
            str(entry),
        ]
        if run(args) != 0:
            print(f"PyInstaller 失败：{name}")
            return False

    shared_dir = DIST / "macos" / "sdmd"
    shared_internal = shared_dir / "_internal"
    helper_runtimes = [
        (name, DIST / "macos" / name / "_internal")
        for name, *_ in TARGETS[1:]
        if name != "sdmd"
    ]
    if not _verify_helper_runtime(shared_internal, helper_runtimes):
        return False

    # 2. SwiftUI 客户端（XcodeGen + xcodebuild）。
    macos_dir = ROOT.parent / "macos"
    if run([xcodegen, "generate", "--quiet"], cwd=str(macos_dir)) != 0:
        print("xcodegen 失败")
        return False
    derived = ROOT / "build" / "macos" / "xcodebuild"
    if derived.exists():
        shutil.rmtree(derived)
    xcode = subprocess.run(
        [
            "xcodebuild",
            "-project", str(macos_dir / "SDM.xcodeproj"),
            "-scheme", "SDM",
            "-configuration", "Release",
            "-derivedDataPath", str(derived),
            "build",
            "CODE_SIGNING_ALLOWED=NO",
        ],
        capture_output=True,
        errors="replace",
        text=True,
    )
    if xcode.returncode != 0:
        print("xcodebuild 失败")
        print((xcode.stdout + xcode.stderr)[-3000:])
        return False
    built_app = derived / "Build" / "Products" / "Release" / f"{APP_NAME}.app"
    if not built_app.is_dir():
        print(f"没找到 Swift 应用产物：{built_app}")
        return False
    app = DIST / "macos" / f"{APP_NAME}.app"
    if app.exists():
        shutil.rmtree(app)
    app.parent.mkdir(parents=True, exist_ok=True)
    if subprocess.call(["ditto", str(built_app), str(app)]) != 0:
        print("复制 .app 失败")
        return False

    # 3. Info.plist：版本号以 version.py 为准。
    plist = app / "Contents" / "Info.plist"
    data = plistlib.loads(plist.read_bytes())
    data["CFBundleShortVersionString"] = version
    data["CFBundleVersion"] = str(build)
    data["CFBundleIdentifier"] = BUNDLE_ID
    data["CFBundleName"] = "Super Download Manager"
    data["CFBundleDisplayName"] = "Super Download Manager"
    data["CFBundleIconFile"] = "AppIcon.icns"
    data["OSAScriptingDefinition"] = "SuperDownloadManager.sdef"
    data["NSAppleScriptEnabled"] = True
    data.setdefault("NSAppTransportSecurity", {})["NSAllowsLocalNetworking"] = True
    plist.write_bytes(plistlib.dumps(data))
    print(f"Info.plist 已更新：version={version} build={build} bundle={BUNDLE_ID}")

    # 4. Python helper 放进 Contents/Resources。
    resources = app / "Contents" / "Resources"
    donor_dest = resources / "sdmd-daemon"
    if donor_dest.exists():
        shutil.rmtree(donor_dest)
    shutil.copytree(shared_dir, donor_dest, symlinks=True)

    for name, dest_name in (("sdm", "sdm-cli"), ("sdmd-native-host", "native-host")):
        src_built = DIST / "macos" / name
        exe = src_built / name
        if not exe.is_file():
            print(f"找不到 {name} 的可执行文件：{exe}")
            return False
        dest = resources / dest_name
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        shutil.copy2(exe, dest / name)
        os.symlink("../sdmd-daemon/_internal", dest / "_internal")
    print("Python helper 已放进 Resources（共享 sdmd runtime）")

    # 5. 安装脚本、AppleScript 字典、浏览器扩展（含油猴脚本）。
    for script_name in ("install.sh", "uninstall.sh"):
        src = ROOT / "scripts" / script_name
        if src.is_file():
            dest = resources / script_name
            shutil.copy2(src, dest)
            dest.chmod(0o755)
    sdef_src = ROOT / "sdm" / "gui" / "applescript" / "SuperDownloadManager.sdef"
    if sdef_src.is_file():
        shutil.copy2(sdef_src, resources / "SuperDownloadManager.sdef")
    else:
        print("警告：找不到 AppleScript 字典，跳过")
    ext_src = ROOT.parent / "Extensions"
    if ext_src.is_dir():
        ext_dest = resources / "extensions"
        if ext_dest.exists():
            shutil.rmtree(ext_dest)
        shutil.copytree(
            ext_src,
            ext_dest,
            ignore=shutil.ignore_patterns("native-messaging-host"),
        )
        names = sorted(p.name for p in ext_dest.iterdir() if p.is_dir())
        print(f"浏览器扩展已放进 Resources/extensions：{', '.join(names)}")
    else:
        print("警告：找不到 Extensions 目录，浏览器接管没有扩展可装")

    # 6. ad-hoc 签名并验证。
    if not _codesign(app):
        print("签名失败")
        return False
    verify = subprocess.run(
        ["codesign", "--verify", "--deep", "--strict", str(app)],
        capture_output=True,
        errors="replace",
        text=True,
    )
    if verify.returncode != 0:
        print(f"签名验证失败：{verify.stderr.strip()[:400]}")
        return False
    print("签名验证通过")

    print(f"macOS 打包完成（{time.time() - t0:.0f}s）：{app}")
    if not _smoke_test_swift(app):
        return False
    if not _make_dmg(app, version, _platform.system()):
        print("DMG 生成失败")
        return False
    return True


def build_windows() -> bool:
    if sys.platform != "win32":
        print("跳过 Windows 打包：当前不是 Windows（需要 Windows CI runner）")
        return False
    if not ensure_pyinstaller():
        return False

    t0 = time.time()
    win_dist = DIST / "windows"

    # 先打 CLI 和 daemon（onedir）。
    #
    # GUI 是 onefile 单文件，装不下第二份 Python 运行时。所以把
    # CLI/daemon 打成 zip 塞进 GUI 里，首次运行时解到
    # %LOCALAPPDATA%\SuperDownloadManager\ 下——解出来的还是
    # onedir，启动快（onefile 每次启动要解包，慢十几秒）。
    for name, module, func, imports, with_assets, _onefile in TARGETS:
        if name == APP_NAME:
            continue
        entry = build_entrypoint(name, module, func)
        args = [
            sys.executable, "-m", "PyInstaller",
            *common_args(name, False, imports, with_assets, False),
            str(entry),
        ]
        if run(args) != 0:
            print(f"PyInstaller 失败：{name}")
            return False
        print(f"  {name}.exe 完成")

    # CLI/daemon/原生宿主打成 zip
    zips: list[tuple[Path, str]] = []
    for name, archive_name in (
        ("sdm", "sdm-cli.zip"),
        ("sdmd", "sdmd-daemon.zip"),
        ("sdmd-native-host", "sdmd-native-host.zip"),
    ):
        src = win_dist / name
        if not src.is_dir():
            print(f"找不到 {src}")
            return False
        archive = win_dist / archive_name
        shutil.make_archive(str(archive.with_suffix("")), "zip", root_dir=str(src))
        zips.append((archive, "."))
        print(f"  {archive_name} 完成（{archive.stat().st_size // 1024} KB）")

    # 浏览器扩展也塞进 GUI（onefile 会解到临时目录）。
    #
    # 用户得能拿到扩展文件——浏览器的「加载已解压的扩展程序」要选
    # 的就是这个目录。应用的「设置 → 浏览器接管」板块直接从
    # `sys._MEIPASS/extensions` 里找。
    #
    # 先拷一份到暂存目录，把 `native-messaging-host` 剔掉——那是宿主
    # 清单模板，不是浏览器扩展。`--add-data` 没有「排除子目录」的参数，
    # 只能先自己拷干净。
    ext_src = ROOT.parent / "Extensions"
    if ext_src.is_dir():
        staging = ROOT / "build" / "extensions-staging"
        if staging.exists():
            shutil.rmtree(staging)
        shutil.copytree(
            ext_src,
            staging,
            ignore=shutil.ignore_patterns("native-messaging-host"),
        )
        zips.append((staging, "extensions"))
        print("  浏览器扩展已打包进 GUI")

    # GUI（onefile），带上三个 zip
    entry = build_entrypoint(APP_NAME, "sdm.gui.main", "main")
    args = [
        sys.executable, "-m", "PyInstaller",
        *common_args(APP_NAME, True, GUI_EXTRA_IMPORTS, True, True, extra_data=zips),
        str(entry),
    ]
    if run(args) != 0:
        print("PyInstaller 失败：GUI")
        return False
    print(f"  {APP_NAME}.exe 完成")

    print(f"Windows 打包完成（{time.time() - t0:.0f}s）")
    return smoke_test(win_dist, darwin=False)


def _codesign(path: Path) -> bool:
    """ad-hoc 签名一个文件或目录。返回是否成功。"""
    result = subprocess.run(
        ["codesign", "--force", "--sign", "-", str(path)],
        capture_output=True,
        errors="replace",
        text=True,
    )
    if result.returncode != 0:
        print(f"  codesign 失败 {path.name}: {result.stderr.strip()[:200]}")
        return False
    return True


def _make_dmg(app: Path, version: str, system: str) -> bool:
    """从 .app 生成 DMG，输出到 ~/Downloads/Archives/"""
    out_dir = Path.home() / "Downloads" / "Archives"
    # 架构名从真实机器读。之前写死「macOS 就是 arm64」——
    # Intel Mac 上文件名会标错，跟实际产物对不上。
    arch = _platform.machine() or ("arm64" if system == "Darwin" else "x86_64")
    out_name = f"SuperDownloadManager-{version}-{arch}.dmg"
    out = out_dir / out_name

    # 检查 .app 是否存在
    if not app.exists():
        print(f"[make-dmg] .app 不存在：{app}")
        return False

    # 创建输出目录
    out_dir.mkdir(parents=True, exist_ok=True)

    # 临时目录
    tmp_dir = Path("/tmp/sdm-dmg-tmp") / str(os.getpid())
    try:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(app, tmp_dir / app.name)
    except Exception as e:
        print(f"[make-dmg] 临时目录操作失败：{e}")
        return False

    # 优先用 create-dmg（可选工具）
    if shutil.which("create-dmg") is not None:
        try:
            subprocess.run(
                [
                    "create-dmg",
                    "--volname", "Super Download Manager",
                    "--window-pos", "200", "120",
                    "--window-size", "600", "400",
                    "--icon-size", "100",
                    "--icon", f"{app.name}", "175", "190",
                    "--hide-extension", app.name,
                    "--app-drop-link", "425", "190",
                    str(out),
                    str(tmp_dir),
                ],
                capture_output=True,
                errors="replace",
            )
            # create-dmg 遇到 ad-hoc 签名问题会非零退出，但 dmg 仍然可能生成
            if out.exists():
                print(f"[make-dmg] create-dmg 生成成功：{out}")
                print(f"[make-dmg] shasum: {subprocess.run(['shasum', '-a', '256', str(out)], capture_output=True, text=True).stdout.strip()}")
                return True
        except Exception as e:
            print(f"[make-dmg] create-dmg 失败，回退到 hdiutil：{e}")

    # 回退到 hdiutil
    try:
        subprocess.run(
            [
                "hdiutil", "create",
                "-ov",
                "-volname", "Super Download Manager",
                "-fs", "HFS+",
                "-srcfolder", str(tmp_dir),
                "-format", "UDZO",
                str(out),
            ],
            capture_output=True,
            errors="replace",
            check=True,
        )
        print(f"[make-dmg] hdiutil 生成成功：{out}")
        print(f"[make-dmg] shasum: {subprocess.run(['shasum', '-a', '256', str(out)], capture_output=True, text=True).stdout.strip()}")
        return True
    except subprocess.CalledProcessError as e:
        print(f"[make-dmg] hdiutil 失败：{e.stderr.strip()[:200] if e.stderr else str(e)}")
        return False
    finally:
        # 清理临时目录
        try:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


def smoke_test(bin_dir: Path, darwin: bool, helpers: Path | None = None) -> bool:
    """验证打出来的可执行文件真能启动。

    打包成功不等于能运行——入口函数名写错、依赖没 collect 到，
    这些都要等到运行才暴露。所以打包完必须实际跑一次。

    GUI 不适合在这里启动（会开窗口），改用 `--self-test` 验证。
    """
    ok = True

    gui_name = "SuperDownloadManager" if darwin else "SuperDownloadManager.exe"
    gui = bin_dir / gui_name
    if not gui.is_file():
        # onedir 形态：可执行文件在 <name>/ 目录里
        nested = bin_dir / gui_name / gui_name
        if nested.is_file():
            gui = nested
    if gui.is_file():
        result = subprocess.run(
            [str(gui), "--self-test"],
            capture_output=True,
            errors="replace",
            text=True,
            timeout=180,
        )
        if result.returncode == 0:
            print("  冒烟：SuperDownloadManager --self-test 通过")
        else:
            print(f"  冒烟：SuperDownloadManager --self-test 失败（exit {result.returncode}）")
            print(result.stdout[-1500:])
            print(result.stderr[-1500:])
            ok = False
    else:
        print(f"  冒烟：找不到 {gui}")
        ok = False

    # CLI：跑一个必然失败的子命令，看它是不是正常报「用法」而不是崩溃。
    # `ping` 在 daemon 没跑时应该报连接失败，退出码非 0 但不该有 traceback。
    #
    # CLI 是 onedir：可执行文件在 <name>/<name> 里。
    #
    # macOS 上 CLI 在 Contents/Resources/sdm-cli/sdm。
    # Windows 上 CLI 和 GUI 一起打包，在 bin_dir/sdm/sdm.exe。
    cli_name = "sdm" if darwin else "sdm.exe"
    cli = None
    search_dirs = [bin_dir]
    if helpers is not None:
        search_dirs.insert(0, helpers)
    for search_dir in search_dirs:
        for candidate in (
            search_dir / cli_name,
            search_dir / "sdm" / cli_name,
            search_dir / "sdm-cli" / cli_name,
        ):
            if candidate.is_file():
                cli = candidate
                break
        if cli is not None:
            break
    if cli.is_file():
        started = time.monotonic()
        result = subprocess.run(
            [str(cli), "ping"],
            capture_output=True,
            errors="replace",
            text=True,
            timeout=120,
        )
        elapsed = time.monotonic() - started
        combined = result.stdout + result.stderr
        if "Traceback" in combined:
            print("  冒烟：sdm 启动就崩了")
            print(combined[-1500:])
            ok = False
        else:
            print(f"  冒烟：sdm 能启动并正常报错（exit {result.returncode}）")
        # 启动时间上限。onefile 每次启动要解包到临时目录，
        # 实测能让 daemon 建 socket 花 13 秒——命令行工具不能这样。
        if elapsed > 5.0:
            print(f"  冒烟：sdm 启动 {elapsed:.1f}s，太慢（onefile 解包？）")
            ok = False
        else:
            print(f"  冒烟：sdm 启动 {elapsed:.2f}s")
    else:
        print(f"  冒烟：找不到 {cli}")
        ok = False

    return ok


def _force_utf8_stdio() -> None:
    """把 stdout/stderr 切到 UTF-8。

    Windows 控制台默认用 locale 编码（简体中文系统是 GBK）。
    这个脚本打印中文，编码对不上会抛 UnicodeEncodeError——
    打包跑到一半崩掉，比打包失败更难查。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def main() -> int:
    _force_utf8_stdio()
    ap = argparse.ArgumentParser()
    ap.add_argument("--mac", action="store_true")
    ap.add_argument("--windows", action="store_true")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()

    DIST.mkdir(parents=True, exist_ok=True)

    ok = True
    if args.all:
        ok = build_macos() and build_windows()
    elif args.mac:
        ok = build_macos()
    elif args.windows:
        ok = build_windows()
    else:
        ok = build_macos() if sys.platform == "darwin" else build_windows()

    if ok:
        print("\n=== 产物 ===")
        for p in sorted(DIST.rglob("*")):
            if p.is_file() and p.suffix in (".app", ".exe", ".dmg", ".zip"):
                print(f"  {p}  ({p.stat().st_size / 1e6:.1f} MB)")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
