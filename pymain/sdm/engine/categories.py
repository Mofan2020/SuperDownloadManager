"""下载分类与 URL 启发式。

分类定义（名称、文件夹、扩展名）可以在设置里修改并持久化到
`config_dir()/categories.json`；默认七个内置分类与早期版本一致。
`category_for_*` 默认返回 `DownloadCategory` 枚举，自定义分类返回
一个带 `.value` / `.folder_name` 的轻量对象，调用方两种都能用。
"""

from __future__ import annotations

import enum
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .. import category_store, paths
from ..category_store import CategoryDef, CategoryStore, default_categories


class DownloadCategory(enum.Enum):
    VIDEO = "video"
    MUSIC = "music"
    PICTURES = "pictures"
    ARCHIVES = "archives"
    DOCUMENTS = "documents"
    SOFTWARE = "software"
    OTHER = "other"

    @property
    def folder_name(self) -> str:
        folder = _folder_for_id(self.value)
        if folder:
            return folder
        return _DEFAULT_FOLDERS[self.value]

    @property
    def icon(self) -> str:
        return {
            DownloadCategory.VIDEO: "video",
            DownloadCategory.MUSIC: "music",
            DownloadCategory.PICTURES: "image",
            DownloadCategory.ARCHIVES: "archive",
            DownloadCategory.DOCUMENTS: "file-text",
            DownloadCategory.SOFTWARE: "package",
            DownloadCategory.OTHER: "help-circle",
        }[self]

    @property
    def tint(self) -> str:
        return {
            DownloadCategory.VIDEO: "#ec4899",
            DownloadCategory.MUSIC: "#a855f7",
            DownloadCategory.PICTURES: "#14b8a6",
            DownloadCategory.ARCHIVES: "#f59e0b",
            DownloadCategory.DOCUMENTS: "#3b82f6",
            DownloadCategory.SOFTWARE: "#6366f1",
            DownloadCategory.OTHER: "#9ca3af",
        }[self]


class DynamicCategory:
    """非内置分类的轻量引用：只需要 `.value` 和 `.folder_name`。"""

    __slots__ = ("folder_name", "value")

    def __init__(self, value: str, folder_name: str) -> None:
        self.value = value
        self.folder_name = folder_name

    @property
    def icon(self) -> str:
        return "folder"

    @property
    def tint(self) -> str:
        return "#64748b"

    def __repr__(self) -> str:
        return f"DynamicCategory({self.value!r}, {self.folder_name!r})"


_BUILTIN_VALUES = frozenset(item.value for item in DownloadCategory)
_DEFAULT_FOLDERS = {
    "video": "Video",
    "music": "Music",
    "pictures": "Pictures",
    "archives": "Archives",
    "documents": "Documents",
    "software": "Software",
    "other": "Other",
}

_cache_lock = threading.Lock()
_cache: dict[str, Any] = {
    "key": None,
    "items": [],
    "by_id": {},
    "ext_map": {},
}


def _cache_key() -> tuple[str, int, int, int, int]:
    path: Path = paths.categories_path()
    try:
        stat = path.stat()
        return (
            str(path),
            stat.st_mtime_ns,
            stat.st_size,
            getattr(stat, "st_ino", 0),
            category_store.revision(),
        )
    except OSError:
        return (str(path), 0, 0, 0, category_store.revision())


def _state() -> dict[str, Any]:
    key = _cache_key()
    with _cache_lock:
        if _cache["key"] == key:
            return _cache
    path = Path(key[0])
    if key[1] == 0 and not path.exists():
        items = default_categories()
    else:
        items = CategoryStore(path).load()
    by_id = {item.id: item for item in items}
    ext_map: dict[str, CategoryDef] = {}
    for item in items:
        for ext in item.extensions:
            ext_map.setdefault(ext, item)
    with _cache_lock:
        _cache["key"] = key
        _cache["items"] = items
        _cache["by_id"] = by_id
        _cache["ext_map"] = ext_map
        return _cache


