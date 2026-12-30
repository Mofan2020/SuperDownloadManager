"""后端进程的定位与拉起（Python 侧客户端用）。

Windows pywebview 客户端启动时如果后端（sdmd）没在跑，就把它拉起来。
macOS 的 SwiftUI 客户端在 Swift 里做同样的事（读同一个路径约定）。
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .. import paths
from ..logging_setup import CAT_GUI, get_logger
from .client import APIClient

log = get_logger()

#: 拉起后端后最多等多久（秒）——冷启动 Python 进程要几秒。
START_TIMEOUT = 15.0


def backend_command() -> list[str] | None:
    """找到启动后端服务的命令行。找不到返回 None。"""
    override = os.environ.get("SDM_BACKEND_CMD", "").strip()
    if override:
        return shlex.split(override)

    frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        try:
            from ..gui import bootstrap

            if paths.is_windows():
                layout = bootstrap.windows_install_paths()
                for key in ("daemon_exe",):
                    candidate = layout.get(key)
                    if candidate and Path(candidate).is_file():
                        return [str(candidate)]
            resources = bootstrap.bundle_resources()
            if resources is not None:
                exe = resources / "sdmd-daemon" / ("sdmd.exe" if paths.is_windows() else "sdmd")
                if exe.is_file():
                    return [str(exe)]
        except Exception as err:
            log.debug(CAT_GUI, f"定位打包版后端失败: {err}")

    # 源码运行：用它自己的模块入口。包在 pymain/ 下，PYTHONPATH 指向它。
    pymain_root = Path(__file__).resolve().parents[2]
    env_python = os.environ.get("SDM_PYTHON") or sys.executable
    if env_python and Path(env_python).exists():
        return [env_python, "-m", "sdm.daemon.main"]
    if pymain_root.is_dir():
        return [sys.executable, "-m", "sdm.daemon.main"]
    return None


def ensure_backend_running(
    client: APIClient | None = None,
    wait: float = START_TIMEOUT,
    start: bool = True,
) -> dict[str, Any]:
    """确保后端在跑。返回 `{ok, started, health?, pid?, error?}`。"""
    client = client or APIClient()

    def _health() -> dict[str, Any] | None:
        return client.health()

    health = _health()
    if health is not None:
        return {"ok": True, "started": False, "health": health}
    if not start:
        return {"ok": False, "started": False, "error": "后端服务没有运行"}

    cmd = backend_command()
    if not cmd:
        return {"ok": False, "started": False, "error": "找不到后端服务程序"}

    if shutil.which(cmd[0]) is None and not Path(cmd[0]).exists():
        return {"ok": False, "started": False, "error": f"找不到后端服务程序: {cmd[0]}"}
    env = os.environ.copy()
    env["SDM_DAEMON"] = "1"
    env["SDM_API_PORT"] = str(paths.api_port())
    # 让源码模式的后端 import 到 sdm 包。
    pymain_root = str(Path(__file__).resolve().parents[2])
    existing = env.get("PYTHONPATH", "")
    if pymain_root not in existing.split(os.pathsep):
        env["PYTHONPATH"] = pymain_root + (os.pathsep + existing if existing else "")
    env.setdefault("PYTHONIOENCODING", "utf-8")

    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": env,
        "close_fds": True,
    }
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
        kwargs["creationflags"] = creationflags
    else:
        kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except OSError as err:
        return {"ok": False, "started": False, "error": f"后端服务启动失败: {err}"}

    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        health = _health()
        if health is not None:
            return {"ok": True, "started": True, "health": health, "pid": proc.pid}
        if proc.poll() is not None:
            return {"ok": False, "started": False, "error": f"后端服务启动后立即退出（{proc.returncode}）"}
        time.sleep(0.2)
    return {"ok": False, "started": False, "error": "后端服务启动超时", "pid": proc.pid}
