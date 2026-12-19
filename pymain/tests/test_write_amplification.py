"""写放大：一次下载往磁盘写了多少字节。

**这是「固态硬盘保护」的验收依据。** SSD 的写入量预算（TBW）是
有限的，一个 4 GB 的文件多写一遍就是 4 GB 的寿命。下载器的写入量
必须可量化、可断言，不能靠「应该省了」这种说法。

## 口径

macOS 没有 `/proc/self/io`，`psutil` 的 `io_counters()` 也不提供
`write_bytes`（只有 rchar/wchar——那是「进程读写请求的字节」，含
socket 流量，不等于磁盘写入）。所以用文件级口径：

**目标目录在下载过程中的峰值占用**（逻辑大小 / 实际占块）。

- 旧模型（每分片一个文件 + 结束时合并）：分片写 1 遍 + 合并复制
  1 遍 = **2.00× 写**，合并时再读 1 遍 = **1.00× 读**，
  磁盘 I/O 合计 3.00× 文件大小。
- 共享文件模型（所有分片写一个预分配文件，收尾只改名）：
  **1.00× 写、0.00× 读**，磁盘 I/O 合计 1.00× 文件大小。

这些数字是改造前在本机实测的（32 MB 文件：写 64 MB、读 32 MB）。
下面的断言把新行为钉住——**改回旧模型这条测试必须红**。

## 为什么用峰值而不是最终值

最终目录里只有目标文件（1 份），两种模型都是 1.00×——看不出差别。
差别在**下载过程中**：旧模型那一瞬间盘上同时存在「全部分片文件」
和「合并中的目标文件」，共 2 份。

数据文件是预分配的（`truncate` 到目标长度），所以它的逻辑大小一
开始就是全长；真正写过的部分用 `st_blocks` 看（APFS 上没写过的
区间是稀疏的，不占块）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from sdm.engine.download_engine import DownloadEngine, StartSpec
from tests.conftest import run_async
from tests.range_server import RangeServer

#: 下载期间允许的峰值占用（文件大小的倍数）。
#:
#: 1.00 = 每个字节只写一遍。旧的实现是 2.00。
MAX_PEAK_RATIO = 1.05


def _dir_usage(directory: Path) -> tuple[int, int]:
    """目录里所有文件的（逻辑大小之和, 实际占用块之和）。"""
    logical = 0
    blocks = 0
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        logical += stat.st_size
        blocks_on_disk = getattr(stat, "st_blocks", None)
        if blocks_on_disk is None:
            # Windows 的 os.stat_result 没有 st_blocks——退回逻辑
            # 大小。数据文件是预分配的（全长），旧模型那两份文件
            # 照样能看出 2×。
            blocks += stat.st_size
        else:
            blocks += blocks_on_disk * 512
    return logical, blocks


def test_download_writes_each_byte_only_once(tmp_path: Path) -> None:
    """一次下载的磁盘写入量 = 文件大小的 1 倍。

    **这是 SSD 保护的核心指标。** 旧实现是 2 倍写 + 1 倍读。

    测的是**目标目录在下载过程中的峰值占用**——旧模型那一瞬间盘上
    同时有「全部分片文件」和「合并中的目标文件」，两份；新模型只有
    一份数据文件，收尾时改名成目标文件。
    """
    size = 16 * 1024 * 1024

    async def _inner() -> int:
        with RangeServer(total_bytes=size) as server:
            out_dir = tmp_path / "out"
            out_dir.mkdir()
            engine = DownloadEngine(parallelism_cap=32, max_concurrent_tasks=1)
            await engine.start(
                [
                    StartSpec(
                        url=server.url,
                        destination_directory=out_dir,
                        filename_override="payload.bin",
                    )
                ]
            )
            peak_logical = 0
            peak_blocks = 0
            for _ in range(900):
                logical, blocks = _dir_usage(out_dir)
                peak_logical = max(peak_logical, logical)
                peak_blocks = max(peak_blocks, blocks)
                summary = next(iter(engine.tasks.values()))
                if summary.state in ("completed", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.05)
            summary = next(iter(engine.tasks.values()))
            await engine.aclose()
            assert summary.state == "completed", f"下载没成功：{summary.error_message}"
            return max(peak_logical, peak_blocks)

    peak = run_async(_inner)
    ratio = peak / size
    assert ratio <= MAX_PEAK_RATIO, (
        f"写放大 {ratio:.2f}× 文件（超过 {MAX_PEAK_RATIO:.2f}×）"
        "——每个字节应该只写一遍"
    )


def test_final_file_has_no_temporary_leftovers(tmp_path: Path) -> None:
    """下载完，目录里只剩目标文件。

    数据文件是点开头的隐藏文件，收尾时被改名成目标文件——所以
    不该有第二个文件留在那儿（哪怕是隐藏的）。
    """
    async def _inner() -> None:
        with RangeServer(total_bytes=512 * 1024) as server:
            out_dir = tmp_path / "out"
            out_dir.mkdir()
            engine = DownloadEngine(parallelism_cap=8, max_concurrent_tasks=1)
            await engine.start(
                [
                    StartSpec(
                        url=server.url,
                        destination_directory=out_dir,
                        filename_override="payload.bin",
                    )
                ]
            )
            for _ in range(300):
                summary = next(iter(engine.tasks.values()))
                if summary.state in ("completed", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.05)
            summary = next(iter(engine.tasks.values()))
            await engine.aclose()
            assert summary.state == "completed", summary.error_message

    run_async(_inner)
    leftovers = sorted(p.name for p in (tmp_path / "out").iterdir() if p.name != "payload.bin")
    assert not leftovers, f"下载目录有残留：{leftovers}"


def test_session_file_is_not_rewritten_when_nothing_changed(tmp_path: Path, monkeypatch) -> None:
    """会话文件在「内容和布局都没变」时不重写。

    **每 2 秒无条件重写一次几百个分片的 JSON，是实打实的 SSD
    写入量。** 布局和进度都没动的时候重写它纯属浪费。

    判据：`SessionState.write` 的调用次数（不看 mtime——Windows 上
    mtime 粒度粗，同一次 tick 里写没写分不出来）。

    **节流在流程层**（`DownloadFlow._write_session` 拿序列化结果跟
    上次写的比较），不在 `SessionState.write` 里——后者是「怎么写
    这个文件」的实现，前者是「什么时候该写它」的策略。
    """
    from sdm.engine.download_flow import DownloadFlow
    from sdm.engine.session_state import SessionState

    flow = DownloadFlow(
        url="https://example.invalid/x.bin",
        destination=tmp_path / "x.bin",
    )
    flow._planner = _FakePlanner()
    flow._probe = _FakeProbe()

    calls: list[Path] = []
    real_write = SessionState.write

    def counting_write(self, destination):
        calls.append(destination)
        return real_write(self, destination)

    monkeypatch.setattr(SessionState, "write", counting_write)

    flow._write_session()
    assert len(calls) == 1, "第一次必须写"

    # 内容和布局都没变 → 不该重写。
    flow._write_session()
    assert len(calls) == 1, "会话文件内容没变却被重写了——这是纯浪费的 SSD 写入量"

    # 进度变了但在最小间隔内 → 也不写（攒到下一个间隔）。
    flow._planner._chunks[0].bytes_done = 10
    flow._write_session()
    assert len(calls) == 1, "最小间隔内不该写"

    # 强制写必须落盘（布局变了、任务结束时都要走这条路）。
    flow._write_session(force=True)
    assert len(calls) == 2, "强制写必须真的落盘"


class _FakeChunk:
    def __init__(self, chunk_id: int, start: int, end: int) -> None:
        self.id = chunk_id
        self.start = start
        self.end = end
        self.bytes_done = 0


class _FakePlanner:
    def __init__(self) -> None:
        self._chunks = [_FakeChunk(0, 0, 100), _FakeChunk(1, 100, 200)]

    def chunks(self) -> list[_FakeChunk]:
        return self._chunks


class _FakeProbe:
    etag = None
    last_modified = None
    content_length = 200


def test_data_file_is_removed_when_the_download_is_cancelled(tmp_path: Path) -> None:
    """取消任务后数据文件要清掉。

    留着它 = 用户的下载目录里一直躺着一个几十 GB 的隐藏文件。
    """
    from sdm.engine import work_dir

    async def _inner() -> None:
        slow = RangeServer(total_bytes=4 * 1024 * 1024, chunk_delay=0.02, delay_per_block=True)
        try:
            out_dir = tmp_path / "out"
            out_dir.mkdir()
            engine = DownloadEngine(parallelism_cap=4, max_concurrent_tasks=1)
            await engine.start(
                [
                    StartSpec(
                        url=slow.url,
                        destination_directory=out_dir,
                        filename_override="payload.bin",
                    )
                ]
            )
            await asyncio.sleep(0.2)
            task_id = next(iter(engine.tasks))
            await engine.cancel(task_id)
            await asyncio.sleep(0.3)
            await engine.aclose()
        finally:
            slow.stop()

    run_async(_inner)
    dest = tmp_path / "out" / "payload.bin"

    assert not work_dir.part_path(dest).exists(), "取消后数据文件没清掉"
    assert not dest.exists(), "取消后不该产出目标文件"


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__])
