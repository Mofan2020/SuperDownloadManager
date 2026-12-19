"""引擎缺陷的回归测试（D1 / D2 / D3 / D5 / D6 / D12）。

每条测试的 docstring 都写清「修之前会怎样」——不然几年后有人
改回去，只看到一条红测试，不知道它守的是什么。
"""

from __future__ import annotations

import asyncio
import time

import pytest

from sdm.engine.download_engine import DownloadEngine, StartSpec
from sdm.engine.download_flow import DownloadFlow
from sdm.engine.http_downloader import DownloadError, DownloadFailure
from sdm.engine.range_planner import Chunk, DynamicPlanner, InvalidSessionLayout, RangeStrategy
from sdm.engine.session_state import SessionChunk, SessionState
from sdm.engine.slot_pool import SlotPool
from sdm.engine.task_queue import ConnectionBudget
from tests.conftest import run_async
from tests.range_server import RangeServer


async def _wait_until(predicate, timeout: float = 15.0) -> None:
    """等某个条件成立再继续。

    **不要用固定 sleep 等启动**：Windows runner 上探测 + 建 flow 比
    macOS 慢，0.2 秒时任务可能还没登记份额或还没建 flow。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("等待条件超时")

# ---------------------------------------------------------------------------
# D1 暂停的任务不能白占份额
# ---------------------------------------------------------------------------


def test_d1_paused_task_releases_its_share(tmp_path) -> None:
    """暂停之后，那个任务的份额要立刻让出来。

    修之前：`pause()` 只改了 `summary.state`，任务队列账里它还是
    `downloading`（`_slot_queue.remove()` 要等 `_run_task` 的
    finally 才跑），中间的窗口里别的任务算份额时会把暂停的任务
    算进去——两个任务各 16 条，暂停一个之后另一个还是 16 条。
    """

    async def _inner() -> None:
        srv = RangeServer(total_bytes=8 * 1024 * 1024, chunk_delay=0.05)
        try:
            engine = DownloadEngine(parallelism_cap=32, max_concurrent_tasks=4)
            ids = await engine.start(
                [
                    StartSpec(url=srv.url, destination_directory=tmp_path, filename_override="a.bin"),
                    StartSpec(url=srv.url, destination_directory=tmp_path, filename_override="b.bin"),
                ]
            )
            await asyncio.sleep(0.2)
            a, b = ids
            # 两个都在下：每人 32 // 2 = 16 条。
            await _wait_until(
                lambda: engine._slot_queue.available_slots(a) == 16
                and engine._slot_queue.available_slots(b) == 16
            )
            assert engine._slot_queue.available_slots(a) == 16
            await engine.pause(a)
            # 暂停后立刻（不等待事件循环推进）：b 一个人拿满 32。
            assert engine._slot_queue.available_slots(b) == 32
            assert engine._slot_queue._active.get(a) == "paused"
            await engine.aclose()
        finally:
            srv.stop()

    run_async(_inner)


# ---------------------------------------------------------------------------
# D2 缩小线程上限要立刻重算份额
# ---------------------------------------------------------------------------


def test_d2_shrinking_thread_cap_rebalances_running_tasks(tmp_path) -> None:
    """把线程上限调小，运行中任务的份额要马上跟着降。

    修之前：`set_max_threads()` 只改了 cap，没触发份额重算——任务的
    `slot_limit` 还是旧值（32），要等这一批分片全部下完才降下来。
    """

    async def _inner() -> None:
        srv = RangeServer(total_bytes=16 * 1024 * 1024, chunk_delay=0.05)
        try:
            engine = DownloadEngine(parallelism_cap=32, max_concurrent_tasks=1)
            ids = await engine.start(
                [StartSpec(url=srv.url, destination_directory=tmp_path, filename_override="a.bin")]
            )
            await asyncio.sleep(0.2)
            await _wait_until(lambda: engine.live[ids[0]].flow is not None)
            live = engine.live[ids[0]]
            assert live.flow is not None
            engine.set_max_threads(8)
            assert live.flow._slot_limit <= 8, (
                f"线程上限调到 8 了，运行中的任务份额还是 {live.flow._slot_limit}"
            )
            await engine.aclose()
        finally:
            srv.stop()

    run_async(_inner)


# ---------------------------------------------------------------------------
# D12 move_task 收到未知 position 不能静默改队列
# ---------------------------------------------------------------------------


def test_d12_move_task_unknown_position_does_nothing() -> None:
    """未知的 position 什么都不做。

    修之前：`else` 分支是 `append`，传错一个值就把任务静默丢到
    队尾——队列顺序变了，用户看不出来。
    """
    engine = DownloadEngine()
    engine._queue = ["a", "b", "c"]
    run_async(engine.move_task, "a", "sideways")
    assert engine._queue == ["a", "b", "c"], "未知 position 改动了队列"

    # 正常的两种还是照旧。
    run_async(engine.move_task, "c", "top")
    assert engine._queue == ["c", "a", "b"]
    run_async(engine.move_task, "c", "bottom")
    assert engine._queue == ["a", "b", "c"]


# ---------------------------------------------------------------------------
# D5 max_concurrent_tasks 设置要真的进到引擎
# ---------------------------------------------------------------------------


def test_d5_bridge_pushes_max_concurrent_tasks() -> None:
    """设置页改「同时下载数」要推给引擎。

    修之前：`max_concurrent_tasks` 在 settings 里、界面也能改，但
    bridge 的 bootstrap / save_settings 都没把它推给引擎——引擎一直
    用构造时的默认 5。
    """
    from sdm.gui.bridge import GuiBridge
    from sdm.settings import Settings

    class _Store:
        def __init__(self) -> None:
            self.settings = Settings()

        def update(self, changes: dict) -> None:
            for key, value in changes.items():
                setattr(self.settings, key, value)

    bridge = GuiBridge.__new__(GuiBridge)
    bridge.settings_store = _Store()
    bridge.engine = DownloadEngine()
    bridge._emit_event = lambda *a, **k: None
    bridge._apply_global_proxy = lambda s: None
    calls: list[tuple] = []
    bridge._apply_engine_setting = lambda name, *args: calls.append((name, args))
    result = bridge.save_settings({"max_concurrent_tasks": 3})
    assert result["ok"], result
    assert ("set_max_concurrent_tasks", (3,)) in calls, (
        f"save_settings 没把 max_concurrent_tasks 推给引擎：{calls}"
    )


# ---------------------------------------------------------------------------
# D6 会话布局不合法要拒绝（不能硬用）
# ---------------------------------------------------------------------------


def test_d6_restore_rejects_overlapping_layout() -> None:
    planner = DynamicPlanner(RangeStrategy(), content_length=100)
    with pytest.raises(InvalidSessionLayout):
        planner.restore([Chunk(id=0, start=0, end=60), Chunk(id=1, start=50, end=100)])


def test_d6_restore_rejects_gap_in_layout() -> None:
    planner = DynamicPlanner(RangeStrategy(), content_length=100)
    with pytest.raises(InvalidSessionLayout):
        planner.restore([Chunk(id=0, start=0, end=40), Chunk(id=1, start=60, end=100)])


def test_d6_restore_rejects_duplicate_ids() -> None:
    planner = DynamicPlanner(RangeStrategy(), content_length=100)
    with pytest.raises(InvalidSessionLayout):
        planner.restore([Chunk(id=0, start=0, end=50), Chunk(id=0, start=50, end=100)])


def test_d6_restore_rejects_out_of_range() -> None:
    planner = DynamicPlanner(RangeStrategy(), content_length=100)
    with pytest.raises(InvalidSessionLayout):
        planner.restore([Chunk(id=0, start=0, end=120)])


def test_d6_restore_accepts_a_valid_layout() -> None:
    planner = DynamicPlanner(RangeStrategy(), content_length=100)
    planner.restore([Chunk(id=0, start=0, end=50), Chunk(id=1, start=50, end=100)])
    assert planner.chunk_count == 2


def test_d6_invalid_session_falls_back_to_fresh_download(tmp_path) -> None:
    """会话文件里是坏的布局 → 丢掉会话、从头下，不拿坏布局硬用。"""
    from sdm.engine import work_dir
    from sdm.engine.content_sniffer import ContentProbe
    from sdm.engine.download_flow import DownloadFlow

    dest = tmp_path / "x.bin"
    part = work_dir.part_path(dest)
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"\0" * 100)
    identity = work_dir.part_identity(dest)
    assert identity is not None

    state = SessionState(
        url="https://example.invalid/x.bin",
        content_length=100,
        chunks=[SessionChunk(id=0, start=0, end=60), SessionChunk(id=1, start=50, end=100)],
        part_identity=list(identity),
    )
    state.write(dest)

    flow = DownloadFlow(url="https://example.invalid/x.bin", destination=dest)
    probe = ContentProbe(url="https://example.invalid/x.bin", content_length=100)
    planner, pre_existing, session = run_async(flow._prepare_planner, probe, 100, True)
    assert session is None, "布局不合法时不该沿用会话"
    assert pre_existing == 0, "不能把坏布局里的字节数当已下载量"
    # 回退出来的新规划器要能正常工作（分片铺满整个文件）。
    assert sum(c.size for c in planner.chunks()) == 100


# ---------------------------------------------------------------------------
# D3 FIFO 名额池
# ---------------------------------------------------------------------------


def test_d3_slot_pool_is_fifo() -> None:
    """名额按等待顺序发——先来的先拿到。"""

    async def _inner() -> None:
        pool = SlotPool(cap=1)
        await pool.acquire()
        order: list[int] = []

        async def waiter(index: int) -> None:
            await pool.acquire()
            order.append(index)
            pool.release()

        tasks = [asyncio.create_task(waiter(i)) for i in range(3)]
        await asyncio.sleep(0)
        pool.release()
        await asyncio.gather(*tasks)
        assert order == [0, 1, 2], f"等待顺序不是 FIFO：{order}"

    run_async(_inner)


def test_d3_cancelled_waiter_does_not_leak_a_slot() -> None:
    """等待者被取消后，名额不能丢——队里后面的人要能拿到。"""

    async def _inner() -> None:
        pool = SlotPool(cap=1)
        await pool.acquire()
        got: list[str] = []

        async def waiter(name: str) -> None:
            await pool.acquire()
            got.append(name)

        first = asyncio.create_task(waiter("first"))
        second = asyncio.create_task(waiter("second"))
        await asyncio.sleep(0)
        first.cancel()
        await asyncio.sleep(0)
        pool.release()
        await asyncio.sleep(0)
        assert got == ["second"], f"取消一个等待者后名额卡住了：{got}"
        pool.release()
        await asyncio.gather(first, second, return_exceptions=True)

    run_async(_inner)


def test_d3_set_cap_wakes_waiters_in_order() -> None:
    async def _inner() -> None:
        pool = SlotPool(cap=1)
        await pool.acquire()
        got: list[int] = []

        async def waiter(index: int) -> None:
            await pool.acquire()
            got.append(index)

        tasks = [asyncio.create_task(waiter(i)) for i in range(4)]
        await asyncio.sleep(0)
        pool.set_cap(3)
        await asyncio.sleep(0)
        assert got == [0, 1], f"扩容后应按顺序唤醒两个，实际 {got}"
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    run_async(_inner)


def test_connection_budget_still_shares_one_cap() -> None:
    """重构后 ConnectionBudget 的对外契约没变。"""

    async def _inner() -> None:
        budget = ConnectionBudget(cap=2)
        await budget.acquire()
        await budget.acquire()
        assert budget.used == 2
        assert budget.available == 0
        waiter = asyncio.create_task(budget.acquire())
        await asyncio.sleep(0)
        budget.release()
        await waiter
        assert budget.used == 2
        budget.release()
        budget.release()
        assert budget.used == 0
        budget.set_cap(4)
        assert budget.cap == 4 and budget.available == 4

    run_async(_inner)


# ---------------------------------------------------------------------------
# D4 自适应退避
# ---------------------------------------------------------------------------


def test_d4_repeated_errors_grow_cooldown_and_cool_down_repeatedly(tmp_path) -> None:
    """连续错误：冷却翻倍；同一个窗口里的重复错误不再减半。

    修之前：每次错误都减半、冷却固定 5 秒。
    """
    flow = DownloadFlow(url="http://example.com/a.bin", destination=tmp_path / "a.bin")
    flow._governor.set_limit(16)
    err = DownloadError(DownloadFailure.STATUS, "HTTP 429", status=429)

    flow._on_transient_error(err)
    assert flow._governor.limit == 8
    first = flow._error_backoff_until - time.monotonic()

    # 同一窗口内的重复错误：不再减半。
    flow._on_transient_error(err)
    assert flow._governor.limit == 8, "同一窗口内的重复错误不该再次减半"

    # 过一个窗口（把上次减半时刻往前拨）。
    flow._last_halved_at -= 2.0
    flow._on_transient_error(err)
    assert flow._governor.limit == 4
    second = flow._error_backoff_until - time.monotonic()
    assert second > first, f"第二轮冷却没有加长：{first:.2f}s → {second:.2f}s"


def test_d4_retry_after_is_respected(tmp_path) -> None:
    """服务器给 Retry-After 时，冷却至少等那么久。"""
    flow = DownloadFlow(url="http://example.com/a.bin", destination=tmp_path / "a.bin")
    flow._on_transient_error(
        DownloadError(DownloadFailure.STATUS, "HTTP 429", status=429, retry_after=30.0)
    )
    assert flow._error_backoff_until - time.monotonic() >= 29.5


def test_d4_streak_resets_after_stable_progress(tmp_path) -> None:
    """稳定一段时间后，错误计数归零（冷却回到最短）。"""
    flow = DownloadFlow(url="http://example.com/a.bin", destination=tmp_path / "a.bin")
    err = DownloadError(DownloadFailure.NETWORK, "timeout")
    flow._on_transient_error(err)
    flow._on_transient_error(err)
    assert flow._error_streak >= 1
    # 模拟「已经稳定 31 秒」。
    flow._last_error_at = time.monotonic() - 31.0
    flow._note_progress()
    assert flow._error_streak == 0


# ---------------------------------------------------------------------------
# 实验兼容开关（复现 v2.3.2 数字）
# ---------------------------------------------------------------------------


def test_compat_fixed5_restores_the_old_cooldown(tmp_path) -> None:
    """`backoff_policy="fixed5"` = v2.3.2 行为：每次减半、固定 5 秒。"""
    flow = DownloadFlow(
        url="http://example.com/a.bin",
        destination=tmp_path / "a.bin",
        backoff_policy="fixed5",
    )
    flow._governor.set_limit(16)
    err = DownloadError(DownloadFailure.STATUS, "HTTP 429", status=429)
    flow._on_transient_error(err)
    assert flow._governor.limit == 8
    # 同一窗口内再错一次也照样减半（旧行为没有窗口聚合）。
    flow._on_transient_error(err)
    assert flow._governor.limit == 4
    cooldown = flow._error_backoff_until - time.monotonic()
    assert 4.5 <= cooldown <= 5.5, f"旧模式冷却不是 5 秒：{cooldown:.2f}s"


def test_compat_fair_waiters_false_wakes_all_waiters() -> None:
    """`fair_waiters=False` 退回「释放时唤醒全部等待者」。"""

    async def _inner() -> None:
        pool = SlotPool(cap=1, fifo=False)
        await pool.acquire()
        woken: list[int] = []

        async def waiter(index: int) -> None:
            await pool.acquire()
            woken.append(index)

        tasks = [asyncio.create_task(waiter(i)) for i in range(3)]
        await asyncio.sleep(0)
        pool.release()
        await asyncio.sleep(0)
        # 旧模式一次唤醒所有等待者；只有一个能拿到名额，其余重新睡回去。
        assert len(woken) == 1
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    run_async(_inner)


def test_compat_switches_are_passed_from_the_engine(tmp_path) -> None:
    """引擎构造参数要真的传到 ConnectionBudget 和 DownloadFlow。"""
    engine = DownloadEngine(fair_waiters=False, backoff_policy="fixed5")
    assert engine._budget._pool._fifo is False
    assert engine.backoff_policy == "fixed5"


def test_engine_snapshot_exposes_cooldown_remaining() -> None:
    """退避冷却中，snapshot 里要带上剩余秒数（界面显示「冷却中」）。"""
    from sdm.engine.download_engine import TaskSummary

    class _Flow:
        _error_backoff_until = time.monotonic() + 10.0

    class _Live:
        flow = _Flow()

    engine = DownloadEngine()
    engine.tasks["t1"] = TaskSummary(
        id="t1", url="http://x/a.bin", state="downloading"
    )
    engine.live["t1"] = _Live()
    snapshot = engine.snapshot()
    assert snapshot[0].cooldown_remaining > 0
    assert snapshot[0].to_dict()["cooldown_remaining"] > 0


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__])
