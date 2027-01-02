"""油猴脚本：配对令牌、dispatch 服务端点与脚本导出。"""

from __future__ import annotations

import json
import re
import socket
from pathlib import Path

import pytest

from sdm import paths
from sdm.ipc import dispatch_server as dispatch_mod
from sdm.ipc import pair_token, userscript

ROOT = Path(__file__).resolve().parents[2]
USERSCRIPT_FILE = ROOT / "Extensions" / "userscript" / "sdm-capture.user.js"


@pytest.fixture
def token_store(tmp_path, monkeypatch):
    """把 token 存档和设置文件都指到临时目录。"""
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(paths, "config_dir", lambda: config_dir)
    monkeypatch.setattr(paths, "settings_path", lambda: config_dir / "settings.json")
    return config_dir


# -- 配对令牌 -------------------------------------------------------


def test_ensure_pair_token_generates_and_persists(token_store):
    first = pair_token.ensure_pair_token()
    assert first and len(first) >= 32
    assert pair_token.ensure_pair_token() == first
    assert (token_store / pair_token.PAIR_TOKEN_FILENAME).read_text(encoding="utf-8").strip() == first


def test_pair_token_is_mirrored_into_settings(token_store):
    token = pair_token.ensure_pair_token()
    settings = json.loads((token_store / "settings.json").read_text(encoding="utf-8"))
    assert settings[pair_token.PAIR_TOKEN_KEY] == token


def test_pair_token_mirror_keeps_other_settings_keys(token_store):
    settings_path = token_store / "settings.json"
    settings_path.write_text(json.dumps({"locale": "zh-CN"}), encoding="utf-8")
    pair_token.ensure_pair_token()
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings["locale"] == "zh-CN"
    assert settings[pair_token.PAIR_TOKEN_KEY]


def test_verify_pair_token(token_store):
    token = pair_token.ensure_pair_token()
    assert pair_token.verify_pair_token(token) is True
    assert pair_token.verify_pair_token(token + "x") is False
    assert pair_token.verify_pair_token("") is False
    assert pair_token.verify_pair_token(None) is False


def test_verify_pair_token_rejects_when_no_token_configured(token_store):
    assert pair_token.verify_pair_token("whatever") is False


def test_reset_pair_token_invalidates_the_old_one(token_store):
    old = pair_token.ensure_pair_token()
    new = pair_token.reset_pair_token()
    assert new != old
    assert pair_token.load_pair_token() == new
    assert pair_token.verify_pair_token(new) is True
    assert pair_token.verify_pair_token(old) is False


def test_reset_pair_token_writes_both_places(token_store):
    new = pair_token.reset_pair_token()
    assert pair_token.token_path().read_text(encoding="utf-8").strip() == new
    settings = json.loads(paths.settings_path().read_text(encoding="utf-8"))
    assert settings[pair_token.PAIR_TOKEN_KEY] == new


# -- 脚本元数据与令牌注入 --------------------------------------------


def test_userscript_file_has_auto_update_metadata():
    text = USERSCRIPT_FILE.read_text(encoding="utf-8")
    ver_match = re.search(r"^// @version\s+(\S+)", text, re.M)
    assert ver_match is not None
    from sdm.version import __version__

    assert ver_match.group(1) == __version__, "@version 要跟 version.py 一致"
    for key in ("@updateURL", "@downloadURL"):
        line = re.search(rf"^// {key}\s+(\S+)", text, re.M)
        assert line is not None, f"脚本缺少 {key}"
        assert line.group(1) == (
            "http://127.0.0.1:7955/userscript.user.js?token=__SDM_PAIR_TOKEN__"
        ), f"{key} 指向本机 dispatch 服务的脚本端点"


def test_inject_pair_token_replaces_const_and_update_url():
    source = USERSCRIPT_FILE.read_text(encoding="utf-8")
    out = userscript.inject_pair_token(source, "tok-abc")
    assert 'const SDM_PAIR_TOKEN = "tok-abc";' in out
    assert "userscript.user.js?token=tok-abc" in out
    assert '"__SDM_PAIR_TOKEN__"' not in out
    assert 'const LOOKUP_PLACEHOLDER = "__SDM_" + "PAIR_TOKEN__";' in out


