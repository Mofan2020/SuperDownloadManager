"""后端 HTTP API 的 Python 客户端（CLI、Windows GUI 的 RemoteBridge 用）。

只用标准库 `http.client`：不受系统代理环境变量影响，回环地址直连。
SSE 事件流在单独线程里读，断线自动重连（`stream_events`）。
"""

from __future__ import annotations

import http.client
import json
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlparse

from .. import paths
from .token import ensure_api_token


class APIClientError(Exception):
    """API 调用失败（连不上、鉴权失败、方法报错）。"""


class APIClient:
    """同步的 HTTP 客户端。线程安全：每次调用新建连接。"""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = (base_url or paths.api_base_url()).rstrip("/")
        parsed = urlparse(self.base_url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or paths.api_port()
        self._token = token
        self.timeout = timeout

    @property
    def token(self) -> str:
        if self._token is None:
            self._token = ensure_api_token()
        return self._token

    # -- 底层请求 ----------------------------------------------------

    def _connection(self, timeout: float | None = None) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)

    def health(self, timeout: float = 1.0) -> dict | None:
        """探测后端是否在跑。连不上返回 None（不抛异常）。"""
        conn = None
        try:
            conn = self._connection(timeout)
            conn.request("GET", "/api/health")
            resp = conn.getresponse()
            data = resp.read()
            if resp.status != 200:
                return None
            payload = json.loads(data.decode("utf-8"))
            return payload if isinstance(payload, dict) and payload.get("ok") else None
        except Exception:
            return None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def call(
        self,
        method: str,
        args: list[Any] | None = None,
        kwargs: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        """调一个后端方法，返回 result。失败抛 APIClientError。"""
        body: dict[str, Any] = {"method": method, "args": list(args or [])}
        if kwargs:
            body["kwargs"] = kwargs
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        conn = None
        try:
            conn = self._connection(timeout)
            conn.request(
                "POST",
                "/api/call",
                body=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.token}",
                    "Content-Length": str(len(payload)),
                },
            )
            resp = conn.getresponse()
            raw = resp.read()
        except (OSError, http.client.HTTPException) as err:
            raise APIClientError(f"连不上后端服务（{self.host}:{self.port}）: {err}") from err
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

        if resp.status == 401:
            raise APIClientError("后端拒绝访问：API token 不匹配")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as err:
            raise APIClientError(f"后端返回了无法解析的响应（HTTP {resp.status}）: {err}") from err
        if not isinstance(data, dict):
            raise APIClientError("后端响应格式不对")
        if not data.get("ok"):
            raise APIClientError(str(data.get("error") or f"HTTP {resp.status}"))
        return data.get("result")

    # -- SSE 事件流 --------------------------------------------------

    def stream_events(
        self,
        on_event: Callable[[str, Any], None],
        stop_event: threading.Event | None = None,
        reconnect_delay: float = 1.0,
        read_timeout: float = 30.0,
    ) -> None:
        """阻塞读 SSE 事件，直到 stop_event 置位。断线自动重连。"""
        stop = stop_event or threading.Event()
        path = f"/api/events?token={quote(self.token)}"
        while not stop.is_set():
            conn = None
            try:
                conn = self._connection(read_timeout)
                conn.request("GET", path, headers={"Accept": "text/event-stream"})
                resp = conn.getresponse()
                if resp.status != 200:
                    raise APIClientError(f"事件流连接失败（HTTP {resp.status}）")
                while not stop.is_set():
                    line = resp.readline()
                    if not line:
                        break
                    text = line.decode("utf-8", errors="replace").rstrip("\r\n")
                    if not text.startswith("data:"):
                        continue
                    try:
                        data = json.loads(text[5:].strip())
                    except json.JSONDecodeError:
                        continue
                    if isinstance(data, dict):
                        on_event(str(data.get("kind") or ""), data.get("payload"))
            except Exception as err:
                if stop.is_set():
                    break
                # 连不上/断开：稍后重连。调用方不关心重试细节。
                _ = err
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
            if not stop.is_set():
                deadline = time.monotonic() + reconnect_delay
                while not stop.is_set() and time.monotonic() < deadline:
                    stop.wait(min(0.2, max(0.0, deadline - time.monotonic())))
