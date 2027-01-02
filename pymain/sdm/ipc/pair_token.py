"""油猴脚本的配对 token 存取与校验。

token 是油猴脚本访问回环 dispatch 服务的凭据（`POST /add` 与
`GET /userscript.user.js`）。它同时写两份：设置文件的
`browser_pair_token` 键和 `config_dir()/browser_pair_token` 存档——
设置文件优先，存档兜底，避免 GUI 用启动时的旧内存副本把镜像抹掉。

键名、文件名沿用 `browser_pair_token`，和 `settings.Settings`
里的字段保持一致；旧版本装过扩展的用户升级后 token 不会丢。
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Any

from .. import paths
from ..logging_setup import CAT_IPC, get_logger

log = get_logger()

#: 配对 token 在设置文件里的键名。
PAIR_TOKEN_KEY = "browser_pair_token"

#: 配对 token 的独立存档文件名。
PAIR_TOKEN_FILENAME = "browser_pair_token"


def token_path() -> Path:
    """token 存档路径。"""
    return paths.config_dir() / PAIR_TOKEN_FILENAME


def _read_settings_json() -> dict[str, Any]:
    """读设置文件的原始 JSON。读不了就当空字典。"""
    try:
        raw = paths.settings_path().read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_settings_token(token: str) -> None:
    """把 token 镜像到设置文件的 `browser_pair_token` 键。

    **只改这一个键**，别的键原样写回。写失败就算了，token 已经在
    自己的文件里。
    """
    path = paths.settings_path()
    data = _read_settings_json()
    if data.get(PAIR_TOKEN_KEY) == token:
        return
    data[PAIR_TOKEN_KEY] = token
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError as err:
        log.warning(CAT_IPC, f"配对 token 写设置文件失败（不影响配对）: {err}")


def _write_token_file(token: str) -> None:
    """写 token 存档。权限 0600。"""
    path = token_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(token, encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(path)
        os.chmod(path, 0o600)
    except OSError as err:
        log.error(CAT_IPC, f"配对 token 落盘失败: {err}")


def load_pair_token() -> str:
    """读当前配对 token。没有就返回空串。

    顺序：**设置文件优先，token 存档兜底**。设置文件优先是因为
    GUI 可能会重置配对（写一个新 token 进设置文件），那次重置必须
    真的生效；存档兜底是为了扛住 GUI 用启动时的旧内存副本保存设置、
    把镜像抹掉的情况。
    """
    settings_token = _read_settings_json().get(PAIR_TOKEN_KEY)
    if isinstance(settings_token, str) and settings_token:
        return settings_token
    try:
        stored = token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return stored


def ensure_pair_token() -> str:
    """拿配对 token，没有就生成一个。

    32 字节随机（`secrets.token_urlsafe`）——长期凭据，不用 `random`。
    """
    token = load_pair_token()
    if not token:
        token = secrets.token_urlsafe(32)
        _write_token_file(token)
        log.info(CAT_IPC, "已生成新的浏览器配对 token")
    else:
        _write_token_file(token)
    _write_settings_token(token)
    return token


def reset_pair_token() -> str:
    """**作废当前 token，换一个新的。** 两边都写。"""
    token = secrets.token_urlsafe(32)
    _write_token_file(token)
    _write_settings_token(token)
    log.info(CAT_IPC, "已重置浏览器配对 token")
    return token


def verify_pair_token(token: Any) -> bool:
    """校验 token（常数时间比较）。"""
    if not isinstance(token, str) or not token:
        return False
    expected = load_pair_token()
    if not expected:
        return False
    return hmac.compare_digest(expected, token)