def test_read_userscript_source_from_repo():
    source = userscript.read_userscript_source()
    assert source is not None
    assert "@name" in source
    assert userscript.userscript_path() == USERSCRIPT_FILE


# -- dispatch 服务 --------------------------------------------------


def _raw_request(port: int, request: str) -> tuple[int, str, str]:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(request.encode("utf-8"))
        chunks = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
    raw = b"".join(chunks).decode("utf-8")
    head, _, body = raw.partition("\r\n\r\n")
    status = int(head.split(" ", 2)[1])
    return status, head, body


def _get_raw(port: int, path: str) -> tuple[int, str, str]:
    return _raw_request(port, f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n")


def _post_json(port: int, path: str, body: dict, headers: dict | None = None):
    payload = json.dumps(body).encode("utf-8")
    head = (
        f"POST {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(payload)}\r\n"
    )
    for key, value in (headers or {}).items():
        head += f"{key}: {value}\r\n"
    head += "\r\n"
    status, _h, body_text = _raw_request(port, head + payload.decode("utf-8"))
    return status, json.loads(body_text)


@pytest.fixture
def dispatch_server():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()

    received: list[dispatch_mod.AddRequest] = []

    def on_add(request: dispatch_mod.AddRequest) -> dict:
        received.append(request)
        return {"task_id": "task-1"}

    server = dispatch_mod.DispatchServer(
        port=port,
        on_add_full=on_add,
        token_provider=lambda: "test-token",
    )
    server.start()
    try:
        yield port, received
    finally:
        server.stop()


def test_ping_stays_open(dispatch_server):
    port, _ = dispatch_server
    status, _head, body = _get_raw(port, "/ping")
    assert status == 200
    assert json.loads(body)["ok"] is True


def test_add_without_token_is_rejected(dispatch_server):
    port, received = dispatch_server
    status, body = _post_json(port, "/add", {"url": "https://example.com/a.zip"})
    assert status == 401
    assert body["error"] == "unauthorized"
    assert received == []


def test_add_with_wrong_token_is_rejected(dispatch_server):
    port, received = dispatch_server
    status, body = _post_json(
        port, "/add", {"url": "https://example.com/a.zip"}, {"X-SDM-Token": "nope"}
    )
    assert status == 401
    assert body["error"] == "unauthorized"
    assert received == []


def test_add_with_token_accepts_post_body(dispatch_server):
    port, received = dispatch_server
    status, body = _post_json(
        port,
        "/add",
        {
            "url": "https://example.com/a.zip",
            "filename": "a.zip",
            "referer": "https://example.com/page",
            "cookie": "sid=1",
            "user_agent": "UA/1.0",
        },
        {"X-SDM-Token": "test-token"},
    )
    assert status == 200
    assert body["ok"] is True
    assert body["result"]["task_id"] == "task-1"
    assert len(received) == 1
    request = received[0]
    assert request.url == "https://example.com/a.zip"
    assert request.filename == "a.zip"
    assert request.referer == "https://example.com/page"
    assert request.cookie == "sid=1"
    assert request.user_agent == "UA/1.0"


def test_add_accepts_token_in_query(dispatch_server):
    port, received = dispatch_server
    status, _head, _body = _get_raw(
        port, "/add?token=test-token&url=https%3A%2F%2Fexample.com%2Fa.zip"
    )
    assert status == 200
    assert len(received) == 1


@pytest.mark.parametrize("url", ["blob:https://example.com/abc", "data:text/plain;base64,aGk="])
def test_add_rejects_unsupported_scheme_with_distinct_error(dispatch_server, url):
    port, received = dispatch_server
    status, body = _post_json(
        port, "/add", {"url": url}, {"X-SDM-Token": "test-token"}
    )
    assert status == 400
    assert body["error"] == "unsupported_scheme"
    assert received == []


def test_add_keeps_cors_header(dispatch_server):
    port, _ = dispatch_server
    _status, head, _body = _get_raw(port, "/ping")
    assert "Access-Control-Allow-Origin: *" in head


def test_legacy_on_add_callback_still_works():
    seen: list[tuple] = []
    server = dispatch_mod.DispatchServer(
        port=0,
        on_add=lambda url, filename, referer: seen.append((url, filename, referer)),
        token_provider=lambda: "test-token",
    )
    request = dispatch_mod.AddRequest(url="https://example.com/a.zip", filename="a.zip")
    server._dispatch(request)
    assert seen == [("https://example.com/a.zip", "a.zip", None)]


def test_userscript_endpoint_serves_raw_script_without_token(dispatch_server):
    port, _ = dispatch_server
    status, head, body = _get_raw(port, "/userscript.user.js")
    assert status == 200
    assert "text/javascript" in head
    assert "token=__SDM_PAIR_TOKEN__" in body
    assert "test-token" not in body, "不带 token 的请求不能拿到配对令牌"


def test_userscript_endpoint_injects_token_when_valid(dispatch_server):
    port, _ = dispatch_server
    status, _head, body = _get_raw(port, "/userscript.user.js?token=test-token")
    assert status == 200
    assert 'const SDM_PAIR_TOKEN = "test-token";' in body
    assert "userscript.user.js?token=test-token" in body


def test_userscript_endpoint_rejects_wrong_token(dispatch_server):
    port, _ = dispatch_server
    status, _head, _body = _get_raw(port, "/userscript.user.js?token=wrong")
    assert status == 401


def test_userscript_endpoint_accepts_placeholder_token_as_anonymous(dispatch_server):
    port, _ = dispatch_server
    status, _head, body = _get_raw(port, "/userscript.user.js?token=__SDM_PAIR_TOKEN__")
    assert status == 200
    assert "token=__SDM_PAIR_TOKEN__" in body


# -- 服务层与前端 ---------------------------------------------------


def test_get_userscript_info_injects_token_and_reports_path(token_store):
    from sdm.api.service import ServiceBridge

    token = pair_token.ensure_pair_token()
    svc = ServiceBridge.__new__(ServiceBridge)
    info = svc.get_userscript_info()
    assert info["ok"] is True
    assert info["available"] is True
    assert info["token"] == token
    assert info["script"].startswith("// ==UserScript==")
    assert f'const SDM_PAIR_TOKEN = "{token}";' in info["script"]
    assert info["filename"] == "sdm-capture.user.js"


def test_save_userscript_writes_injected_file(token_store, tmp_path):
    from sdm.api.service import ServiceBridge

    token = pair_token.ensure_pair_token()
    svc = ServiceBridge.__new__(ServiceBridge)
    result = svc.save_userscript(str(tmp_path / "out"))
    assert result["ok"] is True
    written = Path(result["path"])
    assert written.is_file()
    assert f'const SDM_PAIR_TOKEN = "{token}";' in written.read_text(encoding="utf-8")


def test_frontend_and_bridge_agree_on_the_method_names():
    from sdm.api.service import API_METHODS, ServiceBridge
    from sdm.gui.bridge import GuiBridge

    app_js = (ROOT / "pymain" / "sdm" / "gui" / "assets" / "app.js").read_text(encoding="utf-8")
    for name in ("get_userscript_info", "reset_pair_token", "save_userscript"):
        called = f"api()?.{name}(" in app_js or f"api()?.{name}?.(" in app_js
        assert called, f"前端没调 {name}"
        assert hasattr(ServiceBridge, name) or hasattr(GuiBridge, name), f"桥接层没有 {name}"
        if hasattr(GuiBridge, name):
            assert name in API_METHODS


def test_removed_extension_methods_are_gone():
    from sdm.api.service import API_METHODS
    from sdm.gui.bridge import GuiBridge

    for name in (
        "get_browser_capture_info",
        "install_browser_extension",
        "open_browser_extension_folder",
        "open_browser_extensions_page",
    ):
        assert name not in API_METHODS
        assert not hasattr(GuiBridge, name)


def test_settings_section_is_rendered():
    app_js = (ROOT / "pymain" / "sdm" / "gui" / "assets" / "app.js").read_text(encoding="utf-8")
    assert "renderUserscriptSection()" in app_js
    assert "settingsUserscript" in app_js
    assert "get_browser_capture_info" not in app_js
