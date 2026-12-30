"""设置项 schema：给 SwiftUI 设置页与其它客户端动态渲染用。

每个字段描述一个 `Settings` 字段：类型、默认值、范围、选项、文案 key。
文案 key 沿用 `sdm/i18n/*.json` 里已有的键，客户端按当前语言翻译。
"""

from __future__ import annotations

from typing import Any

from ..settings import Settings


def _field(
    key: str,
    label_key: str,
    kind: str,
    **extra: Any,
) -> dict[str, Any]:
    field: dict[str, Any] = {"key": key, "label_key": label_key, "type": kind}
    field.update(extra)
    return field


def settings_schema() -> dict[str, Any]:
    """完整的设置页 schema。

    返回 `{"sections": [{"id", "title_key", "fields": [...], "custom": bool}]}`。
    `custom: true` 的 section（站点规则、浏览器接管、关于/更新）由客户端
    用自己的界面渲染，不走通用表单。
    """
    defaults = Settings()

    sections: list[dict[str, Any]] = [
        {
            "id": "general",
            "title_key": "settingsSectionGeneral",
            "fields": [
                _field(
                    "locale",
                    "settingsLanguage",
                    "select",
                    hint_key="settingsLanguageHint",
                    special="language",
                    default=defaults.locale,
                    options=[
                        {"value": "system", "label_key": "settingsLanguageSystem"},
                        {"value": "en", "label": "English"},
                        {"value": "zh-Hans", "label_key": "settingsLanguageZh"},
                    ],
                ),
                _field(
                    "classify_enabled",
                    "settingsToggleAutoCategorize",
                    "toggle",
                    default=defaults.classify_enabled,
                ),
                _field(
                    "capture_clipboard",
                    "settingsToggleClipboardCapture",
                    "toggle",
                    hint_key="settingsToggleClipboardCaptureHint",
                    default=defaults.capture_clipboard,
                ),
                _field(
                    "notify_on_complete",
                    "settingsToggleSystemNotifications",
                    "toggle",
                    default=defaults.notify_on_complete,
                ),
                _field(
                    "hide_dock_when_window_closed",
                    "settingsToggleHideDockWhenWindowClosed",
                    "toggle",
                    default=defaults.hide_dock_when_window_closed,
                    platforms=["macos"],
                ),
                _field(
                    "toolbar_show_labels",
                    "settingsToggleShowToolbarLabels",
                    "toggle",
                    default=defaults.toolbar_show_labels,
                    platforms=["windows"],
                ),
                _field(
                    "network_ignore_ssl",
                    "settingsToggleIgnoreSSL",
                    "toggle",
                    hint_key="settingsIgnoreSSLHint",
                    default=defaults.network_ignore_ssl,
                ),
                _field(
                    "theme",
                    "settingsTheme",
                    "select",
                    hint_key="settingsThemeHint",
                    default=defaults.theme,
                    options=[
                        {"value": "system", "label_key": "themeSystem"},
                        {"value": "light", "label_key": "themeLight"},
                        {"value": "dark", "label_key": "themeDark"},
                    ],
                ),
            ],
        },
        {
            "id": "defaults",
            "title_key": "settingsSectionDefaults",
            "fields": [
                _field(
                    "threads_default",
                    "settingsDefaultThreadsLabel",
                    "slider",
                    default=defaults.threads_default,
                    min=1,
                    max=128,
                ),
                _field(
                    "bandwidth_bytes_per_sec",
                    "settingsBandwidth",
                    "bandwidth",
                    hint_key="settingsBandwidthHint",
                    unit_key="settingsKbps",
                    default=defaults.bandwidth_bytes_per_sec,
                    min=0,
                    max=10 * 1024 * 1024,
                ),
                _field(
                    "max_concurrent_tasks",
                    "settingsMaxConcurrent",
                    "number",
                    hint_key="settingsMaxConcurrentHint",
                    default=defaults.max_concurrent_tasks,
                    min=1,
                    max=20,
                ),
                _field(
                    "initial_connections",
                    "settingsInitialConnections",
                    "number",
                    hint_key="settingsChunkLimitsHint",
                    default=defaults.initial_connections,
                    min=1,
                    max=32,
                ),
                _field(
                    "max_chunk_count",
                    "settingsInitialConnections",
                    "number",
                    hint_key="settingsChunkLimitsHint",
                    default=defaults.max_chunk_count,
                    min=1,
                    max=128,
                    label_suffix="max",
                ),
                _field(
                    "ssd_protection",
                    "settingsSsdProtection",
                    "toggle",
                    hint_key="settingsSsdProtectionHint",
                    default=defaults.ssd_protection,
                ),
            ],
        },
        {
            "id": "network",
            "title_key": "settingsSectionNetwork",
            "fields": [
                _field(
                    "proxy_url",
                    "settingsGlobalProxy",
                    "text",
                    hint_key="settingsGlobalProxyHint",
                    placeholder="http://127.0.0.1:7890",
                    default=defaults.proxy_url,
                ),
                _field(
                    "proxy_scheme",
                    "settingsGlobalProxy",
                    "select",
                    default=defaults.proxy_scheme,
                    inline=True,
                    options=[
                        {"value": "http", "label": "http"},
                        {"value": "https", "label": "https"},
                        {"value": "socks4", "label": "socks4"},
                        {"value": "socks5", "label": "socks5"},
                    ],
                ),
                _field(
                    "network_user_agent",
                    "settingsUserAgent",
                    "text",
                    hint_key="settingsUserAgentHint",
                    reset_key="settingsUserAgentReset",
                    default=defaults.network_user_agent,
                ),
            ],
        },
        {
            "id": "categories",
            "title_key": "settingsSectionCategories",
            "custom": True,
            "fields": [],
        },
        {
            "id": "browser_capture",
            "title_key": "settingsBrowserCaptureTitle",
            "custom": True,
            "fields": [],
        },
        {
            "id": "startup",
            "title_key": "settingsSectionStartup",
            "fields": [
                _field(
                    "open_at_login",
                    "settingsOpenAtLogin",
                    "toggle",
                    hint_key="settingsOpenAtLoginHint",
                    special="open_at_login",
                    default=defaults.open_at_login,
                ),
                _field(
                    "update_channel",
                    "settingsUpdateChannel",
                    "select",
                    default=defaults.update_channel,
                    options=[
                        {"value": "stable", "label_key": "settingsUpdateStable"},
                        {"value": "pre", "label_key": "settingsUpdatePrerelease"},
                    ],
                ),
            ],
        },
        {
            "id": "logs",
            "title_key": "settingsSectionLogs",
            "custom": True,
            "fields": [
                _field(
                    "logs_level",
                    "settingsLogsLevelLabel",
                    "select",
                    hint_key="settingsLogsLevelHint",
                    default=defaults.logs_level,
                    options=[
                        {"value": 0, "label": "Debug"},
                        {"value": 1, "label": "Info"},
                        {"value": 2, "label": "Notice"},
                        {"value": 3, "label": "Warning"},
                        {"value": 4, "label": "Error"},
                    ],
                ),
                _field(
                    "logs_persistence",
                    "settingsLogsPersistenceLabel",
                    "toggle",
                    hint_key="settingsLogsPersistenceHint",
                    default=defaults.logs_persistence,
                ),
                _field(
                    "logs_retention_days",
                    "settingsLogsRetentionLabel",
                    "number",
                    default=defaults.logs_retention_days,
                    min=1,
                    max=365,
                ),
                _field(
                    "logs_max_bytes_kb",
                    "settingsLogsMaxBytesLabel",
                    "number",
                    default=defaults.logs_max_bytes_kb,
                    min=64,
                    max=1024 * 1024,
                ),
                _field(
                    "logs_max_lines",
                    "settingsLogsMaxLinesLabel",
                    "number",
                    default=defaults.logs_max_lines,
                    min=100,
                    max=1_000_000,
                ),
            ],
        },
        {
            "id": "about",
            "title_key": "settingsSidebarAbout",
            "custom": True,
            "fields": [],
        },
    ]
    return {"sections": sections}
