"""固态硬盘保护设置项：默认值、设置键映射、接线、行为差异。"""

from __future__ import annotations

from sdm.engine.content_sniffer import ContentProbe
from sdm.engine.download_engine import DownloadEngine
from sdm.engine.download_flow import DownloadFlow
from sdm.engine.range_planner import DynamicPlanner, RangeStrategy
from sdm.engine.session_state import SessionState
from sdm.settings import _KEY_MAP, Settings


def test_setting_defaults_to_on() -> None:
    assert Settings().ssd_protection is True
    assert _KEY_MAP["sdm.ssd_protection"] == "ssd_protection"


def test_bridge_pushes_ssd_protection_to_the_engine() -> None:
    """设置页改了开关，要推到引擎。"""
    from sdm.gui.bridge import GuiBridge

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

    result = bridge.save_settings({"ssd_protection": False})
    assert result["ok"], result
    assert ("set_ssd_protection", (False,)) in calls, calls


def test_engine_toggles_live_flows() -> None:
    """引擎改开关时，已经在跑的任务也要跟着变。"""

    class _Flow:
        ssd_protection = True

    class _Live:
        flow = _Flow()

    engine = DownloadEngine()
    engine.live["t1"] = _Live()
    assert engine.ssd_protection is True
    engine.set_ssd_protection(False)
    assert engine.ssd_protection is False
    assert engine.live["t1"].flow.ssd_protection is False


def _flow(tmp_path, *, ssd_protection: bool) -> tuple[DownloadFlow, object]:
    dest = tmp_path / "a.bin"
    flow = DownloadFlow(
        url="http://example.com/a.bin",
        destination=dest,
        ssd_protection=ssd_protection,
    )
    flow._probe = ContentProbe(
        url="http://example.com/a.bin", content_length=1_000_000, etag="x"
    )
    flow._planner = DynamicPlanner(
        RangeStrategy(), content_length=1_000_000, initial_chunks=1, target_chunks=4
    )
    return flow, dest


def test_throttle_off_writes_every_time(tmp_path, monkeypatch) -> None:
    """关掉保护后，即使内容没变也会写（退回旧行为）。"""
    flow, dest = _flow(tmp_path, ssd_protection=False)
    calls = {"n": 0}
    real_write = SessionState.write

    def _counting_write(self, destination):
        calls["n"] += 1
        return real_write(self, destination)

    monkeypatch.setattr(SessionState, "write", _counting_write)
    flow._write_session()
    flow._write_session()
    assert calls["n"] == 2
    assert not dest.exists(), "写会话不该动目标文件"


def test_throttle_on_skips_identical_writes(tmp_path, monkeypatch) -> None:
    flow, dest = _flow(tmp_path, ssd_protection=True)
    calls = {"n": 0}
    real_write = SessionState.write

    def _counting_write(self, destination):
        calls["n"] += 1
        return real_write(self, destination)

    monkeypatch.setattr(SessionState, "write", _counting_write)
    flow._write_session()
    flow._write_session()
    assert calls["n"] == 1, "内容没变又写了一遍会话文件"
    assert not dest.exists()


def test_i18n_keys_exist_in_both_catalogs() -> None:
    import json
    from pathlib import Path

    i18n = Path(__file__).resolve().parents[1] / "sdm" / "i18n"
    zh = json.loads((i18n / "zh-Hans.json").read_text(encoding="utf-8"))
    en = json.loads((i18n / "en.json").read_text(encoding="utf-8"))
    for key in ("settingsSsdProtection", "settingsSsdProtectionHint"):
        assert key in zh and key in en, f"缺翻译键：{key}"
