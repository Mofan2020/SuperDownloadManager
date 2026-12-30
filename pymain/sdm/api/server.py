"""后端 HTTP API 服务器：127.0.0.1 上的 JSON 调用 + SSE 事件流。

端点：
    GET  /api/health                     无鉴权，探活用
    POST /api/call                       调 ServiceBridge 的方法
    GET  /api/events?token=<token>       SSE 事件流

鉴权：Authorization: Bearer <token>、X-SDM-Token 头、或 SSE 的
query token。token 在 `api.token`（0600）里，只有本机当前用户读得到。
不返回任何 CORS 头——浏览器页面读不到 token，也就调不动。
"""

from __future__ import annotations

import hmac
import json
import os
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .. import paths
from ..logging_setup import CAT_IPC, get_logger
from ..version import __version__
from .service import APIError, ServiceBridge
from .token import ensure_api_token

log = get_logger()

#: 请求体上限（8 MB）。任何 API 参数都不会接近这个大小。
MAX_BODY_BYTES = 8 * 1024 * 1024

#: SSE 心跳间隔（秒）。中间没有事件时定期发注释行，客户端据此知道连接还活着。
HEARTBEAT_SECONDS = 10.0


class _APIServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], api: APIHTTPServer) -> None:
        self.api = api
        super().__init__(address, _Handler)


class APIHTTPServer:
    """后端 API 服务器。"""

    def __init__(
        self,
        service: ServiceBridge,
        host: str = "127.0.0.1",
        port: int | None = None,
        token: str | None = None,
    ) -> None:
        self.service = service
        self.host = host
        #: 0 表示让系统分配端口（测试用）；启动后 `port` 是真实端口。
        self.port = paths.api_port() if port is None else int(port)
        self.token = token or ensure_api_token()
        self._httpd: _APIServer | None = None
        self._thread: threading.Thread | None = None
        self._closing = threading.Event()

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        if self._httpd is not None:
            return
        self._closing.clear()
        httpd = _APIServer((self.host, self.port), self)
        # 端口传 0 时 `self.port` 要更新成系统分配的那个。
        self.port = int(httpd.server_address[1])
        self._httpd = httpd
        self._thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="sdm-api",
            daemon=True,
        )
        self._thread.start()
        log.info(CAT_IPC, f"后端 API 已启动: {self.base_url}")

    def stop(self) -> None:
        self._closing.set()
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def authorized(self, headers: Any, query: dict[str, list[str]]) -> bool:
        supplied = ""
        auth = headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
        if not supplied:
            supplied = headers.get("X-SDM-Token", "").strip()
        if not supplied:
            values = query.get("token") or []
            supplied = values[0].strip() if values else ""
        if not supplied or not self.token:
            return False
        return hmac.compare_digest(self.token, supplied)


class _Handler(BaseHTTPRequestHandler):
    server_version = "SDMAPI/1"
    protocol_version = "HTTP/1.0"

    # -- 工具 --------------------------------------------------------

    def log_message(self, format: str, *args: Any) -> None:
        # 静默访问日志：本机 API 每秒都有探活，别把日志淹掉。
        return

    @property
    def api(self) -> APIHTTPServer:
        return self.server.api  # type: ignore[attr-defined]

    def _write_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _read_json_body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    # -- GET ---------------------------------------------------------

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path == "/api/health":
            self._write_json(
                200,
                {
                    "ok": True,
                    "app": "SuperDownloadManager",
                    "version": __version__,
                    "pid": os.getpid(),
                    "api": 1,
                },
            )
            return
        if parsed.path == "/api/events":
            if not self.api.authorized(self.headers, query):
                self._write_json(401, {"ok": False, "error": "unauthorized"})
                return
            self._stream_events()
            return
        self._write_json(404, {"ok": False, "error": "not found"})

    def _stream_events(self) -> None:
        hub = self.api.service.hub
        q = hub.subscribe()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(b": connected\n\n")
            try:
                snapshot = self.api.service.event_snapshot()
                frame = json.dumps(
                    {"kind": "snapshot", "payload": snapshot}, ensure_ascii=False
                ).encode("utf-8")
                self.wfile.write(b"data: " + frame + b"\n\n")
            except Exception as err:
                log.warning(CAT_IPC, f"发送事件快照失败: {err}")
            self.wfile.flush()
        except OSError:
            hub.unsubscribe(q)
            return
        self.close_connection = True
        try:
            while not self.api._closing.is_set():
                try:
                    event = q.get(timeout=HEARTBEAT_SECONDS)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                data = json.dumps(event, ensure_ascii=False).encode("utf-8")
                self.wfile.write(b"data: " + data + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass
        finally:
            hub.unsubscribe(q)

    # -- POST --------------------------------------------------------

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path != "/api/call":
            self._write_json(404, {"ok": False, "error": "not found"})
            return
        if not self.api.authorized(self.headers, query):
            self._write_json(401, {"ok": False, "error": "unauthorized"})
            return
        body = self._read_json_body()
        if body is None:
            self._write_json(400, {"ok": False, "error": "invalid JSON body"})
            return
        method = body.get("method")
        if not isinstance(method, str) or not method:
            self._write_json(400, {"ok": False, "error": "missing 'method'"})
            return
        args = body.get("args")
        kwargs = body.get("kwargs")
        if args is not None and not isinstance(args, list):
            self._write_json(400, {"ok": False, "error": "'args' must be a list"})
            return
        if kwargs is not None and not isinstance(kwargs, dict):
            self._write_json(400, {"ok": False, "error": "'kwargs' must be an object"})
            return
        try:
            result = self.api.service.call_api_method(method, args or [], kwargs or {})
        except APIError as err:
            self._write_json(200, {"ok": False, "error": str(err)})
            return
        except Exception as err:  # 业务方法内部异常：返回错误而不是 500 断连
            log.warning(CAT_IPC, f"API 调用 {method} 失败: {err}")
            self._write_json(200, {"ok": False, "error": str(err)})
            return
        self._write_json(200, {"ok": True, "result": result})
