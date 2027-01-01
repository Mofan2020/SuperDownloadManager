"""应用自动更新：检查 GitHub Release、下载校验、替换当前程序。

流程：`check_for_update()` 拿最新版本信息 → `download_update()` 下载
zip 并核对 sha256 → `apply_update()` 把新版本换上并重启。

**两个开关都来自设置页**：`update_channel`（`stable` 只看正式版，
`pre` 包含预发布）与 `network_ignore_ssl`（忽略 TLS 证书错误）。
它们作为参数传进来，这个模块不读 SettingsStore——单测直接传值。

**安全**：每个发布包都有同名的 `.sha256` 资产；缺校验文件就拒绝安装。
下载后核对不上的包会被删掉并报错。
"""

from __future__ import annotations

import hashlib
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from .version import __version__

REPO = "Mofan2020/SuperDownloadManager"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases?per_page=30"

#: 平台 → 发布包资产名。
PLATFORM_ASSETS = {
    "macos": "SuperDownloadManager-macOS.zip",
    "windows": "SuperDownloadManager-Windows.zip",
}

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class UpdateError(Exception):
    """更新过程中的错误（网络、校验、安装）。"""


@dataclass
class UpdateInfo:
    """一条可用的更新。"""

    tag: str
    version: str
    prerelease: bool
    notes: str
    html_url: str
    published_at: str
    asset_name: str
    asset_url: str
    asset_size: int
    sha256_url: str | None


def current_platform() -> str:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "win32":
        return "windows"
    return "linux"


def parse_version(text: str) -> tuple[int, ...]:
    """`"v2.3.2"` → `(2, 3, 2)`。前缀不合法就抛 ValueError。"""
    m = re.match(r"^[vV]?(\d+(?:\.\d+)*)", (text or "").strip())
    if not m:
        raise ValueError(f"认不出版本号：{text!r}")
    return tuple(int(part) for part in m.group(1).split("."))


def _is_newer(candidate: tuple[int, ...], current: tuple[int, ...]) -> bool:
    length = max(len(candidate), len(current))
    a = candidate + (0,) * (length - len(candidate))
    b = current + (0,) * (length - len(current))
    return a > b


def _make_client(ignore_ssl: bool, timeout: float) -> httpx.Client:
    return httpx.Client(
        verify=not ignore_ssl,
        timeout=timeout,
        follow_redirects=True,
        headers={
            "User-Agent": f"SuperDownloadManager/{__version__}",
            "Accept": "application/vnd.github+json",
        },
    )


def check_for_update(
    current: str | None = None,
    *,
    channel: str = "stable",
    ignore_ssl: bool = False,
    timeout: float = 10.0,
    platform: str | None = None,
    client: httpx.Client | None = None,
) -> UpdateInfo | None:
    """看有没有比当前更新的版本。

    `channel="stable"` 跳过 GitHub 上标了 pre-release 的发布；
    `channel="pre"` 连预发布一起看。没有更新返回 None。
    """
    current_tuple = parse_version(current or __version__)
    platform = platform or current_platform()
    asset_name = PLATFORM_ASSETS.get(platform)
    if asset_name is None:
        raise UpdateError(f"当前平台（{platform}）没有可用的更新包")

    own_client = client is None
    client = client or _make_client(ignore_ssl, timeout)
    try:
        try:
            resp = client.get(RELEASES_URL)
        except httpx.HTTPError as err:
            raise UpdateError(f"连不上更新服务器：{err}") from err
        if resp.status_code != 200:
            raise UpdateError(f"更新服务器返回 {resp.status_code}")
        try:
            releases = resp.json()
        except ValueError as err:
            raise UpdateError("更新服务器的响应不是合法 JSON") from err
        if not isinstance(releases, list):
            raise UpdateError("更新服务器的响应格式不对")

        best: tuple[tuple[int, ...], dict] | None = None
        for rel in releases:
            if not isinstance(rel, dict) or rel.get("draft"):
                continue
            if channel != "pre" and rel.get("prerelease"):
                continue
            tag = rel.get("tag_name") or ""
            try:
                version = parse_version(tag)
            except ValueError:
                continue
            if not _is_newer(version, current_tuple):
                continue
            assets = rel.get("assets") or []
            if not any(a.get("name") == asset_name for a in assets):
                continue
            if best is None or version > best[0]:
                best = (version, rel)

        if best is None:
            return None
        version, rel = best
        assets = rel.get("assets") or []
        asset = next(a for a in assets if a.get("name") == asset_name)
        sha_asset = next(
            (a for a in assets if a.get("name") == asset_name + ".sha256"), None
        )
        return UpdateInfo(
            tag=str(rel.get("tag_name") or ""),
            version=".".join(str(p) for p in version),
            prerelease=bool(rel.get("prerelease")),
            notes=str(rel.get("body") or ""),
            html_url=str(rel.get("html_url") or ""),
            published_at=str(rel.get("published_at") or ""),
            asset_name=asset_name,
            asset_url=str(asset.get("browser_download_url") or ""),
            asset_size=int(asset.get("size") or 0),
            sha256_url=(
                str(sha_asset.get("browser_download_url") or "")
                if sha_asset is not None
                else None
            ),
        )
    finally:
        if own_client:
            client.close()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _fetch_sha256(client: httpx.Client, url: str) -> str:
    try:
        resp = client.get(url)
    except httpx.HTTPError as err:
        raise UpdateError(f"下载校验文件失败：{err}") from err
    if resp.status_code != 200:
        raise UpdateError(f"校验文件返回 {resp.status_code}")
    first = (resp.text or "").strip().split()[0].lower() if resp.text.strip() else ""
    if not _SHA256_RE.match(first):
        raise UpdateError("校验文件的内容不是 sha256")
    return first


