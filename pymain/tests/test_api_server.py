"""后端 API 与 CLI 的端到端测试：真起一个后端，真走 HTTP。"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from sdm.api.client import APIClient, APIClientError
from sdm.api.server import APIHTTPServer
from sdm.api.service import API_METHODS, ServiceBridge
from sdm.engine.download_engine import DownloadEngine


@pytest.fixture()
def backend(tmp_path: Path):
    engine = DownloadEngine()
    svc = ServiceBridge(engine)
    svc.bootstrap()
    server = APIHTTPServer(svc, port=0)
    server.start()
    try:
        yield server, svc
    finally:
        server.stop()
        try:
            engine.shutdown()
        except Exception:
            pass


def test_health_needs_no_auth(backend) -> None:
    server, _ = backend
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    conn.request("GET", "/api/health")
    resp = conn.getresponse()
    body = json.loads(resp.read())
    assert resp.status == 200
    assert body["ok"] is True and body["api"] == 1
    assert body["version"]


def test_call_requires_bearer_token(backend) -> None:
    server, _ = backend
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    conn.request("POST", "/api/call", body=json.dumps({"method": "get_settings"}))
    resp = conn.getresponse()
    assert resp.status == 401


def test_unknown_method_is_an_error(backend) -> None:
    server, _ = backend
    client = APIClient(base_url=server.base_url, token=server.token)
    with pytest.raises(APIClientError) as excinfo:
        client.call("definitely_not_a_method")
    assert "unknown method" in str(excinfo.value)


def test_api_methods_all_exist_on_bridge(backend) -> None:
    _, svc = backend
    for name in API_METHODS:
        assert callable(getattr(svc, name, None)), name


def test_translations_locale_override(backend) -> None:
    server, _ = backend
    client = APIClient(base_url=server.base_url, token=server.token)
    zh = client.call("get_translations", ["zh-Hans"])
    en = client.call("get_translations", ["en"])
    assert zh["locale"] == "zh-Hans"
    assert "settingsLanguage" in zh["translations"]
    assert zh["translations"]["settingsLanguage"] != en["translations"]["settingsLanguage"]
    schema = client.call("get_settings_schema")
    ids = [section["id"] for section in schema["sections"]]
    assert "categories" in ids and "general" in ids


def test_cli_end_to_end(tmp_path: Path, monkeypatch, capsys) -> None:
    """起后端 + 本地 HTTP 下载，跑 CLI 的 add/list/pause/resume/remove。"""
    from http.server import HTTPServer, SimpleHTTPRequestHandler

    serve_dir = tmp_path / "serve"
    serve_dir.mkdir()
    payload = serve_dir / "hello.bin"
    payload.write_bytes(os.urandom(64 * 1024))

    class _Quiet(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(serve_dir), **kw)

        def log_message(self, *a):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), _Quiet)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    from sdm.cli import sdmdm

    engine = DownloadEngine()
    svc = ServiceBridge(engine)
    svc.bootstrap()
    server = APIHTTPServer(svc, port=0)
    server.start()
    try:
        monkeypatch.setattr(sdmdm, "APIClient", lambda: APIClient(base_url=server.base_url, token=server.token))
        url = f"http://127.0.0.1:{port}/hello.bin"
        code = sdmdm.run(["add", url, "--json"])
        assert code == 0
        out = capsys.readouterr().out
        added = json.loads(out)
        task_id = added["task_id"]
        assert task_id

        code = sdmdm.run(["list", "--json"])
        assert code == 0
        tasks = json.loads(capsys.readouterr().out)
        assert any(t["id"] == task_id for t in tasks)

        code = sdmdm.run(["pause", task_id, "--json"])
        assert code == 0
        capsys.readouterr()

        # 短前缀也能定位任务
        code = sdmdm.run(["cancel", task_id[:6], "--json"])
        assert code == 0
        capsys.readouterr()

        code = sdmdm.run(["remove", task_id, "--json"])
        assert code == 0
        capsys.readouterr()
    finally:
        server.stop()
        httpd.shutdown()
        try:
            engine.shutdown()
        except Exception:
            pass


def test_cli_settings_set_roundtrip(tmp_path: Path, monkeypatch, capsys) -> None:
    from sdm.cli import sdmdm

    engine = DownloadEngine()
    svc = ServiceBridge(engine)
    svc.bootstrap()
    server = APIHTTPServer(svc, port=0)
    server.start()
    try:
        monkeypatch.setattr(
            sdmdm, "APIClient", lambda: APIClient(base_url=server.base_url, token=server.token)
        )
        capsys.readouterr()
        assert sdmdm.run(["settings", "set", "max_concurrent_tasks", "3"]) == 0
        capsys.readouterr()
        assert sdmdm.run(["settings", "get", "max_concurrent_tasks", "--json"]) == 0
        assert json.loads(capsys.readouterr().out) == 3
        assert sdmdm.run(["settings", "set", "no_such_key", "1"]) == 1
        capsys.readouterr()
    finally:
        server.stop()
        try:
            engine.shutdown()
        except Exception:
            pass
