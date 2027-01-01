"""分片规划器。

对应 Swift 版 Engine/RangeManager.swift。

分片就是一串左闭右开的字节区间。分裂 = 去掉一个片，换成共享中点的
两片；合并 = 去掉相邻两片，换成它们的并集。速度采样用滑动窗口，
避免一个从下载开始就存在的慢片一直拖累整体。

Swift 版用 actor 串行化，这里用一个普通类加锁——规划操作都是纯计算，
锁的临界区没有 IO。

**两类规划器，职责不同：**

- `RangePlanner` —— 一次规划、之后不变。Swift 版只有这一个，而且
  `rearrange()` 从来没有调用方，所以「动态分裂合并」实际从未运行过。
- `DynamicPlanner` —— **下载过程中持续变化**的布局。规格 §1.2 要求
  的就是它：「不是开始时一次性切死分片。空闲连接到来时，找到当前
  最大的未完成分片，将其对半拆分，新连接从拆分点继续下载。」
"""

from __future__ import annotations

import asyncio
import enum
import threading
import time
from collections import deque
from dataclasses import dataclass

from .slot_pool import SlotPool


class InvalidSessionLayout(ValueError):
    """会话文件里的分片布局不合法。

    会话文件是磁盘上的 JSON，可能被手工改过、可能损坏、可能是
    上一个版本的残留。布局不合法（越界、重叠、有空洞）时**不能**
    硬用它：分片写进错误的偏移，落盘的文件大小正常、内容全错。

    调用方（`DownloadFlow._prepare_planner`）捕获取消会话、
    从头重新下载。
    """


@dataclass
class Chunk:
    """一个下载分片。start 闭、end 开。"""

    id: int
    start: int
    end: int
    bytes_done: int = 0

    @property
    def size(self) -> int:
        return self.end - self.start

    @property
    def progress(self) -> float:
        if self.size <= 0:
            return 1.0
        return min(1.0, max(0.0, self.bytes_done / self.size))

    @property
    def complete(self) -> bool:
        return self.bytes_done >= self.size

    @property
    def write_position(self) -> int:
        """这个分片当前写到的绝对偏移。

        拆分在途分片时要拿它算拆点——拆点必须落在「已经写过的部分」
        之后，否则会把已落盘的字节判成新分片的内容。
        """
        return self.start + self.bytes_done

    @property
    def remaining(self) -> int:
        """还剩多少字节没下。"""
        return max(0, self.end - self.write_position)

    def range_header(self) -> str:
        if self.end - self.start == 1:
            return f"bytes={self.start}-{self.start}"
        return f"bytes={self.start}-{self.end - 1}"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "start": self.start,
            "end": self.end,
            "bytes_done": self.bytes_done,
            "size": self.size,
            "progress": round(self.progress, 6),
        }


@dataclass
class RangeStrategy:
    """动态重划分的调参。默认值沿用 Swift v1.0 的「激进」策略。"""

    initial_chunk_size: int = 2 * 1024 * 1024      # 2 MB
    min_chunk_size: int = 1 * 1024 * 1024          # 1 MB
    max_chunk_size: int = 16 * 1024 * 1024         # 16 MB
    max_chunks: int = 128                         # 硬上限
    default_chunks: int = 32                      # 目标分片数
    #: **初始**分片数（规格 §1.2.3「初始连接数保守」）。
    #: 动态规划从这里起步，靠拆分长到 `default_chunks`。
    initial_chunks: int = 2
    sample_window_sec: float = 5.0
    split_threshold: float = 1.5                  # max/min 速度比 > 此值则分裂
    merge_threshold: float = 0.3                  # min/max 速度比 < 此值则合并
    split_streak_sec: float = 5.0
    first_rearrange_after: float = 10.0           # v1.0 激进版：10 秒而非 30 秒
    #: 能把一个分片拆到多小的**硬地板**。
    #:
    #: **这个值决定了下载末尾还有没有速度。** 剩下的字节少到每片
    #: 都不到两倍最小尺寸时，一片都拆不动——末尾的活只能由还活着
    #: 的那几条连接慢慢磨，速度掉到 1/N，这就是「长尾」。
    #:
    #: 64KB 是权衡出来的：再小的话，光是请求头和连接建立的开销就
    #: 超过下载本身的时间了，得不偿失。
    min_split_bytes: int = 64 * 1024