def download_update(
    info: UpdateInfo,
    dest_dir: Path,
    *,
    ignore_ssl: bool = False,
    timeout: float = 120.0,
    progress: Callable[[int, int], None] | None = None,
    client: httpx.Client | None = None,
) -> Path:
    """下载更新包并核对 sha256。返回下载好的 zip 路径。

    **没有 `.sha256` 资产就拒绝安装**——下载一个无法校验的更新包
    比不更新更糟。
    """
    if not info.sha256_url:
        raise UpdateError("发布里缺少 sha256 校验文件，拒绝安装")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    own_client = client is None
    client = client or _make_client(ignore_ssl, timeout)
    try:
        expected = _fetch_sha256(client, info.sha256_url)
        target = dest_dir / info.asset_name
        total = int(info.asset_size or 0)
        done = 0
        try:
            with client.stream("GET", info.asset_url) as resp:
                if resp.status_code != 200:
                    raise UpdateError(f"下载更新包失败：HTTP {resp.status_code}")
                if not total:
                    total = int(resp.headers.get("content-length") or 0)
                with target.open("wb") as fh:
                    for chunk in resp.iter_bytes(256 * 1024):
                        fh.write(chunk)
                        done += len(chunk)
                        if progress is not None:
                            progress(done, total)
        except httpx.HTTPError as err:
            raise UpdateError(f"下载更新包失败：{err}") from err
        actual = _sha256_file(target)
        if actual != expected:
            try:
                target.unlink()
            except OSError:
                pass
            raise UpdateError("更新包的校验和不匹配，已丢弃")
        return target
    finally:
        if own_client:
            client.close()


# -- 安装 -----------------------------------------------------------


