"""sdm 命令行客户端。

跟后端服务（sdmd）走本机 HTTP API（127.0.0.1:7958）。默认输出给人看
的表格 / 进度 / 状态；`--json` 输出机器可读的 JSON（给脚本和 AI agent
用，永远走 stdout、失败时退出码非 0；输出被重定向/管道时自动切 JSON）。

子命令：
    add <url>... [--filename F] [--dir D] [--category C] [--threads N]
        [--referer R] [--wait]
    list [--state STATE[,STATE...]] [--json]
    status
    watch [--interval 秒]
    pause <id|all> | resume <id|all> | cancel <id> | remove <id> [--delete-file]
    retry <id> | relink <id> <new_url> | clear
    open <id> | reveal <id> | show
    config speed <bytes/sec|kbps> | config threads <n>
    settings [get [key] | set <key> <value>]
    history [--limit N]
    ping | version | doctor
"""

from __future__ import annotations

import json
import os
import sys
import time
import unicodedata
from typing import Any

from .. import paths
from ..api.client import APIClient, APIClientError
from ..api.token import read_api_token
from ..console import force_utf8_stdio
from ..version import __version__

USAGE = """用法:
  sdm add <url>... [--filename F] [--dir D] [--category C] [--threads N] [--referer R] [--wait]
  sdm list [--state downloading,paused]       列出任务
  sdm status                                  全局状态（速度、活跃数、限速）
  sdm watch [--interval 1]                    实时刷新任务列表（Ctrl-C 退出）
  sdm pause <id|all> | resume <id|all> | cancel <id>
  sdm remove <id> [--delete-file]             从列表移除（可选删掉文件）
  sdm retry <id> | relink <id> <new_url> | clear
  sdm open <id> | reveal <id> | show
  sdm config speed <bytes/sec|kbps> | config threads <n>
  sdm settings [get [key] | set <key> <value>]
  sdm history [--limit N]
  sdm ping | version | doctor

全局选项:
  --json        输出 JSON（给脚本用；管道里自动启用）
  --no-color    不用颜色
  -h, --help    显示本帮助

示例:
  sdm add https://example.com/file.zip --wait
  sdm list --state downloading
  sdm settings set bandwidth_bytes_per_sec 524288
  sdm config speed 512k
"""

_EXIT_USAGE = 64


class ParseError(Exception):
    pass


class CliError(Exception):
    pass


# -- 输出辅助 --------------------------------------------------------