@dataclass
class SpeedSample:
    chunk_id: int
    bytes_per_sec: float


class RearrangeDelta(enum.Enum):
    SPLIT = "split"
    MERGE = "merge"

    def __init__(self, kind: str, chunk_id: int = -1, other_id: int = -1) -> None:
        self.kind = kind
        self.chunk_id = chunk_id
        self.other_id = other_id


@dataclass
class SplitResult:
    """一次拆分的结果。"""

    chunk: Chunk        # 新分片（后半段）
    source: Chunk       # 被拆的分片（前半段，区间已缩短）
    split_at: int       # 拆点的绝对偏移
    was_inflight: bool  # 被拆的分片当时是否正在传输


class DynamicPlanner:
    """下载过程中持续变化的分片布局（规格 §1.2）。

    **它替代的不是「分片」，是「一次规划」。** 布局的起点很粗
    （默认 2 片），每来一个空闲连接就把当前**最大的未完成分片**
    对半拆开，于是分片数随着连接数一起长。

    为什么敢拆**在途**的分片：那一条 HTTP 请求的 Range 头已经发出
    去了，服务器还会继续发字节。拆开之后旧分片的区间缩短，写入
    时按新上限截断（见 `FileAssembler.append_limited`），超出的字节
    丢掉——最多丢一个数据块。换来的是真正多了一条连接在下载。
    """

    def __init__(
        self,
        strategy: RangeStrategy | None = None,
        content_length: int = 0,
        initial_chunks: int | None = None,
        target_chunks: int | None = None,
    ) -> None:
        self.strategy = strategy or RangeStrategy()
        self.content_length = content_length
        self.target = max(1, min(
            target_chunks if target_chunks is not None else self.strategy.default_chunks,
            self.strategy.max_chunks,
        ))
        initial = initial_chunks if initial_chunks is not None else self.strategy.initial_chunks
        initial = max(1, min(initial, self.target))
        self._chunks: dict[int, Chunk] = {}
        self._pending: deque[int] = deque()
        self._next_id = 0
        self._inflight: set[int] = set()
        self._lock = threading.RLock()
        self._seed(initial)

    # -- 建立 --------------------------------------------------------

    def _seed(self, count: int) -> None:
        """初始布局：把整个文件均分成 `count` 片。"""
        length = max(0, self.content_length)
        if length <= 0:
            return
        count = max(1, min(count, length))
        base = length // count
        start = 0
        for i in range(count):
            end = length if i == count - 1 else start + base
            self._chunks[self._next_id] = Chunk(id=self._next_id, start=start, end=end)
            self._pending.append(self._next_id)
            start = end
            self._next_id += 1

    def restore(self, chunks: list[Chunk]) -> None:
        """用会话文件里的布局恢复（续传）。

        恢复出来的分片**全部进待办队列**——已完成的部分靠
        `bytes_done` 跳过，没完成的重新排队。

        **先校验布局。** 会话文件是磁盘上的 JSON，可能被手工改过、
        损坏、或者来自另一个版本。布局不合法时直接抛
        `InvalidSessionLayout`，**不要**硬用它——分片会被写到错误
        的偏移上，产出一个大小正常、内容全错的文件。

        校验：分片非空、id 不重复、每片 `start < end`、
        `end <= content_length`、按 start 排序后从 0 开始首尾相接
        铺满 `[0, content_length)`（既无空洞也无重叠）、`bytes_done`
        落在 `[0, size]`。
        """
        if not chunks:
            raise InvalidSessionLayout("会话里一个分片都没有")
        seen_ids: set[int] = set()
        for chunk in chunks:
            if chunk.id in seen_ids:
                raise InvalidSessionLayout(f"分片 id 重复：{chunk.id}")
            seen_ids.add(chunk.id)
            if chunk.start < 0 or chunk.end <= chunk.start:
                raise InvalidSessionLayout(
                    f"分片 {chunk.id} 的区间不合法：[{chunk.start}, {chunk.end})"
                )
            if self.content_length and chunk.end > self.content_length:
                raise InvalidSessionLayout(
                    f"分片 {chunk.id} 越界：end={chunk.end} > 总长 {self.content_length}"
                )
            if chunk.bytes_done < 0 or chunk.bytes_done > chunk.size:
                raise InvalidSessionLayout(
                    f"分片 {chunk.id} 的 bytes_done={chunk.bytes_done} 超出区间"
                )
        ordered = sorted(chunks, key=lambda c: c.start)
        cursor = 0
        for chunk in ordered:
            if chunk.start != cursor:
                raise InvalidSessionLayout(
                    f"分片 {chunk.id} 的起点是 {chunk.start}，应为 {cursor}"
                    "（布局有空洞或重叠）"
                )
            cursor = chunk.end
        if self.content_length and cursor != self.content_length:
            raise InvalidSessionLayout(
                f"分片合计 {cursor} 字节，与总长 {self.content_length} 不一致"
            )
        with self._lock:
            self._chunks.clear()
            self._pending.clear()
            self._inflight.clear()
            self._next_id = 0
            for chunk in chunks:
                self._chunks[chunk.id] = chunk
                if not chunk.complete:
                    self._pending.append(chunk.id)
                self._next_id = max(self._next_id, chunk.id + 1)

    # -- 取分片 ------------------------------------------------------

    def take_pending(self) -> Chunk | None:
        """取一个待下载的分片。没有就返回 None。"""
        with self._lock:
            # **只扫一遍。**
            #
            # 在途的分片要**跳过但保留**（不能从队列里丢掉——丢掉
            # 就永远没人下它了，那段区间留个空洞）。
            #
            # 不能用「放回队列再继续」的写法：队列里在途的分片会
            # 一直排在前面，无限循环。
            skipped: list[int] = []
            result: Chunk | None = None
            while self._pending:
                chunk_id = self._pending.popleft()
                chunk = self._chunks.get(chunk_id)
                if chunk is None or chunk.complete:
                    continue
                if chunk_id in self._inflight:
                    # 在途——别的 worker 正在下它，跳过但**保留**。
                    #
                    # 动态分段切出来的新分片会同时「在途」和「在队列
                    # 里」：在途是防别人抢它（两个 worker 抢同一个
                    # 分片会写坏文件），在队列是让它能被接手。
                    #
                    # 以前这里直接 `continue`（弹出的 id 就没了），
                    # 于是「在途的分片」如果被别人在它完成之前碰到，
                    # 就**永远不会被下载**——那段区间留个空洞，合并
                    # 出来的文件大小正常、内容缺一块。
                    skipped.append(chunk_id)
                    continue
                result = chunk
                break
            # 在途的那些放回队列尾部——等它们跑完了自然会被跳过。
            for chunk_id in skipped:
                self._pending.append(chunk_id)
            return result

    def pending_count(self) -> int:
        """队列里还有几个**没人领**的分片。

        「空闲连接有没有现成的活」看这个。分片数的增长以前完全靠
        worker 抢不到活时才去切——所有连接在同一个瞬间开工、分片
        大小又一样的时候，它们会几乎同时收工，整段下载里一次都没人
        切，分片数就停在连接数上，长尾那套（空闲连接切走最大分片的
        一半）根本没机会发生。

        在途的分片不算：它们已经有人在下，切了也不会多出一份能立刻
        被接手的活。
        """
        with self._lock:
            return sum(
                1
                for chunk_id in self._pending
                if chunk_id in self._chunks
                and not self._chunks[chunk_id].complete
                and chunk_id not in self._inflight
            )

    def split_largest(self) -> SplitResult | None:
        """把当前**最大的未完成分片**对半拆开。

        规格 §1.2：「空闲连接到来时，找到当前最大的未完成分片，
        将其对半拆分，新连接从拆分点继续下载。」

        拆点：
        - 分片**在途** → 取「已写位置到末尾」的中点。旧连接继续写
          到拆点为止，新连接从拆点接着往末尾下。已写的字节不会白下。
        - 分片**空闲** → 取整体中点。

        拆不动的情况：分片数已达硬上限、剩下的不够再拆一半
        （小于两倍最小可拆大小）、或者没有未完成的分片。

        **上限是 `max_chunks`，不是 `target`。** 这两个数以前被搞混
        了，后果是长尾：

        - `target` 是**目标分片数**，实际上等于连接数（设置里的
          「线程数」）。
        - 以前拿它当硬上限，于是分片数永远不超过连接数。连接一下
          完，空闲 worker 想去切最大的未完成分片，切不动
          （`len(chunks) >= target`）→ **worker 直接退出**。

        于是下载末尾的活越来越少人干：最后那条连接一个人磨剩下的
        全部字节，速度掉到 1/N。这就是 IDM 不会有的那种「下到 96%
        就不动了」。

        分片数比连接数多是**故意的**：多出来的分片就是给空闲连接
        准备的活干——空闲连接切走最大分片的一半，剩下的活就分给了
        大家，末尾的速度才掉不下去。
        """
        with self._lock:
            if len(self._chunks) >= self.strategy.max_chunks:
                return None
            source = self._pick_split_target()
            if source is None:
                return None

            inflight = source.id in self._inflight
            if inflight:
                low = source.write_position
            else:
                low = source.start
            remaining = source.end - low
            if remaining < 2 * self._min_split_size():
                return None

            mid = (low + source.end) // 2
            if mid <= source.start or mid >= source.end:
                return None

            old_end = source.end
            source.end = mid
            new_chunk = Chunk(id=self._next_id, start=mid, end=old_end, bytes_done=0)
            self._next_id += 1
            self._chunks[new_chunk.id] = new_chunk
            # **新分片进 `_pending`，交给 whoever 先取到谁下。**
            #
            # 调用方（worker）**不要**直接用返回值里的 `chunk`——
            # 那会让两个 worker 同时下载同一个分片（见下面）。
            #
            # 以前这里是「既放进 `_pending`、又让调用方直接用」，
            # 结果**两个 worker 同时下载同一个分片**：
            #
            # - worker A：`split_largest()` 切出新分片，直接开始下
            # - worker B：`take_pending()` 从队列里把**同一个**分片
            #   取走，也开始下
            #
            # 两个协程写**同一个分片文件**。A 从分片开头写，B 从
            # 中途写（它看到盘上已经有字节了），B 的写入**覆盖**掉
            # A 已经写好的部分——而 B 拿到的数据起点比 A 的靠后。
            #
            # 结果就是分片文件里出现「同一段数据错位重放」，
            # 合并出来的文件**大小完全正常、内容全是错的**。
            #
            # 实测（2026-10-30）：13MB 的 dmg，7 个分片内容全错，
            # 错位量正好是 64KB（一个数据块）的整数倍。
            #
            # **不能改成「不进队列」。** 尾段只剩一两个分片时，
            # 靠「切出新分片再让别人接手」才能把并发拉满（规格
            # §1.2 的核心）。不进队列的话尾段并发直接掉到 1，
            # 「下到 96% 就不动了」那个老毛病就回来了。
            #
            # 所以：**只进队列，由取到它的那个 worker 独占。**
            # `take_pending()` 是互斥的（popleft），一个分片只会被
            # 一个 worker 拿到。
            #
            # **放队首，不放队尾。** 拆分的那个 worker 接下来第一
            # 次 `take_pending()` 就会拿到它——刚切出来的分片正是
            # 它最该干的活（从拆点接着往末尾下）。放队尾的话，
            # 中间隔着别的分片，它可能要等——尾段并发就上不来了
            # （尾段只剩一两个分片可拆，队列里通常空的，但顺序
            # 还是按「谁拆谁先干」更合理）。
            self._pending.appendleft(new_chunk.id)
            return SplitResult(
                chunk=new_chunk,
                source=source,
                split_at=mid,
                was_inflight=inflight,
            )

    def _min_split_size(self) -> int:
        """能拆的最小粒度——**跟着剩余量缩放**。

        固定 1MB 的话，下载到 90% 之后每个分片都不到 2MB，一片都
        拆不动，末尾只能剩一两条连接在磨。

        缩放规则：按「剩余总量 / 分片硬上限（`max_chunks`）」算出
        平均每片该多大，再夹在硬地板和策略上限（`min_chunk_size`）
        之间。剩得越少，切得越细——这正是末尾需要的。

        **除数必须是 `max_chunks`，不能是连接数 `target`。**
        拿 `target` 算的话，分片数一旦达到连接数、各片大小又接近
        平均，每片的剩余量就恰好小于 `2 × (剩余总量 / target)`——
        `split_largest()` 永远返回 `None`。表现是：连接数到齐后
        多出来的空闲 worker 没有新分片可接，慢连接拖住的那部分
        字节只能干等，进度条卡住，线程列表里全是「已完成」和
        「排队中」。分片数要多于连接数（有富余分片可分给空闲
        连接），最小可拆粒度必须按硬上限来算。

        硬地板是 `min(min_split_bytes, min_chunk_size)`——**不能是
        绝对的 64KB**。策略自己把 `min_chunk_size` 调小的时候（小
        文件测试、或者用户把分片调细），地板也得跟着降，否则一片都
        拆不动。
        """
        remaining_total = sum(chunk.remaining for chunk in self._chunks.values())
        if remaining_total <= 0:
            return self._floor_split_size()
        adaptive = remaining_total // max(1, self.strategy.max_chunks)
        capped = min(adaptive, self.strategy.min_chunk_size)
        return max(capped, self._floor_split_size())

    def _floor_split_size(self) -> int:
        return min(self.strategy.min_split_bytes, self.strategy.min_chunk_size)

    def _pick_split_target(self) -> Chunk | None:
        """挑「最大的未完成分片」——按剩余字节数比。"""
        best: Chunk | None = None
        best_remaining = 0
        for chunk in self._chunks.values():
            if chunk.complete:
                continue
            remaining = chunk.remaining
            if remaining > best_remaining:
                best = chunk
                best_remaining = remaining
        return best

    # -- 状态 --------------------------------------------------------

    def mark_inflight(self, chunk_id: int) -> None:
        with self._lock:
            self._inflight.add(chunk_id)

    def mark_finished(self, chunk_id: int) -> None:
        with self._lock:
            self._inflight.discard(chunk_id)

    def update_progress(self, chunk_id: int, delta: int) -> None:
        """累计分片已下载字节。

        拆分在途分片时要靠它算拆点，所以必须**及时**更新——
        差得太多，拆点就可能落在已经写过的位置上。
        """
        with self._lock:
            chunk = self._chunks.get(chunk_id)
            if chunk is None:
                return
            chunk.bytes_done = min(chunk.size, chunk.bytes_done + delta)

    def chunks(self) -> list[Chunk]:
        with self._lock:
            return list(self._chunks.values())

    def chunk(self, chunk_id: int) -> Chunk | None:
        with self._lock:
            return self._chunks.get(chunk_id)

    @property
    def chunk_count(self) -> int:
        with self._lock:
            return len(self._chunks)

    @property
    def inflight_count(self) -> int:
        with self._lock:
            return len(self._inflight)

    def inflight_ids(self) -> set[int]:
        """当前正在传输的分片 id 快照。"""
        with self._lock:
            return set(self._inflight)

    def bytes_done(self) -> int:
        with self._lock:
            return sum(c.bytes_done for c in self._chunks.values())

    def all_complete(self) -> bool:
        with self._lock:
            return all(c.complete for c in self._chunks.values())


