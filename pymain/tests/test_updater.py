"""自动更新：检查版本、下载校验、安装替换。

**全部用 httpx.MockTransport 拦网络**——不打真 GitHub，也不碰
用户真实配置（conftest 已经把配置/下载目录钉到临时目录）。
"""

from __future__ import annotations

import hashlib
import io
import os
import plistlib
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import httpx
import pytest

from sdm import updater

MAC_ZIP = "SuperDownloadManager-macOS.zip"
WIN_ZIP = "SuperDownloadManager-Windows.zip"
MAC_ASSETS = (MAC_ZIP, MAC_ZIP + ".sha256")


def _release(tag: str, *, prerelease: bool = False, draft: bool = False, assets: tuple[str, ...] = MAC_ASSETS) -> dict:
    return {
        "tag_name": tag,
        "prerelease": prerelease,
        "draft": draft,
        "body": f"notes for {tag}",
        "html_url": f"https://github.com/Mofan2020/SuperDownloadManager/releases/tag/{tag}",
        "published_at": "2026-12-19T00:00:00Z",
        "assets": [
            {
                "name": name,
                "browser_download_url": f"https://example.invalid/{name}",
                "size": 123,
            }
            for name in assets
        ],
    }


def _client(releases: list[dict], routes: dict[str, httpx.Response] | None = None) -> httpx.Client:
    routes = routes or {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/releases"):
            return httpx.Response(200, json=releases)
        path = "/" + request.url.path.lstrip("/")
        if path in routes:
            return routes[path]
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _info_plist(version: str, bundle_id: str = "com.skyc8266.superdownloadmanager") -> bytes:
    return plistlib.dumps(
        {
            "CFBundleIdentifier": bundle_id,
            "CFBundleShortVersionString": version,
            "CFBundleVersion": "1",
        }
    )


def _info(payload: bytes, *, sha_url: str | None = "https://example.invalid/x.sha256") -> updater.UpdateInfo:
    return updater.UpdateInfo(
        tag="v2.4.0",
        version="2.4.0",
        prerelease=False,
        notes="notes",
        html_url="",
        published_at="",
        asset_name=MAC_ZIP,
        asset_url=f"https://example.invalid/{MAC_ZIP}",
        asset_size=len(payload),
        sha256_url=sha_url,
    )


class TestVersionComparison:
    def test_parse_version(self) -> None:
        assert updater.parse_version("v2.3.2") == (2, 3, 2)
        assert updater.parse_version("2.4.0") == (2, 4, 0)
        with pytest.raises(ValueError):
            updater.parse_version("nightly")

    def test_numeric_comparison_not_lexicographic(self) -> None:
        """2.10.0 比 2.9.0 新——按字符串比会反过来。"""
        assert updater._is_newer((2, 10, 0), (2, 9, 0))
        assert not updater._is_newer((2, 9, 0), (2, 10, 0))
        assert updater._is_newer((2, 4, 0), (2, 3, 2))
        assert not updater._is_newer((2, 3, 2), (2, 3, 2))


class TestCheckForUpdate:
    def test_stable_channel_skips_prerelease(self) -> None:
        client = _client([_release("v2.4.0", prerelease=True)])
        assert updater.check_for_update("2.3.2", channel="stable", platform="macos", client=client) is None

    def test_pre_channel_includes_prerelease(self) -> None:
        client = _client([_release("v2.4.0", prerelease=True)])
        info = updater.check_for_update("2.3.2", channel="pre", platform="macos", client=client)
        assert info is not None
        assert info.version == "2.4.0"
        assert info.prerelease is True
        assert info.sha256_url and info.sha256_url.endswith(".sha256")

    def test_picks_highest_newer_release(self) -> None:
        client = _client([_release("v2.4.0"), _release("v2.10.0"), _release("v2.3.2")])
        info = updater.check_for_update("2.3.2", platform="macos", client=client)
        assert info is not None
        assert info.version == "2.10.0"

    def test_up_to_date_returns_none(self) -> None:
        client = _client([_release("v2.3.2"), _release("v2.3.1")])
        assert updater.check_for_update("2.3.2", platform="macos", client=client) is None

    def test_draft_is_ignored(self) -> None:
        client = _client([_release("v9.9.9", draft=True)])
        assert updater.check_for_update("2.3.2", platform="macos", client=client) is None

    def test_release_without_platform_asset_is_skipped(self) -> None:
        client = _client([_release("v2.4.0", assets=(WIN_ZIP,))])
        assert updater.check_for_update("2.3.2", platform="macos", client=client) is None

    def test_http_error_is_reported(self) -> None:
        client = httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(403)),
        )
        with pytest.raises(updater.UpdateError, match="403"):
            updater.check_for_update("2.3.2", platform="macos", client=client)

    def test_ignore_ssl_controls_verify_flag(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: dict = {}
        real_client = httpx.Client

        def fake_client(*args, **kwargs):
            seen.update(kwargs)
            kwargs.pop("verify", None)
            kwargs["transport"] = httpx.MockTransport(lambda req: httpx.Response(200, json=[]))
            return real_client(*args, **kwargs)

        monkeypatch.setattr(updater.httpx, "Client", fake_client)
        updater.check_for_update("2.3.2", platform="macos", ignore_ssl=True)
        assert seen["verify"] is False
        updater.check_for_update("2.3.2", platform="macos", ignore_ssl=False)
        assert seen["verify"] is True


class TestDownloadUpdate:
    def test_downloads_and_verifies_sha256(self, tmp_path: Path) -> None:
        payload = _zip_bytes({"a.txt": b"hello"})
        digest = hashlib.sha256(payload).hexdigest()
        routes = {
            f"/{MAC_ZIP}": httpx.Response(200, content=payload),
            f"/{MAC_ZIP}.sha256": httpx.Response(200, text=f"{digest}  {MAC_ZIP}\n"),
        }
        info = _info(payload)
        info.asset_url = f"https://example.invalid/{MAC_ZIP}"
        info.sha256_url = f"https://example.invalid/{MAC_ZIP}.sha256"
        client = _client([], routes)
        progress: list[tuple[int, int]] = []
        path = updater.download_update(
            info, tmp_path, client=client, progress=lambda d, t: progress.append((d, t))
        )
        assert path.read_bytes() == payload
        assert progress and progress[-1] == (len(payload), len(payload))

    def test_checksum_mismatch_is_rejected(self, tmp_path: Path) -> None:
        payload = _zip_bytes({"a.txt": b"hello"})
        routes = {
            f"/{MAC_ZIP}": httpx.Response(200, content=payload),
            f"/{MAC_ZIP}.sha256": httpx.Response(200, text="0" * 64),
        }
        info = _info(payload)
        info.asset_url = f"https://example.invalid/{MAC_ZIP}"
        info.sha256_url = f"https://example.invalid/{MAC_ZIP}.sha256"
        client = _client([], routes)
        with pytest.raises(updater.UpdateError, match="校验和"):
            updater.download_update(info, tmp_path, client=client)
        assert not (tmp_path / MAC_ZIP).exists(), "校验失败的包要删掉"

    def test_missing_sha256_asset_is_refused(self, tmp_path: Path) -> None:
        info = _info(b"x", sha_url=None)
        with pytest.raises(updater.UpdateError, match="sha256"):
            updater.download_update(info, tmp_path, client=_client([]))


class TestApplyUpdate:
    def test_macos_bundle_is_replaced(self, tmp_path: Path) -> None:
        bundle = tmp_path / "SuperDownloadManager.app"
        (bundle / "Contents").mkdir(parents=True)
        (bundle / "Contents" / "old.txt").write_text("old", encoding="utf-8")
        zip_path = tmp_path / MAC_ZIP
        zip_path.write_bytes(
            _zip_bytes(
                {
                    "SuperDownloadManager.app/Contents/MacOS/SuperDownloadManager": b"new-binary",
                }
            )
        )
        updater.apply_update(zip_path, platform="macos", app_path=bundle, relaunch=False)
        assert (bundle / "Contents/MacOS/SuperDownloadManager").read_bytes() == b"new-binary"
        assert not (bundle / "Contents/old.txt").exists()
        assert not (tmp_path / "SuperDownloadManager.app.old").exists()

    def test_windows_replacement_script(self, tmp_path: Path) -> None:
        exe = tmp_path / "SuperDownloadManager.exe"
        exe.write_bytes(b"old")
        zip_path = tmp_path / WIN_ZIP
        zip_path.write_bytes(_zip_bytes({"SuperDownloadManager.exe": b"new"}))
        updater.apply_update(zip_path, platform="windows", app_path=exe, relaunch=False)
        script = (tmp_path / "sdm-update.bat").read_text(encoding="utf-8")
        assert "copy /Y" in script
        assert str(exe) in script
        assert "start" in script

    def test_windows_scheme_command_parses_quoted_exe(self, tmp_path: Path) -> None:
        exe = tmp_path / "SuperDownloadManager.exe"
        exe.write_bytes(b"gui")
        assert updater._parse_windows_exe_from_command(
            f'"{exe}" "%1"'
        ) == exe
        assert updater._parse_windows_exe_from_command(f"{exe} %1") == exe
        assert updater._parse_windows_exe_from_command("") is None

    @pytest.mark.skipif(sys.platform != "darwin", reason="macOS 更新看门狗脚本只在 macOS 上执行")
    def test_macos_relaunch_waits_for_gui_and_backend_before_cleanup(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        apps = tmp_path / "Applications"
        apps.mkdir()
        bundle = apps / "SuperDownloadManager.app"
        (bundle / "Contents").mkdir(parents=True)
        (bundle / "Contents" / "Info.plist").write_bytes(_info_plist("2.5.3"))
        (bundle / "Contents" / "old.txt").write_text("old", encoding="utf-8")
        work = tmp_path / "work"
        work.mkdir()
        zip_path = work / MAC_ZIP
        zip_path.write_bytes(
            _zip_bytes(
                {
                    "SuperDownloadManager.app/Contents/Info.plist": _info_plist("2.5.4"),
                    "SuperDownloadManager.app/Contents/MacOS/SuperDownloadManager": b"new-binary",
                }
            )
        )
        result = tmp_path / "update-result.txt"
        gui = subprocess.Popen(["/bin/sleep", "0.4"])
        backend = subprocess.Popen(["/bin/sleep", "0.9"])
        try:
            monkeypatch.setattr(updater, "_macos_gui_pids", lambda _bundle: [gui.pid])
            updater.apply_update(
                zip_path,
                platform="macos",
                app_path=bundle,
                relaunch=True,
                wait_pid=backend.pid,
                result_path=result,
                version="2.5.4",
                open_command="/bin/echo",
            )
            assert (bundle / "Contents/MacOS/SuperDownloadManager").read_bytes() == b"new-binary"
            assert (apps / "SuperDownloadManager.app.old").exists()
            assert not result.exists(), "看门狗要等旧 GUI 和后端都退出才开始收尾"
            deadline = time.monotonic() + 8
            while not result.exists() and time.monotonic() < deadline:
                time.sleep(0.1)
            assert result.exists(), f"看门狗没有写出结果：{result}"
            text = result.read_text(encoding="utf-8")
            assert "status=success" in text and "version=2.5.4" in text
            assert not (apps / "SuperDownloadManager.app.old").exists()
            assert not work.exists(), "看门狗收尾时应清掉临时工作目录"
        finally:
            for proc in (gui, backend):
                proc.kill()
                proc.wait()

    def test_macos_update_rejects_wrong_version_before_replacing(self, tmp_path: Path) -> None:
        bundle = tmp_path / "SuperDownloadManager.app"
        (bundle / "Contents").mkdir(parents=True)
        (bundle / "Contents" / "Info.plist").write_bytes(_info_plist("2.5.3"))
        (bundle / "Contents" / "old.txt").write_text("old", encoding="utf-8")
        zip_path = tmp_path / MAC_ZIP
        zip_path.write_bytes(
            _zip_bytes(
                {
                    "SuperDownloadManager.app/Contents/Info.plist": _info_plist("2.5.4"),
                    "SuperDownloadManager.app/Contents/MacOS/SuperDownloadManager": b"new-binary",
                }
            )
        )
        with pytest.raises(updater.UpdateError, match="版本号"):
            updater.apply_update(
                zip_path, platform="macos", app_path=bundle, relaunch=False, version="2.5.5"
            )
        assert (bundle / "Contents" / "old.txt").read_text(encoding="utf-8") == "old"

    def test_quit_after_update_waits_before_exit_when_no_callback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sdm.gui.bridge import GuiBridge

        bridge = GuiBridge()
        bridge.on_quit = None
        bridge.RESTART_EXIT_DELAY = 0.15
        exits: list[int] = []
        monkeypatch.setattr("sdm.gui.bridge.os._exit", lambda code: exits.append(code))
        started = time.monotonic()
        bridge._quit_after_update()
        elapsed = time.monotonic() - started
        assert exits == [0]
        assert elapsed >= 0.12, "远程 GUI 需要时间收到 restarting 事件"

    def test_unsupported_platform(self, tmp_path: Path) -> None:
        with pytest.raises(updater.UpdateError, match="不支持"):
            updater.apply_update(tmp_path / "x.zip", platform="linux", relaunch=False)


class TestBridgeWiring:
    def test_bridge_check_for_update_passes_channel_and_ssl(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from sdm.gui.bridge import GuiBridge

        bridge = GuiBridge()
        bridge.settings_store.settings.update_channel = "pre"
        bridge.settings_store.settings.network_ignore_ssl = True
        seen: dict = {}

        def fake_check(current=None, **kwargs):
            seen.update(kwargs)
            return updater.UpdateInfo(
                tag="v2.4.0",
                version="2.4.0",
                prerelease=True,
                notes="n",
                html_url="",
                published_at="",
                asset_name=MAC_ZIP,
                asset_url="",
                asset_size=0,
                sha256_url=None,
            )

        monkeypatch.setattr(updater, "check_for_update", fake_check)
        res = bridge.check_for_update()
        assert res["ok"] is True and res["available"] is True
        assert res["latest"] == "2.4.0" and res["prerelease"] is True
        assert seen["channel"] == "pre"
        assert seen["ignore_ssl"] is True

    def test_start_update_runs_in_background_and_quits(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from sdm.gui.bridge import GuiBridge

        bridge = GuiBridge()
        info = updater.UpdateInfo(
            tag="v2.4.0",
            version="2.4.0",
            prerelease=False,
            notes="",
            html_url="",
            published_at="",
            asset_name=MAC_ZIP,
            asset_url="",
            asset_size=0,
            sha256_url=None,
        )
        monkeypatch.setattr(updater, "check_for_update", lambda *a, **k: info)
        monkeypatch.setattr(updater, "download_update", lambda *a, **k: tmp_path / MAC_ZIP)
        applied: list[tuple[Path, dict]] = []
        monkeypatch.setattr(
            updater,
            "apply_update",
            lambda zip_path, **kwargs: applied.append((zip_path, kwargs)),
        )
        quit_called: list[bool] = []
        bridge.on_quit = lambda: quit_called.append(True)

        res = bridge.start_update()
        assert res["ok"] is True
        assert bridge._update_thread is not None
        bridge._update_thread.join(timeout=5)
        assert not bridge._update_thread.is_alive()
        assert applied and applied[0][0] == tmp_path / MAC_ZIP
        assert applied[0][1]["version"] == "2.4.0"
        assert applied[0][1]["wait_pid"] == os.getpid()
        assert applied[0][1]["result_path"].name == "update-result.txt"
        assert quit_called == [True]
        assert bridge.get_update_state()["stage"] == "restarting"

    def test_update_progress_emits_state_and_restarting_events(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from sdm.gui.bridge import GuiBridge

        class RecordingBridge(GuiBridge):
            def __init__(self) -> None:
                super().__init__()
                self.events: list[tuple[str, object]] = []

            def _emit_event(self, kind: str, payload: object = None) -> None:
                self.events.append((kind, payload))

        bridge = RecordingBridge()
        info = updater.UpdateInfo(
            tag="v2.5.2",
            version="2.5.2",
            prerelease=True,
            notes="",
            html_url="",
            published_at="",
            asset_name=MAC_ZIP,
            asset_url="",
            asset_size=0,
            sha256_url=None,
        )

        def fake_download(_info, _staging, **kwargs):
            progress = kwargs.get("progress")
            if progress is not None:
                progress(40, 100)
                progress(75, 100)
            return tmp_path / MAC_ZIP

        monkeypatch.setattr(updater, "check_for_update", lambda *a, **k: info)
        monkeypatch.setattr(updater, "download_update", fake_download)
        monkeypatch.setattr(updater, "apply_update", lambda *a, **k: None)
        bridge.on_quit = lambda: None

        assert bridge.start_update()["ok"] is True
        assert bridge._update_thread is not None
        bridge._update_thread.join(timeout=5)

        states = [payload for kind, payload in bridge.events if kind == "update_state"]
        stages = [payload.get("stage") for payload in states if isinstance(payload, dict)]
        assert "downloading" in stages and "installing" in stages and "restarting" in stages
        progresses = [
            payload.get("progress")
            for payload in states
            if isinstance(payload, dict) and payload.get("stage") == "downloading"
        ]
        assert 40.0 in progresses and 75.0 in progresses
        assert any(kind == "restarting" for kind, _ in bridge.events)
        assert sum(1 for kind, _ in bridge.events if kind == "restarting") == 1
