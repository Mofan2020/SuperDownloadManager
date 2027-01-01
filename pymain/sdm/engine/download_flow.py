"""下载流：一次完整下载的编排。

对应 Swift 版 Engine/DownloadFlow.swift。

流程：
1. 探测（拿总长度、是否支持 Range、真实文件名）。
2. 恢复：盘上有会话文件就按它的布局续传，并校验资源有没有变。
3. 规划分片；**下载过程中分片布局会持续变化**（规格 §1.2）。
4. 并发跑分片 worker，字节边收边落盘。
5. 全部分片完成后合并成目标文件，写 sidecar，删会话文件。

**为什么第 2 步要扫盘**：暂停/取消/崩溃都会留下分片临时文件。
不扫盘的话，续传会从 0 开始重下，续传功能等于没有。

**为什么第 3 步的布局是动态的**：规格 §1.2 要求「不是开始时一次性
切死分片」。分片布局在下载过程中由 `DynamicPlanner` 持续拆分，
会话文件负责把这个布局记下来，崩溃之后才能原样接着下。
"""

from __future__ import annotations

import asyncio
import enum
import hashlib
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from ..logging_setup import CAT_ENGINE, CAT_STORE, get_logger
from . import work_dir
from .content_sniffer import ContentProbe, ProbeError
from .errors import RETRYABLE_BY_DEFAULT, ErrorCategory, TaskError
from .file_assembler import FileAssembler
from .http_downloader import DownloadError, DownloadFailure, HTTPDownloader
from .progress_channel import ChunkProgress, ProgressChannel
from .range_planner import (
    Chunk,
    ConnectionGovernor,
    DynamicPlanner,
    InvalidSessionLayout,
    RangeStrategy,
)
from .resume_state import ResumeState
from .session_state import SessionChunk, SessionState
from .speed_limiter import SpeedLimiter
from .task_queue import ConnectionBudget

log = get_logger()