class ConnectionGovernor:
    """并发连接数的调节器（规格 §1.2.3）。

    **初始连接数保守**（默认 2），随下载推进逐步放开；出现错误就
    收回来——服务器在报错的时候继续加连接只会让它更糟。

    名额的排队与分配交给 `SlotPool`（FIFO，先来先得）。
    """

    def __init__(
        self, initial: int = 2, maximum: int = 32, *, fair_waiters: bool = True
    ) -> None:
        self.maximum = max(1, maximum)
        self._pool = SlotPool(
            max(1, min(initial, self.maximum)), fifo=fair_waiters
        )

    @property
    def limit(self) -> int:
        return self._pool.cap

    @property
    def running(self) -> int:
        return self._pool.used

    def set_limit(self, value: int) -> None:
        new = max(1, min(self.maximum, value))
        if new == self._pool.cap:
            return
        self._pool.set_cap(new)

    async def acquire(self) -> None:
        """等一个下载名额。"""
        await self._pool.acquire()

    def release(self) -> None:
        self._pool.release()


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


class RangePlanner:
    """持有分片 ID 并根据速度采样给出分裂/合并建议。

    规划本身是纯逻辑，实际的移动由引擎在锁内执行——保持规划器可单测。

    **注意：这个类只服务「按速度重划分」的旧策略，下载流程已经不用
    它了**（`DynamicPlanner` 接了规格 §1.2 的位置）。留着是因为
    Swift 版的语义对照还在用它，测试也要锁住那些行为。
    """

    def __init__(self, strategy: RangeStrategy | None = None) -> None:
        self.strategy = strategy or RangeStrategy()
        self._chunks: list[Chunk] = []
        self._next_id = 0
        self._started_at = time.monotonic()
        self._last_rearrange = 0.0
        self._lock = threading.RLock()

    # -- 计划 --------------------------------------------------------

    def start_plan(self, content_length: int, chunk_count: int | None = None) -> None:
        """规划分片。

        `chunk_count` 给了就用它，否则按「策略期望片大小」算：
        片数 = min(默认分片数, 文件大小 / 期望片大小)。
        传 0 结果是 1 片（整个文件当一片）。
        """
        with self._lock:
            if self._chunks:
                raise RuntimeError("plan already started")
            if chunk_count is not None:
                n = max(1, min(self.strategy.max_chunks, chunk_count))
            else:
                target = min(
                    self.strategy.default_chunks,
                    int(content_length / max(1, self.strategy.initial_chunk_size)),
                )
                n = max(1, target)
            base = content_length // n
            start = 0
            for i in range(n):
                end = content_length if i == n - 1 else start + base
                self._chunks.append(Chunk(id=self._next_id, start=start, end=end))
                start = end
                self._next_id += 1

    def all_chunks(self) -> list[Chunk]:
        with self._lock:
            return list(self._chunks)

    def replace_chunks(self, new_chunks: list[Chunk]) -> None:
        """整体替换计划，但保持分片数量不变。

        数量必须一致——正在跑的工作单元引用的是同一批 id，
        重新编号会让在途的下载失去归属。改了布局就得重启下载。
        """
        with self._lock:
            if len(new_chunks) != len(self._chunks):
                raise ValueError("replace_chunks: chunk count must match")
            self._chunks = list(new_chunks)

    def consume(self, chunk_id: int, bytes_count: int) -> None:
        with self._lock:
            for chunk in self._chunks:
                if chunk.id == chunk_id:
                    chunk.bytes_done = min(chunk.end, chunk.bytes_done + bytes_count)
                    return

    def complete(self, chunk_id: int) -> None:
        with self._lock:
            for chunk in self._chunks:
                if chunk.id == chunk_id:
                    chunk.bytes_done = chunk.end
                    return

    # -- 重划分 ------------------------------------------------------

    def rearrange(self, samples: list[SpeedSample], now: float | None = None) -> list[RearrangeDelta]:
        """根据速度采样给出分裂/合并建议。"""
        now = time.monotonic() if now is None else now
        with self._lock:
            if now - self._started_at < self.strategy.first_rearrange_after:
                return []
            if now - self._last_rearrange < 1.0:
                return []

            by_id = {s.chunk_id: s.bytes_per_sec for s in samples}
            max_speed = max(by_id.values()) if by_id else 0.0
            if max_speed <= 0:
                return []

            deltas: list[RearrangeDelta] = []
            used: set[int] = set()

            # 先处理慢片——分裂会把工作单元从池子里短暂拿走，
            # 所以慢片和快片都需要照顾时，要先把工作单元让给快片。
            ordered = sorted(
                self._chunks,
                key=lambda c: by_id.get(c.id, float("inf")),
            )

            for chunk in ordered:
                if chunk.id in used:
                    continue
                speed = by_id.get(chunk.id)
                if speed is None:
                    continue
                ratio = speed / max_speed

                # 慢片：尝试和相邻慢片合并
                if ratio < self.strategy.merge_threshold and chunk.size < self.strategy.max_chunk_size:
                    idx = self._chunks.index(chunk)
                    neighbours: list[Chunk] = []
                    if idx > 0:
                        neighbours.append(self._chunks[idx - 1])
                    if idx + 1 < len(self._chunks):
                        neighbours.append(self._chunks[idx + 1])
                    partner = next(
                        (
                            n
                            for n in neighbours
                            if n.id not in used
                            and by_id.get(n.id, 0) < max_speed * (self.strategy.merge_threshold + 0.2)
                            and (chunk.size + n.size) <= self.strategy.max_chunk_size
                        ),
                        None,
                    )
                    if partner is not None:
                        used.add(chunk.id)
                        used.add(partner.id)
                        deltas.append(RearrangeDelta("merge", chunk.id, partner.id))
                        continue

                # 快片相对慢片优势明显 → 分裂慢片，把慢片拆小重新分配
                if (
                    len(self._chunks) < self.strategy.max_chunks
                    and chunk.size >= 4 * 1024 * 1024
                    and ratio < (1.0 / self.strategy.split_threshold)
                ):
                    used.add(chunk.id)
                    deltas.append(RearrangeDelta("split", chunk.id))

            if deltas:
                self._last_rearrange = now
            return deltas

    def apply(self, delta: RearrangeDelta) -> None:
        """执行一次重划分。"""
        with self._lock:
            if delta.kind == "split":
                idx = next((i for i, c in enumerate(self._chunks) if c.id == delta.chunk_id), None)
                if idx is None:
                    return
                chunk = self._chunks.pop(idx)
                mid = (chunk.start + chunk.end) // 2
                left = Chunk(id=self._next_id, start=chunk.start, end=mid, bytes_done=chunk.bytes_done)
                right = Chunk(id=self._next_id + 1, start=mid, end=chunk.end, bytes_done=chunk.bytes_done)
                self._chunks.insert(idx, left)
                self._chunks.insert(idx + 1, right)
                self._next_id += 2
            elif delta.kind == "merge":
                ai = next((i for i, c in enumerate(self._chunks) if c.id == delta.chunk_id), None)
                bi = next((i for i, c in enumerate(self._chunks) if c.id == delta.other_id), None)
                if ai is None or bi is None:
                    return
                lo, hi = (ai, bi) if ai < bi else (bi, ai)
                c1, c2 = self._chunks[lo], self._chunks[hi]
                merged = Chunk(
                    id=self._next_id,
                    start=min(c1.start, c2.start),
                    end=max(c1.end, c2.end),
                    bytes_done=c1.bytes_done + c2.bytes_done,
                )
                self._chunks.pop(hi)
                self._chunks.pop(lo)
                self._chunks.insert(lo, merged)
                self._next_id += 1