def _extract_zip(zip_path: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin" and Path("/usr/bin/ditto").exists():
        # ditto 保留扩展属性与签名记录；unzip 会丢，导致 codesign 报错。
        result = subprocess.run(
            ["/usr/bin/ditto", "-x", "-k", str(zip_path), str(dest)],
            capture_output=True,
            timeout=600,
        )
        if result.returncode != 0:
            raise UpdateError("解压更新包失败（ditto）")
        return
    try:
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(dest)
    except (OSError, zipfile.BadZipFile) as err:
        raise UpdateError(f"解压更新包失败：{err}") from err


def _current_macos_bundle() -> Path | None:
    if not getattr(sys, "frozen", False):
        return None
    exe = Path(sys.executable).resolve()
    for parent in [exe, *exe.parents]:
        if parent.suffix == ".app":
            return parent
    return None


def build_windows_update_script(new_exe: Path, target_exe: Path) -> str:
    """生成 Windows 的替换脚本（运行中的 exe 不能直接覆盖）。

    脚本每 2 秒试一次 `copy`，直到旧进程退出、文件锁放开；
    复制成功后启动新 exe 并删掉自己。
    """
    return (
        "@echo off\r\n"
        "setlocal\r\n"
        "set tries=0\r\n"
        ":wait\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        f'copy /Y "{new_exe}" "{target_exe}" >nul 2>nul\r\n'
        "if not errorlevel 1 goto ok\r\n"
        "set /a tries+=1\r\n"
        "if %tries% LSS 60 goto wait\r\n"
        "exit /b 1\r\n"
        ":ok\r\n"
        f'start "" "{target_exe}"\r\n'
        'del "%~f0"\r\n'
    )


def _read_bundle_info(bundle: Path) -> dict:
    info_path = bundle / "Contents" / "Info.plist"
    if not info_path.is_file():
        return {}
    try:
        data = plistlib.loads(info_path.read_bytes())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _macos_gui_pids(bundle: Path) -> list[int]:
    """当前从 ``bundle`` 的 Contents/MacOS 跑着的 GUI 进程（后端自己不算）。"""
    try:
        import psutil
    except Exception:
        return []
    prefix = os.path.realpath(bundle / "Contents" / "MacOS").rstrip("/") + os.sep
    pids: list[int] = []
    try:
        for proc in psutil.process_iter(["pid", "exe"]):
            exe = proc.info.get("exe")
            if not exe:
                continue
            if os.path.realpath(exe).startswith(prefix):
                pids.append(int(proc.info["pid"]))
    except Exception:
        pass
    return pids


def build_macos_relaunch_script(
    target: Path,
    backup: Path,
    work_dir: Path,
    *,
    daemon_pid: int | None = None,
    gui_pids: list[int] | None = None,
    result_path: Path | None = None,
    version: str | None = None,
    open_command: str = "/usr/bin/open -n",
) -> str:
    """生成退出后清备份、重新打开新应用的看门狗脚本。

    脚本放在临时目录里，因此不会被它要清理/替换的 .app 带走。先等 GUI 退出
    （等不到就强制结束旧实例），再等后端旧进程退出，然后清掉 .old 备份并
    启动新版本。结果写进 result_path，下次排障能看出是替换成功还是重开失败。
    """
    template = r"""#!/bin/sh
set -u

TARGET=__TARGET__
BACKUP=__BACKUP__
WORK=__WORK__
OLD_PID=__OLD_PID__
GUI_PIDS="__GUI_PIDS__"
VERSION=__VERSION__
RESULT=__RESULT__

write_result() {
    [ -n "$RESULT" ] || return 0
    /bin/rm -f "$RESULT" 2>/dev/null || true
    {
        printf 'status=%s\n' "$1"
        printf 'version=%s\n' "$VERSION"
        printf 'message=%s\n' "$2"
    } > "$RESULT" 2>/dev/null || true
    /bin/chmod 644 "$RESULT" 2>/dev/null || true
}

pid_alive() {
    /bin/kill -0 "$1" 2>/dev/null || return 1
    case "$(/bin/ps -o stat= -p "$1" 2>/dev/null)" in
        *Z*) return 1 ;;
    esac
    return 0
}

gui_alive() {
    if [ -n "$GUI_PIDS" ]; then
        for p in $GUI_PIDS; do
            pid_alive "$p" && return 0
        done
        return 1
    fi
    /bin/ps -axo command= 2>/dev/null | /usr/bin/grep -F "$TARGET/Contents/MacOS/" >/dev/null 2>&1
}

# 等旧的 GUI 收到「即将重启」后自己退出（最多 30 秒）。
i=0
while [ "$i" -lt 150 ] && gui_alive; do
    /bin/sleep 0.2
    i=$((i + 1))
done
if gui_alive; then
    if [ -n "$GUI_PIDS" ]; then
        for p in $GUI_PIDS; do
            /bin/kill -TERM "$p" 2>/dev/null || true
        done
    else
        /usr/bin/pkill -TERM -f "$TARGET/Contents/MacOS/" >/dev/null 2>&1 || true
    fi
    /bin/sleep 1
fi

# 等后端旧进程退出（它会在广播 restarting 后稍作停留再退出）。
if [ -n "$OLD_PID" ]; then
    i=0
    while [ "$i" -lt 150 ] && pid_alive "$OLD_PID"; do
        /bin/sleep 0.2
        i=$((i + 1))
    done
fi

if [ -n "$BACKUP" ]; then
    /bin/rm -rf "$BACKUP" >/dev/null 2>&1 || true
fi
/bin/sleep 1
if __OPEN_CMD__ "$TARGET" >/dev/null 2>&1; then
    write_result success "已更新到 $VERSION"
else
    write_result relaunch_failed "已替换应用到 $TARGET，但自动重新打开失败，请手动打开"
fi

/bin/rm -rf "$WORK" >/dev/null 2>&1 || true
"""
    replacements = {
        "__TARGET__": shlex.quote(str(target)),
        "__BACKUP__": shlex.quote(str(backup)),
        "__WORK__": shlex.quote(str(work_dir)),
        "__OLD_PID__": shlex.quote(str(daemon_pid) if daemon_pid else ""),
        "__GUI_PIDS__": " ".join(str(p) for p in (gui_pids or [])),
        "__VERSION__": shlex.quote(str(version or "")),
        "__RESULT__": shlex.quote(str(result_path) if result_path else ""),
        "__OPEN_CMD__": open_command,
    }
    script = template
    for key, value in replacements.items():
        script = script.replace(key, value)
    return script


def _spawn_macos_relaunch(script_path: Path) -> bool:
    try:
        subprocess.Popen(
            ["/bin/sh", str(script_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        return False
    return True


def _relaunch_macos_after_exit(bundle: Path) -> None:
    """兜底：看门狗没能派生时，等几秒再启动（旧行为）。"""
    script = f"sleep 3; /usr/bin/open -n {shlex.quote(str(bundle))}"
    subprocess.Popen(
        ["/bin/sh", "-c", script],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _parse_windows_exe_from_command(command: str) -> Path | None:
    """从 URL scheme 注册的 ``"C:\\...\\SuperDownloadManager.exe" "%1"`` 取 exe。"""
    text = (command or "").strip()
    if not text:
        return None
    if text.startswith('"'):
        end = text.find('"', 1)
        raw = text[1:end] if end != -1 else text[1:]
    else:
        raw = text.split(" ", 1)[0]
    path = Path(raw)
    return path if path.is_file() else None


def _windows_update_target() -> Path | None:
    """Windows 打包版要替换的是 GUI 的 exe，不是 daemon 的 sdmd.exe。

    daemon 与 GUI 是两个进程，daemon 的 ``sys.executable`` 指向运行时目录里的
    ``sdmd.exe``；把更新包里的 GUI exe 复制过去会把 daemon 弄坏。先找正在
    运行的 SuperDownloadManager.exe，找不到再读注册表里 URL scheme 登记的
    路径；两者都没有就报错，留给用户手动替换。
    """
    if getattr(sys, "frozen", False):
        own = Path(sys.executable)
        if own.name.lower() == "superdownloadmanager.exe":
            return own
    if sys.platform != "win32":
        return None
    try:
        import psutil

        for proc in psutil.process_iter(["pid", "name", "exe"]):
            if proc.info.get("pid") == os.getpid():
                continue
            if (proc.info.get("name") or "").lower() == "superdownloadmanager.exe":
                exe = proc.info.get("exe")
                if exe and Path(exe).is_file():
                    return Path(exe)
    except Exception:
        pass
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Classes\superdownloadmanager\shell\open\command",
        ) as key:
            command = str(winreg.QueryValueEx(key, "")[0])
        found = _parse_windows_exe_from_command(command)
        if found is not None:
            return found
    except Exception:
        pass
    return None


def apply_update(
    zip_path: Path,
    *,
    platform: str | None = None,
    app_path: Path | None = None,
    relaunch: bool = True,
    wait_pid: int | None = None,
    result_path: Path | None = None,
    version: str | None = None,
    open_command: str = "/usr/bin/open -n",
) -> Path:
    """把下载好的更新包装上去。返回被替换的路径（.app 或 .exe）。

    macOS 上替换完成后派生一个退出看门狗脚本：它等旧 GUI 和后端进程退出，
    再删掉 .old 备份并重新打开新版本。macOS 允许重命名正在运行的 .app，
    但旧进程没退出时删掉整个旧包、或立刻开新实例，都会让旧窗口卡在
    「正在安装更新」，所以备份要留到旧进程全退出为止。
    """
    platform = platform or current_platform()
    zip_path = Path(zip_path)
    if platform == "macos":
        bundle = Path(app_path) if app_path else _current_macos_bundle()
        if bundle is None or not bundle.exists():
            raise UpdateError("找不到当前的应用包，只能在打包后的应用里自动更新")
        target_info = _read_bundle_info(bundle)
        extract_dir = zip_path.parent / "extracted"
        shutil.rmtree(extract_dir, ignore_errors=True)
        _extract_zip(zip_path, extract_dir)
        new_app = extract_dir / bundle.name
        if not new_app.is_dir():
            candidates = [p for p in extract_dir.iterdir() if p.suffix == ".app"]
            if not candidates:
                raise UpdateError("更新包里没有 .app")
            new_app = candidates[0]
        if version is not None:
            new_info = _read_bundle_info(new_app)
            if not new_info:
                raise UpdateError("更新包里缺少 Info.plist，拒绝安装")
            new_id = str(new_info.get("CFBundleIdentifier") or "")
            target_id = str(target_info.get("CFBundleIdentifier") or "")
            if new_id and target_id and new_id != target_id:
                raise UpdateError("更新包的应用标识与当前应用不一致，拒绝安装")
            new_version = str(new_info.get("CFBundleShortVersionString") or "")
            if new_version != version:
                raise UpdateError(
                    f"更新包版本号不对：期望 {version}，实际 {new_version or '未知'}"
                )
        if not os.access(str(bundle.parent), os.W_OK):
            raise UpdateError(f"没有写入权限，请手动把更新包替换到 {bundle}")
        gui_pids = _macos_gui_pids(bundle) if relaunch else []
        backup = bundle.with_name(bundle.name + ".old")
        shutil.rmtree(backup, ignore_errors=True)
        try:
            os.replace(bundle, backup)
        except OSError as err:
            raise UpdateError(f"无法替换应用（没有写入权限？）：{err}") from err
        try:
            shutil.move(str(new_app), str(bundle))
        except OSError as err:
            try:
                os.replace(backup, bundle)
            except OSError:
                pass
            raise UpdateError(f"替换应用失败：{err}") from err
        if relaunch:
            if result_path is not None:
                result_path = Path(result_path)
                try:
                    result_path.parent.mkdir(parents=True, exist_ok=True)
                    result_path.unlink()
                except OSError:
                    pass
            script_path = zip_path.parent / "relaunch.sh"
            script = build_macos_relaunch_script(
                bundle,
                backup,
                zip_path.parent,
                daemon_pid=wait_pid,
                gui_pids=gui_pids,
                result_path=result_path,
                version=version,
                open_command=open_command,
            )
            try:
                script_path.write_text(script, encoding="utf-8")
                os.chmod(script_path, 0o700)
            except OSError:
                _relaunch_macos_after_exit(bundle)
                shutil.rmtree(backup, ignore_errors=True)
                return bundle
            if not _spawn_macos_relaunch(script_path):
                _relaunch_macos_after_exit(bundle)
                shutil.rmtree(backup, ignore_errors=True)
            return bundle
        shutil.rmtree(backup, ignore_errors=True)
        return bundle

    if platform == "windows":
        if app_path is not None:
            exe = Path(app_path)
        else:
            exe = _windows_update_target()
        if exe is None or not exe.exists():
            raise UpdateError("找不到界面程序 SuperDownloadManager.exe，请手动替换更新包")
        extract_dir = zip_path.parent / "extracted"
        shutil.rmtree(extract_dir, ignore_errors=True)
        try:
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(extract_dir)
        except (OSError, zipfile.BadZipFile) as err:
            raise UpdateError(f"解压更新包失败：{err}") from err
        new_exe = extract_dir / exe.name
        if not new_exe.exists():
            candidates = list(extract_dir.rglob("*.exe"))
            if not candidates:
                raise UpdateError("更新包里没有 exe")
            new_exe = candidates[0]
        script = zip_path.parent / "sdm-update.bat"
        script.write_text(
            build_windows_update_script(new_exe, exe), encoding="utf-8"
        )
        if relaunch:
            flags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
            subprocess.Popen(
                ["cmd", "/c", str(script)],
                creationflags=flags,
                close_fds=True,
            )
        return exe

    raise UpdateError(f"当前平台（{platform}）不支持自动更新")
