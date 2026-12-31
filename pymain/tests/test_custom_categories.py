"""自定义分类：持久化、校验、缓存失效、bridge API 与油猴令牌注入。"""

from __future__ import annotations

from pathlib import Path

import pytest

from sdm import paths
from sdm.category_store import CategoryStore
from sdm.engine import categories as cats
from sdm.engine.categories import DownloadCategory


@pytest.fixture
def isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CategoryStore:
    monkeypatch.setattr(paths, "categories_path", lambda: tmp_path / "categories.json")
    return CategoryStore()


def test_default_categories_are_seven_builtins(isolated_store: CategoryStore) -> None:
    items = isolated_store.list()
    assert [item.id for item in items] == [
        "video", "music", "pictures", "archives", "documents", "software", "other",
    ]
    assert all(item.builtin for item in items)
    assert DownloadCategory.VIDEO.folder_name == "Video"
    assert cats.category_for_extension("mp4") == DownloadCategory.VIDEO


def test_edit_builtin_changes_folder_and_classification(isolated_store: CategoryStore) -> None:
    # 先确认缓存里是旧映射
    assert cats.category_for_extension("ts") == DownloadCategory.VIDEO
    res = isolated_store.upsert({
        "id": "video",
        "name": "影片",
        "folder": "Movies",
        "extensions": ["mp4", "mkv", "m4v"],
    })
    assert res["ok"] is True
    saved = res["category"]
    assert saved["id"] == "video" and saved["builtin"] is True
    assert saved["folder"] == "Movies"

    assert DownloadCategory.VIDEO.folder_name == "Movies"
    assert cats.category_for_extension("mp4") == DownloadCategory.VIDEO
    assert cats.category_for_extension("ts") is None
    assert cats.category_from_url("https://example.com/a.ts").value == "other"


def test_edit_rejects_extension_conflict(isolated_store: CategoryStore) -> None:
    res = isolated_store.upsert({
        "id": "video",
        "name": "视频",
        "folder": "Video",
        "extensions": ["mp4", "zip"],
    })
    assert res["ok"] is False
    assert "zip" in res["error"] and "压缩包" in res["error"]
    # 失败不写盘
    assert all(item.folder == "Video" for item in isolated_store.load() if item.id == "video")


def test_add_custom_category_and_classify(isolated_store: CategoryStore) -> None:
    res = isolated_store.upsert({
        "name": "电子书",
        "folder": "Ebooks",
        "extensions": "azw3 azw cbr",
    })
    assert res["ok"] is True
    cid = res["category"]["id"]
    assert cid.startswith("custom-") and res["category"]["builtin"] is False
    assert res["category"]["extensions"] == ["azw3", "azw", "cbr"]
    loaded = isolated_store.load()
    assert [i.id for i in loaded][-2:] == [cid, "other"]

    found = cats.category_for_filename("book.azw3")
    assert found is not None and found.value == cid and found.folder_name == "Ebooks"
    assert cats.category_for_download("https://example.com/download/1", "book.azw3").value == cid
    assert cats.resolve_category_id(cid) == cid
    assert cats.resolve_category_id("azw3") is None

    # 新分类的文件夹生效
    assert cats.category_from_url("https://example.com/a.azw").folder_name == "Ebooks"


def test_delete_category_rules_and_restore(isolated_store: CategoryStore) -> None:
    assert isolated_store.delete("other")["ok"] is False
    added = isolated_store.upsert({"name": "设计", "folder": "Design", "extensions": ["psd"]})
    cid = added["category"]["id"]
    isolated_store.upsert({"id": "video", "name": "影片", "folder": "Movies", "extensions": ["mp4"]})

    deleted = isolated_store.delete(cid)
    assert deleted["ok"] is True
    assert cats.category_for_extension("psd") is None
    assert all(item.id != cid for item in isolated_store.load())

    restored = isolated_store.restore_defaults()
    assert restored["ok"] is True
    after = isolated_store.load()
    assert [item.id for item in after][-1] == "other"
    assert len(after) == 7
    assert next(i for i in after if i.id == "video").folder == "Video"
    assert cats.category_for_extension("psd") is None
    assert cats.category_for_extension("mp4") == DownloadCategory.VIDEO


def test_category_validation(isolated_store: CategoryStore) -> None:
    assert isolated_store.upsert({"name": "", "folder": "X", "extensions": []})["ok"] is False
    assert isolated_store.upsert({"name": "X", "folder": "../escape", "extensions": []})["ok"] is False
    assert isolated_store.upsert({"name": "X", "folder": "X", "extensions": "bad/ext"})["ok"] is False
    bad_ext = isolated_store.upsert({"name": "X", "folder": "X", "extensions": "<bad>"})
    assert bad_ext["ok"] is False


def test_bridge_category_api_roundtrip(isolated_store: CategoryStore) -> None:
    from sdm.api.service import API_METHODS
    from sdm.gui.bridge import GuiBridge

    class RecordingBridge(GuiBridge):
        def __init__(self) -> None:
            super().__init__()
            self.events: list[tuple[str, object]] = []

        def _emit_event(self, kind: str, payload: object = None) -> None:
            self.events.append((kind, payload))

    for method in ("get_categories", "save_category", "delete_category", "restore_default_categories"):
        assert method in API_METHODS

    bridge = RecordingBridge()
    assert len(bridge.get_categories()) == 7
    res = bridge.save_category({"name": "电子书", "folder": "Ebooks", "extensions": ["azw3"]})
    assert res["ok"] is True
    cid = res["category"]["id"]
    assert any(kind == "categories_updated" for kind, _ in bridge.events)
    from sdm.gui.bridge import _resolve_category

    assert _resolve_category(cid).folder_name == "Ebooks"
    assert bridge.get_default_dir(cid)["path"].endswith("Ebooks")
    assert bridge.delete_category(cid)["ok"] is True
    assert bridge.restore_default_categories()["ok"] is True
    assert len(bridge.get_categories()) == 7
    # 时间点冲突与不存在 id 都返回 ok=False
    assert bridge.save_category({"id": "nope", "name": "x", "folder": "x", "extensions": []})["ok"] is False
    assert bridge.delete_category("nope")["ok"] is False


def test_userscript_token_injection_keeps_placeholder_check() -> None:
    from sdm.api.service import _inject_userscript_token

    root = Path(__file__).resolve().parents[2]
    script = (root / "Extensions" / "userscript" / "sdm-capture.user.js").read_text(encoding="utf-8")
    out = _inject_userscript_token(script, "tok-abc")
    assert 'const SDM_PAIR_TOKEN = "tok-abc";' in out
    assert '"__SDM_PAIR_TOKEN__"' not in out
    assert 'const LOOKUP_PLACEHOLDER = "__SDM_" + "PAIR_TOKEN__";' in out

    # 还没配过 token 时脚本保持占位符，手工安装后可在顶部填写
    raw = _inject_userscript_token(script, "")
    assert 'const SDM_PAIR_TOKEN = "__SDM_PAIR_TOKEN__";' in raw
