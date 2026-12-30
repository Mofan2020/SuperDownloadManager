"""Windows 托盘常驻的补测：装失败重试、勾选状态现读、图标提升。"""

from __future__ import annotations

import pytest

from sdm.gui import tray, win32_tray


def test_failed_install_is_retried_when_notification_area_appears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """登录时任务栏晚起导致装失败，之后要自己补装，不能永远没有托盘。"""
    monkeypatch.setattr(tray, "available", lambda: True)
    monkeypatch.setattr(win32_tray, "notification_area_ready", lambda: False)

    controller = tray.TrayController(bridge=None)
    controller._make_image = lambda: None  # 第一次装失败
    assert controller.install() is False

    calls: list[int] = []

    def fake_install() -> bool:
        calls.append(1)
        controller._icon = object()
        return True

    controller._install_icon = fake_install  # type: ignore[method-assign]

    # 任务栏还没起来：不重试
    controller._watch_tick()
    assert calls == []

    # 任务栏起来了：补装
    monkeypatch.setattr(win32_tray, "notification_area_ready", lambda: True)
    controller._watch_tick()
    assert calls == [1]
    controller._stop_watchdog()


def test_not_wanted_controller_does_not_retry_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tray, "available", lambda: True)
    monkeypatch.setattr(win32_tray, "notification_area_ready", lambda: True)

    controller = tray.TrayController(bridge=None)
    called: list[int] = []
    controller._install_icon = lambda: (called.append(1), True)[1]  # type: ignore[method-assign]
    controller._watch_tick()
    assert called == []


def test_clipboard_checkbox_reads_fresh_settings() -> None:
    """设置页改了剪贴板开关，托盘勾选状态要跟着变。"""

    class _Bridge:
        def __init__(self) -> None:
            self.enabled = False

        def get_settings(self) -> dict:
            return {"capture_clipboard": self.enabled}

    bridge = _Bridge()
    controller = tray.TrayController(bridge=bridge)
    assert controller._clipboard_checked_now() is False
    bridge.enabled = True
    assert controller._clipboard_checked_now() is True
    assert controller._clipboard_checked is True


def test_promote_tray_icon_marks_promoted(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[tuple[str, str]] = []

    def fake_promote(executable_path: str = "", tooltip: str = "") -> bool:
        called.append((executable_path, tooltip))
        return True

    monkeypatch.setattr(win32_tray, "promote_notification_icon", fake_promote)
    controller = tray.TrayController(bridge=None)
    assert controller._promote_tray_icon() is True
    assert controller._promoted is True
    assert called and called[0][1] == "Super Download Manager"
    # 已经提升过就不重复写注册表
    assert controller._promote_tray_icon() is True
    assert len(called) == 1


def test_remote_bridge_exposes_all_api_methods_as_instance_attributes() -> None:
    """pywebview 的 get_functions 用 dir(instance) 枚举方法；setattr 生的也在。"""
    from sdm.api.client import APIClient
    from sdm.gui.remote_bridge import RemoteBridge

    bridge = RemoteBridge(APIClient())
    names = dir(bridge)
    for method in ("get_tasks", "get_settings", "create_task", "request_show_window"):
        assert method in names
        assert callable(getattr(bridge, method))
