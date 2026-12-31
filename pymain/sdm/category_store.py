"""下载分类的持久化与增删改。

默认七个分类（video / music / pictures / archives / documents / software /
other）是内置定义，但用户可以改名称、文件夹名和扩展名；也可以添加自定义
分类、删除分类（`other` 是未匹配文件的兜底分类，不能删除）或恢复默认。

存储位置：`config_dir()/categories.json`。文件不存在时返回默认分类，不
主动写盘。分类 id 一旦创建就不可变：任务、历史与下载目录都按 id 关联。
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import paths

#: 扩展名允许的字符：字母数字开头，后面可跟字母数字、加号、下划线、连字符。
_EXT_RE = re.compile(r"^[a-z0-9][a-z0-9+_-]*$")
#: 文件夹名里不允许的字符（两个平台的非法字符都挡住）。
_FOLDER_BAD = set('/\\:*?"<>|')
_BUILTIN_IDS = (
    "video",
    "music",
    "pictures",
    "archives",
    "documents",
    "software",
    "other",
)
_FALLBACK_ID = "other"

#: 每次写盘递增，供 `engine.categories` 的内存缓存失效。
_REVISION = 0
_REVISION_LOCK = threading.Lock()


def revision() -> int:
    with _REVISION_LOCK:
        return _REVISION


@dataclass
class CategoryDef:
    id: str
    name: str
    folder: str
    extensions: list[str] = field(default_factory=list)
    builtin: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "folder": self.folder,
            "extensions": list(self.extensions),
            "builtin": self.builtin,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CategoryDef:
        exts = data.get("extensions")
        if not isinstance(exts, list):
            exts = []
        clean = []
        for item in exts:
            value = str(item).strip().lower().lstrip(".")
            if value and value not in clean:
                clean.append(value)
        cid = str(data.get("id") or "").strip().lower()
        return cls(
            id=cid,
            name=str(data.get("name") or cid or ""),
            folder=str(data.get("folder") or cid or "Other"),
            extensions=clean,
            builtin=bool(data.get("builtin", cid in _BUILTIN_IDS)),
        )


DEFAULT_SPECS: tuple[dict[str, Any], ...] = (
    {
        "id": "video",
        "name": "视频",
        "folder": "Video",
        "extensions": ["mp4", "mov", "mkv", "webm", "avi", "flv", "m4v", "wmv", "ts"],
    },
    {
        "id": "music",
        "name": "音乐",
        "folder": "Music",
        "extensions": ["mp3", "flac", "wav", "aac", "ogg", "m4a", "opus"],
    },
    {
        "id": "pictures",
        "name": "图片",
        "folder": "Pictures",
        "extensions": ["jpg", "jpeg", "png", "gif", "webp", "heic", "svg", "bmp", "tiff"],
    },
    {
        "id": "archives",
        "name": "压缩包",
        "folder": "Archives",
        "extensions": ["zip", "7z", "rar", "tar", "gz", "bz2", "xz", "iso", "tgz", "tbz2", "txz"],
    },
    {
        "id": "documents",
        "name": "文档",
        "folder": "Documents",
        "extensions": [
            "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx",
            "txt", "md", "epub", "mobi", "rtf", "csv",
        ],
    },
    {
        "id": "software",
        "name": "软件",
        "folder": "Software",
        "extensions": ["exe", "msi", "deb", "rpm", "apk", "app", "dmg", "pkg"],
    },
    {
        "id": "other",
        "name": "其他",
        "folder": "Other",
        "extensions": [],
    },
)


def default_categories() -> list[CategoryDef]:
    return [CategoryDef.from_dict({**spec, "builtin": True}) for spec in DEFAULT_SPECS]


def normalize_extensions(raw: Any) -> list[str]:
    """把用户输入（列表或逗号/空白/顿号分隔的字符串）规范成扩展名列表。"""
    if raw is None:
        parts: list[str] = []
    elif isinstance(raw, list | tuple):
        parts = []
        for item in raw:
            parts.extend(re.split(r"[\s,，、;；]+", str(item)))
    else:
        parts = re.split(r"[\s,，、;；]+", str(raw))
    out: list[str] = []
    for part in parts:
        value = part.strip().lower().lstrip(".")
        if not value:
            continue
        if not _EXT_RE.match(value):
            raise ValueError(f"扩展名“{part.strip()}”不合法")
        if value not in out:
            out.append(value)
    return out


def validate_folder(folder: str) -> str:
    value = (folder or "").strip()
    if not value:
        raise ValueError("文件夹名不能为空")
    if len(value) > 60:
        raise ValueError("文件夹名太长")
    if value in (".", "..") or any(ch in _FOLDER_BAD for ch in value):
        raise ValueError("文件夹名不能包含 / \\ : * ? \" < > |")
    return value


class CategoryStore:
    """`categories.json` 的读写。每次操作都读当前路径，方便测试隔离。"""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path or paths.categories_path()

    def load(self) -> list[CategoryDef]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError:
            return default_categories()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return default_categories()
        if not isinstance(data, list) or not data:
            return default_categories()
        out: list[CategoryDef] = []
        seen: set[str] = set()
        for item in data:
            if not isinstance(item, dict):
                continue
            cat = CategoryDef.from_dict(item)
            if not cat.id or not cat.name or not cat.folder or cat.id in seen:
                continue
            cat.extensions = [x for x in cat.extensions if _EXT_RE.match(x)]
            out.append(cat)
            seen.add(cat.id)
        return out or default_categories()

    def _write(self, items: list[CategoryDef]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = [item.to_dict() for item in items]
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        global _REVISION
        with _REVISION_LOCK:
            _REVISION += 1

    def list(self) -> list[CategoryDef]:
        return self.load()

    def list_dicts(self) -> list[dict[str, Any]]:
        return [item.to_dict() for item in self.load()]

    def _check_conflicts(self, items: list[CategoryDef], target_id: str, exts: list[str]) -> None:
        for ext in exts:
            for other in items:
                if other.id == target_id:
                    continue
                if ext in other.extensions:
                    raise ValueError(f"扩展名 .{ext} 已被「{other.name}」使用")

    def upsert(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {"ok": False, "error": "分类参数必须是一个对象"}
        cid = str(payload.get("id") or "").strip().lower()
        name = str(payload.get("name") or "").strip()
        folder = str(payload.get("folder") or "").strip()
        try:
            exts = normalize_extensions(payload.get("extensions"))
            folder = validate_folder(folder)
        except ValueError as err:
            return {"ok": False, "error": str(err)}
        if not name:
            return {"ok": False, "error": "分类名称不能为空"}
        if len(name) > 40:
            return {"ok": False, "error": "分类名称太长"}

        items = self.load()
        target = next((item for item in items if item.id == cid), None) if cid else None
        if cid and target is None:
            return {"ok": False, "error": "分类不存在"}
        try:
            self._check_conflicts(items, cid, exts)
        except ValueError as err:
            return {"ok": False, "error": str(err)}

        if target is not None:
            target.name = name
            target.folder = folder
            target.extensions = exts
            saved = target
        else:
            saved = CategoryDef(
                id=f"custom-{uuid.uuid4().hex[:8]}",
                name=name,
                folder=folder,
                extensions=exts,
                builtin=False,
            )
            # 新分类追加在兜底分类 other 之前，其它顺序保持。
            fallback = next((i for i, item in enumerate(items) if item.id == _FALLBACK_ID), -1)
            if fallback >= 0:
                items.insert(fallback, saved)
            else:
                items.append(saved)
        self._write(items)
        return {"ok": True, "category": saved.to_dict(), "categories": self.list_dicts()}

    def delete(self, cid: str) -> dict[str, Any]:
        value = (cid or "").strip().lower()
        if value == _FALLBACK_ID:
            return {"ok": False, "error": "「其他」是未匹配文件的兜底分类，不能删除"}
        items = self.load()
        if not any(item.id == value for item in items):
            return {"ok": False, "error": "分类不存在"}
        self._write([item for item in items if item.id != value])
        return {"ok": True, "categories": self.list_dicts()}

    def restore_defaults(self) -> dict[str, Any]:
        self._write(default_categories())
        return {"ok": True, "categories": self.list_dicts()}