class FlowError(Exception):
    """下载流程的错误分类。"""

    def __init__(
        self,
        kind: str,
        detail: str = "",
        category: ErrorCategory | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail
        #: 显式指定的错误类别。规格 §5.1 的分类靠它——
        #: 「探测时拿到 404」和「探测时 DNS 解析失败」都是
        #: probe_failed，但前者是 `not_found`、后者是 `network`，
        #: 重试策略完全不一样。
        self._category = category
        self.status = status

    @property
    def category(self) -> ErrorCategory:
        """这个错误对应的规格 §5.1 类别。"""
        if self._category is not None:
            return self._category
        return _FLOW_CATEGORY.get(self.kind, ErrorCategory.UNKNOWN)

    def to_task_error(self) -> TaskError:
        return TaskError(
            category=self.category,
            detail=self.detail or str(self),
            status=self.status,
            # 用共享的默认可重试表，别自己写一份——之前这里漏了
            # `rate_limited`，429（被限流）被判成不可重试，可限流
            # 等一会儿就好，不该让用户手动重来。
            retryable=self.category in RETRYABLE_BY_DEFAULT,
        )


class FlowFailure(enum.Enum):
    PROBE_FAILED = "probe_failed"
    NO_CONTENT_LENGTH = "no_content_length"
    NOT_SEGMENTABLE = "not_segmentable"
    PARTIAL = "partial"
    MERGE_FAILED = "merge_failed"
    SIDECAR_FAILED = "sidecar_failed"
    EXPIRED_LINK = "expired_link"
    CANCELLED = "cancelled"
    #: 服务器不支持分块（对 Range 请求返回 200）——规格 §1.2.4。
    RANGE_UNSUPPORTED = "range_unsupported"
    #: 恢复时资源变了——规格 §1.3。
    STALE_SESSION = "stale_session"
    #: 磁盘写不进去——规格 §5.3。
    DISK_ERROR = "disk_error"


#: 流程级失败 → 规格 §5.1 的错误类别。
_FLOW_CATEGORY: dict[str, ErrorCategory] = {
    FlowFailure.PROBE_FAILED.value: ErrorCategory.NETWORK,
    FlowFailure.NO_CONTENT_LENGTH.value: ErrorCategory.CLIENT_ERROR,
    FlowFailure.PARTIAL.value: ErrorCategory.NETWORK,
    FlowFailure.MERGE_FAILED.value: ErrorCategory.DISK,
    FlowFailure.SIDECAR_FAILED.value: ErrorCategory.DISK,
    FlowFailure.EXPIRED_LINK.value: ErrorCategory.AUTH,
    FlowFailure.RANGE_UNSUPPORTED.value: ErrorCategory.RANGE_ERROR,
    FlowFailure.STALE_SESSION.value: ErrorCategory.STALE_SESSION,
    FlowFailure.DISK_ERROR.value: ErrorCategory.DISK,
}


#: 资源标识的中文名，给「服务器文件已变化」的错误详情用。
_STALE_LABELS = {
    "etag": "ETag",
    "last_modified": "Last-Modified",
    "content_length": "文件大小",
}


def _stale_detail(reason: str) -> str:
    """「资源变了」的错误详情。"""
    label = _STALE_LABELS.get(reason, reason)
    return f"资源标识 {label} 与下载开始时不一致"


@dataclass
class FlowOutcome:
    destination: Path
    bytes_written: int
    elapsed: float
    checksum: str | None = None
    checksum_algorithm: str | None = None
    server_supports_ranges: bool = True


class DownloadFlow:
    """一次下载的完整执行体。

    用法：
        flow = DownloadFlow(url=..., destination=...)
        await flow.run()
    """

    def __init__(
        self,
        url: str,
        destination: Path,
        strategy: RangeStrategy | None = None,
        parallelism_cap: int = 32,
        limiter: SpeedLimiter | None = None,
        downloader: HTTPDownloader | None = None,
        progress_channel: ProgressChannel | None = None,
        headers: dict[str, str] | None = None,
        initial_connections: int | None = None,
        chunk_count: int | None = None,
        checksum_algorithm: str | None = None,
        probe: ContentProbe | None = None,
        probe_error: ProbeError | None = None,
        budget: ConnectionBudget | None = None,
        fair_waiters: bool = True,
        backoff_policy: str = "adaptive",
        ssd_protection: bool = True,
    ) -> None:
        self.url = url
        self.destination = Path(destination)
        self.strategy = strategy or RangeStrategy()
        self.parallelism_cap = max(1, parallelism_cap)
        #: 名额等待是否 FIFO。`False` = 旧行为（v2.3.2 的「唤醒全部
        #: 等待者重新抢」），只给复现旧实验数字用。
        self.fair_waiters = fair_waiters
        #: 瞬时错误退避策略。`"adaptive"` = 新的自适应冷却；
        #: `"fixed5"` = 旧行为（每次错误减半 + 固定 5 秒冷却），
        #: 给复现 v2.3.2 的实验三数字用。
        self.backoff_policy = backoff_policy
        #: 固态硬盘保护：会话文件按最小间隔节流写盘。关掉之后每个
        #: tick 都会写（排查用）。
        self.ssd_protection = ssd_protection
        self.limiter = limiter or SpeedLimiter(0)
        self.downloader = downloader or HTTPDownloader()
        self.progress_channel = progress_channel or ProgressChannel()
        self.headers = headers or {}
        #: 初始连接数（规格 §1.2.3「初始连接数保守」）。
        self.initial_connections = max(
            1,
            min(
                initial_connections if initial_connections is not None else self.strategy.initial_chunks,
                self.parallelism_cap,
            ),
        )
        #: 目标分片数。None = 用策略里的 `default_chunks`。
        self.chunk_count = chunk_count
        self.checksum_algorithm = checksum_algorithm
        #: 调用方已经探好的结果。有就直接用，**不再探第二次**。
        #:
        #: 引擎层为了拿真实文件名和总长度会先探一次，流程层
        #: 原先又探一次——两次探测 = 两个 RTT。用户看到的是
        #: 「下载卡在 0 KB/s」，实测这条链路上服务器光建连就
        #: 要 2.5 秒，两次探测就是 5 秒纯等待，还没有任何提示。
        self._probe_hint = probe
        #: 调用方探测时拿到的错误。有就直接抛，**不再探第二次**。
        #:
        #: 探测本身已经带重试和预算了，重复探一次只是把同一个
        #: 错误再等一遍（用户等的是两倍时间，看到的是同一个错）。
        self._probe_error = probe_error
        self._cancelled = False
        self._chunk_tasks: set[asyncio.Task] = set()
        self._assembler: FileAssembler | None = None
        self._planner: DynamicPlanner | None = None
        self._governor = ConnectionGovernor(
            self.initial_connections,
            self.parallelism_cap,
            fair_waiters=self.fair_waiters,
        )
        #: 空闲 worker 等新分片的轮询间隔（秒）。
        #:
        #: 拆不动但还没下完时，worker 得等着别人切出新分片。20 毫秒
        #: 足够跟得上，又不至于让几十个 worker 空转烧 CPU。
        self._idle_poll = 0.02
        #: **worker 因为「拆不出新分片」而空等的次数。**
        #:
        #: 这个计数是长尾修复的**直接证据**：worker 空等，说明
        #: 「当前没有可拆的活，但下载还没完」——这一刻如果 worker
        #: 直接退出，那条连接就永久没了，末尾的活只能由剩下的连接
        #: 慢慢磨。修复后它等着，切出新分片的 worker 会把活分过来。
        #:
        #: 暴露出来是为了让测试能盯住这个行为本身（而不是只盯
        #: 「末尾速度够不够快」这种间接指标）。
        self.worker_idle_waits = 0
        #: worker **提前下班**的次数（下载还没完就退出）。
        #:
        #: **这个数必须恒为 0。** 非零就说明还有 worker 在活没干完
        #: 的时候跑了——那正是长尾的成因。
        self.workers_exited_early = 0
        #: 当前活着的 worker 数。
        self._live_workers = 0
        #: **空转到「没救了」的上限（秒）。**
        #:
        #: worker 拿不到活时会一直等（这是长尾修复的一部分）。但
        #: 「一直等」有个前提：总会有别的 worker 切出新分片，或者
        #: 总有在途的分片在推进。
        #:
        #: 万一这个前提不成立（分片既不在待办队列也不在途、还
        #: 永远完不成），worker 就会**永远空转**——下载挂在「下载
        #: 中」，一个字节都不动。Windows CI 上真的挂过一次。
        #:
        #: 所以加一道保险：**没有任何在途分片、而且超过这个时间
        #: 一个字节都没进展，就报错退出**。宁可失败，也不要永远
        #: 假装在下载。
        self._idle_deadline_sec = 30.0
        #: 下载**还没完**的时候，存活 worker 数的最低值。
        #:
        #: 这是长尾的直接度量：连接数是随着 worker 一起消失的，
        #: 所以「活着的 worker 越来越少」就等于「速度越来越慢」。
        #: 好的实现里这个数应该一直是满的（= 并发上限），
        #: 直到最后一刻才一起下班。
        self.min_live_workers = 0
        #: 每个分片开始传输的时刻，用于算该分片自己的耗时
        self._chunk_started_at: dict[int, float] = {}
        #: 规划好的分片布局。详情面板要展示真实的分片状态，
        #: Swift 版这里是「合成的」（假的），这里是真的。
        self.planned_chunks: list[Chunk] = []
        #: 分片进度回调。引擎用它把分片状态同步到任务快照。
        self.on_chunk_progress: Callable[[list[dict]], None] | None = None
        #: 服务器支不支持分块。False 时整个任务退化成单流下载。
        self.server_supports_ranges = True
        #: 最近一次失败的结构化错误。
        self.last_error: TaskError | None = None
        #: 最近一次收到字节的时刻。连接数放开要看它——卡住的时候
        #: 加连接没有意义。
        self._last_progress_at = time.monotonic()
        #: 每个分片实际下载耗时（秒）。详情页的「耗时」列用它。
        self._chunk_elapsed: dict[int, float] = {}
        #: 退避过一次的标记——单流回退只做一次。
        self._fell_back = False
        #: 「资源变了」之后自动从头开始过。
        #:
        #: 引擎靠它给用户一个提示（「服务器上的文件已变化，已重新
        #: 开始下载」）——资源真的变了，本来就只能重下，但必须说清楚，
        #: 不然用户以为续传又失灵了。
        self.stale_restarted = False
        #: 「资源变了」的回退只做一次。
        self._stale_fallback = False
        self._probe: ContentProbe | None = None
        #: 上次写进会话文件的内容（序列化后的字符串）。
        #:
        #: **用来节流**：内容没变就不重写那个文件。每 2 秒无条件
        #: 重写一次几百个分片的 JSON，是实打实的 SSD 写入量。
        #:
        #: 初值是 None——跟任何内容都不一样，所以第一次一定写。
        self._last_session_payload: str | None = None
        #: 上次写进会话文件的分片布局（(id, start, end) 的元组）。
        #: 布局一变必须立刻写——续传靠的就是 id 与区间的对应关系。
        self._last_session_layout: tuple | None = None
        #: 上次写会话文件的时刻（monotonic 秒）。
        self._last_session_write = 0.0
        #: 会话文件的最小写入间隔（秒）。进度一直在变，不设这个的话
        #: 2 秒一次的循环每次都会重写几百个分片的 JSON。
        self._session_min_interval = 5.0

        #: 全局连接预算分给这个任务的份额（由引擎在启动时计算并设置）。
        #: Governor 的 limit 不能超过这个值。
        self._slot_limit = self.parallelism_cap
        #: 瞬时错误（429/5xx/timeout/网络错误）触发的回退冷却截止时间。
        self._error_backoff_until = 0.0
        #: 连续错误次数。驱动冷却时长（1s → 2s → 4s → …）。
        self._error_streak = 0
        #: 上一次错误发生的时刻。用来判断「服务器是不是已经恢复了」。
        self._last_error_at = 0.0
        #: 上一次真正减半连接数的时刻。
        #:
        #: **减半按时间窗口聚合。** `on_transient_error` 是每个分片的
        #: 每次重试都调用的——32 个连接同时撞上 429 就是 32 次回调，
        #: 不聚合的话连接数会被一路砍到 1，比限流本身还糟。
        self._last_halved_at = 0.0
        #: 减半的聚合窗口（秒）。窗口内的重复错误只延长冷却。
        self._halve_window = 1.0
        #: 冷却时长的基准值与上限（秒）。
        self._base_backoff = 1.0
        self._max_backoff = 30.0
        #: **全局硬池**：所有任务从这里拿连接名额。
        #:
        #: 没有它的话，份额切换的那一瞬间会超发——第一个任务独占时
        #: 已经开了 32 条，第二个任务进来后份额降到 16，但**已经在传
        #: 的连接砍不断**，总量会冲到 48。硬池保证同时在传的连接数
        #: 永远不超过全局上限。
        #:
        #: 没有传就用一个自己的私有池（上限 = 本任务的 parallelism_cap），
        #: 行为跟以前一样——独立跑一个 flow 时不该被别的任务影响。
        self._budget = budget or ConnectionBudget(cap=self.parallelism_cap)
        #: 真正在传的分片数（占到全局预算的那种）。
        self._active_transfers = 0

    # -- 对外状态 ----------------------------------------------------

    @property
    def active_connections(self) -> int:
        """当前同时在传的分片数。详情面板要显示「连接数」。

        **数的是「真正在传」的，不是「占着名额等预算」的。**
        Governor 的 running 把等全局预算的 worker 也算上了——
        那个连接还没建，只是排队。报出去会让用户看到「32 条连接」
        而实际只传了 8 条。
        """
        return self._active_transfers

    @property
    def chunk_count_now(self) -> int:
        return self._planner.chunk_count if self._planner else 0

    def cancel(self) -> None:
        """请求中止当前下载。

        置标志 + 取消所有在途的分片任务。标志给「还没起跑」的分片用，
        取消给「已经在传」的分片用——两者都需要，光设标志的话
        已经在传的分片会把整个文件下完（实测踩过）。

        分片临时文件**不删**——暂停（pause）也走这条路，
        暂停要保留分片以便 resume 接着下。真正删除分片是
        引擎层 `cancel()` 的职责。
        """
        self._cancelled = True
        for task in list(self._chunk_tasks):
            if not task.done():
                task.cancel()

    def set_slot_limit(self, limit: int) -> None:
        """引擎给这个任务分配的连接上限。

        运行时可变：引擎会在任务启动/结束、其他任务启动/结束时
        重新计算并调用。limit 被夹在 [1, parallelism_cap]。
        """
        self._slot_limit = max(1, min(int(limit), self.parallelism_cap))
        if self._governor.limit > self._slot_limit:
            self._governor.set_limit(self._slot_limit)

    def _on_transient_error(self, err: DownloadError) -> None:
        """瞬时错误（429/5xx/timeout/网络错误）回调。

        服务器在报错时继续加连接只会让它更糟，所以：
        1. 立即把连接数减半（至少保留 1）。
        2. 进入冷却期，期间 `_ramp_connections` 不放开连接。

        **冷却时长是自适应的，不是固定的 5 秒。**

        固定 5 秒有个致命的问题：**它会跟服务器的故障周期对齐。**
        服务器每 5 秒来一次 1 秒的限流时，冷却刚结束、连接刚爬回
        峰值就又撞上下一次限流，于是又减半、又冷却——连接数长期被
        压在低位。本项目的对照实验实测过这个场景：周期突发下
        「减半 + 固定 5 秒」让完成时间从 11.70 秒涨到 55.14 秒
        （4.7 倍）；关掉退避的对照组虽然 429 更多，却快得多。

        现在的规则：
        - **连续错误越多，冷却越长**（1s → 2s → 4s → 8s → 16s，
          封顶 30 秒）。偶发错误只冷 1 秒，不拖慢整体。
        - **冷却时长加随机抖动**（最多 25%）。所有分片同时出错时
          冷却结束时刻错开，不会又变成一波齐发的冲击。
        - **尊重服务器的 `Retry-After`**：服务器说了等多久就等多久
          （下限是自适应算出来的值）。
        - **成功一段时间后重置计数**：服务器恢复了，冷却要跟着
          回到起点，否则一次早期故障会让整段下载都在长冷却里。
        - **减半有门槛**：连接数已经很小时不再减半（否则 32 个连接
          同时失败会一路减到 1）。

        **区分「分片内重试」和「任务级事件」**：一个分片的重试不该
        把整个任务的连接数砍半——那是 32 个 worker 各自的重试，
        一起把并发打到 1，比服务器限流本身还糟。所以这里按
        **时间窗口**聚合：窗口内的重复错误只触发一次减半。
        """
        now = time.monotonic()
        self._last_error_at = now
        if self.backoff_policy == "fixed5":
            # **旧行为（v2.3.2），只为复现实验数字保留。**
            # 每次错误都减半、冷却固定 5 秒，没有抖动、没有窗口聚合。
            # 默认不用它：固定 5 秒会跟周期性限流对齐，实测完成时间
            # 涨到 4.7 倍。
            current = self._governor.limit
            if current > 1:
                self._governor.set_limit(max(1, current // 2))
            self._error_backoff_until = now + 5.0
            log.info(
                CAT_ENGINE,
                f"下载 {self.destination.name} 遇瞬时错误 ({err.kind.value})，"
                f"连接数回退至 {self._governor.limit}，冷却 5s",
            )
            return
        # **一个时间窗口内只减半一次。**
        #
        # 这是关键：`on_transient_error` 是**每个分片的每次重试**都
        # 调用的。32 个连接同时撞上 429，32 次回调会把连接数
        # 32→16→8→4→2→1 —— 比限流本身还糟。
        #
        # 所以减半按时间窗口聚合：窗口内的重复错误只算一次。
        # 窗口取「上一次减半后经过的时间」，超过 1 秒才算新的一轮。
        if now - self._last_halved_at >= self._halve_window:
            current = self._governor.limit
            # **减半有门槛。** 连接数已经很小时再减就直接归零了
            # （下限是 1，但 1 条连接也等于「几乎停了」）。
            if current > 2:
                self._governor.set_limit(max(1, current // 2))
            self._last_halved_at = now
            # **连续轮次**（不是「连续回调次数」）决定冷却时长。
            # 同一窗口里的重复错误只延长冷却、不再加长下一轮的底数，
            # 否则一次限流风暴里 32 个回调会把冷却直接推到 30 秒。
            self._error_streak += 1

        # **连续错误越多，冷却越长。** 第一次 1 秒，之后翻倍，
        # 封顶 30 秒。
        backoff = min(
            self._base_backoff * (2 ** min(self._error_streak - 1, 5)),
            self._max_backoff,
        )
        # **加抖动。** 所有分片同时出错时，冷却结束时刻错开一点，
        # 不会变成又一波齐发的冲击。抖动最多 25%。
        backoff += random.uniform(0, backoff * 0.25)
        # **尊重 Retry-After。** 服务器明确说了等多久，就等那么久。
        if err.retry_after:
            backoff = max(backoff, float(err.retry_after))

        self._error_backoff_until = now + backoff
        log.info(
            CAT_ENGINE,
            f"下载 {self.destination.name} 遇瞬时错误 ({err.kind.value})，"
            f"连接数回退至 {self._governor.limit}，冷却 {backoff:.1f}s"
            f"（连续 {self._error_streak} 次）",
        )

    def _note_progress(self) -> None:
        """有字节进来了——记一笔「服务器是好的」。

        用来重置退避计数：连续稳定一段时间之后，下一次错误应该
        从最短的冷却开始，而不是接着上一轮的长冷却。
        """
        self._last_progress_at = time.monotonic()
        if self._error_streak and self._last_progress_at - self._last_error_at > 30.0:
            self._error_streak = 0
            self._last_halved_at = 0.0

    def close_partial_handles(self) -> None:
        """关掉分片文件的句柄。

        引擎层删除分片前调用。Windows 上文件被打开时删不掉
        （PermissionError），POSIX 上删打开的文件只是延迟释放 inode。

        句柄由 FileAssembler 缓存着——分片写完不立刻关，是为了
        同一分片的后续写入不用反复 open。任务结束时没人关它们，
        所以删除前得显式关。
        """
        assembler = self._assembler
        if assembler is None:
            return
        try:
            assembler.close_all()
        except Exception:
            pass

    def discard_partials(self) -> None:
        """删掉分片临时文件（引擎层取消任务时用）。

        公开方法——引擎层要通过它删，不能自己按文件名 glob 删。
        自己 glob 删会漏掉文件句柄：Windows 上文件还开着，
        unlink 直接 PermissionError，分片就留在下载目录里了。

        暂停（pause）不能调这个——暂停要保留分片。
        """
        self._cleanup_partials()
        self._remove_session()

    def _discard_session_partials(self) -> None:
        """把数据文件删掉（会话作废时调用）。

        **共享文件模型下只有一个文件**，不像旧模型那样一个分片一个
        文件。删掉它等于「这次下载的进度全没了」，所以只在明确
        要作废重来的时候才调。

        删不掉也没关系——从头开始时 `open_part(fresh=True)` 会
        重建它（重建时旧内容全清）。Windows 上文件被句柄占着时
        `unlink` 会抛 PermissionError，删是尽力而为，重建才是
        兜底。
        """
        path = work_dir.part_path(self.destination)
        try:
            path.unlink()
        except OSError:
            pass

    def _cleanup_partials(self) -> None:
        """删掉所有分片临时文件。

        取消或失败时调用。留着它们的后果是：用户取消后下载目录里
        躺着一堆 `.sdm.partial-N`，看起来像下载到一半的垃圾，
        而且下次同名任务会扫到它们。

        链接失效（403/410/451）**不**清理——那种情况下分片数据
        要留着，用户换新链接后能接着下。
        """
        assembler = self._assembler
        if assembler is None:
            return
        try:
            assembler.cleanup_partials()
        except Exception:
            pass

    # -- 主流程 ------------------------------------------------------

    async def run(self) -> FlowOutcome:
        """跑完一次下载。服务器不支持分块时自动退化成单流。"""
        try:
            return await self._run_once(use_range=True)
        except FlowError as err:
            if err.kind == FlowFailure.RANGE_UNSUPPORTED.value and not self._fell_back:
                # 规格 §1.2.4：服务器对 Range 请求返回 200 → 立刻回退
                # 为单流下载，不进行分块。
                self._fell_back = True
                self.server_supports_ranges = False
                log.notice(
                    CAT_ENGINE,
                    "服务器不支持分块请求（对 Range 返回 200），改用单流下载",
                )
                # 单流重来之前要把分片清干净——它们的区间是按分块
                # 算的，跟单流的内容对不上。
                self._cleanup_partials()
                self._remove_session()
                return await self._run_once(use_range=False)
            if err.kind == FlowFailure.STALE_SESSION.value and not self._stale_fallback:
                # **服务器上的文件变了 → 旧字节作废，从头开始。**
                #
                # 会话文件里的 ETag / 长度跟服务器现在的对不上，这个
                # 会话**永久**不可用。清掉它和分片，重新下一次——
                # **在同一个协程里重跑**，不新建后台任务。
                #
                # 资源真的变了，本来就只能重下；但必须让用户知道
                # 「这次是重新开始的」，否则看着像续传又失灵。
                self._stale_fallback = True
                self.stale_restarted = True
                log.notice(
                    CAT_ENGINE,
                    "服务器上的文件已变化，放弃旧进度，重新下载",
                )
                self._cleanup_partials()
                self._discard_session_partials()
                self._remove_session()
                return await self._run_once(use_range=True)
            raise

    async def _run_once(self, use_range: bool) -> FlowOutcome:
        started = time.monotonic()

        # 1. 探测
        #
        # 调用方探过了就直接用——探测是整个下载里最贵的一步
        # （一次完整 RTT），重复探等于让用户白等一次。
        probe = self._probe_hint
        if probe is None and self._probe_error is not None:
            # 调用方探过了，但失败了。错误直接用它的——
            # 分类、状态码都在里面，再探一次只会让用户等两倍时间。
            err = self._probe_error
            if err.is_expired_link:
                raise FlowError(FlowFailure.EXPIRED_LINK.value, err.message) from err
            raise FlowError(
                FlowFailure.PROBE_FAILED.value,
                err.message,
                category=err.category,
                status=err.status,
            ) from err
        if probe is None:
            try:
                probe = await self.downloader.probe(
                    self.url,
                    # 任务级的头（Referer 等）也要带上——探测阶段
                    # 有些站点就 403，不带头根本起不来。
                    extra_headers=dict(self.headers) or None,
                )
            except ProbeError as err:
                # 403/410/451 是链接失效，不是探测出错——任务要进
                # 「等待新链接」状态，已下载的字节要留着。
                if err.is_expired_link:
                    raise FlowError(FlowFailure.EXPIRED_LINK.value, err.message) from err
                # 类别由 `ProbeError` 自己给（规格 §5.1）。
                #
                # **不能一律按 `network` 算**：404 是「文件不存在」，
                # 503 是「服务器错误」，磁力链接是「这个地址压根不走
                # HTTP」——三者的重试策略完全不同。`ProbeError.category`
                # 跟新建任务对话框用的是同一份，不会出现两边说法不一。
                raise FlowError(
                    FlowFailure.PROBE_FAILED.value,
                    err.message,
                    category=err.category,
                    status=err.status,
                ) from err
            except Exception as err:
                raise FlowError(FlowFailure.PROBE_FAILED.value, str(err)) from err

        self._probe = probe
        # **把探测结果缓存下来。** 回退（不支持 Range / 会话过期）
        # 会再跑一次 `_run_once`，那时候不该再探一次——探测是整个
        # 下载里最贵的一步（一次完整 RTT），重复探等于让用户白等。
        self._probe_hint = probe
        content_length = probe.content_length
        if not content_length or content_length <= 0:
            raise FlowError(FlowFailure.NO_CONTENT_LENGTH.value, "服务器没有返回 Content-Length")

        # 探测时跟随了重定向的话，分片请求必须用**最终 URL**。
        # 否则每个分片都要重走一遍重定向链——CDN 会把半开的
        # 连接留着，后续分片全排在它后面，表现就是「只有一个
        # 分片在动」。
        download_url = probe.url

        # 探测阶段就知道服务器认不认 Range：对 `Range: bytes=0-0`
        # 回 206 就是认，回 200 就是不认（规格 §1.2.4）。
        if probe.range_supported is False:
            use_range = False
            self.server_supports_ranges = False

        # 2. 恢复：盘上有会话文件就按它的布局接着下
        planner, pre_existing, session = await self._prepare_planner(probe, content_length, use_range)

        # 3. 数据文件 + 分片登记
        #
        # **所有分片写进同一个文件**（共享文件模型）。每个分片写自己
        # 区间里的字节，区间互不重叠，所以并发写不会错位。收尾时
        # 只改名不复制——磁盘写入量是文件大小的 1 倍，读取量 0 倍。
        #
        # 续传时**不能清空**这个文件：里面已经有下好的字节。全新下载
        # 时清空——残留的旧字节必须清掉。
        assembler = FileAssembler(
            self.destination,
            part_path=work_dir.part_path(self.destination),
            total_size=content_length,
        )
        self._assembler = assembler
        assembler.open_part(fresh=session is None)
        for chunk in planner.chunks():
            # `resume=chunk.bytes_done > 0`：续传时这个分片已经有一部分
            # 字节下好了，接着写它的后面。全新下载时从 0 开始。
            #
            # **「从头开始」不再靠截断分片文件实现**——共享文件不能
            # 截断（会毁掉邻居分片的数据）。残留的旧字节由这个区间
            # 一定会被重新写一遍来覆盖。
            assembler.open_chunk(
                chunk.id,
                chunk.start,
                resume=chunk.bytes_done > 0,
                # 记下「这个分片应该有多长」——收尾前拿它核对账，
                # 长度不对就是坏数据。
                end_offset=chunk.end,
                resume_bytes=chunk.bytes_done,
            )

        if pre_existing > 0:
            self.progress_channel.report(pre_existing)

        # 4. 并发跑分片
        #
        # `base=pre_existing`：续传时盘上已有的字节要算进汇总基数，
        # 否则第一次上报比盘上已有的还小，进度条会倒退一次。
        chunk_progress = ChunkProgress(self.progress_channel, base=pre_existing)
        session_task = asyncio.create_task(self._persist_session_loop())
        try:
            await self._run_chunks(download_url, planner, assembler, chunk_progress, use_range)
        except FlowError:
            raise
        except DownloadError as err:
            self.last_error = err.to_task_error()
            if err.is_expired_link:
                # 链接失效：分片文件要留着，用户换新链接后能接着下。
                raise FlowError(FlowFailure.EXPIRED_LINK.value, err.detail) from err
            if err.kind is DownloadFailure.NOT_PARTIAL_CONTENT:
                # **服务器不支持分块 —— 走单流回退。**
                #
                # 规格 §1.2.4 的回退信号。这里必须**原样传上去**，
                # 上面 `run()` 才能接住它、改用单流重下一次。
                #
                # 原来这里把它一律转成 PARTIAL，回退信号就丢了：
                # 任务直接判失败，用户拿到的是「下载失败」；而且
                # **更糟的是分片里的脏数据还留在盘上**——下次续传
                # 会拿它接着下，产出的是一个大小正常但内容全错的文件。
                #
                # 实测（2026-10-30）：用户下的 4 个文件全部损坏，
                # 每个分片的前 64KB 都等于文件开头，就是这条路径。
                raise FlowError(
                    FlowFailure.RANGE_UNSUPPORTED.value, err.detail
                ) from err
            if err.kind is DownloadFailure.CONTENT_MISMATCH:
                # **服务器给的数据跟它承诺的不符 —— 硬失败，不回退。**
                #
                # 这跟「服务器不支持分块」是两回事：
                #
                # - 不支持分块 → 服务器对**整个文件**的响应通常是好的，
                #   退回单流能下对。
                # - 内容不符 → 服务器给的根本不是它承诺的那一段，
                #   同一个服务器对整个文件的响应**同样可能是错的**。
                #   退回单流只是换个姿势再被它骗一次。
                #
                # 这条路径上**一个字节都不能写进最终文件**。分片里
                # 已经写下的脏数据必须清掉——留着的话下次续传会拿它
                # 接着下，产出大小正常、内容全错的文件。
                self._cleanup_partials()
                raise FlowError(FlowFailure.PARTIAL.value, err.detail) from err
            raise FlowError(FlowFailure.PARTIAL.value, str(err)) from err
        except asyncio.CancelledError:
            # 取消要原样往上抛，不能转成 FlowError。
            #
            # 转了的话，调用方（引擎）会走 except FlowError 分支，
            # 把任务状态标成「失败」——暂停/取消就变成了失败。
            # Swift 版就有这个毛病（暂停被报成失败），这里不能重复。
            #
            # CancelledError 在 Python 3.8+ 继承自 BaseException，
            # 不转的话 asyncio 才知道这是「请求取消」而不是「出错」。
            raise
        except OSError as err:
            # 磁盘满、权限拒绝。
            self.last_error = TaskError(
                category=ErrorCategory.DISK,
                detail=str(err),
                retryable=False,
            )
            raise FlowError(FlowFailure.DISK_ERROR.value, str(err)) from err
        finally:
            session_task.cancel()
            # **收尾这一次必须无条件写。** 平时有最小间隔节流，但
            # 暂停 / 取消 / 失败之后要立刻续传——盘上的会话必须是
            # 最新进度，晚一拍就会把已下的字节重下一遍。
            self._write_session(force=True)
            # 关掉所有分片文件句柄。Windows 上不关就删不掉，
            # macOS/Linux 上也会泄露 fd（进程退出前都不释放）。
            self.close_partial_handles()

        # 5. 收尾：校验布局 + 改名
        chunks = planner.chunks()
        try:
            await asyncio.to_thread(assembler.finalize, chunks)
        except Exception as err:
            raise FlowError(FlowFailure.MERGE_FAILED.value, str(err)) from err

        state = ResumeState.from_probe(probe, self.destination.name, chunks)
        try:
            state.write(self.destination)
        except OSError as err:
            raise FlowError(FlowFailure.SIDECAR_FAILED.value, str(err)) from err

        # 下完了，会话文件没用了。
        self._remove_session()

        checksum = self._compute_checksum()

        self.progress_channel.flush()
        self.progress_channel.finish()

        elapsed = time.monotonic() - started
        log.notice(
            CAT_ENGINE,
            f"下载完成 {self.destination.name} bytes={content_length} elapsed={elapsed:.2f}s",
        )
        return FlowOutcome(
            destination=self.destination,
            bytes_written=content_length,
            elapsed=elapsed,
            checksum=checksum,
            checksum_algorithm=self.checksum_algorithm,
            server_supports_ranges=self.server_supports_ranges,
        )

    # -- 恢复 --------------------------------------------------------

    async def _prepare_planner(
        self,
        probe: ContentProbe,
        content_length: int,
        use_range: bool = True,
    ) -> tuple[DynamicPlanner, int, SessionState | None]:
        """决定这次是「续传」还是「从头下」，并给出分片规划。

        返回 `(规划器, 盘上已有的字节数, 会话)`。会话是 None 表示
        「从头下」。
        """
        session = SessionState.read(self.destination) if use_range else None
        # 单流模式只能有一片：每个请求都会收到整个文件，拆片会让每片都
        # 拿到完整内容，比对字节数时直接炸成「服务器无视了 Range」。
        # 屏蔽拆分的开关是 `max_chunks=1`，不是 `min_split_size`——后者
        # 按 `max_chunks` 缩放之后对单流分片再也不会自动挡住拆分。
        planner_strategy = (
            self.strategy if use_range else replace(self.strategy, max_chunks=1)
        )

        if session is not None:
            if session.url and session.url != self.url and session.url != probe.url:
                # 会话文件是**另一个 URL** 的。同名文件重新下载时
                # 不能拿旧的布局续传——内容根本不是一回事。
                log.notice(CAT_STORE, "会话文件的 URL 与本次不同，重新下载")
                session = None
            elif session.content_length and session.content_length != content_length:
                # 资源大小变了——会话文件里的布局对不上新文件。
                # 这不是能自动修的，得用户决定：重新下载还是强制续传。
                raise FlowError(
                    FlowFailure.STALE_SESSION.value,
                    _stale_detail("content_length"),
                )
            else:
                stale = session.staleness(probe)
                # **「ETag 变了但长度一样」先别急着判死。**
                #
                # 有些服务器每次请求都给不同的强 ETag（按节点生成、
                # 按请求时间生成都见过）。这种情况内容其实没变，
                # 判成 stale 就等于把用户的「继续下载」变成「从头
                # 重下」——正是最该避免的行为。
                #
                # 用字节比对确认：拿盘上已下的那段字节，去服务器取
                # 同样的偏移，逐字节比。一样 = 资源没变，可以续。
                if (
                    stale == "etag"
                    and session.content_length == content_length
                    and not await self._confirm_changed_by_bytes(session, probe)
                ):
                    stale = None
                    log.notice(
                        CAT_STORE,
                        "服务器的 ETag 变了但内容一致，按可续传处理",
                    )
                if stale:
                    log.notice(CAT_STORE, f"会话文件校验不通过（{stale}），需要用户决策")
                    raise FlowError(
                        FlowFailure.STALE_SESSION.value,
                        _stale_detail(stale),
                    )

        if session is None:
            # **单流模式只有一片。** 服务器无视 Range，每个请求都会
            # 把整个文件发过来——分成多片的话每片都写一遍完整文件，
            # 合并出来是乱的。
            initial = 1 if not use_range else self.initial_connections
            target = 1 if not use_range else (self.chunk_count or self.strategy.default_chunks)
            planner = DynamicPlanner(
                planner_strategy,
                content_length=content_length,
                initial_chunks=initial,
                target_chunks=target,
            )
            return planner, 0, None

        # **会话必须跟盘上那个数据文件是一对。**
        #
        # 会话里记着「每个分片下了多少字节」——那些数只有对同一个
        # 数据文件才有意义。文件被删了、被换了一个、或者根本不是
        # 这个任务写的（换了别的下载占了这个文件名），那些数就是
        # 错的，拿它续传会写出一个大小正常、内容全错的文件。
        #
        # 靠数据文件的身份（inode + 设备号）认：会话里记的身份跟
        # 盘上现在的身份对不上，就老实重新下一遍。
        if not self._session_matches_part(session, content_length):
            log.notice(CAT_STORE, "会话文件与盘上的数据文件对不上，重新下载")
            session = None
            initial = 1 if not use_range else self.initial_connections
            target = 1 if not use_range else (self.chunk_count or self.strategy.default_chunks)
            planner = DynamicPlanner(
                planner_strategy,
                content_length=content_length,
                initial_chunks=initial,
                target_chunks=target,
            )
            return planner, 0, None

        # 恢复布局。**字节数以会话文件为准**——会话里记的是每个分片
        # **已落盘**的字节数，写会话前先 fsync 过数据文件，所以它
        # 永远小于等于盘上真实存在的字节数。
        chunks: list[Chunk] = []
        pre_existing = 0
        for session_chunk in session.chunks:
            chunk = Chunk(
                id=session_chunk.id,
                start=session_chunk.start,
                end=session_chunk.end,
                bytes_done=0,
            )
            chunk.bytes_done = min(session_chunk.bytes_done, chunk.size)
            pre_existing += chunk.bytes_done
            chunks.append(chunk)

        planner = DynamicPlanner(
            self.strategy,
            content_length=content_length,
            initial_chunks=1,
            target_chunks=max(len(chunks), self.chunk_count or self.strategy.default_chunks),
        )
        try:
            planner.restore(chunks)
        except InvalidSessionLayout as err:
            # **会话文件里的布局不合法**（被改过 / 损坏 / 旧版本残留）。
            # 硬用它会把分片写进错误的偏移——产出大小正常、内容全错
            # 的文件。丢掉会话，从头重新下载。
            log.warning(CAT_STORE, f"会话布局不合法，重新下载: {err}")
            fresh = DynamicPlanner(
                self.strategy,
                content_length=content_length,
                initial_chunks=self.initial_connections if use_range else 1,
                target_chunks=(
                    (self.chunk_count or self.strategy.default_chunks) if use_range else 1
                ),
            )
            return fresh, 0, None
        log.notice(
            CAT_ENGINE,
            f"续传 {self.destination.name}：{len(chunks)} 个分片，已有 {pre_existing} 字节",
        )
        return planner, pre_existing, session

    def _session_matches_part(self, session: SessionState, content_length: int) -> bool:
        """会话文件跟盘上的数据文件是不是一对。

        三个条件都要满足：

        1. **身份对得上**（inode + 设备号）。数据文件被删了、被换
           一个、或者换了别的下载占了这个名字，身份就变了。
        2. **长度对得上**。数据文件是预分配到目标长度的，长度不对
           说明它不是这次下载留下的那个。
        3. 会话里记了身份。旧版本（v1）的会话没有这个字段，
           它对应的是「每个分片一个文件」的旧模型，跟现在的数据
           文件根本不是一回事——`SESSION_VERSION` 已经把它挡掉了，
           这里再兜一层。
        """
        if not session.part_identity:
            return False
        identity = work_dir.part_identity(self.destination)
        if identity is None:
            return False
        if list(identity) != list(session.part_identity):
            return False
        try:
            size = work_dir.part_path(self.destination).stat().st_size
        except OSError:
            return False
        return size == content_length

    async def _confirm_changed_by_bytes(
        self,
        session: SessionState,
        probe: ContentProbe,
    ) -> bool:
        """资源是不是真的变了？

        **用盘上已下载的字节跟服务器现在的字节比一比。**

        判「变了」的依据只有 ETag 时，会被服务器「每次请求换 ETag」
        的行为骗到——那种情况下内容其实一模一样，把用户的续传打成
        「资源已变化」是最糟的结果。字节比对是内容级的，不会骗人。

        返回 True = 确实变了（维持 stale 判断）；
        返回 False = 内容一样，可以续传。

        **一段字节都没比成的时候返回 True。** 没有证据不等于
        「没变」——拿不到样本时必须维持原来的判断，不能因为
        「没法验证」就放行。
        """
        compared = 0
        part = work_dir.part_path(self.destination)
        for chunk in sorted(session.chunks, key=lambda c: c.start):
            if chunk.bytes_done <= 0:
                continue
            try:
                # **按偏移读共享数据文件。** 旧模型里每个分片一个
                # 文件，读「这个分片的头部」就是读那个文件的头部；
                # 现在所有分片共用一个文件，得按绝对偏移读。
                with part.open("rb") as handle:
                    handle.seek(chunk.start)
                    data = handle.read(min(4096, chunk.bytes_done))
            except OSError:
                continue
            if not data:
                continue
            compared += 1
            end = chunk.start + len(data) - 1
            try:
                remote = await self.downloader.fetch_range(probe.url, chunk.start, end)
            except Exception as err:
                # 取不到就没法证明「没变」——保守起见维持「变了」。
                log.warning(
                    CAT_ENGINE,
                    f"取样失败（偏移 {chunk.start}），无法确认资源未变化: {err}",
                )
                return True
            if not remote:
                return True
            if remote != data:
                log.notice(
                    CAT_ENGINE,
                    f"偏移 {chunk.start} 处的字节不同，资源确实变了",
                )
                return True
        # **一个字节都没比成**——盘上没东西可比。没有证据就
        # 不能推翻「资源变了」的判断。
        return compared == 0

    # -- 并发 --------------------------------------------------------

    async def _run_chunks(
        self,
        url: str,
        planner: DynamicPlanner,
        assembler: FileAssembler,
        chunk_progress: ChunkProgress,
        use_range: bool,
    ) -> None:
        """并发跑分片。任一分片失败则整体失败。

        **这里是动态分段的落点。** worker 池不是「每个分片一个任务」，
        而是「固定数量的 worker 抢分片」——抢不到就拆分当前最大的
        未完成分片，从拆分点接着下（规格 §1.2）。
        """
        self._planner = planner
        # Governor 的硬上限 = 这个任务自己想要的（任务级覆盖 或 引擎默认）。
        #
        # **不用当前份额做上限。** 份额会随别的任务进出而变（引擎会
        # 重新算），Governor 的 maximum 是构造时定死的——用它当上限
        # 的话，份额缩水之后 Governor 反而涨不回去。
        #
        # 实际生效的上限 = min(maximum, _slot_limit)，_ramp_connections
        # 每次放开连接时都按这个算。
        self._governor = ConnectionGovernor(
            min(self.initial_connections, self._slot_limit), self.parallelism_cap
        )

        async def worker() -> None:
            self._live_workers += 1
            if self._live_workers > self.min_live_workers:
                self.min_live_workers = self._live_workers
            try:
                await _worker_body()
            finally:
                self._live_workers -= 1
                # **下载还没完就有 worker 走了 = 提前下班。**
                #
                # 记下来是为了让测试能盯住这个行为本身——「末尾速度
                # 够不够快」是间接指标，机器一忙就飘；「有没有 worker
                # 在活没干完的时候跑了」是直接的事实。
                if not planner.all_complete():
                    self.workers_exited_early += 1

        async def _worker_body() -> None:
            while True:
                if self._cancelled:
                    raise asyncio.CancelledError()

                # 1) 找活干：先看待办队列，再看能不能切一块出来。
                #
                # **找活干不占连接名额**——名额只在真的在下载的时候
                # 才占。这样「连接数」限制的是**同时在传输的连接数**，
                # 不是「已经分好片的数量」。
                chunk = planner.take_pending()

                # 手上有活、但队列空了 —— 先切一份备着。
                #
                # 分片数以前只靠「worker 抢不到活」来增长。所有连接
                # 同时开工、分片大小又一样时它们几乎同时收工，整段
                # 下载里一次都没人切，分片数停在连接数上，长尾失效。
                # 留一份备着，空闲连接随时有活接。
                #
                # **必须走下面那段记账。** 分裂会把源分片的末尾改短，
                # 不告诉 assembler 的话合并时报「分片长度不对」——
                # 切分的目标很可能就是手上这块（take_pending 不标在途）。
                if chunk is not None and planner.pending_count() == 0:
                    spare = planner.split_largest()
                    if spare is not None:
                        if spare.was_inflight:
                            assembler.shrink_chunk(spare.source.id, spare.split_at)
                        else:
                            assembler.set_chunk_length(
                                spare.source.id, spare.split_at
                            )
                        # **布局变了，会话必须立刻重写。** 拆分之后
                        # 「分片 id ↔ 字节区间」的对应关系变了，续传
                        # 靠的就是这个对应关系。写晚了（下一轮 2 秒
                        # 定时器之前）崩掉，续传就会把字节写错位置。
                        self._write_session(force=True)

                if chunk is None:
                    split = planner.split_largest()
                    if split is not None:
                        # 被拆的分片区间缩短了。
                        #
                        # **在途的**要砍掉已经写超的部分——那些字节
                        # 属于新分片的区间，留着会重叠。
                        #
                        # **不在途的**（盘上已有一些字节、等着续传）
                        # partial 文件的内容仍然有效——那部分区间
                        # 没变——但**区间长度变了**，必须同步记下来，
                        # 否则合并前核对长度时会误判成「分片损坏」。
                        if split.was_inflight:
                            assembler.shrink_chunk(split.source.id, split.split_at)
                        else:
                            assembler.set_chunk_length(
                                split.source.id, split.split_at
                            )
                        # **从队列里取新分片，不要直接用 `split.chunk`。**
                        #
                        # 新分片已经进了 `_pending`，谁先取到谁下。
                        # 这里直接用它的话，**两个 worker 会同时下载
                        # 同一个分片**——一个从开头写、一个从中途写，
                        # 后者覆盖前者写好的部分。合并出来的文件
                        # **大小正常、内容全错**（2026-10-30 实测：
                        # 用户下的 4 个文件全损，错位量是 64KB 的
                        # 整数倍）。
                        #
                        # 从队列取是互斥的（popleft）——这个分片就归
                        # 当前 worker 独占，别的 worker 拿不到它。
                        #
                        # 取到的可能是别的分片（新分片在队尾），
                        # 也可能是刚切出来的那个——都行。
                        chunk = planner.take_pending()

                if chunk is None:
                    # 2) 没活干。
                    if planner.all_complete():
                        # 全下完了，这个 worker 可以下班。
                        return
                    # **下载还没完，但这个 worker 拿不到活。**
                    #
                    # 这是长尾的成因所在。以前这里直接 `return`：
                    # worker 一退出，那条连接就永久没了。下载末尾只剩
                    # 几个分片时，活跃连接数一路往下掉（32 → 8 → 2 → 1），
                    # 速度跟着掉到 1/N——这就是「下到 96% 就不动了」。
                    #
                    # 现在改成等：别的 worker 切出新分片时自己会醒，
                    # 末尾的活照样分给所有连接。
                    self.worker_idle_waits += 1
                    # **没救了就别空转。** 没有在途分片 + 长时间
                    # 没有进展 = 这个下载已经卡死，继续等只是假装
                    # 在下载。报错退出，至少让用户知道出了什么事。
                    if (
                        planner.inflight_count == 0
                        and time.monotonic() - self._last_progress_at > self._idle_deadline_sec
                    ):
                        raise FlowError(
                            FlowFailure.PARTIAL.value,
                            "下载卡住了：没有在途的分片，也没有进展",
                        )
                    await asyncio.sleep(self._idle_poll)
                    continue

                # 3) 有活：占两个名额才下。
                #
                # - **Governor**：这个任务自己的份额上限。
                # - **Budget**：全局硬池。所有任务加起来不超过全局上限。
                #
                # 两个都要占：只占 Governor 的话，份额切换的那一瞬间
                # 会超发（第一个任务独占时开了 32 条，第二个任务进来
                # 后份额降到 16，但已经在传的连接砍不断，总量冲到 48）。
                #
                # **顺序有讲究**：先 Governor 后 Budget。反过来的话，
                # 一个任务可能占着 Budget 的名额却在等 Governor——
                # 那是白占。占 Governor 等 Budget 才是真在排队。
                await self._governor.acquire()
                try:
                    await self._budget.acquire()
                    self._active_transfers += 1
                    try:
                        planner.mark_inflight(chunk.id)
                        try:
                            await self._download_one(
                                url, chunk, planner, assembler, chunk_progress, use_range
                            )
                        finally:
                            planner.mark_finished(chunk.id)
                    finally:
                        self._active_transfers -= 1
                        self._budget.release()
                finally:
                    self._governor.release()

        worker_count = max(1, min(self.parallelism_cap, self.parallelism_cap))
        tasks = [asyncio.create_task(worker()) for _ in range(worker_count)]
        self._chunk_tasks = set(tasks)
        ramp_task = asyncio.create_task(self._ramp_connections(planner))
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            # **等收尾要有上限。**
            #
            # `gather(..., return_exceptions=True)` 会一直等到所有
            # 任务结束。worker 卡在不可中断的地方（系统调用、没
            # 响应的 socket）时，它不响应取消，`gather` 就永远等
            # 下去——**整个下载卡死**，用户看到的是「下载中」，
            # 一个字节都不动，界面也没有任何提示。
            #
            # 给 10 秒：还没收完的 worker 就是孤儿了，让它们自己
            # 烂掉，但**不能因为收尾收不干净就把整个下载挂住**。
            await asyncio.wait(tasks, timeout=10.0)
            raise
        finally:
            ramp_task.cancel()
            self._chunk_tasks = set()
            self.progress_channel.flush()

    async def _download_one(
        self,
        url: str,
        chunk: Chunk,
        planner: DynamicPlanner,
        assembler: FileAssembler,
        chunk_progress: ChunkProgress,
        use_range: bool,
    ) -> None:
        """下载一个分片。"""
        self._chunk_started_at[chunk.id] = time.monotonic()

        def on_progress(delta: int) -> None:
            # 增量上报：所有分片的增量求和 = 文件级进度。
            chunk_progress.report(delta)
            planner.update_progress(chunk.id, delta)
            # 记一笔「服务器是好的」——顺便给自适应退避的连续错误
            # 计数复位（稳定一段时间后从头开始算）。
            self._note_progress()

        result = await self.downloader.download_chunk(
            url=url,
            chunk=chunk,
            assembler=assembler,
            progress=on_progress,
            headers=dict(self.headers),
            limiter=self.limiter,
            use_range=use_range,
            on_transient_error=self._on_transient_error,
        )

        # **记下这个分片实际花了多久。**
        #
        # 详情页的「耗时」列要的是「这个分片下了多久」——从开始
        # 请求到收完字节。下载器测的正是这个（`_stream_chunk` 里
        # 的 `time.monotonic() - started`）。
        #
        # **不能用「距上次写入多少秒」代替。** 那是另一个意思：
        # 对已完成的分片它会一直涨，越早完成的数字越大，看着
        # 像卡住了。用户报的「分片耗时显示不对」就是这个错位。
        self._chunk_elapsed[chunk.id] = result.elapsed

        # 分片完成：把 bytes_done 顶到末尾。
        planner.update_progress(chunk.id, chunk.size)
        chunk.bytes_done = chunk.size
        # 通知放在 bytes_done 更新之后——顺序反了的话，最后
        # 完成的那个分片在详情面板里永远显示「未完成」。
        self._notify_chunk_progress()

    async def _ramp_connections(self, planner: DynamicPlanner) -> None:
        """逐步放开并发连接数（规格 §1.2.3）。

        初始连接数保守（默认 2）。服务器健康就放开一个，一直到上限；
        出现错误就收回来——服务器在报错的时候继续加连接只会让它更糟。

        **间隔 0.1 秒，而且每级翻倍，不是每条 +1。**

        用户把线程数调到 32，要的是 32 条连接。每 100 毫秒只放一条
        的话，32 条要 3 秒——这 3 秒里分片已经被 worker 领走、
        显示「排队中」，用户看到的就是「还有线程在排队好一会」。

        翻倍爬坡保留「一开始只开 2 条」的克制（服务器认得出这不是
        连接风暴），但 2→4→8→16→32 只要 0.4 秒。128 条也只要 0.6 秒。
        真出问题由错误冷却兜底（429/5xx 立刻减半并停 5 秒），
        不需要靠「加得慢」来保护服务器。

        **要有进度才放开。** 字节卡住不动的时候加连接只会让情况更糟，
        所以「最近有进度」是放开的前提。

        **错误冷却期内不放开。** 遇到 429/5xx/timeout 时，`_on_transient_error`
        会把连接数减半并设置 `_error_backoff_until`；冷却期内暂停放开。
        """
        interval = 0.1
        while True:
            await asyncio.sleep(interval)
            if self._cancelled:
                return
            try:
                if planner.all_complete():
                    continue
                # 错误冷却期内不放开连接
                if time.monotonic() < self._error_backoff_until:
                    continue
                # 最近没有字节流动 → 不加连接。
                if self._last_progress_at < time.monotonic() - 2.0:
                    continue
                # 硬上限 = min(parallelism_cap, _slot_limit)
                effective_max = min(self.parallelism_cap, self._slot_limit)
                if self._governor.limit < effective_max:
                    # 翻倍而不是加一：见上面 docstring。加一让 32 个
                    # 线程等 3 秒才用上，用户看到的是「有线程一直排队」。
                    self._governor.set_limit(
                        min(effective_max, max(1, self._governor.limit) * 2)
                    )
            except Exception as err:
                # **后台任务不能静默死掉。** 之前这里抛过一次
                # AttributeError（属性名写错），任务当场没了，
                # 连接数从此再也不涨——下载看着「正常」，只是永远
                # 用 2 条连接。异常必须留下痕迹。
                log.warning(CAT_ENGINE, f"连接数调节出错: {err}")
                return

    # -- 会话文件 ----------------------------------------------------

    async def _persist_session_loop(self) -> None:
        """定期把分片布局写到会话文件。

        崩了、进程被杀了、机器断电——布局得在盘上，否则续传时
        不知道哪个 id 对应哪段字节，已下的字节就白下了。

        **写之前先把数据文件 fsync 落盘**（`_write_session` 里做）。
        顺序反了会出事：会话里记的字节数比盘上真实存在的多，续传时
        会跳过一段没下到的字节——那段永远是零，文件大小正常、
        内容全错。

        **落盘频率按「有没有变化」来。** 每 2 秒无条件重写一次会话
        文件，写的是几百个分片的 JSON——SSD 上这是实打实的写入量，
        而下载期间布局大部分时间是不变的。所以内容没变就不写。
        """
        try:
            while True:
                await asyncio.sleep(2.0)
                self._write_session()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    def _write_session(self, *, force: bool = False) -> None:
        """把当前布局写进会话文件。

        `force=True` 时无视「内容没变就不写」的节流——**布局变了
        必须立刻写**：分片被拆分后 id 与区间的对应关系变了，续传时
        靠的就是这个对应关系，对不上就会把字节写错位置。

        写之前先 `flush_durable()`：把数据文件 fsync 落盘，然后才
        记「这个分片下了多少字节」。顺序保证会话里记的数永远小于
        等于盘上真实存在的字节数。
        """
        planner = self._planner
        probe = self._probe
        if planner is None or probe is None:
            return
        assembler = self._assembler
        try:
            # **先落盘再记账。** 见上面的说明。
            if assembler is not None:
                assembler.flush_durable()
            identity = work_dir.part_identity(self.destination)
            chunks = [
                SessionChunk(
                    id=c.id,
                    start=c.start,
                    end=c.end,
                    # 记的是**已落盘**的字节数，不是「已经写进缓冲区
                    # 但还没 fsync」的数。后者可能比盘上真实存在的多。
                    #
                    # `getattr` 兜底：规划器换了实现、或者分片对象
                    # 缺这个字段时，会话里记 0——**宁可少记**（续传
                    # 时重下一段），不能因为一个字段缺失就让整个
                    # 会话写不出来（那等于续传彻底失效）。
                    bytes_done=(
                        assembler.chunk_bytes_on_disk(c.id)
                        if assembler is not None
                        else int(getattr(c, "bytes_done", 0) or 0)
                    ),
                )
                for c in planner.chunks()
            ]
            state = SessionState(
                url=self.url,
                etag=probe.etag,
                last_modified=probe.last_modified,
                content_length=probe.content_length,
                chunks=chunks,
                # 数据文件的身份。续传时拿它核对「会话和盘上那个
                # 文件是一对」。
                part_identity=list(identity) if identity else None,
            )
            payload = state.payload()
            layout = tuple((c.id, c.start, c.end) for c in chunks)
            layout_changed = layout != self._last_session_layout
            now = time.monotonic()
            if not force and self.ssd_protection and not layout_changed:
                if payload == self._last_session_payload:
                    # **内容没变就不写。** 布局和进度都没动的时候
                    # 重写会话文件是纯浪费——SSD 上每一次写入都算数。
                    return
                if now - self._last_session_write < self._session_min_interval:
                    # 进度在变、但还没到最小间隔——攒一攒再写。
                    # 布局变化不受这条限制（上面的 layout_changed）。
                    return
            state.write(self.destination)
            self._last_session_payload = payload
            self._last_session_layout = layout
            self._last_session_write = now
        except Exception as err:
            # **别静默。** 这里以前会吞掉一个 AttributeError
            # （属性忘了初始化），表现是「会话文件一直不写」，
            # 而症状出现在别处——续传时布局对不上，字节写错位置。
            log.warning(CAT_STORE, f"会话文件写入失败: {err}")

    def _remove_session(self) -> None:
        try:
            SessionState.remove(self.destination)
        except Exception as err:
            # **不要静默吞掉。** 之前这里只有一个 `except Exception:
            # pass`，结果 `SessionState.remove` 少了 `@classmethod`
            # 装饰器、调用直接抛 TypeError，异常被吞掉，会话文件永远
            # 留在下载目录里，症状是「下完之后目录里多一个
            # .sdm.session.json」，查不出原因。
            log.warning(CAT_STORE, f"会话文件删除失败: {err}")

    # -- 校验和 ------------------------------------------------------

    def _compute_checksum(self) -> str | None:
        """算校验和（规格 §1.7）。

        只算用户明确选了的算法，没选就不算——SHA-256 一遍几百 MB
        要好几秒，用户没要求就别偷偷花他的 CPU。
        """
        algorithm = (self.checksum_algorithm or "").strip().lower()
        if not algorithm or algorithm == "none":
            return None
        digests = {
            "md5": hashlib.md5,
            "sha1": hashlib.sha1,
            "sha256": hashlib.sha256,
        }
        factory = digests.get(algorithm)
        if factory is None:
            log.warning(CAT_ENGINE, f"未知的校验算法: {algorithm}")
            return None
        digest = factory()
        try:
            with open(self.destination, "rb") as handle:
                while True:
                    block = handle.read(1024 * 1024)
                    if not block:
                        break
                    digest.update(block)
        except OSError as err:
            log.warning(CAT_ENGINE, f"校验和计算失败: {err}")
            return None
        return digest.hexdigest()

    # -- 分片状态 ----------------------------------------------------

    def _notify_chunk_progress(self) -> None:
        """把当前分片状态推给上层（详情面板用）。

        每个分片带自己的「距上次写入秒数」。所有分片显示同一个值
        是没意义的——快的分片和慢的分片差别很大，而这个数字能
        告诉用户「哪个分片卡住了」。
        """
        if self.on_chunk_progress is None:
            return
        now = time.monotonic()
        # 用规划器的**实时**布局。动态分段会不断加新分片，快照要是
        # 启动时那份，用户看到的分片数就跟实际下载对不上了。
        planner = self._planner
        if planner is not None:
            current = planner.chunks()
            self.planned_chunks = current
            inflight = planner.inflight_ids()
        else:
            current = self.planned_chunks
            inflight = set()
        states = []
        for c in current:
            if c.complete:
                chunk_state = "completed"
            elif c.id in inflight:
                chunk_state = "downloading"
            else:
                chunk_state = "queued"
            states.append({
                "id": c.id,
                "start": c.start,
                "end": c.end,
                "size": c.size,
                "bytes_done": c.bytes_done,
                # **真实状态**：已经拿到连接在收字节 = downloading，
                # 还没轮到它 = queued。以前界面靠 bytes_done 猜，刚
                # 发出去的请求在收到第一个字节前会显示成「排队中」。
                "state": chunk_state,
                # **「耗时」列：真实下载这个分片花了多久。**
                #
                # 下完了 = 完整耗时；还在下 = 已经花的时间（会继续涨）。
                # 没开始 = None（显示「—」）。
                #
                # **不是 idle_seconds。** 那是「距上次写入多少秒」，
                # 语义完全不同：已完成的分片它会一直涨，越早完成的
                # 数字越大，看着像卡住了。
                "elapsed_seconds": self._chunk_elapsed_seconds(c, now),
                # 保留「距上次写入」——用来发现**卡住**的分片。
                # 下载中但长时间没进字节的分片，就是真正有问题的那种。
                "idle_seconds": self._chunk_idle_seconds(c.id, now),
            })
        try:
            self.on_chunk_progress(states)
        except Exception:
            pass

    def _chunk_elapsed_seconds(self, chunk: Chunk, now: float) -> float | None:
        """某个分片已经花掉的下载时间（秒）。

        已完成 = 完整耗时（固定不变）。
        进行中 = 已经花的时间（继续涨）。
        没开始 = None。
        """
        chunk_id = chunk.id
        done = self._chunk_elapsed.get(chunk_id)
        if done is not None:
            return done
        # 还在下：已经写了字节，但还没下完——用「首次写入到现在」
        # 估算已经花了多久。
        assembler = self._assembler
        if assembler is None:
            return None
        started = assembler.chunk_started_at(chunk_id)
        if started is None:
            return None
        return max(0.0, now - started)

    def _chunk_idle_seconds(self, chunk_id: int, now: float) -> float | None:
        """某个分片距上次写入过了多少秒。

        还没开始写的分片返回 None——「0 秒」会被误读成「刚写过」。
        """
        assembler = self._assembler
        if assembler is None:
            return None
        updated = assembler.chunk_updated_at(chunk_id)
        if updated is None:
            return None
        return max(0.0, now - updated)

    def _partial_path(self, chunk_id: int) -> Path:
        """**旧模型遗留的接口**。

        现在所有分片写进同一个数据文件（`work_dir.part_path`），
        没有「每个分片一个文件」了。这个方法返回共享的数据文件，
        保留它是为了让读分片内容的调用方（字节比对、换链取样）
        不用改签名——**它返回的是整个文件，不是某个分片**。
        """
        return work_dir.part_path(self.destination)