def _ref_for_item(item: CategoryDef) -> DownloadCategory | DynamicCategory:
    if item.id in _BUILTIN_VALUES:
        return DownloadCategory(item.id)
    return DynamicCategory(item.id, item.folder)


def _folder_for_id(cid: str) -> str | None:
    item = _state()["by_id"].get(cid)
    if item is not None:
        return item.folder
    return None


def active_categories() -> list[CategoryDef]:
    """当前生效的分类定义（按显示顺序）。"""
    return list(_state()["items"])


def active_category_ids() -> list[str]:
    return [item.id for item in _state()["items"]]


def resolve_category_ref(name: str | None) -> DownloadCategory | DynamicCategory | None:
    """把分类 id 或扩展名解析成分类引用；认不出来的返回 None。"""
    value = (name or "").strip().lower()
    if not value:
        return None
    state = _state()
    item = state["by_id"].get(value)
    if item is not None:
        return _ref_for_item(item)
    item = state["ext_map"].get(value.lstrip("."))
    if item is not None:
        return _ref_for_item(item)
    return None


def resolve_category_id(name: str | None) -> str | None:
    """只接受真正的分类 id（不接受扩展名）；未知值返回 None。"""
    value = (name or "").strip().lower()
    if not value:
        return None
    item = _state()["by_id"].get(value)
    return item.id if item is not None else None


def folder_for_id(cid: str, default: str | None = None) -> str:
    item = _state()["by_id"].get((cid or "").strip().lower())
    if item is not None:
        return item.folder
    return default or _DEFAULT_FOLDERS.get(cid, cid or "Other")


def category_for_extension(ext: str) -> DownloadCategory | DynamicCategory | None:
    """按扩展名判断分类。未知扩展名返回 None。"""
    item = _state()["ext_map"].get((ext or "").strip().lower().lstrip("."))
    return _ref_for_item(item) if item is not None else None


def category_for_filename(name: str) -> DownloadCategory | DynamicCategory | None:
    """按**文件名**判断分类（认扩展名）。

    为什么不能只看 URL：CDN 的路径常常没有扩展名
    （`/download/12345`），真正的文件名在 `Content-Disposition` 里。
    探测拿到真实文件名后用它判分类，比猜 URL 准得多。

    判不出来返回 None——调用方决定回退到 URL 猜测还是「其他」。
    """
    if not name:
        return None
    base = name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].strip()
    if "." not in base:
        return None
    ext = base.rsplit(".", 1)[-1]
    if not ext or len(ext) > 12:
        return None
    return category_for_extension(ext)


def _fallback_ref() -> DownloadCategory | DynamicCategory:
    state = _state()
    item = state["by_id"].get("other")
    if item is None:
        items = state["items"]
        item = items[0] if items else None
    if item is not None:
        return _ref_for_item(item)
    return DownloadCategory.OTHER


def category_from_url(url: str) -> DownloadCategory | DynamicCategory:
    """按 URL 路径扩展名判断分类，判不出来归兜底分类。"""
    path = urlparse(url).path
    ext = path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
    cat = category_for_extension(ext)
    return cat or _fallback_ref()


def category_for_download(url: str, filename: str | None = None) -> DownloadCategory | DynamicCategory:
    """综合 URL 和真实文件名判分类。

    **真实文件名优先。** URL 是用户粘进来的地址，可能是无扩展名的
    CDN 路径；服务器给的文件名才是文件真正的类型。
    先看文件名（认扩展名），看不了再退回 URL 猜，最后才兜底分类。
    """
    if filename:
        cat = category_for_filename(filename)
        if cat is not None:
            return cat
    return category_from_url(url)


def is_likely_file_url(url: str) -> bool:
    """判断一个 URL 是不是「几乎肯定是文件」。

    规则刻意保守——宁可漏掉候选，也别每复制一条聊天里的链接
    就弹一次下载确认。扩展名能映射到当前生效的分类才算。
    """
    path = urlparse(url).path
    name = path.rsplit("/", 1)[-1]
    if "." not in name:
        return False
    ext = name.rsplit(".", 1)[-1]
    if not ext or "/" in ext or "?" in ext:
        return False
    return category_for_extension(ext) is not None
