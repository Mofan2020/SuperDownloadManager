"""连接名额的 FIFO 池。

**谁先来，谁先拿到名额。** 以前 `ConnectionBudget` 和
`ConnectionGovernor` 各写了一份「计数器 + 唤醒全部等待者」：释放
名额时把所有等待者都唤醒，大家醒来后重新抢——等待者越多抖动越大，
而且**没有先后顺序**，某个任务的 worker 可能长期抢不到名额
（饿死）。

这里换成一条等待队列：

- `acquire()` 有空位就直接占一个；没有就排到队尾等。
- `release()` **直接把名额交给队首**（`set_result` 之前就把
  `used += 1`），不是「唤醒一群人来抢」。
- `set_cap()` 调大时按可用名额数依次唤醒队首若干个。
- 等待者被取消时从队列里摘掉；如果名额已经交到它手上（取消发生
  在 `set_result` 之后），**把名额还回池子**——不还就会出现
  「取消一个等待者，名额永久丢一个」。
"""

from __future__ import annotations

import asyncio
from collections import deque


class SlotPool:
    """有上限的名额池。上限可改（可升可降），已在用名额不追回。

    `fifo=False` 时退回旧行为（v2.3.2）：释放时**唤醒全部等待者**，
    大家醒来重新抢，没有先后顺序。只给复现旧实验数字用，默认是
    FIFO。
    """

    def __init__(self, cap: int, *, fifo: bool = True) -> None:
        self._cap = max(1, int(cap))
        self._used = 0
        self._fifo = fifo
        #: 等待者队列，FIFO。每项是一个 future。
        self._waiters: deque[asyncio.Future] = deque()

    @property
    def cap(self) -> int:
        return self._cap

    @property
    def used(self) -> int:
        return self._used

    @property
    def available(self) -> int:
        return max(0, self._cap - self._used)

    async def acquire(self) -> None:
        """等一个名额。有空位就立刻占一个，没有就排队。"""
        if self._fifo:
            if not self._waiters and self._used < self._cap:
                self._used += 1
                return
            loop = asyncio.get_running_loop()
            fut = loop.create_future()
            self._waiters.append(fut)
            try:
                await fut
            except asyncio.CancelledError:
                if fut in self._waiters:
                    # 还在排队——摘掉，别占着位置。
                    self._waiters.remove(fut)
                elif fut.done() and not fut.cancelled():
                    # 名额已经交到我们手上了，取消发生在之后——
                    # **要把名额还回去**，否则就漏了一个。
                    self.release()
                raise
            return
        # 旧模式：醒来之后重新检查条件（唤醒只是「可能有位置了」）。
        while True:
            if self._used < self._cap:
                self._used += 1
                return
            loop = asyncio.get_running_loop()
            fut = loop.create_future()
            self._waiters.append(fut)
            try:
                await fut
            finally:
                if fut in self._waiters:
                    self._waiters.remove(fut)

    def release(self) -> None:
        """还一个名额。有等待者就立刻交给队首。"""
        if self._used > 0:
            self._used -= 1
        if self._fifo:
            self._grant()
        else:
            self._wake_all()

    def set_cap(self, value: int) -> None:
        """改上限。调大就按可用的数量依次唤醒队首。"""
        new = max(1, int(value))
        if new == self._cap:
            return
        self._cap = new
        if self._fifo:
            if new > self._used:
                self._grant()
        else:
            self._wake_all()

    def _grant(self) -> None:
        """把空出来的名额按队列顺序交出去。"""
        while self._waiters and self._used < self._cap:
            fut = self._waiters.popleft()
            if fut.done():
                # 已经被取消的等待者：跳过（名额没被占）。
                continue
            # **先把计数加上再 set_result。** 反过来的话，等待者被
            # 唤醒后到它真正恢复执行之间，另一个 acquire() 可能抢先
            # 看到一个还没扣的空位。
            self._used += 1
            fut.set_result(None)

    def _wake_all(self) -> None:
        """旧模式：把所有等待者都唤醒，让他们重新抢。"""
        for fut in list(self._waiters):
            if not fut.done():
                try:
                    fut.set_result(None)
                except Exception:
                    pass
