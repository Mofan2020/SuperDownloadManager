"""油猴脚本：定位、读取、令牌注入。

脚本随应用分发：源码运行时在仓库根的
`Extensions/userscript/sdm-capture.user.js`，打包后在
`Resources/extensions/userscript/sdm-capture.user.js`（macOS）或
`sys._MEIPASS/extensions/userscript/sdm-capture.user.js`（Windows
onefile）。dispatch 服务通过 `/userscript.user.js` 把它提供给
Tampermonkey 做自动更新——返回的脚本不带 token 时是原始文件，
带正确 token 时把 `__SDM_PAIR_TOKEN__` 替换成当前 token。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ..logging_setup import CAT_IPC, get_logger

log = get_logger()

USERSCRIPT_FILENAME = "sdm-capture.user.js"
USERSCRIPT_TOKEN_PLACEHOLDER = "__SDM_PAIR_TOKEN__"
BUNDLE_EXTENSIONS_DIRNAME = "extensions"


def _candidates() -> list[Path]:
    """脚本的候选路径，按优先级排。"""
    if getattr(sys, "frozen", False):
        found: list[Path] = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            found.append(
                Path(meipass) / BUNDLE_EXTENSIONS_DIRNAME / "userscript" / USERSCRIPT_FILENAME
            )
        exe = Path(sys.executable).resolve()
        found.append(
            exe.parent.parent
            / "Resources"
            / BUNDLE_EXTENSIONS_DIRNAME
            / "userscript"
            / USERSCRIPT_FILENAME
        )
        for ancestor in exe.parents:
            found.append(
                ancestor
                / "Resources"
                / BUNDLE_EXTENSIONS_DIRNAME
                / "userscript"
                / USERSCRIPT_FILENAME
            )
        return found
    return [
        Path(__file__).resolve().parents[3] / "Extensions" / "userscript" / USERSCRIPT_FILENAME
    ]


def userscript_path() -> Path | None:
    """当前运行环境下脚本文件的位置。找不到返回 None。"""
    for candidate in _candidates():
        if candidate.is_file():
            return candidate
    return None


def read_userscript_source() -> str | None:
    """读脚本原文（未注入 token）。找不到或读不了返回 None。"""
    path = userscript_path()
    if path is None:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError as err:
        log.warning(CAT_IPC, f"读取油猴脚本失败: {err}")
        return None


def inject_pair_token(script: str, token: str) -> str:
    """把脚本里的占位符换成真 token。

    先替换带引号的常量声明（用 JSON 转义），再替换其余裸出现的位置
    （`@updateURL` / `@downloadURL` 的 `?token=__SDM_PAIR_TOKEN__`）。
    token 为空时原样返回，脚本里留着占位符，用户在油猴菜单里填。
    """
    if not token:
        return script
    literal = '"' + USERSCRIPT_TOKEN_PLACEHOLDER + '"'
    replaced = script.replace(literal, json.dumps(token))
    return replaced.replace(USERSCRIPT_TOKEN_PLACEHOLDER, token)
