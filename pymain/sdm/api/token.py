"""本机 API token：读写 `api.token`（0600）。

后端启动时生成/读取它，客户端从同一个文件读。token 只经本机回环
网络传输，凭据本身不进日志、不进界面。
"""

from __future__ import annotations

import os
import secrets
import time

from .. import paths

#: token 至少这么长才当成有效。64 个 URL 安全字符远大于这个数。
_MIN_TOKEN_LEN = 32


def read_api_token() -> str:
    """读已有 token；文件不存在或读不出来返回空串。"""
    try:
        token = paths.api_token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return token if len(token) >= _MIN_TOKEN_LEN else ""


def ensure_api_token() -> str:
    """返回可用的 token，没有就创建一个。

    用 O_CREAT|O_EXCL 直接创建目标文件：两个进程同时调用时只有一个
    能创建成功，另一个读到它写下的值，不会各自生成一份不一样的。
    另一个进程可能正写到一半——读到空就重试一小会儿。
    """
    existing = read_api_token()
    if existing:
        return existing

    path = paths.api_token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # 别人刚创建，等它写完再读。
        for _ in range(50):
            token = read_api_token()
            if token:
                return token
            time.sleep(0.02)
        # 文件存在但是空的/坏的：重写它。
        token = secrets.token_urlsafe(32)
        tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
        tmp.write_text(token, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        return token
    except OSError:
        # 目录权限之类的问题：退回临时文件写法。
        token = secrets.token_urlsafe(32)
        tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
        tmp.write_text(token, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        return token

    token = secrets.token_urlsafe(32)
    try:
        os.write(fd, token.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token
