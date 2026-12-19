"""分片写入与最终落盘（单文件直写模型）。

对应 Swift 版 Engine/FileAssembler.swift。

**现在只有一个临时文件，不再是每分片一个。**

所有分片写进同一个预分配的目标临时文件，各写各的绝对偏移区间；
全部下完后 `os.replace` 成目标文件，中间不做任何复制。

**为什么改成这样。** 旧模型（每分片一个文件 + 结束时合并）的代价是：

- 磁盘写入量 = 文件大小的 **2 倍**（分片写 1 遍 + 合并时再写 1 遍）
- 磁盘读取量 = 文件大小的 **1 倍**（合并时把分片读回来）

SSD 的写入量预算（TBW）是有限的，为一个 4 GB 的文件多写 4 GB 纯属浪费；
合并那一次全文件读写还额外拖慢收尾。实测旧模型 32 MB 文件的磁盘 I/O
是文件大小的 3.00 倍（写 2.00× + 读 1.00×），新模型是 1.00 倍。

**并发写同一个文件为什么不会错位。** 每个分片写的是自己区间内的
字节，区间互不重叠，所以「各自 seek 到自己的偏移再写」不会互相干扰。
写入用一把全局锁串行化 seek+write 这一对操作（锁的持有时间只是一次
内存写），跨分片的并行度由网络决定，不受这把锁限制。

**动态分段（拆分）在新模型下同样成立。** 拆分点一定落在「已经写过的
位置」之后（`Chunk.write_position`），所以被拆分的分片不会留下
「写到拆点之外」的字节——写入有上限（`append_limited`），超出部分
当场丢掉。新模型不需要像旧模型那样把分片文件截断（共享文件不能截断，
截断会毁掉邻居分片的数据）：区间变短只需要更新记账。

**续传靠会话文件，不靠分片文件的大小。** 旧模型里「盘上分片文件有
多大」就是「这个分片下了多少」的真相；新模型只有一个文件，没法从文件
大小推出每个分片各下了多少，所以这个真相搬到了会话文件里。

**会话文件里记的字节数必须小于等于盘上真实存在的字节数。** 靠顺序
保证：先把数据文件 `fsync` 落盘，再写会话文件。这样崩了之后会话
记的数只会比盘上少（少的那部分重下），绝不会比盘上多（多了就跳过
了没下到的字节 → 文件里留一段零 → 大小正常内容全错）。

第一原则不变：**文件不能坏，速度可以慢。**
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from . import work_dir


def _unlink_with_retry(path: Path, attempts: int = 20, delay: float = 0.05) -> bool:
    """删文件，失败就重试。

    Windows 上文件被别的句柄打开时 unlink 会抛 PermissionError。
    分片任务取消后还在收尾，句柄要过一会儿才释放，所以重试几次。

    macOS 上第一次就成功，这条路径主要是给 Windows 用的。
    """
    for i in range(attempts):
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if i == attempts - 1:
                return False
            time.sleep(delay)
    return False


class AssemblerError(Exception):
    pass


class FileAssembler:
    """把一个下载的所有分片写进同一个文件。

    用法：

    ```
    asm = FileAssembler(destination, part_path=..., total_size=1024)
    asm.open_part(fresh=True)          # 新建并预分配
    asm.open_chunk(0, 0, end_offset=512)
    asm.append_limited(b"..." , 0, limit=512)
    asm.flush_durable()                 # fsync，记账变成「已落盘」
    asm.finalize([0, 1])                # 校验 + os.replace
    ```
    """

    def __init__(
        self,
        destination: Path,
        part_path: Path | None = None,
        total_size: int | None = None,
    ) -> None:
        self.destination = Path(destination)
        #: 真正写数据的临时文件。**必须与目标文件同卷**——
        #: 收尾那一步是 `os.replace`，它不能跨文件系统。
        self._path = Path(part_path) if part_path is not None else work_dir.part_path(self.destination)
        #: 文件总长。用来预分配和收尾时核对「有没有铺满」。
        self._total_size = int(total_size) if total_size else None
        self._handle: BinaryIO | None = None
        #: 保护 seek+write 这一对操作。**只锁这一对，不锁整个写流程**——
        #: 分片锁（`_chunk_locks`）负责「同一分片串行」，这把锁负责
        #: 「同一个句柄的偏移量不被别的分片改掉」。
        self._write_lock = threading.Lock()
        self._chunk_locks: dict[int, threading.Lock] = {}
        self._chunk_starts: dict[int, int] = {}
        #: 每个分片**已经写进文件**的字节数（还没 fsync）。
        self._chunk_written: dict[int, int] = {}
        #: 每个分片**已 fsync 落盘**的字节数。会话文件记的是这个值。
        self._chunk_durable: dict[int, int] = {}
        #: 每个分片**应该**有多长（区间长度）。
        #:
        #: 收尾前要拿它核对账——长度不对说明这个分片没下完（空洞）
        #: 或者下多了（溢出覆盖邻居）。两种都产出「大小正常、内容全错」
        #: 的文件。
        self._chunk_lengths: dict[int, int] = {}
        #: 每个分片最后一次写入的时刻
        self._chunk_updated: dict[int, float] = {}
        #: 每个分片**首次**写入的时刻——「这个分片从什么时候开始下」
        self._chunk_started: dict[int, float] = {}
        #: 每个分片**写满**的时刻——「这个分片什么时候下完的」
        self._chunk_finished: dict[int, float] = {}
        self._queue_lock = threading.Lock()
        #: 实际写进文件的总字节数。用来在界面上展示「写放大降到多少」。
        self.bytes_written_total = 0

    # -- 临时文件 ----------------------------------------------------

    @property
    def part_path(self) -> Path:
        """数据临时文件的路径。"""
        return self._path

    def open_part(self, *, fresh: bool) -> None:
        """打开（必要时新建）数据临时文件。

        `fresh=True` 表示这是一次全新的下载——文件从零开始，旧的残留
        字节必须清掉。旧模型靠「截断分片文件」清残留，新模型只有一个
        文件，直接整体重置。

        `fresh=False` 表示续传——文件里已经有下过的字节，**一个字都不能
        动**。
        """
        with self._queue_lock:
            if self._handle is not None:
                return
            self._path.parent.mkdir(parents=True, exist_ok=True)
            if fresh and self._path.exists():
                # 截断到 0：残留字节全清。
                try:
                    self._path.unlink()
                except OSError:
                    pass
            # 先建再开——`r+b` 不会创建文件。
            if not self._path.exists():
                self._path.touch()
            handle = open(self._path, "r+b")  # noqa: SIM115
            if self._total_size and self._total_size > 0:
                # 预分配。文件长度一次到位，FS 对象不用反复扩，
                # 写完直接 rename 过去也不会因为「文件在长大」而碎片化。
                handle.truncate(self._total_size)
            self._handle = handle

    def _ensure_open(self) -> None:
        """还没打开数据文件就打开它。

        流程层会显式调 `open_part(fresh=...)`（它要决定「续传」还是
        「从头下」）。直接用 assembler 的调用方（测试、将来的别的
        使用者）没这个概念——它们只是想「登记一个分片然后往里写」。

        这时按「从头开始」处理：文件是新建的，没有旧字节要清。
        """
        with self._queue_lock:
            if self._handle is not None:
                return
        self.open_part(fresh=True)

    def file_size_on_disk(self) -> int:
        """数据文件在盘上多大（用于核对有没有被外部改动过）。"""
        try:
            return self._path.stat().st_size
        except OSError:
            return 0

    def data_file_intact(self) -> bool:
        """数据文件还是我们打开的那一个吗？

        **重试前的守卫。** 旧模型里每个分片一个文件，重试前拿
        「分片文件大小」跟记账比对，对不上就报错——那是防「盘上的
        文件被别人动过」（删了又建、截断了），避免重试时把已下载的
        数据覆盖成错位的内容。

        共享文件模型下没有「分片文件大小」可比，但同一件事要看：
        **我们打开的那个文件还在不在原位**。文件被删了又建了一个
        同名的、或者被截断了，我们往里写就会写到一个错误的地方。

        判据两条：inode 没变（还是同一个文件）、长度没变（没被
        截断）。两条都是 O(1) 的 stat。
        """
        with self._queue_lock:
            handle = self._handle
        if handle is None:
            return False
        try:
            opened = os.fstat(handle.fileno())
            current = self._path.stat()
        except OSError:
            return False
        if opened.st_ino != current.st_ino or opened.st_dev != current.st_dev:
            # 路径指向的已经不是我们打开的那个文件了。
            return False
        if self._total_size and current.st_size != self._total_size:
            # 长度变了——被截断或被扩过。数据不可信。
            return False
        return not self._total_size or current.st_size == self._total_size

    # -- 分片登记 ----------------------------------------------------

    def open_chunk(
        self,
        chunk_id: int,
        start_offset: int,
        resume: bool = True,
        end_offset: int | None = None,
        resume_bytes: int | None = None,
    ) -> None:
        """登记一个分片，记下它在文件里的区间。

        `resume_bytes` 是「这个分片已经有多少字节下好了」。

        - 续传（`resume=True`）：传会话文件里记的**已落盘**字节数。
          它小于等于盘上真实字节数（写会话前先 fsync 保证了这一点），
          所以从这个位置接着写不会覆盖掉任何没下到的字节。
        - 新分片（`resume=False`）：`resume_bytes` 忽略不计，从 0 开始。
          区间里残留的旧字节会被新下载的字节覆盖掉——旧模型靠截断清
          残留，新模型靠「这段区间一定会被重新写一遍」。

        `end_offset` 是这个分片在最终文件里的结束位置。给了就记下
        「这个分片应该有多长」，收尾前拿它核对账。
        """
        self._ensure_open()
        with self._queue_lock:
            if chunk_id in self._chunk_locks:
                return
            self._chunk_locks[chunk_id] = threading.Lock()
            self._chunk_starts[chunk_id] = int(start_offset)
            already = int(resume_bytes or 0) if resume else 0
            if already < 0:
                already = 0
            self._chunk_written[chunk_id] = already
            self._chunk_durable[chunk_id] = already
            if end_offset is not None:
                self._chunk_lengths[chunk_id] = max(0, int(end_offset) - int(start_offset))

    def partial_path(self, chunk_id: int) -> Path:
        """**旧模型遗留的接口**。

        新模型没有「每个分片一个文件」了，这个方法返回的是共享的
        数据文件。保留它是为了让读分片内容的调用方（字节比对、
        调试用）不用改签名——**它返回的是整个文件，不是某个分片**。
        """
        return self._path

    def chunk_offset(self, chunk_id: int) -> int:
        """这个分片在文件里的起始偏移。"""
        with self._queue_lock:
            return self._chunk_starts.get(chunk_id, 0)

    # -- 写入 --------------------------------------------------------

    def append(self, data: bytes, chunk_id: int) -> int:
        """往分片追加字节，返回写入量。"""
        return self.append_limited(data, chunk_id, limit=None)[0]

    def append_limited(
        self,
        data: bytes,
        chunk_id: int,
        limit: int | Callable[[], int | None] | None,
    ) -> tuple[int, bool]:
        """追加字节，但**不超过** `limit`（绝对偏移上限）。

        返回 `(写入量, 是否因为到达上限而截断)`。

        **为什么需要上限。** 动态分段会在下载过程中把一个在途分片
        对半拆开——旧分片的区间随之缩短。那一路传输的 HTTP 请求
        已经带着旧的 Range 发出去了，服务器还会继续发字节。如果照单
        全收，这些字节就写到了新分片的区间里，两个分片的内容重叠，
        最后落成的文件是坏的，而且**大小看着正常**，极难发现。

        所以写入前先看上限，超出的部分丢掉。最多丢一个数据块
        （64 KB），换来的是「文件一定是对的」。

        **`limit` 可以传一个取值函数。** 这是必须的：拆分线程会在
        传输线程读上限的同一瞬间把上限改小。取值函数在**分片锁内**
        调用，于是「读上限」和「写字节」是原子的——拆分线程想改
        上限也得先拿这把锁。

        传函数时的时序：
        1. 传输线程拿锁 → 调 limit() 拿到当前上限 → 写。
        2. 拆分线程等锁 → 拿到锁 → 砍掉超出部分（`shrink_chunk`）。

        两步都拿同一把锁，所以不会出现「上限是旧的、字节已经写下去
        了」的交叉状态。
        """
        with self._queue_lock:
            lock = self._chunk_locks.get(chunk_id)
            handle = self._handle
            start = self._chunk_starts.get(chunk_id, 0)
            written = self._chunk_written.get(chunk_id, 0)
        if lock is None or handle is None:
            raise AssemblerError(f"chunk {chunk_id} is not open")

        truncated = False
        with lock:
            # `pos` 现在就是**文件里的绝对偏移**——新模型里分片起点
            # 和文件偏移是同一个坐标系，不需要再换算（旧模型要减掉
            # 分片内的相对偏移，换算错了会让第二个分片写进两倍于它
            # 应有的数据）。
            pos = start + written
            current_limit = limit() if callable(limit) else limit
            if current_limit is not None:
                if pos >= current_limit:
                    return 0, True
                if pos + len(data) > current_limit:
                    data = data[: current_limit - pos]
                    truncated = True
            with self._write_lock:
                handle.seek(pos)
                handle.write(data)
            written += len(data)
        n = len(data)
        with self._queue_lock:
            self._chunk_written[chunk_id] = written
            self.bytes_written_total += n
            now = time.monotonic()
            # 每个分片自己的最后写入时刻。详情页的「耗时」列用它——
            # 所有分片显示同一个值是没意义的。
            self._chunk_updated[chunk_id] = now
            # **首次写入 = 这个分片开始下载的时刻。**
            # 详情页的「耗时」列要的是「这个分片下了多久」，
            # 不是「距上次写入多久」——后者对已完成的分片会一直涨，
            # 越老的分片数字越大，看着像卡住了。
            self._chunk_started.setdefault(chunk_id, now)
            # **写满 = 这个分片下完的时刻。**
            length = self._chunk_lengths.get(chunk_id)
            if length is not None and written >= length:
                self._chunk_finished.setdefault(chunk_id, now)
        return n, truncated

    def shrink_chunk(self, chunk_id: int, new_end: int) -> int:
        """把分片的结束位置往前挪（动态分段把在途分片拆开时调）。

        **新模型里不截断文件。** 共享文件不能截断——截一刀会毁掉
        邻居分片的数据。

        那多出来的字节怎么办？**它本来就不会存在。** 拆分点一定落在
        「已经写过的位置」之后，写入又有上限，所以拆点之后不会有任何
        字节。所以这里只需要把「这个分片应该有多长」改小。

        返回被砍掉的字节数（正常情况下是 0）。
        """
        with self._queue_lock:
            lock = self._chunk_locks.get(chunk_id)
            start = self._chunk_starts.get(chunk_id, 0)
        keep = max(0, new_end - start)
        if lock is not None:
            # **必须与写分片拿同一把锁。** 否则拆分线程改长度的
            # 瞬间，传输线程可能正在往这个区间里写——两个线程对
            # 「这个分片有多长」的认知就会错开。
            with lock, self._queue_lock:
                # **区间变短了，「应该有多长」也要跟着变。**
                # 收尾前要拿它核对账——不更新的话会拿旧长度去核对
                # 新内容，误判成「分片损坏」，好端端的下载合并不了。
                self._chunk_lengths[chunk_id] = keep
                written = self._chunk_written.get(chunk_id, 0)
                if written > keep:
                    # 写过的字节比新区间还多——那些字节落在新分片
                    # 的区间里，由新分片重新下载覆盖。**本分片的
                    # 记账要压到新区间长度**，否则收尾核对会认为
                    # 这个分片超长。
                    self._chunk_written[chunk_id] = keep
                    self._chunk_durable[chunk_id] = min(
                        self._chunk_durable.get(chunk_id, 0), keep
                    )
                    return written - keep
        return 0

    def set_chunk_length(self, chunk_id: int, end_offset: int) -> None:
        """更新「这个分片应该有多长」。

        动态分段把一个**不在途**的分片拆开时用：区间缩短了，
        但盘上已经写好的字节仍然有效（那部分区间没变），
        只是「应该有多长」这个记录要跟着改。
        """
        with self._queue_lock:
            lock = self._chunk_locks.get(chunk_id)
            start = self._chunk_starts.get(chunk_id, 0)
        keep = max(0, end_offset - start)
        if lock is not None:
            with lock, self._queue_lock:
                self._chunk_lengths[chunk_id] = keep
                written = self._chunk_written.get(chunk_id, 0)
                if written > keep:
                    # 同 `shrink_chunk`：写超了的部分归新分片。
                    self._chunk_written[chunk_id] = keep
                    self._chunk_durable[chunk_id] = min(
                        self._chunk_durable.get(chunk_id, 0), keep
                    )
        else:
            with self._queue_lock:
                self._chunk_lengths[chunk_id] = keep

    # -- 记账 --------------------------------------------------------

    def chunk_updated_at(self, chunk_id: int) -> float | None:
        """这个分片最后一次写入的时刻（monotonic 秒）。"""
        with self._queue_lock:
            return self._chunk_updated.get(chunk_id)

    def chunk_started_at(self, chunk_id: int) -> float | None:
        """这个分片**首次**写入的时刻（monotonic 秒）。

        没有就是「还没开始写」。详情页的「耗时」列用它算
        「还在下载中的分片已经花了多久」。
        """
        with self._queue_lock:
            return self._chunk_started.get(chunk_id)

    def chunk_finished_at(self, chunk_id: int) -> float | None:
        """这个分片**写满**的时刻（monotonic 秒）。

        没有就是「还没下完」。
        """
        with self._queue_lock:
            return self._chunk_finished.get(chunk_id)

    def chunk_bytes_on_disk(self, chunk_id: int) -> int:
        """这个分片**已落盘**（已 fsync）的字节数。

        **跟 `bytes_written()` 的区别**：后者是「已经写进文件但可能
        还在内核缓冲里」，前者是「已经 fsync 到盘上」。会话文件记的
        是这个值——它是续传时唯一可信的「下到哪儿了」。

        重连时 Range 头按这个值往后推——从「服务器发过的量」推算
        会在丢包时多下一段重复数据。
        """
        with self._queue_lock:
            return self._chunk_durable.get(chunk_id, 0)

    def bytes_written(self, chunk_id: int) -> int:
        """这个分片已经写进文件的字节数。

        跟 `chunk_bytes_on_disk()` 的区别：后者是「已 fsync 的量」。
        """
        with self._queue_lock:
            return self._chunk_written.get(chunk_id, 0)

    def durable_bytes(self, chunk_id: int) -> int:
        """已 fsync 落盘的字节数（`chunk_bytes_on_disk` 的别名）。"""
        return self.chunk_bytes_on_disk(chunk_id)

    def flush_durable(self) -> None:
        """把数据 flush + fsync 到盘上，并把「已落盘字节数」推到最新。

        **写会话文件之前必须调它。** 顺序反过来会出现这种情况：
        会话文件说「这个分片下了 1000 字节」，但那 1000 字节还在
        核心里没落盘——机器断电后盘上只有 500 字节，续传从 1000 接着
        下，中间 500 字节永远是零。**大小正常，内容全错。**

        取写锁再 fsync：fsync 期间正在写的分片不能被算进「已落盘」。
        """
        with self._queue_lock:
            handle = self._handle
        if handle is None:
            return
        with self._write_lock:
            handle.flush()
            os.fsync(handle.fileno())
            with self._queue_lock:
                for chunk_id, written in self._chunk_written.items():
                    self._chunk_durable[chunk_id] = written

    def close_chunk(self, chunk_id: int) -> None:
        """**旧模型遗留的接口**（新模型没有分片句柄了）。

        保留是为了不打断外部调用；它什么也不做——共享文件只有一个
        句柄，生命周期由 `close_all()` 管。
        """

    # -- 收尾 --------------------------------------------------------

    def finalize(self, chunks_in_order: list) -> None:
        """校验布局，然后把临时文件改名成目标文件。

        `chunks_in_order` 是分片列表：可以是 `Chunk` 对象（有 `.id` /
        `.start` / `.end`），也可以只是 id 列表（那样就用登记时记下的
        起点）。

        **不复制任何数据。** 旧模型在这里把全部分片读出来再写一遍
        （磁盘写入 1 遍 + 读取 1 遍），新模型只是改名（`os.replace`
        在同一目录内是原子的）。

        校验两件事：

        1. 每个分片的记账写入量 == 它的区间长度。少了说明这个分片
           没下完（那段会留零），多了说明写越界。
        2. 所有分片的区间首尾相接，正好铺满 `[0, 总长)`——不能有
           空洞，也不能有重叠。

        两种情况都产出「大小正常、内容全错」的文件，所以必须在这里
        拦住——拦晚了目标文件已经替换上去了。
        """
        with self._queue_lock:
            handle = self._handle
            lengths = dict(self._chunk_lengths)
            written = dict(self._chunk_written)
            starts = dict(self._chunk_starts)
            self._chunk_locks.clear()

        pairs: list[tuple[int, int]] = []
        for item in chunks_in_order:
            if isinstance(item, int):
                # 旧调用方式：只给 id，起点用登记时记下的。
                if item not in starts:
                    raise AssemblerError(f"分片 {item} 没有登记过")
                pairs.append((item, starts[item]))
            else:
                pairs.append((item.id, item.start))
        ordered = sorted(pairs, key=lambda pair: pair[1])
        if not ordered:
            raise AssemblerError("没有可落盘的分片")

        cursor = 0
        for chunk_id, start in ordered:
            if start != cursor:
                raise AssemblerError(
                    f"分片 {chunk_id} 的起点不对：应为 {cursor}，实际 {start}"
                    "（分片之间有空洞或重叠）"
                )
            length = lengths.get(chunk_id)
            if length is None:
                raise AssemblerError(f"分片 {chunk_id} 没有记录长度，无法核对")
            if written.get(chunk_id, 0) != length:
                raise AssemblerError(
                    f"分片 {chunk_id} 的长度不对："
                    f"应为 {length} 字节，盘上是 {written.get(chunk_id, 0)} 字节"
                )
            cursor += length
        if self._total_size and cursor != self._total_size:
            raise AssemblerError(
                f"分片加起来是 {cursor} 字节，文件总长 {self._total_size} 字节"
            )

        if handle is not None:
            with self._write_lock:
                handle.flush()
                os.fsync(handle.fileno())
            handle.close()
            with self._queue_lock:
                self._handle = None

        self.destination.parent.mkdir(parents=True, exist_ok=True)
        # 原子替换——用户不会看到一个写了一半的目标文件。
        #
        # 用 os.replace 而不是 unlink + rename：
        #   - POSIX 上 rename 静默覆盖，但 unlink + rename 中间有
        #     一个「目标文件不存在」的空窗，别人可能抓到。
        #   - Windows 上 Path.rename 在目标已存在时直接抛
        #     FileExistsError，目标正被占用时 unlink 也会失败。
        # os.replace 是跨平台的原子覆盖，语义一致。
        os.replace(self._path, self.destination)

    def close_all(self) -> None:
        """关掉数据文件的句柄。

        Windows 上文件被打开时删不掉。取消任务要删临时文件，得先
        把句柄关掉——POSIX 上删打开的文件只是延迟释放 inode，
        Windows 上直接 PermissionError。
        """
        with self._queue_lock:
            handle = self._handle
            self._handle = None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def cleanup_partials(self) -> None:
        """删掉数据临时文件（取消任务时用）。

        Windows 上正在被写的文件删不掉——unlink 抛 PermissionError。
        所以要重试：分片任务收到取消信号后会停下，句柄随之释放，
        删就能成功。

        **也扫旧模型留下的分片文件。** 升级前的版本留下的一堆
        `<key>.sdm.partial-*` 不清掉的话会一直占着磁盘，而且下次
        同名下载时可能被当成「已经下好的字节」接着下，产出的是一
        个大小正常、内容全错的文件。

        漏掉的后果很严重：**脏分片留在盘上**，下次续传会拿它
        当「已经下好的字节」接着下，产出的是一个大小正常、
        内容全错的文件。实测（2026-10-30）：用户下的 4 个文件
        全部损坏，每个分片的前 64KB 都等于文件开头。
        """
        self.close_all()
        to_delete = [self._path]
        # 局部变量不叫 `paths`——`sdm.paths` 是本项目的一个模块，
        # 静态检查器会把 `paths.xxx` 当成跨模块引用来查。
        try:
            key = work_dir.task_key(self.destination)
            root = work_dir.work_root()
            if root.is_dir():
                for found in root.glob(f"{key}{work_dir.PARTIAL_INFIX}*"):
                    to_delete.append(found)
        except OSError:
            pass
        for path in to_delete:
            _unlink_with_retry(path)
