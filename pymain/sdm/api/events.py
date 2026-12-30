"""事件总线：后端把要推给客户端的事件放进来，SSE 连接逐个取走。

跟 GuiBridge 的 `_emit_event` 同一套 kind（task_updated / task_removed /
global_speed_updated / notice / settings_updated），另外加了
clipboard_candidate / clipboard_dismissed / schedule_fired / show_window /
cli_install。

订阅者队列满了就丢**最旧**的一条——客户端慢了也不能让后端内存涨。
"""

from __future__ import annotations

import queue
import threading
from typing import Any

#: 单个订阅者最多积压多少条事件。
DEFAULT_MAX_QUEUE = 512


class EventHub:
    """线程安全的事件发布/订阅。"""

    def __init__(self, max_queue: int = DEFAULT_MAX_QUEUE) -> None:
        self._max_queue = max_queue
        self._subscribers: list[queue.Queue[dict[str, Any]]] = []
        self._lock = threading.Lock()

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=self._max_queue)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def publish(self, kind: str, payload: Any = None) -> None:
        event = {"kind": kind, "payload": payload}
        with self._lock:
            subscribers = list(self._subscribers)
        for q in subscribers:
            try:
                q.put_nowait(event)
            except queue.Full:
                # 丢最旧的，再塞新的。
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass
