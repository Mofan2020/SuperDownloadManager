"""后端生命周期测试：bootstrap 幂等、终态通知、SSE 首帧快照。"""

from __future__ import annotations

import http.client
import json
import threading
import time
from pathlib import Path

import pytest

from sdm.api.client import APIClient
from sdm.api.server import APIHTTPServer
from sdm.api.service import ServiceBridge
from sdm.engine.download_engine import DownloadEngine


@pytest.fixture()
def backend(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SDM_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("SDM_DOWNLOAD_DIR", str(tmp_path / "dl"))
    engine = DownloadEngine()
    svc = ServiceBridge(engine)
    svc.bootstrap()
    server = APIHTTPServer(svc, port=0)
    server.start()
    try:
        yield server, svc, engine
    finally:
        server.stop()
        try:
            engine.shutdown()
        except Exception:
            pass


def test_bootstrap_is_idempotent(backend, monkeypatch) -> None:
    """第二次 bootstrap 不再把全部设置重推给引擎。"""
    _server, svc, _ = backend

    calls: list[str] = []

    def fake_apply(name, *args):
        calls.append(name)

    monkeypatch.setattr(svc, "_apply_engine_setting", fake_apply)
    monkeypatch.setattr(svc, "start_event_push", lambda: None)
    monkeypatch.setattr(svc, "schedules", type("S", (), {"start": lambda self, cb: None})())

    first = svc.bootstrap()
    assert calls == []  # 已经 bootstrap 过：这次不该推任何设置
    assert first["app"]["name"]
    assert isinstance(first["tasks"], list)

    # 新桥第二次才会真的推
    fresh = ServiceBridge(svc.engine)
    fresh._apply_engine_setting = fake_apply
    fresh.start_event_push = lambda: None
    fresh.schedules = type("S", (), {"start": lambda self, cb: None})()
    fresh.bootstrap()
    assert len(calls) >= 5
    before = list(calls)
    fresh.bootstrap()
    assert calls == before


def test_terminal_notification_fires_from_push_loop(backend) -> None:
    """没有客户端轮询 get_tasks，推送循环也要发完成通知。"""
    _, svc, _ = backend

    events: list[tuple[str, dict]] = []
    svc.hub.publish = lambda kind, payload=None: events.append((kind, payload))  # type: ignore[method-assign]

    task = {
        "id": "t1",
        "state": "completed",
        "filename": "a.bin",
        "url": "http://example.com/a.bin",
        "total_bytes": 10,
        "error_message": None,
    }
    svc._notify_terminal([task])

    kinds = [kind for kind, _ in events]
    assert "task_terminal" in kinds
    assert "notice" in kinds
    terminal = next(payload for kind, payload in events if kind == "task_terminal")
    assert terminal["kind"] == "completed"
    assert terminal["task"]["id"] == "t1"

    # 第二轮不重复通知
    count = len(events)
    svc._notify_terminal([task])
    assert len(events) == count


def test_sse_first_frame_is_snapshot(backend) -> None:
    server, _, _ = backend
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    conn.request("GET", f"/api/events?token={server.token}")
    resp = conn.getresponse()
    assert resp.status == 200

    frames: list[str] = []
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not frames:
        line = resp.fp.readline()
        if not line:
            break
        text = line.decode("utf-8", errors="replace").strip()
        if text.startswith("data: "):
            frames.append(text[6:])
    conn.close()

    assert frames, "没读到任何 data 帧"
    first = json.loads(frames[0])
    assert first["kind"] == "snapshot"
    payload = first["payload"]
    for key in ("app", "tasks", "settings", "global_speed", "clipboard_candidate", "update_state"):
        assert key in payload, key


def test_sse_client_receives_snapshot(backend) -> None:
    server, _svc, _ = backend
    client = APIClient(base_url=server.base_url, token=server.token)
    seen: list[tuple[str, dict]] = []
    done = threading.Event()

    def on_event(kind, payload):
        seen.append((kind, payload))
        if kind == "snapshot":
            done.set()

    stop = threading.Event()
    thread = threading.Thread(target=client.stream_events, args=(on_event, stop), daemon=True)
    thread.start()
    try:
        assert done.wait(5), "5 秒内没收到 snapshot"
    finally:
        stop.set()
        thread.join(timeout=2)
    assert seen[0][0] == "snapshot"
