"""会话文件的写入节流。

**为什么节流。** 会话文件是几百个分片的 JSON，下载期间每 2 秒重写
一次。进度一直在变，所以「内容没变就不写」挡不住它——需要一条
最小间隔。布局（分片集合）变化不受间隔限制：续传靠的就是 id 与
区间的对应关系，晚写一拍就可能对不上。
"""

from __future__ import annotations

from sdm.engine.content_sniffer import ContentProbe
from sdm.engine.download_flow import DownloadFlow
from sdm.engine.range_planner import DynamicPlanner, RangeStrategy
from sdm.engine.session_state import SessionState


def _flow(tmp_path):
    dest = tmp_path / "a.bin"
    flow = DownloadFlow(url="http://example.com/a.bin", destination=dest)
    flow._probe = ContentProbe(
        url="http://example.com/a.bin", content_length=1_000_000, etag="x"
    )
    flow._planner = DynamicPlanner(
        RangeStrategy(), content_length=1_000_000, initial_chunks=1, target_chunks=4
    )
    return flow, dest


def test_first_session_write_always_lands(tmp_path) -> None:
    flow, dest = _flow(tmp_path)
    flow._write_session()
    assert SessionState.path_for(dest).exists()


def test_progress_change_within_interval_is_not_written(tmp_path) -> None:
    flow, dest = _flow(tmp_path)
    flow._write_session()
    path = SessionState.path_for(dest)
    first = path.read_text(encoding="utf-8")
    # 改进度（bytes_done），5 秒内再写：被最小间隔挡住。
    flow._planner.chunks()[0].bytes_done = 10
    flow._write_session()
    assert path.read_text(encoding="utf-8") == first
    # 把上次写入时刻拨到 6 秒前——现在该写了。
    flow._last_session_write -= 6.0
    flow._write_session()
    assert path.read_text(encoding="utf-8") != first


def test_layout_change_is_written_immediately(tmp_path) -> None:
    flow, dest = _flow(tmp_path)
    flow._write_session()
    path = SessionState.path_for(dest)
    first = path.read_text(encoding="utf-8")
    # 拆分（布局变化）——不能被最小间隔挡住。
    assert flow._planner.split_largest() is not None
    flow._write_session()
    assert path.read_text(encoding="utf-8") != first


def test_force_write_ignores_the_interval(tmp_path) -> None:
    flow, dest = _flow(tmp_path)
    flow._write_session()
    path = SessionState.path_for(dest)
    first = path.read_text(encoding="utf-8")
    flow._planner.chunks()[0].bytes_done = 10
    flow._write_session(force=True)
    assert path.read_text(encoding="utf-8") != first