class Style:
    """极简 ANSI 着色；不输出到终端或 --no-color 时全部是空串。"""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\x1b[{code}m{text}\x1b[0m"

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)


def _width(text: str) -> int:
    """按终端显示宽度算字符串长度（中日韩字符占两格）。"""
    total = 0
    for ch in text:
        total += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return total


def _pad(text: str, width: int, right: bool = False) -> str:
    """按显示宽度补空格；超宽就截断加省略号。"""
    if _width(text) > width:
        out = ""
        used = 0
        for ch in text:
            w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
            if used + w > width - 1:
                break
            out += ch
            used += w
        text = out + "…"
        used = _width(text)
        return (" " * max(0, width - used)) + text if right else text + (" " * max(0, width - used))
    pad = " " * (width - _width(text))
    return pad + text if right else text + pad


def fmt_size(value: Any) -> str:
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    while abs(v) >= 1024 and i < len(units) - 1:
        v /= 1024
        i += 1
    return f"{v:.0f} {units[i]}" if i == 0 else f"{v:.1f} {units[i]}"


def fmt_rate(value: Any) -> str:
    if not value:
        return "—"
    return f"{fmt_size(value)}/s"


def fmt_eta(task: dict) -> str:
    if task.get("state") != "downloading":
        return "—"
    total = task.get("total_bytes") or 0
    done = task.get("bytes_done") or 0
    speed = float(task.get("speed_bytes_per_sec") or 0)
    if not total or speed <= 0:
        return "—"
    remain = max(0.0, float(total - done) / speed)
    if remain < 1:
        return "<1s"
    if remain < 60:
        return f"{int(remain)}s"
    if remain < 3600:
        return f"{int(remain // 60)}m{int(remain % 60):02d}s"
    return f"{int(remain // 3600)}h{int((remain % 3600) // 60):02d}m"


def task_fraction(task: dict) -> float:
    total = task.get("total_bytes") or 0
    done = task.get("bytes_done") or 0
    if not total:
        return 0.0
    return max(0.0, min(1.0, float(done) / float(total)))


def progress_bar(fraction: float, width: int = 16) -> str:
    filled = round(fraction * width)
    return "[" + "#" * filled + "-" * (width - filled) + "]"


STATE_LABELS = {
    "queued": "排队",
    "downloading": "下载中",
    "paused": "已暂停",
    "completed": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
    "awaiting_new_link": "等待新链接",
}


def state_text(task: dict) -> str:
    state = str(task.get("state") or "")
    if task.get("connecting") and state == "downloading":
        return "连接中"
    if state == "downloading":
        cooldown = float(task.get("cooldown_remaining") or 0)
        if cooldown > 0:
            return f"冷却 {cooldown:.0f}s"
    return STATE_LABELS.get(state, state)


# -- 参数解析 --------------------------------------------------------


class Options:
    def __init__(self) -> None:
        self.json = False
        self.color = True
        self.interval = 1.0
        self.state: str | None = None
        self.limit: int = 30
        self.wait = False
        self.filename: str | None = None
        self.directory: str | None = None
        self.category: str | None = None
        self.threads: int | None = None
        self.referer: str | None = None
        self.delete_file = False


_SUBCOMMANDS = {
    "add", "list", "ls", "status", "watch", "pause", "resume", "cancel",
    "remove", "rm", "retry", "relink", "clear", "open", "reveal", "show",
    "config", "settings", "history", "ping", "version", "doctor", "help",
}


def _parse_int(value: str, flag: str) -> int:
    try:
        return int(value)
    except ValueError as err:
        raise ParseError(f"{flag} 需要整数，收到 {value!r}") from err


def _parse_float(value: str, flag: str) -> float:
    try:
        return float(value)
    except ValueError as err:
        raise ParseError(f"{flag} 需要数字，收到 {value!r}") from err


def _split_flags(args: list[str]) -> tuple[list[str], Options]:
    opts = Options()
    rest: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--json":
            opts.json = True
        elif arg == "--no-color":
            opts.color = False
        elif arg == "--wait":
            opts.wait = True
        elif arg == "--delete-file":
            opts.delete_file = True
        elif arg in ("--filename", "--dir", "--category", "--threads", "--referer", "--state",
                     "--limit", "--interval"):
            if i + 1 >= len(args):
                raise ParseError(f"缺少 {arg} 的值")
            value = args[i + 1]
            i += 1
            if arg == "--filename":
                opts.filename = value
            elif arg == "--dir":
                opts.directory = value
            elif arg == "--category":
                opts.category = value
            elif arg == "--threads":
                opts.threads = _parse_int(value, "--threads")
            elif arg == "--referer":
                opts.referer = value
            elif arg == "--state":
                opts.state = value
            elif arg == "--limit":
                opts.limit = _parse_int(value, "--limit")
            elif arg == "--interval":
                opts.interval = max(0.2, _parse_float(value, "--interval"))
        elif arg in ("-h", "--help"):
            rest.append("help")
        else:
            rest.append(arg)
        i += 1
    return rest, opts


def _parse_scalar(text: str) -> Any:
    """把 settings set 的值转成 bool / int / float / str。"""
    lowered = text.strip().lower()
    if lowered in ("true", "yes", "on"):
        return True
    if lowered in ("false", "no", "off"):
        return False
    if lowered in ("null", "none"):
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    stripped = text.strip()
    if stripped.startswith("[") or stripped.startswith("{"):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass
    return text


def _parse_speed(text: str) -> int:
    """512k / 2M / 1048576 → bytes/sec（0 = 不限速）。"""
    raw = text.strip().lower().replace(" ", "")
    multipliers = {"k": 1024, "kb": 1024, "m": 1024 * 1024, "mb": 1024 * 1024, "g": 1024 ** 3}
    for suffix, mult in sorted(multipliers.items(), key=lambda kv: -len(kv[0])):
        if raw.endswith(suffix):
            number = raw[: -len(suffix)]
            try:
                return int(float(number) * mult)
            except ValueError:
                continue
    if raw in ("0", "off", "unlimited", "none"):
        return 0
    if raw.isdigit():
        return int(raw)
    raise ParseError(f"看不懂的速率 {text!r}（例子：512k / 2M / 1048576）")


# -- 后端访问 --------------------------------------------------------


def _friendly_connection_error(err: Exception) -> str:
    return (
        f"连不上后端服务（{paths.api_base_url()}）：{err}\n"
        "先打开 Super Download Manager 应用，或确认后台服务 sdmd 正在运行。"
    )


def _resolve_task(client: APIClient, token: str) -> dict:
    """按完整 id 或唯一前缀找任务。"""
    tasks = client.call("get_tasks") or []
    if not isinstance(tasks, list):
        raise CliError("后端返回的任务列表格式不对")
    for task in tasks:
        if task.get("id") == token:
            return task
    matches = [t for t in tasks if str(t.get("id", "")).startswith(token)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise CliError(f"任务 ID 前缀 {token!r} 不唯一（匹配 {len(matches)} 个），请写长一点")
    raise CliError(f"找不到任务 {token!r}（用 sdm list 看现有任务）")


def _resolve_task_id(client: APIClient, token: str) -> str:
    if token == "all":
        return "all"
    return str(_resolve_task(client, token).get("id"))


# -- 命令实现 --------------------------------------------------------


def _output_json(value: Any) -> None:
    print(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False))


def _task_name(task: dict) -> str:
    return str(task.get("filename") or task.get("name") or "(未命名)")


def _print_task_table(tasks: list[dict], style: Style) -> None:
    if not tasks:
        print(style.dim("没有任务。用 `sdm add <url>` 加一个。"))
        return
    header = (
        _pad("ID", 10)
        + _pad("状态", 10)
        + _pad("进度", 24)
        + _pad("大小", 10, True)
        + "  "
        + _pad("速度", 11, True)
        + "  "
        + _pad("剩余", 8, True)
        + "  "
        + "文件名"
    )
    print(style.bold(header))
    for task in tasks:
        state = task.get("state")
        frac = task_fraction(task)
        bar = progress_bar(frac) + f" {int(frac * 100):3d}%"
        line = (
            _pad(str(task.get("id", ""))[:8], 10)
            + _pad(state_text(task), 10)
            + _pad(bar, 24)
            + _pad(fmt_size(task.get("total_bytes")), 10, True)
            + "  "
            + _pad(fmt_rate(task.get("speed_bytes_per_sec")), 11, True)
            + "  "
            + _pad(fmt_eta(task), 8, True)
            + "  "
            + _task_name(task)
        )
        if state == "failed":
            line = style.red(line)
        elif state == "completed":
            line = style.green(line)
        elif state == "downloading":
            line = style.cyan(line)
        print(line)


def cmd_ping(client: APIClient, style: Style) -> int:
    started = time.monotonic()
    health = client.health(timeout=2.0)
    if health is None:
        raise CliError(_friendly_connection_error(APIClientError("连接被拒绝或超时")))
    ms = (time.monotonic() - started) * 1000
    print(style.green(
        f"后端服务在线 v{health.get('version', '?')}（{ms:.0f} ms，pid {health.get('pid', '?')}）"
    ))
    return 0


def cmd_version(client: APIClient, style: Style) -> int:
    health = client.health(timeout=1.5)
    print(f"Super Download Manager CLI {__version__}")
    if health:
        print(f"后端服务 v{health.get('version', '?')}（pid {health.get('pid', '?')}）")
    else:
        print(style.dim("后端服务未运行"))
    return 0


def cmd_add(client: APIClient, args: list[str], opts: Options, style: Style) -> int:
    urls = [u.strip() for u in args if u.strip()]
    if not urls:
        raise ParseError("add 需要至少一个 URL")
    created: list[dict] = []
    failed = 0
    for url in urls:
        options: dict[str, Any] = {}
        if opts.filename and len(urls) == 1:
            options["filename"] = opts.filename
        if opts.directory:
            options["save_dir"] = opts.directory
        if opts.category:
            options["category"] = opts.category
        if opts.threads:
            options["max_threads"] = opts.threads
        if opts.referer:
            options["referer"] = opts.referer
        result = client.call("create_task", [url, options])
        if not isinstance(result, dict) or not result.get("ok"):
            failed += 1
            error = result.get("error") if isinstance(result, dict) else "未知错误"
            print(f"✗ {url}：{error}", file=sys.stderr)
            continue
        task_id = str(result.get("task_id") or "")
        created.append({"url": url, "task_id": task_id})
        if not opts.json:
            print(f"✓ 已添加 {style.bold(task_id[:8])}  {url}")

    if opts.json and len(created) == 1 and len(urls) == 1:
        _output_json(created[0] if created else {"ok": False, "error": "添加失败"})
    elif opts.json:
        _output_json(created)

    if opts.wait and created:
        ids = {c["task_id"] for c in created if c["task_id"]}
        return _wait_for_tasks(client, ids, opts, style)
    return 1 if failed and not created else 0


def _wait_for_tasks(client: APIClient, ids: set[str], opts: Options, style: Style) -> int:
    """等这些任务到终态，边等边显示进度（--wait）。"""
    tty = sys.stdout.isatty()
    last_line_len = 0
    while True:
        tasks = client.call("get_tasks") or []
        wanted = [t for t in tasks if t.get("id") in ids]
        if not wanted:
            if tty:
                print()
            print("任务已不在列表里（被移除或完成）。")
            return 0
        if not opts.json and tty:
            parts = []
            for task in wanted:
                frac = task_fraction(task)
                parts.append(
                    f"{_task_name(task)} {progress_bar(frac)} {int(frac * 100)}% "
                    f"{fmt_rate(task.get('speed_bytes_per_sec'))} {state_text(task)}"
                )
            line = " | ".join(parts)
            pad = max(0, last_line_len - _width(line))
            sys.stdout.write("\r" + line + " " * pad)
            sys.stdout.flush()
            last_line_len = _width(line)
        states = [t.get("state") for t in wanted]
        if all(s in ("completed", "failed", "cancelled") for s in states):
            if tty:
                print()
            if opts.json:
                _output_json(wanted)
            else:
                for task in wanted:
                    mark = "✓" if task.get("state") == "completed" else "✗"
                    print(f"{mark} {_task_name(task)}：{state_text(task)}")
            return 0 if all(s == "completed" for s in states) else 1
        try:
            time.sleep(0.5)
        except KeyboardInterrupt:
            if tty:
                print()
            print("已停止等待；任务仍在后台继续下载。")
            return 130


def cmd_list(client: APIClient, opts: Options, style: Style) -> int:
    tasks = client.call("get_tasks") or []
    if opts.state:
        states = {s.strip() for s in opts.state.split(",") if s.strip()}
        tasks = [t for t in tasks if t.get("state") in states]
    if opts.json:
        _output_json(tasks)
        return 0
    _print_task_table(tasks, style)
    return 0


def cmd_status(client: APIClient, opts: Options, style: Style) -> int:
    summary = client.call("get_status_summary") or {}
    tasks = client.call("get_tasks") or []
    if opts.json:
        _output_json({"summary": summary, "tasks": len(tasks)})
        return 0
    counts: dict[str, int] = {}
    for task in tasks:
        key = str(task.get("state"))
        counts[key] = counts.get(key, 0) + 1
    speed = fmt_rate(summary.get("speed"))
    limit = fmt_rate(summary.get("limit")) if summary.get("limit") else "不限速"
    progress = float(summary.get("progress") or 0) * 100
    print(style.bold("Super Download Manager"))
    print(f"  总速度    {speed}")
    print(f"  活跃任务  {summary.get('active_count', 0)}")
    print(f"  总体进度  {progress_bar(progress / 100)} {progress:.0f}%")
    print(f"  限速      {limit}")
    if counts:
        parts = [f"{STATE_LABELS.get(k, k)} {v}" for k, v in sorted(counts.items())]
        print(f"  任务      {' · '.join(parts)}")
    return 0


def cmd_watch(client: APIClient, opts: Options, style: Style) -> int:
    if opts.json:
        raise ParseError("watch 不支持 --json（实时刷新没法输出单份 JSON）")
    try:
        while True:
            if sys.stdout.isatty():
                sys.stdout.write("\x1b[2J\x1b[H")
            print(style.dim(time.strftime("%H:%M:%S") + " · Ctrl-C 退出"))
            cmd_status(client, Options(), style)
            print()
            cmd_list(client, opts, style)
            sys.stdout.flush()
            time.sleep(opts.interval)
    except KeyboardInterrupt:
        print()
        return 0


def cmd_control(client: APIClient, action: str, args: list[str], opts: Options) -> int:
    if not args:
        raise ParseError(f"{action} 需要任务 ID（或 all）")
    token = args[0]
    method_map = {
        "pause": "pause_task",
        "resume": "resume_task",
        "cancel": "cancel_task",
        "retry": "retry_task",
    }
    if token == "all" and action in ("pause", "resume"):
        result = client.call("pause_all" if action == "pause" else "resume_all")
        if opts.json:
            _output_json(result)
        else:
            print("已暂停全部任务" if action == "pause" else "已继续全部任务")
        return 0 if not isinstance(result, dict) or result.get("ok", True) else 1
    task_id = _resolve_task_id(client, token)
    if action == "remove":
        result = client.call("remove_task", [task_id, opts.delete_file])
        if isinstance(result, dict) and not result.get("ok"):
            raise CliError(str(result.get("error") or "移除失败"))
    else:
        result = client.call(method_map[action], [task_id])
        if isinstance(result, dict) and not result.get("ok"):
            raise CliError(str(result.get("error") or f"{action} 失败"))
    if opts.json:
        _output_json({"ok": True, "id": task_id})
    else:
        labels = {"pause": "已暂停", "resume": "已继续", "cancel": "已取消",
                  "retry": "已重试", "remove": "已从列表移除"}
        print(f"{labels.get(action, action)} {task_id[:8]}")
    return 0


def cmd_relink(client: APIClient, args: list[str], opts: Options) -> int:
    if len(args) < 2:
        raise ParseError("relink 需要 <id> <new_url>")
    task_id = _resolve_task_id(client, args[0])
    result = client.call("relink_task", [task_id, args[1]])
    if opts.json:
        _output_json(result)
        return 0
    decision = result.get("decision") if isinstance(result, dict) else None
    reason = result.get("reason") if isinstance(result, dict) else ""
    labels = {
        "safeToResume": "确认是同一个文件，继续续传",
        "unsafeButProceed": "无法确认是否同一个文件，从头开始下载",
        "unsafeReject": "拒绝：新链接不是同一个文件",
    }
    print(labels.get(str(decision), str(decision or result)))
    if reason:
        print(f"  {reason}")
    return 0 if decision != "unsafeReject" else 1


def cmd_clear(client: APIClient, opts: Options) -> int:
    result = client.call("clear_completed")
    if opts.json:
        _output_json(result)
    else:
        print("已清除完成的任务")
    return 0


def cmd_open(client: APIClient, action: str, args: list[str]) -> int:
    if action == "show":
        result = client.call("request_show_window")
        if isinstance(result, dict) and result.get("shown"):
            print("已请求把主窗口叫到前面")
            return 0
        print("没有正在运行的图形界面可以叫出来", file=sys.stderr)
        return 1
    if not args:
        raise ParseError(f"{action} 需要任务 ID")
    task = _resolve_task(client, args[0])
    path = str(task.get("destination") or "")
    if not path:
        raise CliError("这个任务还没有目标文件路径")
    if action == "open":
        result = client.call("open_file", [path])
    else:
        result = client.call("reveal_in_finder", [path])
    if isinstance(result, dict) and not result.get("ok", True):
        raise CliError(str(result.get("error") or "打开失败"))
    print(path)
    return 0


def cmd_config(client: APIClient, args: list[str], opts: Options) -> int:
    if len(args) < 2:
        raise ParseError("config 需要 <key> <value>（key: speed | threads）")
    key, value = args[0], args[1]
    if key == "speed":
        bytes_per_sec = _parse_speed(value)
        client.call("save_settings", [{"bandwidth_bytes_per_sec": bytes_per_sec}])
        if opts.json:
            _output_json({"ok": True, "bandwidth_bytes_per_sec": bytes_per_sec})
        else:
            print("已取消限速" if bytes_per_sec == 0 else f"全局限速已设为 {fmt_rate(bytes_per_sec)}")
        return 0
    if key == "threads":
        count = _parse_int(value, "threads")
        client.call("save_settings", [{"threads_default": count}])
        if opts.json:
            _output_json({"ok": True, "threads_default": count})
        else:
            print(f"默认线程数已设为 {count}")
        return 0
    raise ParseError(f"未知的 config 键 {key!r}（key: speed | threads）")


def cmd_settings(client: APIClient, args: list[str], opts: Options, style: Style) -> int:
    settings = client.call("get_settings") or {}
    if args and args[0] == "set":
        if len(args) < 3:
            raise ParseError("settings set 需要 <key> <value>")
        key = args[1]
        if key not in settings:
            raise CliError(f"没有这个设置项：{key}")
        value = _parse_scalar(" ".join(args[2:]))
        result = client.call("save_settings", [{key: value}])
        if isinstance(result, dict) and not result.get("ok"):
            raise CliError(str(result.get("error") or "保存失败"))
        if opts.json:
            _output_json({"ok": True, key: value})
        else:
            print(f"{key} = {json.dumps(value, ensure_ascii=False)}")
        return 0
    if opts.json:
        if args and args[0] == "get" and len(args) >= 2:
            key = args[1]
            if key not in settings:
                raise CliError(f"没有这个设置项：{key}")
            _output_json(settings[key])
            return 0
        _output_json(settings)
        return 0
    if not args or args[0] == "get":
        if len(args) >= 2:
            key = args[1]
            if key not in settings:
                raise CliError(f"没有这个设置项：{key}")
            print(json.dumps(settings[key], ensure_ascii=False))
            return 0
        for key in sorted(settings):
            print(f"{style.dim(_pad(key, 30))} {json.dumps(settings[key], ensure_ascii=False)}")
        return 0
    raise ParseError("settings 用法: settings [get [key] | set <key> <value>]")


def cmd_history(client: APIClient, opts: Options, style: Style) -> int:
    entries = client.call("get_history", [opts.limit]) or []
    if opts.json:
        _output_json(entries)
        return 0
    if not entries:
        print(style.dim("还没有历史记录。"))
        return 0
    for entry in entries:
        name = str(entry.get("filename") or entry.get("name") or "(未命名)")
        size = fmt_size(entry.get("total_bytes") or entry.get("size"))
        state = str(entry.get("state") or entry.get("status") or "")
        print(f"{_pad(name, 40)}  {_pad(size, 10, True)}  {state}")
    return 0


def cmd_doctor(client: APIClient, style: Style) -> int:
    ok = True

    def line(name: str, good: bool, detail: str) -> None:
        nonlocal ok
        if not good:
            ok = False
        mark = style.green("✓") if good else style.red("✗")
        print(f"  {mark} {name}: {detail}")

    health = client.health()
    line(
        "后端服务",
        health is not None,
        f"v{health.get('version')}，pid {health.get('pid')}" if health else f"连不上 {paths.api_base_url()}",
    )
    token = read_api_token()
    line("API 凭据", bool(token), str(paths.api_token_path()) if token else "没有 api.token")
    try:
        paths.config_dir().mkdir(parents=True, exist_ok=True)
        line("配置目录", True, str(paths.config_dir()))
    except OSError as err:
        line("配置目录", False, str(err))
    line("下载目录", True, str(paths.download_dir()))
    if health:
        try:
            client.call("get_settings")
            line("API 鉴权", True, "Bearer token 有效")
        except APIClientError as err:
            line("API 鉴权", False, str(err))
    print("一切正常" if ok else "有问题需要处理（见上面的 ✗）")
    return 0 if ok else 1


# -- 入口 ------------------------------------------------------------


def run(args: list[str] | None = None) -> int:
    force_utf8_stdio()
    if args is None:
        args = sys.argv[1:]

    try:
        rest, opts = _split_flags(args)
    except ParseError as err:
        print(f"sdm: {err}", file=sys.stderr)
        return _EXIT_USAGE

    if not rest or rest[0] in ("help", "help?"):
        print(USAGE)
        return 0

    command = rest[0]
    if command == "ls":
        command = "list"
    if command == "rm":
        command = "remove"
    if command not in _SUBCOMMANDS:
        print(f"sdm: 未知子命令 {command!r}", file=sys.stderr)
        print("用 `sdm help` 看用法。", file=sys.stderr)
        return _EXIT_USAGE

    if not opts.json and not sys.stdout.isatty():
        # 管道/重定向里默认输出 JSON，脚本拿到的就是数据本身。
        opts.json = True
    if os.environ.get("NO_COLOR"):
        opts.color = False
    style = Style(opts.color and sys.stdout.isatty() and not opts.json)

    client = APIClient()
    try:
        if command == "ping":
            return cmd_ping(client, style)
        if command == "version":
            return cmd_version(client, style)
        if command == "doctor":
            return cmd_doctor(client, style)
        if command == "add":
            return cmd_add(client, rest[1:], opts, style)
        if command == "list":
            return cmd_list(client, opts, style)
        if command == "status":
            return cmd_status(client, opts, style)
        if command == "watch":
            return cmd_watch(client, opts, style)
        if command in ("pause", "resume", "cancel", "remove", "retry"):
            return cmd_control(client, command, rest[1:], opts)
        if command == "relink":
            return cmd_relink(client, rest[1:], opts)
        if command == "clear":
            return cmd_clear(client, opts)
        if command in ("open", "reveal", "show"):
            return cmd_open(client, command, rest[1:])
        if command == "config":
            return cmd_config(client, rest[1:], opts)
        if command == "settings":
            return cmd_settings(client, rest[1:], opts, style)
        if command == "history":
            return cmd_history(client, opts, style)
    except ParseError as err:
        print(f"sdm: {err}", file=sys.stderr)
        print("用 `sdm help` 看用法。", file=sys.stderr)
        return _EXIT_USAGE
    except APIClientError as err:
        print(f"sdm: {_friendly_connection_error(err)}", file=sys.stderr)
        return 1
    except CliError as err:
        print(f"sdm: {err}", file=sys.stderr)
        return 1

    return _EXIT_USAGE


if __name__ == "__main__":
    sys.exit(run())
