# 没动的与原因 / Deliberately Omitted

按星空喵硬偏好："项目文档是给所有维护者看的，包括人类，不要把只对 AI 助手有意义的指令写进仓库文档"。本文件只记录**项目级决策与未做事项 + 原因**，给任何人类/AI 维护者看。


## 现状速览

- **是什么**：IDM 对标的下载管理器。Python 版（`pymain/`，包名 `sdm`）+ 油猴脚本
  （`Extensions/userscript/`）接管浏览器下载，pywebview 做界面，支持 Windows 与 macOS。
- **当前版本**：v2.6.0（`pymain/sdm/version.py` 是唯一事实源）。
- **Swift 版已全部并入 main 并删除**，仓库里只剩 `pymain/` 与 `Extensions/`。
  早期 Swift 版的决策记录还留着（很多行为的由来在那里），代码在 git 历史里。
- **不支持 Linux**，也没有支持计划。
- **release 只发一个包**：v2.0.2 起 CLI 与 daemon 都在 app 里，别再单独发 CLI zip。
- **两条连接预算**：份额（软上限，多任务按比例分）+ 硬池（硬上限，同时在传的连接数
  永远不超 `parallelism_cap`）。份额下限 4 条。
- 文档清单：`docs/` 下有 `api-contract.md`、`functional-inventory.md`、`ui-spec.md`、
  `release.md`。
- v1.0.x 与 v2.0.0 的状态快照搬到了 [notes-history.md](notes-history.md)。

> **关于文中的「Swift 版」**：那是指项目早期的 macOS 原生版。它的源码已
> 从仓库移除（当前仓库只有 Python 版），但**决策记录保留**——很多行为的
> 由来在那里，比如「为什么动态分段要这么设计」「为什么 sidecar 要比对
> etag」。代码在 git 历史里：`git log --all -- Engine/`。


## 借鉴 / 算法事实

| # | 项 | 来源 | 声明位置 |
|---|---|---|---|
| - | (P1 起) Range 合并 / 分裂策略 | 行业通用算法，IDM/aria2/FreeDownloadManager 均有类似实现 | 文件顶部 + commit + 此文档 |

## 参考

- [macos-native-app-development skill](../../../../../.hermes/skills/software-development/macos-native-app-development/SKILL.md) — 所有 macOS 工程的硬规矩底本
- [`sdm-v1.0.md`](./sdm-v1.0.md) — v1.0 主线计划

## v2.0.5 分片计数一直是 0/0

详情面板那行「已完成分片 / 总片数」读的是 `TaskSummary.chunk_count` 和
`completed_chunks`。这两个字段有定义、有默认值、有序列化，但**从来没有
任何一处给它们赋值**——`update_chunk_states` 只写 `self._chunk_states`，
那是给详情面板单独取明细用的另一份数据。

所以列表和详情面板显示的永远是 `0/0`，跟实际分片数无关。

改法：`update_chunk_states` 里同步写摘要的两个字段。判定「分片完成」
用 `bytes_done >= size`（`Chunk.complete` 是同一个判据）。

顺带修了两个相关的：

- **`_notify_chunk_progress()` 的调用顺序**。worker 里原本先通知进度、
  再把 `c.bytes_done` 顶到 `chunk.end`。顺序反了的话最后完成的那个
  分片在面板里永远显示「未完成」。改成先更新 `bytes_done` 再通知。
- **任务结束后 `_chunk_states` 被 pop 掉**。Swift 版的详情面板对已完成
  任务也展示分片（虽然是合成的假数据）。现在保留最终状态，同时按
  `CHUNK_STATE_RETENTION = 20` 限制保留的任务数——每个任务几十到上百个
  dict，无上限会占内存。`remove()` 时仍然彻底清掉。

## unix socket 的路径长度上限

macOS 的 unix socket 路径上限 104 字节，Linux 108。超了 socket 根本建
不出来，daemon 启动直接报 `AF_UNIX path too long`。

正常的 macOS 路径是
`~/Library/Application Support/SuperDownloadManager/sdmd.sock`，七十
几字节没事。但用户名长、或者 HOME 指向深层目录时就超了。

`paths.socket_path()` 现在检查字节数，超过 100 就退回
`/tmp/sdm-<uid>.sock`——短，且带 uid 不会跟别的用户撞，socket 权限
0600 只有本人能连。daemon 和 CLI 都走这个函数，算出来必然一致。

## 图标进了 CI 的校验项

PyInstaller 找不到 `--icon` 时会静默用它自带的
`bootloader/images/icon-windowed.icns`，不报错也不警告。打包脚本传错
路径、写错文件名、或者 tag 上还没有图标文件，产物照样出得来，只是
图标是默认的。

所以校验不能靠「打包命令里有没有 `--icon`」，得查产物：

- macOS：`Info.plist` 的 `CFBundleIconFile` 要等于 `AppIcon.icns`，
  `Contents/Resources/` 下要有这个文件，且内容不能跟 PyInstaller 的
  默认图标字节相同。zip 解出来的那份也要再查一遍——打包过程可能把
  Resources 里的文件弄丢，只查 dist 目录不够。
- Windows：exe 的 `.rsrc` 段必须存在且不能太小（ICO 打不进资源段时
  段几乎不存在）。

另外 `pymain/tests/test_app_icon.py` 在本地也查同一套：icns 头是
`icns`、长度字段自洽、含多个尺寸块；ico 的 reserved/type/count 正确、
含 256x256；`build.py` 拼出来的 GUI 参数里有 `--icon` 且路径存在，
CLI 参数里没有。

## v2.0.3 应用图标

打包时没传 `--icon`，PyInstaller 就用它自己那个默认图标。用户看到的
是访达和 Dock 里一把扳手。

图标资源本来就在仓库里（Swift 版留下的）：

- `Resources/AppIcon.icns` —— macOS 用，509 KB，ic12 格式
- `App/Assets.xcassets/AppIcon.appiconset/` —— 全套 PNG

Windows 那边没有 .ico，用 `pymain/resources/AppIcon.ico`——从
appiconset 的 PNG 手写 ICO 容器（Vista 以后支持 PNG 压缩的 ICO：
6 字节头 + 16 字节目录项 + PNG 数据）。7 个尺寸，16 到 256。

两个都复制到 `pymain/resources/`，让 Python 子项目自包含。

**PyInstaller 的 `--icon` 平台相关**：macOS 收 .icns，Windows 收 .ico，
传错格式直接报错退出。

## PyObjC 踩的坑

macOS 菜单栏图标（NSStatusItem）用 PyObjC 实现，几个不查文档就会卡
住的地方：

| 坑 | 现象 | 解法 |
|---|---|---|
| `variableLength` 拿不到 | Swift 里是 `NSStatusItem.variableLength` 类属性，ObjC 里是宏 `#define variableLength -1`，PyObjC 不暴露 | 用常量 `NSVariableStatusItemLength`（-1） |
| 类里的内部方法被当成 selector | `_run` 不是 ObjC 方法名，PyObjC 照样转换，签名对不上就 `BadPrototypeError` | 内部辅助函数放到类外面 |
| selector 字符串怎么变 SEL | `objc.selectorFromString` / `objc.namedSelector` 都不对（前者不存在，后者返回 Python 函数不能脱 Python 化） | `Foundation.NSSelectorFromString("addURL:")` |
| 方法名到 selector 的映射 | Python 的 `addURL_` 对应 ObjC 的 `addURL:` | 用 `respondsToSelector_` 验证，不报错但点了没反应 |

NSStatusItem 必须在主线程创建——GUI 的 `on_loaded` 回调正好在主线程。

## UserNotifications：没有 bundle identity 会 abort 进程

Swift 版用 `UNUserNotificationCenter` 发通知，Python 版一开始想用
`osascript` 顶一下。差别不只是「点通知能不能回主窗口」——`UN` 那条路
有个会**直接杀掉进程**的坑。

`UNUserNotificationCenter.currentNotificationCenter()` 要求进程有 bundle
identity。从源码跑 Python 时没有，`NSInternalInconsistencyException`
（`bundleProxyForCurrentProcess is nil`）——**ObjC 异常，不是 Python
异常**，`try/except Exception` 接不住，进程直接 abort（exit 134）。

所以判定必须发生在碰框架之前：

```python
def _bundle_identifier() -> str | None:
    from Foundation import NSBundle
    return NSBundle.mainBundle().bundleIdentifier() or None
```

拿不到就走 osascript 兜底。兜底路径只能弹横幅，**点通知回不到主窗口**
——那是 UN 独有的能力。

打包成 .app 就有 bundle identity（`CFBundleIdentifier` 在 Info.plist
里），所以两条路都留着：开发时走 osascript，发版走 UN。

### 打包时得显式声明 hidden import

`requirements.txt` 里加：

```
pyobjc-framework-UserNotifications>=12.0; sys_platform == "darwin"
```

环境标记必须有——Windows 上没这个框架。

**光装上还不够**：`notifications.py` 里是 `import UserNotifications` 包在
`try/except ImportError` 里，PyInstaller 的静态分析会跳过它，不显式
声明的话打包出来的 .app 里没有这个模块，通知会静默退回 osascript。
`build.py` 里加：

```python
MACOS_GUI_EXTRA_IMPORTS = ["UserNotifications"]
```

### ObjC 类名不能重复

PyObjC 把 Python 类按**类名**注册进 Objective-C 运行时。同名类第二次
定义会抛：

```
_NotificationsDelegate is overriding existing Objective-C class
```

`install_delegate()` 被调两次就炸（热重载、或者测试里每个 case 都调一
次）。解法是类名带自增序号：

```python
_delegate_seq += 1
cls_name = f"_SDMNotificationsDelegate{_delegate_seq}"
cls = type(cls_name, (NSObject,), {...})
```

另外 delegate 实例必须**强引用**——局部变量被回收后系统回调就找不到
对象了，表现为「点了通知什么反应都没有」。

### macOS 的 os.log 不存在

Python 3.14 才加 `os.log()`。3.11 上没有。想往统一日志里写，用
`Foundation.NSLog`（实测可用）。

### 通知 identifier 要带任务 id

系统按 identifier 去重。Swift 版是 `complete-<task.id.uuidString>`，
Python 版照抄——同一个任务重复通知会替换掉旧的，不同任务各弹各的。

## URL scheme 怎么接住：NSAppleEventManager

Swift 版实现了 `handleURLEvent` 但从没在 Info.plist 注册 `CFBundleURLTypes`，
系统根本不会送 URL 过来——那个入口是死的（台账 R-13）。Python 版把
注册补上了（`build.py` 往 Info.plist 写 `CFBundleURLTypes`），比 Swift
好。但**注册只是让系统知道「这个 app 收这个 scheme」，还得有东西接住
送来的 URL**。

pywebview 没有 `url_request` 事件（`window.py` 的事件清单里没有），
`window.get_current_url()` 永远返回 index.html。macOS 后端也没实现
`application:openURLs:`。

**解法：`NSAppleEventManager`。** URL scheme 的系统级入口本来就是
Apple Event——`kInternetEventClass` / `kAEGetURL`。注册一个 handler
就能接住，**不碰 pywebview 的任何东西**（它的 NSApplication 实例自己
持有，不去动它的委托）。

三个坑：

1. `setEventHandler:andSelector:forEventClass:andEventID:` 的
   eventClass / eventID 要的是**整数**不是字符串。传 `'GURL'` 报
   `ValueError: depythonifying 'unsigned int', got 'str'`。四字符码
   自己转：`(ord(c[0]) << 24) | (ord(c[1]) << 16) | ...`。
2. ObjC 的 `handleURL:withReplyEvent:` 有两个参数，PyObjC 的 Python
   方法就要写 `self, event, reply` 三个——**self 对应 ObjC 的第一个
   参数**。少一个抛 `BadPrototypeError: expects 2 arguments, ... has
   1 positional arguments`。
3. handler 必须保持**强引用**——局部变量被回收后系统回调找不到对象，
   表现为「双击链接唤起 app 但什么反应都没有」。

取 URL 的路径：`event.paramDescriptorForKeyword_(keyDirectObject)`
拿到描述符，再 `.data()` 取字节串。`keyDirectObject` 是 `'----'`，
四字符码 0x2d2d2d2d。

## referer 要一路传到请求头

Swift 版读了 referer 就扔了（`Daemon/IPC/Dispatcher.swift` 里
`referer` 参数收下但没用，`App/SDMApp.swift` 那套也一样），
Python 版不能照抄。

链路是三段，**每段都要传**，少一段就白搭：

```
dispatcher 读到 referer
  → StartSpec.referer
    → DownloadFlow(headers={"Referer": ...})     ← 分片请求
    → downloader.probe(url, extra_headers={...}) ← 探测请求
```

**探测请求最容易漏。** 探测是 `Range: bytes=0-0` 的 GET，
有些站点探测阶段就 403——不带头的话任务连启动都做不到，
用户看到的是「下载失败」，但真实原因是 Referer 缺失。

`DownloadFlow` 内部还有一次探测（`download_flow.py` 的 `_run`
里），那处也得传 `extra_headers=self.headers`——引擎层探过一次
不代表 flow 不用再探一次。

优先级：**站点规则 > 任务级 referer**。规则是用户为该主机显式
配置的全局设置，任务级 referer 只是一次性补充。

## 测试别往用户目录里写

`SDMLogger` 默认写到 `~/Library/Logs/SuperDownloadManager/sdm.log`，
`HistoryStore` 默认写到 `~/Library/Application Support/SuperDownloadManager/history.sqlite`。
测试跑一次就往那儿追加东西——用户的日志里混着测试的记录，
下载历史里也是，sqlite 还会越涨越大。

**方案一（错的那版）**：在 `tests/conftest.py` 里用 autouse fixture
monkeypatch `paths.log_dir`。当时能挡住大部分，但**漏了**。

漏的原因有两条，都是实测出来的：

**一、logger 是全局单例 + 后台写盘线程。** 日志 entry 先进队列，
写盘线程随后才落盘。fixture 一结束（monkeypatch 回滚），写盘线程
再处理队列里剩下的 entry 时，路径已经变回用户真实目录——那几条
日志就写进用户的日志文件了。实测每次全量测试漏 140 字节左右。

**二、`HistoryStore` 在 `__init__` 里就把路径取走了**
（`path or paths.history_db_path()`）。单例在测试早期构造，
后面再 patch 也不生效。

**方案二（现在这版）**：给 `sdm/paths.py` 加三个环境变量覆盖，
`conftest.py` 在**模块加载时**设好，全程不撤销。

```python
# sdm/paths.py
def config_dir() -> Path:
    override = os.environ.get("SDM_CONFIG_DIR")
    if override:
        return Path(override)
    ...

def log_dir() -> Path:      # SDM_LOG_DIR
def download_dir() -> Path: # SDM_DOWNLOAD_DIR
```

```python
# tests/conftest.py —— 模块级，不是 fixture
_SANDBOX = Path(tempfile.mkdtemp(prefix="sdm-pytest-"))
os.environ["SDM_CONFIG_DIR"] = str(_SANDBOX / "config")
os.environ["SDM_LOG_DIR"] = str(_SANDBOX / "logs")
os.environ["SDM_DOWNLOAD_DIR"] = str(_SANDBOX / "downloads")
```

**环境变量而不是 monkeypatch**：环境变量是进程级的，一改就是整个
pytest 进程的事，不随 fixture 生命周期回滚。后台线程什么时候处理
队列都无所谓。

顺带说，这两个环境变量对产品也有用——便携模式可以把配置和数据库
放在 U 盘里。

**守卫机制**：`tests/test_isolation_guard.py` 断言四个路径都在沙箱里，
外加「环境变量优先级高于平台默认」和「没有环境变量时走平台默认」。
机制哪天被拆了它就红。负向验证做过——把 `SDM_CONFIG_DIR` 的设置
去掉、或者把 `paths.py` 里的覆盖逻辑删掉，守卫都抓到了。

同样的道理适用于**任何会删文件**的功能——比如日志的每日清理
（F119）。测试里那类定时器不能对着真目录跑：清理间隔要可注入，
测试用临时目录。

验证方法：跑一遍全量测试，比对用户目录里文件的大小和 mtime 有没有
变。这条检查现在是每次全量测试都跑的一部分。

## Dock 图标：关窗后藏起来，唤回时露出来

Swift 版 `App/SDMApp.swift:444-541` 的 `updateDockVisibility`：
关窗后切 `.accessory`（不占 Dock，只在菜单栏待着），任一窗口变 key
立刻切回 `.regular`。

Python 侧对应 `sdm/gui/macos_status.py` 的 `set_dock_visible()`。

**AppKit 的策略常量得实测，别凭记忆。** 实测
`AppKit.NSApplicationActivationPolicyRegular = 0`、
`Accessory = 1`。注意非 GUI 进程里 `activationPolicy()` 返回 **2**
（Prohibited）——那是「没有激活策略」，不是 Accessory。

**0.15 秒宽限**：Swift 版关窗后延迟 0.15s 再切策略，避免 cmd-W
之后马上点托盘时 Dock 图标闪一下。Python 版用 `threading.Timer`。

**sheet 和 nonactivating panel 不算「主窗口在前」**：选目录的
NSOpenPanel 关闭时不该触发 Dock 策略切换。判据是
`win.sheetParent() is not None` 和 `styleMask & NSNonactivatingPanelWindowMask`。
后者这个常量 PyObjC 没暴露（实测 `AppKit.NSNonactivatingPanelWindowMask`
是 N/A），值是 1 << 7 = 128，写死并注明出处。

**pywebview 没有「窗口变 key」事件**，所以两条唤回路径分开处理：

| 路径 | 怎么接 |
|---|---|
| 菜单栏「打开主窗口」 | `StatusBarController` 的 `openMainWindow` 回调 → `on_show` 参数 |
| Dock 图标点击 | pywebview 无对应事件；`events.shown` 只在首次显示 set 一次，`events.restored` 是取消最小化/退全屏，都覆盖不到 |

`events.shown` / `events.restored` 也挂了 `_restore_dock`——覆盖
「从最小化恢复」和「首次显示」，但**不能**指望它们覆盖
「关窗后从 Dock 唤回」。

## 分类名和扩展名是两回事

`bridge.add_url()` 收一个 `category` 参数。Swift 版
`App/MainWindow/DownloadListStore.swift:195` 是
`category ?? DownloadCategory.from(url: url)`——直接拿分类枚举用。

Python 版原来写成 `category_for_extension(category)`，把分类名
当扩展名查。前端传的 `"video"` 查不到 → 回退到按 URL 猜 →
落进 `archives` 目录。**用户选了「视频」，文件进了「归档」。**

现在 `sdm/gui/bridge.py` 的 `_resolve_category()` 两种都认：
先按分类名（`DownloadCategory(value)`），认不出来再按扩展名查
（`category_for_extension`）。

## 自检要真的能失败

`--self-test` 是 CI 和打包流程的守门人。给它加检查项时，光加一项
不够——**要证明它失败时退出码非零**，否则它就是个摆设。

`tests/test_self_test.py` 里有两条：

- 把 `_resolve_category` 换成恒返回 None 的假货 → 自检必须退出非零
- 往英文文案表塞一个中文表没有的 key → 「文案键一致」必须报 FAIL

第二条是为了区分「检查恒真」和「检查真的在查」。中英 key 集合本来
就一致，正常数据下这两种实现结果一样——只有造出不一致的数据
才能区分。

**顺带一个坑**：`I18n.catalog()` 返回的是「en 打底 + 当前语言覆盖」
的合并表，key 集合恒等。拿它检查中英一致性永远发现不了缺键。
要直接读 `sdm.i18n.CATALOGS`。


## 关窗口后 app 常驻：pywebview 拦得住


Swift 版关闭窗口后 app 还活着（SwiftUI App + 状态栏图标），能从菜单
栏唤回。

**早先这里写着「pywebview 做不到」，是错的。** 查过源码之后结论反
过来。三个事实：

| 位置 | 事实 |
|---|---|
| `webview/window.py:163` | `self.events.closing = Event(self, True)` —— **should_lock=True** |
| `webview/event.py:53-63` | should_lock 为真时 `execute()` **同步调用** handler，返回值收进 `return_values`；`set()` 返回 `len(false_values) != 0` |
| `webview/platforms/cocoa.py:1315-1317` | `should_cancel = window.events.closing.set()`，为真就 `return Foundation.NO`（取消关闭） |

所以 closing handler **返回 False 就能取消关闭**。

两个坑：

1. handler 的返回值必须是 `False` 本身。返回 `None` 不算取消——`set()`
   只找 `is False` 的值。
2. pywebview 用 `inspect.signature` 决定怎么调 handler：零参数就零参数
   调，带 `window` 这个名字的参数就传 window。写零参数最稳。

窗口被 hide 之后 `webview.start()` 不返回，main 不结束，进程就活着。
菜单栏的 quitApp 走 `window.destroy()`，那条路要能真正退出——用一个
「正在退出」标志位区分，别被关闭拦截挡住。

设置页那个「关闭窗口时隐藏 Dock 图标」开关（Swift 版的
`sdm.hideDockWhenWindowClosed`）跟着这条一起接。

## v2.0.2 分发：为什么只有一个包

早先 macOS 发两个包（`SuperDownloadManager-macOS.zip` 和 `sdm-macOS.zip`），
Windows 发三个（GUI / CLI / daemon）。理由是「用户可能只想拿命令行工具，
不装整个 app」。

这个理由站不住：CLI 需要的 daemon、站点规则、计划任务、历史都在 app 里，
只装 CLI 等于装了个残废的。而且用户还得手动跑 `install.sh` 才能用。

现在的分发：

| 平台 | 包 | CLI 和 daemon 在哪 |
|---|---|---|
| macOS | `SuperDownloadManager-macOS.zip` | `.app/Contents/Resources/sdm-cli/` 和 `sdmd-daemon/` |
| Windows | `SuperDownloadManager-Windows.zip` | GUI exe 内的 zip，首次运行时解到 `%LOCALAPPDATA%` |

GUI 首次启动时在后台线程里做安装（`sdm/gui/bootstrap.py`）：

- macOS：软链 `sdm` 到 `/usr/local/bin`（装不进去退回 `~/.local/bin`），
  写并加载 daemon 的 LaunchAgent
- Windows：解出 CLI/daemon，写 `.cmd` shim，用 `winreg` 改用户 PATH，
  `schtasks` 注册登录计划任务

几个刻意的取舍：

- **不改用户的 shell 配置文件**。往 `~/.zshrc` 里塞 PATH 是侵入式行为。
  装不到 PATH 上的目录时，界面提示用户，不擅自改配置。
- **PATH 里已有同名命令不动**。可能是用户自己装的别的工具，覆盖掉会让人
  怀疑人生。报告冲突，让用户自己决定。
- **daemon 已加载时不 kickstart**。kickstart 会把正在传的文件打断。
  只有 plist 内容变了才重启。
- **Windows 用 winreg 而不是 setx**。setx 有 1024 字符截断，老机器的 PATH
  经常超。

`install.sh` 和 `install.ps1` 仍然保留在仓库里——用户想重装或换安装位置
时用得上，只是不再随 release 分发。

## v2.0 暂不做

|| # | 项 | 原因 |
|---|---|---|
| 1 | 菜单栏常驻模式 | **v2.0.3 部分实现**：用 PyObjC 做了 NSStatusItem，菜单项和快捷键跟 Swift 版一致。**但「关窗口后 app 继续活着」没做**——pywebview 的 closing 事件有竞态不可靠，窗口一关 `webview.start()` 就返回，进程退出。细节见上面「关窗口后 app 常驻：pywebview 做不到」 |
| 2 | 应用内自动更新 | Swift 版用 Sparkle，Python 版没有等价物。发版走 GitHub Releases。**Sparkle 需要 Developer ID 签名 + appcast 服务器**，用户的 ad-hoc 签名方案本来就跑不了 |
| 3 | DMG 封装 | **已实现**（本地 `build.py --mac` 生成 `~/Downloads/Archives/SuperDownloadManager-<version>-<arch>.dmg`，优先用 create-dmg，回退到 hdiutil） |
| 4 | 传输中的动态 split/merge | 只在传输**前**重规划。传输中切分要重开在途工作单元并重算 `bytesDone`，数据损坏风险高。Swift 版的 `RangePlanner.rearrange()` 从来没有调用方，属于同源问题。**Python 版的传输前重规划比 Swift 版更完整** |

## v2.0 已知的妥协

|| # | 项 | 妥协 vs 影响 |
|---|---|---|
| 1 | **Windows 只在 CI runner 上编译过** | 打包脚本的 Windows 分支按平台差异逐条核对过，但没有在 Windows 真机上跑过打包产物。真机验证留给 Windows 用户 |
| 2 | **分片布局在传输开始后固定** | 传输前会按文件大小和期望片大小重规划一次。传输中不再调整 |
| 3 | **详情页分片表默认只列 64 个** | 分片数上限 128，全渲染 DOM 偏大。**v2.0.4 起底下有「展开全部分片」按钮，想看全能看全** |
| 4 | **站点规则密码存系统钥匙串** | JSON 里不存密码。钥匙串不可用时规则退化为无认证 |
| 5 | **扩展派单端口 7955 未做鉴权** | 只监听 loopback。跟 Swift 版一致 |

## v2.0 修掉的 Swift 版缺陷

按 `docs/functional-inventory.md` 的 R 编号：

| R | 缺陷 | 修法 |
|---|---|---|
| R-32 | 服务器返回 206 但 `Content-Range` 与请求不符时，整个文件写进分片。文件大小看着差不多但内容全乱 | 收到 206 时断言 `Content-Range` 起止与请求一致，不一致立刻报错且不写盘 |
| R-10 | 取消任务后残留 `.sdm.partial-*` 文件 | 引擎层 `cancel()` 删分片。`pause()` 保留——resume 靠它续传 |
| R-03 | 进度聚合器接受负值上报，进度条会倒退 | `ChunkProgress.report()` 忽略负值 |
| R-01 | 探测请求遇到 503 直接判任务失败，不重试 | 探测加重试与时间预算 |
| R-01 | 重试用指数退避，服务器持续 503 时要等 25 秒 | 探测与分片各加时间预算，连接类错误用短退避 |
| R-09 | 续传补完 `.part` 后不落成目标文件 | 补完用 `os.replace` 落成最终文件 |
| — | `HistoryStore.open()` 在锁内调 `_prune_old_entries()`，后者拿同一把非重入锁。`insert()` 必死锁 | 清理挪到锁外 |
| — | 分片数超过并发上限时 `active` 列表被截断，截掉的分片永远不下载，文件缺一截 | 不截断。分片数固定，信号量控制同时开几个连接 |
| — | 文件名没清洗，Windows 非法字符导致下载跑完、进度 100%、最后落盘时炸 | `sdm/engine/filenames.py` 统一清洗 |
| — | 落盘用 `Path.rename`，Windows 上目标已存在时抛 `FileExistsError` | 改用 `os.replace` |
| 2 | **CI 的发布 workflow 与 CI workflow 分开** | `release-python.yml` 负责打包发版，`ci-python.yml` 负责测试。Swift 版的 `release.yml` 已去掉 push 触发，只留手动——两个 workflow 抢同一个 tag 会互相覆盖产物 |

## v2.0.0 CI 踩过的坑

| # | 坑 | 现象 | 修法 |
|---|---|---|---|
| 1 | `requirements.txt` 只有运行时依赖 | CI 上 `pytest` 报 `No module named pytest` | workflow 里显式装 pytest |
| 2 | 两个发布 workflow 抢同一个 tag | Swift 版和 Python 版同时跑，Python 版的产物被覆盖 | Swift 版 `release.yml` 去掉 push 触发 |
| 3 | PyInstaller 6 的 `--add-data` 把单文件打成目录 | `install.sh` 变成 `install.sh/install.sh`，脚本没法执行 | 打包完用 Python 直接复制到 `.app/Contents/Resources/` |
| 4 | `PlistBuddy` 的 `Add` 不带类型前缀 | `Add :CFBundleVersion 1` 报 `Unrecognized Type: 1`，键根本没加上 | 改用 `plutil -insert/-replace`，类型明确 |
| 5 | 签名失败没人知道 | `codesign` 的 stderr 被 `DEVNULL` 吞了，返回值也没检查，坏签名直接发出去 | 每步检查返回码，失败就中止打包 |
| 6 | onedir 目录放进 .app 会让签名失败 | `codesign` 递归 `Contents/` 下的目录树，把含 Mach-O 的目录当 nested bundle，一路递归撞到 `_internal/click-8.4.2.dist-info` 这种非 bundle 目录，报 `bundle format unrecognized, invalid, or unsuitable` | CLI/daemon 放 `Contents/Resources/` 下，签名不递归那里 |
| 7 | Windows 上取消后分片删不掉 | `unlink` 抛 `PermissionError` 被 `except OSError: pass` 吞了，分片留在下载目录 | 先 `await` 任务真正结束、关掉文件句柄，再删；删失败重试 |
| 8 | ruff 默认规则集随版本漂 | 0.17 默认开了 YTT/ASYNC/UP 等，同一份代码换个版本就红 | 加 `pyproject.toml` 写死规则集 |

## ruff 抓出来的真 bug

lint 不只是格式问题。这批里有三个是真 bug，都因为没跑到那条路径而一直藏着：

| # | 位置 | 现象 | 影响 |
|---|---|---|---|
| 1 | `sdm/engine/resume_state.py` | `read()` 写成 `@staticmethod` 却用了 `cls` | 过期链接换新链接续传一调就 `NameError`，整条 relink 路径不可用 |
| 2 | `sdm/gui/bridge.py` | `copy_to_clipboard()` 的 else 分支多了一次 `import subprocess` | 局部变量把模块名遮住，剪贴板复制一调就 `NameError` |
| 3 | `sdm/engine/download_flow.py` | 分片 worker 里 `result` 赋值后没用 | 无功能影响，但说明当时写的时候没走一遍 |

第 1、2 条都补了回归测试（`tests/test_regression_bugs.py`）——不是为了覆盖率，是为了这种「改回去就红」。

## Windows 特有行为怎么在 macOS 上测

macOS 上这些路径根本不会触发：POSIX 允许删掉正在被写的文件，Windows 不行。所以本机跑测试永远是绿的，CI 上才红。

`tests/test_windows_semantics.py` 的做法是把 Windows 的失败模式模拟出来——让 `Path.unlink` 前 N 次抛 `PermissionError`（Windows 上文件被别的句柄打开时的真实行为），然后验证重试逻辑、句柄释放、清理不抛异常。这样本机改代码也能守住 Windows 那条路径。

## macOS 签名：onedir 目录不能进 .app

这个坑花了不少时间，值得完整记下来。

### 现象

把 PyInstaller onedir 产物（`sdm/`、`sdmd/`，各有 `_internal/` 子目录）放进 .app 后签名必失败：

```
codesign --force --sign - SuperDownloadManager.app
→ bundle format unrecognized, invalid, or unsuitable
  In subcomponent: .../Contents/Helpers/sdmd/_internal/click-8.4.2.dist-info
```

换 `Contents/MacOS/`、`Contents/Frameworks/`、`Contents/Helpers/` 都一样。CI 上 `codesign --verify --deep --strict` 直接红。

### 根因

codesign 签一个 bundle 时会递归 `Contents/` 下的目录树。判定规则是「目录里直接有 Mach-O 就当 nested bundle 处理」。ondir 的 `_internal/` 里正好有 `python3.11/lib-dynload/*.so`，于是 `_internal` 被当成 nested bundle，codesign 要求它是合法 bundle（得有 `Contents/Info.plist`），没有就报错。

报错的子目录名会变（`click-8.4.2.dist-info`、`python3.11`、`.internal`），因为每次递归到的最深可疑点不一样。**这个变化会误导人往「删掉那个目录」的方向想**——删掉 `.dist-info` 后报错只是换了个对象。

试过但不管用的路子：

| 尝试 | 结果 |
|---|---|
| `codesign --force --deep --sign -` | 一样失败，--deep 只是让递归更彻底 |
| 目录改名（`_internal` → `.internal`） | 隐藏目录也躲不掉 |
| 挪到 `Contents/Frameworks/` | 一样，Frameworks 下同样被递归 |
| 挪到 `Contents/Helpers/` | 一样 |
| 给 `_internal` 加 `Contents/Info.plist` | 变成合法 bundle 了，但报 `unsealed contents present in the bundle root`（bundle 根下的内容必须都在 `Contents/` 里） |
| 删掉 `.dist-info` | 只是让报错对象换人 |

### 解法

`Contents/Resources/` 是 codesign 当**资源**处理的位置——不递归、不签里面的代码。CLI/daemon 放那儿，签名能过，程序照常能跑。

两个细节：

1. **目录名要避开 `sdm` / `sdmd`**。PyInstaller 给 GUI 打的 .app 里已经有 `Contents/Resources/sdm` 软链（指向 `../Resources/sdm`）。同名覆盖会变成自指软链，`codesign --verify --deep` 报 `No such file or directory`，运行时 `Too many levels of symbolic links`。所以改成 `sdm-cli` / `sdmd-daemon`。
2. **签名命令不带 `--deep`**。签完 .app 立刻 `codesign --verify --deep --strict` 验证。

### 为什么不用 onefile

onefile 是单个 Mach-O 文件，放哪儿都不会触发递归，签名天然没问题。但 onefile 每次启动要把整个包解到临时目录再重签名：daemon 建 socket 要 10.9 秒，CLI 要 5.9 秒。onedir 分别是 0.18 秒和 0.06 秒。

daemon 常驻，慢一点无所谓；CLI 是用户每次手敲的，5.9 秒不能接受。所以 CLI/daemon 坚持 onedir。

### 验证

```bash
codesign --verify --deep --strict SuperDownloadManager.app   # exit 0
Contents/Resources/sdm-cli/sdm ping                          # 0.06s
Contents/Resources/sdmd-daemon/sdmd                           # 0.18s 出 socket
```

## 取消语义：CancelledError 不能转成 FlowError

`DownloadFlow.run()` 原来把 `asyncio.CancelledError` 捕获后转成 `FlowError(kind="cancelled")`。看起来无害，实际是错的：

```
flow.run() 抛 FlowError("cancelled")
  → 引擎的 except FlowError 分支
  → summary.state = FAILED
```

**取消/暂停被报成了失败。** Swift 版就有这个毛病（暂停后任务显示失败），Python 版重构时又带进来了。

引擎里其实有正确的分支：

```python
except asyncio.CancelledError:
    if live.cancelled: summary.state = TaskState.CANCELLED.value
    elif live.paused:  summary.state = TaskState.PAUSED.value
```

但它永远走不到——`flow.run()` 已经把 CancelledError 吃掉了。

**修法**：`flow.run()` 里 CancelledError 原样往上抛。它在 Python 3.8+ 继承自 BaseException，不转的话 asyncio 才知道这是「请求取消」而不是「出错」。

引擎的 `except FlowError` 里另加了一条 `kind == "cancelled"` 的判断作为双保险。

R-08 原来只有一条测试，测的是 flow 层抛 FlowError——它锁死了错误行为。拆成两条：一条测 flow 层抛什么，一条测引擎层状态是什么（后者才是用户看到的）。

## CI 上 macOS runner 的 abort（exit 134）

pytest 退出时报：

```
Fatal Python error: _enter_buffered_busy: could not acquire lock for
<_io.BufferedWriter name='<stderr>'> at interpreter shutdown, possibly
due to daemon threads
```

**报的不是真正的失败原因**——真正的失败被这个 abort 盖住了。

原因：客户端取消下载会直接关连接，服务器的线程读 socket 抛 `ConnectionResetError`。socketserver 默认把这个 traceback 打到 stderr。pytest 退出那一刻打，stderr 的锁已经销毁 → 整个进程 abort。

修法是 `QuietErrorMixin`：`handle_error` 里把 `ConnectionResetError` / `BrokenPipeError` / `ConnectionAbortedError` 静默掉。这些是正常现象，不是错误。

**教训**：测试基础设施的 stderr 噪音会在收尾时变成致命的 abort。凡是有后台线程往 stderr 写的地方，都得考虑解释器关闭那一刻。

## monkeypatch 替换类方法时的一个坑

`monkeypatch.setattr(Path, "unlink", fake)` 时，fake 必须是**函数**，不能是对象。

Path.unlink 原本是方法。替换成普通对象时，Python 不会绑定 self——`path.unlink()` 以零参数调用它。于是所有删除请求都被当成「目标文件」的请求，测试变成假绿（看起来在验证锁竞争，实际上验证的是别的东西）。

写成类并实现 `__get__` 也不行：`__get__` 返回绑定方法后，调用时同样不传 path。正确做法是闭包函数：

```python
def make(self):
    def fake_unlink(path=None, *args, **kwargs):
        ...
    return fake_unlink
```

**这个坑差点让我得出错误结论**——看到「分片残留」以为是引擎的问题，实际是 fake 自己的问题。引擎那侧确实也有真 bug（live 被 pop 之后拿不到 flow），但如果 fake 是错的，测试结果就说明不了任何事。

## Windows 的安装方式

macOS 有 .app 包，install.sh 挂在 `Contents/Resources/` 里跟着走。Windows 没有 .app
这种东西——产物就是一个 exe，装 CLI 和注册 daemon 得另外想办法。

对等实现：

| | macOS | Windows |
|---|---|---|
| CLI 上 PATH | 软链 `~/.local/bin/sdm` | `.cmd` shim 放进 `%LOCALAPPDATA%\SuperDownloadManager\bin`，再把该目录加进用户 PATH |
| daemon 常驻 | launchd LaunchAgent | 计划任务（登录时启动） |
| 卸载 | `uninstall.sh` | `uninstall.ps1` |

**为什么 Windows 用 .cmd shim 而不是软链**：Windows 的软链要开开发者模式或者管理员权限，
普通用户装个下载器不该被要求改系统设置。shim 是个两行的批处理，指向真正的 exe。

**计划任务的注册**用 `Register-ScheduledTask`，重复运行前先 `Unregister-ScheduledTask`
——脚本要幂等，跑两次不能报错。

CI 里加了一步用 PowerShell 解析器检查脚本语法：

```powershell
[System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$null, [ref]$errors)
```

脚本写错了要等用户手里才炸，那太晚。这步在 Windows runner 上跑，语法错误当场就红。

## v2.1.0 规格补齐：这一轮做了什么取舍

这一版按用户给的 DeepSeek 规格做了整轮补齐。规格 §7 自己把功能分成两层：
**引擎和错误处理是「真正壁垒」**，**UI 和浏览器接管是「体验放大器」**，
**macOS 深度集成里只有菜单栏和 URL Scheme 低风险高回报**。所以这一轮的
优先级不是按功能点数量排的，是按「错了会毁掉用户已有数据」排的。

### 动态分段：拆在途分片 + 写入上限截断

规格 §1.2 要求「分片不是开始时一次性切死的，是下载过程中根据实际情况动态调整的」。
落地方案有两条路：

1. **字节交接**——旧连接写到的位置交给新分片，新分片从那里接手。
2. **拆点截断**——在旧分片的中点切开，旧连接写到上限就停、丢弃超出部分，
   新连接从拆点重新拉。

选了 2。原因是 1 有竞态：交接点和「新连接实际从哪个字节开始读」这两件事
各自独立发生，交接记账和请求起点对不上的时候，文件中间会有一段错位。
2 的代价是每个拆点最多浪费一个 64 KB 块，换来的是「不可能写出错位的文件」。
**下载器的第一原则是文件不能坏，速度可以慢。**

拆点取「已写位置到分片末尾」的中点，最小分片 1 MB（`min_chunk_size`）——
再小就碎片化了，连接数上限才 32，拆太碎等于自伤。

### `default_chunks` 的语义变了

以前 `default_chunks` 是「开始时切几片」，现在它是「目标分片数」，
实际起点是 `initial_chunks=2`，之后连接数按 ramp 往上走，上限就是
`default_chunks`。这样既满足规格的「不是一次性切死」，又保住了既有测试里
sidecar `chunks == 2` 的约定，也保住了 README 承诺的「默认 32 段、上限 128」。

**规格没覆盖的引擎参数保持项目既有值**，不为了对齐规格文字而改已发布的产品承诺。

### 连接数 ramp 间隔 0.1 秒

用户把线程数调到 32，不应该等 8 秒才开满。保守只体现在最初 100 ms。
ramp 需要「最近确实有进度」才放开下一级——服务器慢的时候盲目开连接只会
让每个连接都超时。

### 名字冲突默认「保留两者」

`foo.zip` 已存在 → 下成 `foo (1).zip`。覆盖策略走 `send2trash`，失败再改名兜底。
**绝不静默删用户文件。** 这是不可逆损失，跟省一个文件名不在一个量级。

### 队列严格 FIFO

`start_when="now"` 不插队。插队会让排在前面用户的任务被推后。
`"scheduled"` 的任务不进队列，等计划触发。

### 保留「链接失效」语义，但错误类别按规格归到 auth

403 / 410 / 451 → 任务转「等待新链接」（既有语义，UI 有橙色 banner 和
「刷新链接」按钮）。错误类别按规格 §5.1 归到 `auth`。两套分类各管一件事：
状态管 UI 流程，类别管「能不能重试 / 该告诉用户什么」。

### 浏览器传输以 Native Messaging 为主通道

规格 §3 明文要求。回环 HTTP 保留作回退，但**强制校验 pair token**，
且非 http(s) 协议直接拒绝。

**`/pair` 不在 HTTP 端口开放**：那个端口带 `Access-Control-Allow-Origin: *`，
开放 `/pair` 等于把 token 贴给任意网页。Safari 和没装宿主的 Firefox
走扩展选项页手填。

### 引擎侧的速度曲线

`get_speed_history` 放在引擎而不是 GUI。GUI 之前是自己轮询攒曲线的，
daemon 模式下没人攒——引擎必须是数据源。窗口按**时间**剪（60 秒）而不是
按条数剪：按条数剪会让慢速任务的曲线只剩几个点，看不出速度变化。

### 菜单栏结构变了，旧测试跟着改

契约 §5.1 把菜单栏钉成：状态行 → 显示主窗口 → 暂停全部 → 继续全部 →
剪贴板监控 → 退出。状态行放第一项、不可点，是「此刻在干什么」的一行摘要。

旧的 `tests/test_macos_status.py` 断言的是 Swift 版的六项菜单，
跟新契约不符，**改的是测试不是菜单**。菜单是用户能看见的东西，
测试是内部约定——对外契约变了才动测试。

## v2.1.0 暂不做

| # | 项 | 原因 |
|---|---|---|
| 1 | Safari 自动拦截下载 | Apple 平台限制，Safari 不允许扩展拦下载；只做右键菜单 + 工具栏按钮的手动派单 |
| 2 | App Intents 原生集成 | 规格里列为可延后；先让 AppleScript 词典把「脚本能驱动」这件事做通 |
| 3 | BT / 磁力 | 沿用 v1.0 的判断：tracker 协议 + DHT + 跨网 NAT 是半年工作量，跟「普通文件下载」定位冲突 |
| 4 | 公网分享 / 云同步 | 下载链接是私密行为，本地 SQLite 足够 |
| 5 | SOCKS 代理内置支持 | `httpx-socks` 不是标准依赖，需要用户自己装；不装时明确报错而不是静默走直连 |

## v2.1.0 已知的妥协

| # | 项 | 妥协 vs 影响 |
|---|---|---|
| 1 | **未经大规模手测** | 按仓库约定发 **Pre-release**。这一轮改动面很大（引擎 + UI + 浏览器 + 系统集成四条线同时动），手测责任在用户 |
| 2 | **Windows 产物只能由 CI 构建** | 本机是 macOS，`build.py --windows` 直接跳过；Windows 上的行为靠 CI 的构建 + 单测覆盖，真机手测没有 |
| 3 | **macOS 仍是 ad-hoc 签名** | Developer ID 签名仍是未来目标。Gatekeeper 首次打开需要用户自己放行 |
| 4 | **SOCKS 代理要额外装包** | `pip install httpx-socks`。不装时引擎明确报 RuntimeError 并说明装什么，不会静默失败 |
| 5 | **动态分段没有做过公网大文件实测** | 引擎侧有本地 Range 服务器的端到端测试，但公网 + 大文件 + 多连接的真实带宽表现还没验证过 |

## v2.1.0 集成期挖出来的三个真 bug

这三条都是「代码看起来对，但整条链路是死的」的类型。它们的共同点：
**每一环单独测都通过，合起来不工作。**

### URL Scheme 收到原始串没人解析

`url_scheme.install()` 把 Apple Event 里取到的**原始串**
（`superdownloadmanager://add?url=http://example.com/a.zip`）直接
交给回调，而 `main.py` 的回调把它当成「目标地址」入队。

结果：引擎去下载 `superdownloadmanager://add?url=...` 这个字符串。
**快捷指令那条路（规格 §4.2 的路径 A）整个是死的**——而它恰恰是
规格里推荐的、不依赖 App Intents 的方案。

`parse_scheme_url()` 写得挺好、测试也全过，只是**没人调它**。
修法是把解析塞进派发层（`make_dispatcher()`），而不是靠调用方记得调。

### Windows 的 URL Scheme 会被 argparse 拒掉

注册表里 `shell\open\command` 是 `"<exe>" "%1"`，双击链接就是拿链接
当命令行参数启动应用。`parse_args()` 原来没有位置参数，argparse 遇到
未知的位置参数**直接报错退出（退出码 2）**——应用连窗口都开不出来。

另外 `register_url_scheme()` 写好了但**没有任何地方调它**，注册表
项从来没被创建过。

### 原生消息的帧长度前缀

Native Messaging 的帧是「4 字节小端长度 + JSON」，长度**不包含**
那 4 个字节本身。文档里手写的 `\x0e` 是按 14 算的，但
`{"op":"ping"}` 只有 13 字节——宿主读到「帧被截断」。

解码器严格拒收是对的（截断的帧说明流坏了），错的是文档里的示例。
现在文档改成让 python 自己算长度，不再手写前缀。

> 顺带一提：`{"op":"ping"}` 的回包是 `{"ok":true,"pong":true}`，
> 文档原来写的是 `{"ok":true,"result":{...,"task_id":...}}`——那是
> `add` 的回包形状，一并改了。

## v2.1.0 打包上的一个坑：macOS 的 Resources 目录名

PyInstaller 打的 .app 里 `Contents/Resources/` 下已经有 `sdm` 和 `sdmd`
两个软链（指向 CLI 和 daemon），所以辅助产物的目录名要避开这两个。

原生宿主的目录名一度在两处不一致：`build.py` 写的是 `sdm-native-host/`，
而 `docs/extension-install.md` 和 `Extensions/native-messaging-host/`
的模板写的是 `native-host/`。**统一成 `native-host/`**——
文档是给人看的，模板是给人手抄的，它们指向的路径必须是真实存在的那一个。

## 发版流程：tag 必须在代码定稿之后打

`.github/workflows/release-python.yml` 监听 `v*` tag，tag 一推上去
就开始构建 macOS + Windows 并发布 Pre-release。**推 tag 之前代码必须
完全定稿**——tag 指向的 commit 就是这次发布的全部内容。

### 推 tag 之后又改了代码怎么办

能改，但要按这个顺序，顺序错了会出两份 release：

1. 先提交改动、推分支
2. **取消已经在跑的 workflow run**（`POST /repos/{owner}/{repo}/actions/runs/{id}/cancel`）
   —— 不取消的话，旧 run 跑完会拿旧 commit 发一份 release
3. 删远端 tag（`git push origin :refs/tags/v2.1.0`）
4. 删本地 tag、重新 `git tag -a` 指向新 commit、再推

第 2 步是关键。tag 删掉**不会**自动取消已经排队的 workflow——GitHub
那边照跑不误，跑完还会把 release 补出来（`softprops/action-gh-release`
遇到不存在的 tag 会自己建一个）。

### 本地先跑一遍打包

`python scripts/build.py --mac` 要在**干净 venv** 里跑。开发机上
anaconda 之类的环境里常常同时装着 PyQt5 和 PySide6，PyInstaller 会
直接报错：

```
ERROR: Aborting build process due to attempt to collect multiple Qt bindings packages
```

这不是代码的问题，是环境的问题——`webview.platforms.qt` 在 hidden
imports 里（Linux 从源码构建要用），它会把环境里的 Qt 绑定一起收进来。
CI 上是干净的 3.11 环境，没这个问题。

### 打包冒烟会跑冻结包的自检

`build.py` 打完包会跑一次 `.app` 里的 `--self-test`。所以自检里
import 一次新模块，就等于验证了「这个模块真的进包了」——比看
PyInstaller 的分析日志可靠。新加模块时记得往自检里加一条。


## 自检项要分平台：Windows CI 抓到的

打包冒烟跑的是**打包后**的可执行文件的 `--self-test`，所以自检里加一条
检查项，等于给「这个资源真的进包了」加一道闸。

但**闸门本身也会写错**。v2.1.0 加了一条「AppleScript 词典在不在」的
检查，macOS 上对（词典在 `Contents/Resources/`），Windows 上必红——
词典是 macOS 专属的东西（Apple Events + Script Editor），Windows 包里
没有它、也不需要它。红掉的不是代码，是检查项写错了地方。

两条经验：

- **自检项要认平台。** macOS 专属资源只在 macOS 上查。
- **检查项要拆成能注入的函数。** `is_macos` 单独传进来而不是在函数里
  读 `sys.platform`——源码跑的时候词典就在模块旁边，查不查都过，
  模拟不出「Windows 冻结包里没有词典」那个情形。两个分支各写一条测试，
  并且**验证过测试确实能红**（把修复回退，测试必须失败）。


## v2.1.1：三个用户报上来的问题

### `launchctl load` 会当场把 job 跑起来

开启「开机自启」时用户报「立刻多了一个 SDM 进程」。原因在 `launchctl load`
的语义：它不只是「注册」这个 LaunchAgent，**当场就把 job 跑起来**。

自启的意思是「下次登录时启动」，不是「现在启动」，所以这一步根本不该做。
而且它也不必要——launchd 每次登录都会扫 `~/Library/LaunchAgents/`，把里面的
plist 装进 launchd 域，`RunAtLoad` 为真就启动。写完 plist 就完事了。

禁用路径保留 `launchctl unload`：卸载已经注册的 job 跟「注册」是两回事，
不装不等于卸载。

### 进度合并窗口到期时要送最新的值

`ProgressChannel.report` 在 50ms 合并窗口到期时送的是 `_pending`（上一个
窗口攒的旧值），把**这一次**的上报值直接抹掉。下载末尾那次上报正好撞上
窗口到期时，最后一段进度就永远少报一截。

症状是 2 MB 的文件最终报成 2031616，正好少一个 64 KB 块——文件本身是
对的（2097152），所以是**进度上报**少了一块，不是文件损坏。

这类 bug 难定位是因为它**概率性**：看最后一个数据块落在窗口的哪一侧。
端到端那条测试跑 60 次挂 2 次。真正的锁要下在机制上——用假时钟把窗口
边界钉死，写确定性的单元测试（`tests/test_progress_channel.py`），
端到端那条只当兜底。

同一处还有第二个 bug：`ChunkProgress` 从 0 起算，续传时第一次上报比盘上
已有的字节数还小，进度条会倒退一次（引擎的 `summary.bytes_done` 直接被
覆盖），紧接着算出来的速度也是个巨大的假值。汇总器要有 `base` 基数。

### 磁力链接：立刻失败并说人话，不重试

用户报「解析链接一直在说所有重试都失败，但别的下载器能下」。磁力链接
（`magnet:` 开头）httpx 根本解析不了，异常被当成网络错误重试 5 次，最后
报「所有重试都失败」——跟真实原因完全对不上号。

**BT / 磁力本身不做**：要支持磁力得整个塞一个 BT 客户端进来（tracker
协议 + DHT + peer 连接 + piece 校验），那是另一个量级的工程。所以这次
解决的是「不支持的地址要立刻失败并说清楚」，不是「支持磁力」。

推论出一条更一般的规则：**不可重试的失败要从重试循环里摘出去。**
404（文件不存在）、416（服务器不认这个 Range）这类重试多少次结果都一样，
硬重试只是让用户多等 7.5 秒，还在日志里刷一串「第 N 次失败」——看起来
就像「所有重试都失败」，其实一次都不会成功。

### 错误分类要只有一份

「新建任务对话框」和「任务列表」对同一个失败给出过两套分类：对话框按
状态码归类，下载路径一律按 `network` 算。磁力链接在任务列表里显示成
「网络连接中断，将自动重试」还标着可重试——用户点了重试还是同样的结果。

分类逻辑收进 `ProbeError.category` 自己，两个调用方共用。

### 设置页重画要保留滚动位置

改任何设置都会重画整个设置页（后端推 `settings_updated` → `render()`），
而重画把滚动容器整个换掉，新容器的 `scrollTop` 是 0。

选「保存 / 恢复滚动位置」而不是「不重画设置页」：后者要动整个设置页的
渲染策略，改动面大得多。放回时同步设一次再用 `requestAnimationFrame`
设一次——站点规则表这种会自己撑高的块，首帧算出来的可滚动高度可能比
最终值小，同步设的位置会被截短。


## 版本号散在几个文件里，改一处不算改完

`pymain/sdm/version.py` 的 `__version__` 和 `pymain/pyproject.toml` 的
`version` 要一致，`tests/test_app_icon.py::test_version_is_consistent`
就是守这条的。

v2.1.1 发版时踩了：改了 `version.py` 忘了 `pyproject.toml`，而且
**改完版本号之后没有再跑一次全量测试**——之前的全量是在改版本号
之前跑的。CI 两个平台的测试作业全红，release 没发出去。

推论出一条流程规则：

- **「跑测试」必须发生在最后一次改动之后。** 流程上写「代码全部定稿
  → 跑测试 → 打 tag → 推 tag」，实际执行时最容易违反的就是这一条：
  改版本号、写发布说明这类"不影响代码"的改动，往往发生在跑完测试
  之后。
- 改版本号之后，最少要跑一遍**带版本一致性检查的那条测试**，不要靠
  "我只改了版本号，能有什么影响"的判断。

## v2.1.2：0 KB/s 与列表布局

### 现象

用户报：一个任务跑了 3 分半，界面一直 0 KB/s，没有报错也没有进度，
最后被取消；顺带说「部分 UI 也有错位」。

用户日志里什么都没有——`settings.json` 的 `logs_level: 3`（WARNING）
把 INFO/NOTICE 全滤掉了。复现要先把日志级别调下来。

### 「卡在 0 KB/s」是三件事叠在一起

用用户的真实链接（`dl.macked.site` 的 SharePoint 直链，服务器建连
要 2.5 秒）复现出的时间线：

```
probe #1  → 206   耗时 2.53s
probe #2  → 206   又 2.59s
chunk 0 GET      又 2.59s 才拿到首字节
```

三条根因：

1. **探测探了两次**：引擎层探一次拿真实文件名和总长度（`download_engine.
   _run_task`），下载流程层又探一次（`download_flow._run_once`）——代码
   注释自己都写着「下面的正式流程会再探一次」。两个 RTT 的纯等待。
   修法：引擎探到的结果直接交给流程层，流程层不再探第二次；探测失败
   也把错误传下去，由流程层统一分类（403 → 等待新链接，404 → 文件
   不存在），不再「探一次失败、再探一次拿错误」。
2. **探测用的超时是分片的看门狗**：`HTTPDownloader.probe` 用的是共享
   客户端的 read 超时（60 秒空闲看门狗）。那个超时是给分片用的（慢而
   健康的连接不能被误杀），给探测用是灾难：服务器不回响应头时一次
   探测就静默 60 秒。修法：探测用自己的短超时（15 秒），写在**请求**
   上而不是改客户端。
3. **重试预算只统计退避的 sleep**：`probe_retry_budget=8.0` 名义上是
   「探测阶段的总时间预算」，但 `elapsed` 只累加 `asyncio.sleep` 的
   时间。服务器不响应时预算永远花不出去，5 次重试 = 5 分钟静默。
   修法：请求本身耗掉的时间也计入预算。

推论出一条更一般的规则：**「预算」必须约束的是用户等的时间，不是
我们自己的记账时间。** 凡是名义上叫「时间预算」的东西，要算的是
用户能感知的那段。

### 「还没开始」和「卡死了」必须分开显示

界面在收到第一个字节之前，速度格恒显示「0 KB/s」。用户看到的是
「下得慢成 0」，而不是「还没开始下」。

修法不是改文案糊过去，是三件事一起做：去掉重复探测（省一个 RTT）、
给探测独立短超时并让预算真正约束总耗时（最坏二十几秒就明确失败）、
连接阶段显示「连接中」。

引擎快照上加了 `connecting` 字段：任务开跑时置 True，收到第一个
字节（进度流里 `total > 0`）时置 False，任务进入任何终态时置 False。
前端徽标和速度格都跟着它走。

### CSS 自定义属性是在「声明它的那个元素」上做替换的

界面错位那条查出来比想象的大：下载列表的 grid 模板**从来没生效过**。

表头和数据行用的是同一套 grid 模板 `--row-cols`（JS 写在列表容器
`.list-wrap` 的行内样式上），值是「`var(--w-name) var(--w-category) …`」，
而 `--w-*` 只定义在 `.row` / `.sort-header` 上。

CSS 自定义属性的 `var()` 是在**声明它的那个元素**上做替换的。写在
`.list-wrap` 上时，替换发生在 `.list-wrap` 上，那里根本没有
`--w-name` → 整个 `--row-cols` 变成「无效值」→ `grid-template-columns`
退回 `none` → **所有列竖着叠起来**（Chromium 和 WebKit 都实测：一行
281px 高，八个格子竖排）。

修法：模板写在**用它的元素**上（表头和每一行各自一份）。这样替换
用的是元素自己的 `--w-*`，容器查询（窄屏收窄列）也跟着生效。

### 表头和数据行不该由 flex 抢宽度

`.list-head` 原来用 flex 排：`.sort-header{flex:1}` +
`.col-picker-btn{flex:none;width:26px}` + `gap:10px` —— 表头因此比
数据行**窄 36px**。两边共用同一个 grid 模板（名字列是 `1fr`），宽度
一差，名字之后每一列都整体错开 36px：表头和行对不上，排序按钮点到的
也不是它下面那一列。

修法：列选择器按钮改绝对定位，浮在表头右端，表头拿回满宽。按钮压在
「操作」列表头上（那一格本来就是空的）。「操作」列被用户关掉时，
最后一列改成左对齐，给按钮腾地方。

顺带修掉两处小的：数字列（大小/速度/剩余时间）行里是左对齐的、表头
是右对齐的，标签和数字永远对不上；排序箭头没选中时是透明的但照样占
宽度 + 一个 3px 的 gap，右对齐的表头文字会整体左移 3px。

### UI 类问题要用无头浏览器量像素

纯 CSS 断言看不出「整张表塌了」「差 36px」这种问题。列对齐用真的
浏览器量：注入假任务 → `renderDownloads()` → 比较 `.sort-header > *`
和 `.row > *` 的 `getBoundingClientRect()`。

两条纪律：

- **量「用户看到的文字位置」，不是盒子位置**。表头格子 `.sh` 带
  `margin:-2px -4px`（给 hover 背景留地方），盒子比轨道宽 8px，
  但文字仍在轨道起点上——量盒子会量到那个负边距。
- **表头和数据行要对齐的是同一个东西**：grid 轨道一致 + 文字边缘
  一致。状态那列行里是 badge 胶囊（自带 9px 内边距），文字天然内缩，
  比轨道就够了，不能比文字。

### 验证方式

- 引擎侧：`tests/test_connect_phase.py`——探测预算把请求耗时算进去
  （回退修复后测试会红）、流程层不重复探测、探测超时要给一句人话、
  连接态的生命周期
- 前端：`tests/test_connecting_js.mjs`（连接中不能显示 0 KB/s）、
  `tests/test_column_alignment_js.mjs`（无头 Chromium 量像素，两种列
  组合都测；缺 playwright 就跳过，CI 上没有浏览器）
- 每条新测试都验过「有牙齿」：临时回退修复，确认测试变红

## v2.1.3 的发布状态

v2.1.3 已由 GitHub Actions 发布，并在用户手测通过后从 Pre-release 转成
**正式版**（`gh release edit v2.1.3 --prerelease=false`）：

> https://github.com/Mofan2020/SuperDownloadManager/releases/tag/v2.1.3

workflow 本身仍然只发 Pre-release（`release-python.yml`），转正式版这一步
始终是人工确认后的手动动作——按仓库约定，未经手测不转正式版。

## v2.1.3：任务卡住不动的根因，和怎么把它挖出来

用户报「一直卡在连接中」。上一轮（v2.1.2）把同类症状当成网络问题修过
一轮（探测超时、重试预算、去掉重复探测）——**那些是真问题，但没碰到
这一次的根因**。这一次的症状是：任务在列表里躺着，0 字节，不报错。

### 静态推理到头了，就去拿进程内的 Python 栈

代码层面的推理只能到「第一次 socket 之前」。`lsof` 显示进程**没有任何
对外连接**（只有两个 LISTEN），说明连 DNS 都没开始；`sample` 只有 C 栈；
`py-spy dump` 在 macOS 上要 root（放弃，没用 sudo）。

最后用的是 lldb attach + CPython 的 C API，在进程内导出所有线程的
Python 栈：

```sh
lldb -p <pid> -b \
 -o "expr (void)PyGILState_Ensure()" \
 -o "expr (int)PyRun_SimpleString(\"exec(open('/tmp/sdm_dump.py').read())\")" \
 -o "expr (void)PyGILState_Release()" \
 -o "detach" -o "quit"
```

`/tmp/sdm_dump.py` 里用 `sys._current_frames()` 拿每个线程的 Python 栈，
再用 `gc.get_objects()` 找到 `GuiBridge` 实例，顺着 `bridge.engine` 把
`engine.tasks` / `engine.live` / `loop._ready` 全导出来。

**这个 app 是 ad-hoc 签名的，lldb 能 attach**（Hardened Runtime 的
Developer ID 应用会被拒）。

导出结果直接指出了根因：

```
=== task df443f43-... ===
  state='paused' connecting=False bytes=0 total=None
=== live df443f43-... ===
  asyncio_task=<Task cancelled ...>
  done=True cancelled=True
  flow=None
bridge._loop = None
```

任务在**跑第一行之前**就被取消了，引擎循环的引用是 None。

### 根因：`set_window()` 猜循环，猜不到就抹成 None

```python
def set_window(self, window):
    self._window = window
    try:
        self._loop = asyncio.get_running_loop()
    except RuntimeError:
        self._loop = None      # ← 这里
```

`main()` 的顺序是 `set_loop(engine_loop)`（第 556 行）→ 建窗口 →
`set_window(window)`（第 608 行）。窗口在**主线程**里建，主线程上没有
asyncio 循环（引擎的循环在 `sdm-engine` 线程里），`get_running_loop()`
必然抛 RuntimeError → **刚设好的引擎循环被抹成 None**。

`_loop is None` 之后 `_run` / `_run_sync` 退化成 `asyncio.run(coro)`——
**一次性循环**。`engine.start()` 在这个循环里把下载任务 `create_task`
出去，`asyncio.run` 一返回就拆循环，任务在跑第一行之前就被取消：

- 任务 0 字节、连 socket 都没建过（`lsof` 无对外连接）
- 暂停/继续/取消都打在错误的循环上，怎么点都没反应
- `start_event_push()` 因为 `_loop is None` 直接 return，推送通道
  从来没启动过

**「解析」能成功是因为它自己开循环同步取结果**，不依赖引擎循环——
这条差异当时就是最关键的线索。

### 教训

- **「猜当前线程的循环」这种写法要极度小心。** 猜测失败时的默认动作
  不该是「把已有的引用清掉」，而该是「什么都不做」。清空一个别人
  刚设好的引用，症状会出现在离现场很远的地方（下载不动），现场却
  一点痕迹都不留。
- **生命周期回调不要顺手改别人的状态。** `set_window` 的职责是挂窗口。
  引擎循环只有一个来源（`set_loop`），就别让第二个来源去覆盖它。
- **一次性循环（`asyncio.run`）不能用来启动常驻任务。** `create_task`
  出来的任务属于那个循环，循环一关任务就没了。要常驻就用常驻循环。
- **拿不到栈就别猜。** 「卡在连接中」的第一直觉是服务器/反爬/UA，
  实际上连第一个请求都没发出去。`lsof` 显示没有对外连接这一条，
  基本上就把「服务器拦的」这个方向排除了——**先排除明显不可能的
  方向，再动网络层**。

### 自动分类：把「自动」和「用户选了」在数据上分开

早先前端把下拉框的第一个选项（video）当成分类发给后端，后端再覆盖
引擎按 URL 猜出来的分类。要修的不是「猜得更准」，而是**让「用户没选」
这件事能传到后端**：

- 下拉第一个选项是 `auto`，默认选中；自动时传 `null`
- 后端只有收到具体分类才覆盖引擎的判断
- 引擎探测之后按**服务器给的文件名**（Content-Disposition）修正分类——
  URL 常常是无扩展名的 CDN 路径，文件名才是真相
- 用户手动改过分类，探测就不再自动改

### 全局 UA 的优先级

**站点规则 > 全局 UA > 内置默认 UA**。规则是用户为某个主机专门配的
「跟这个站点说话的方式」，全局设置只是兜底。清空全局 UA = 恢复内置
默认，不是「发一个空的 UA」。

### 手动分片数

分片本来就是引擎动态规划的（起始连接数按文件大小和实测速度自己长），
添加框里挂一个默认 8 的数字框只会让人以为那个数字决定实际分片数。
去掉之后 `collectAddOptions` 不再传 `chunk_count`，`StartSpec` 里那个
字段保留（CLI 和早期 API 还能用）。

### 验证方式

- `tests/test_gui_task_lifecycle.py`——set_window 不抹循环、GUI 走一遍
  真的把字节下下来、下载任务挂在常驻循环上、分类回填与不覆盖、
  全局 UA 与站点规则优先级、连接池超时有限
- `tests/test_category_auto_js.mjs`——分类下拉第一个是「自动」、自动时
  不把分类发给后端、探测成功后自动切分类、手动改过就不改、
  前端不再有分片数
- `tests/test_ui_contract.py`——添加对话框**不许**再有分片数输入框
- 每条都验过「有牙齿」：临时回退修复，确认测试变红

---

## v2.2.0 浏览器接管的几个决策

### Safari 不签名，走「未签名的临时扩展」

本项目**没有 Apple Developer Program 开发者签名**，所以 Safari 扩展
不签名。Apple 官方给未签名扩展留的路子（macOS 17 / Safari 17 起）是：
设置 → 高级 → 「显示网页开发者功能」→ 设置 → 开发者 → 「允许未签名的
扩展」→ 设置 → 开发者 → 「添加临时扩展…」。

**不需要 Xcode，不需要开发者账号。**

代价是平台给的两条硬限制：退出 Safari 会重置「允许未签名的扩展」，
临时扩展最长 24 小时。这两条不是工程问题，只能在界面和文档里如实标出。

> 早先 v1.0 记的「Safari 强制 7 天重签」已经不适用——那条说的是
> **签名**扩展的过期规则；现在走的是**临时**扩展，完全不签名。

### 回环 HTTP 端口绝不开 `/pair`

那个端口带着 `Access-Control-Allow-Origin: *`，**任何网页**都能调。
在上面开 `/pair` 等于把配对 token 贴给整个互联网——谁拿到谁就能往
用户的下载器塞任务。

所以 Safari 没有原生消息宿主时**必须手动粘一次 token**（扩展选项页和
弹窗折叠区都给了输入框）。Chrome / Edge / Firefox 装了原生宿主就自动
配对，不需要用户操心。

### Chrome / Edge 的扩展 ID 用公钥钉死

宿主清单里的 `allowed_origins` 必须跟扩展的 origin **精确一致**，否则
Chrome 直接拒绝拉起宿主（表现是 "Access to the specified native messaging
host is forbidden"）。

而「加载已解压的扩展程序」装出来的扩展，ID 默认按**目录路径**算哈希——
换个机器、换个目录就变了，清单永远对不上。所以 Chrome / Edge 的
manifest 里写死一把公钥（`key` 字段），ID 恒为
`bangcjehjdodcpfekmnkfmbeffcclpih`。

**升级扩展时不要换这把公钥**——一换 ID 就变了，所有装好的宿主清单全部
失效。`tests/test_extensions_manifests.py` 里有一条测试盯着「manifest
里的 key 算出来的 ID」和「代码里写死的 ID」是否一致，drift 会直接红。

Firefox 不需要这一步：它的扩展 ID 是 manifest 里
`browser_specific_settings.gecko.id` 自己定的，宿主清单用
`allowed_extensions` 授权。

### 判定「装没装」靠 manifest 里的名字，不靠扩展 ID

Chromium 系扩展目录的路径是 `<profile>/Extensions/<id>/<版本>/`，那个
`<id>` 每个开发者都不一样（商店分配的，或者按目录算的）。所以扫描时
读 manifest 的 `name` 字段比对。

Firefox 装好的扩展是 `.xpi`（zip），manifest 在压缩包里——读的时候
得先当 zip 解。

Safari 的临时扩展不进普通扩展目录，只有 `pluginkit -mAvvv -p
com.apple.Safari.web-extension` 知道。

### 扩展跟着应用打包

扩展只躺在源码仓库里的话，装应用的用户永远拿不到它——而浏览器的
「加载已解压的扩展程序」要选的就是那个目录。所以：

- macOS：`Contents/Resources/extensions/<浏览器>/`
- Windows（onefile）：`sys._MEIPASS/extensions/<浏览器>/`

应用的「设置 → 浏览器接管」板块直接把目录在访达/资源管理器里打开，
用户选一下就装好了。

### 验证方式

- `tests/test_browser_capture.py`——三个浏览器的静态信息对（Safari 必须
  手动配对、不能自动接管）、按 manifest 名字认装没装、`.xpi` 当 zip 读、
  重置 token 后旧 token 立刻作废、打包版的扩展目录在 `.app` 的
  `Contents/Resources` 和 onefile 的 `_MEIPASS` 里都能找对
- `tests/test_browser_capture_js.mjs`——设置页板块：三个浏览器都列出来、
  装没装如实显示、Safari 写明只能手动派单、Safari 不给「打开扩展管理页」
  按钮、复制 token 进剪贴板、重新生成调后端
- `tests/test_extensions_manifests.py`——Chrome / Edge 的 manifest 带
  `key`，且算出来的 ID 等于代码里写死的那个
- `tests/test_native_host.py`——默认清单写真 ID 不留占位符；Firefox 的
  清单不带 `allowed_origins`

---

## v2.2.1 剪贴板监控：两个平台都从来没工作过

用户 2026-10-28 实测发现（macOS 和 Windows 同时复现）。这类 bug 的
共同点：**它是个纯后台功能，不工作的时候界面上一点线索都没有**。

### macOS：AppleScript 写错了

```python
subprocess.run(["osascript", "-e", "pbpaste"])   # 错的
```

`pbpaste` 是 **shell 命令**，不是 AppleScript 命令。AppleScript 解释器
把它当变量名，报「变量"pbpaste"没有定义」(-2753)、退出码非 0 →
读取函数返回 `(None, -1)` → **每一轮都失败**。

AppleScript 里读剪贴板的正确写法是 `the clipboard`（Standard Additions
的**属性**，不是命令）。

修法：优先调 `/usr/bin/pbpaste`（纯文本输出，文件类剪贴板时输出空、
退出码 0，不会误报），`osascript -e "the clipboard"` 兜底。

### Windows：没声明 restype，句柄被截断

`GetClipboardData` 返回 `HANDLE`（64 位）。**ctypes 在没声明 `restype`
时默认按 `c_int` 返回** → 64 位 Windows 上句柄被截成 32 位 → 低 32 位
最高位为 1 时 `c_void_p(handle)` 补成错指针 → `GlobalLock` 拿不到数据
→ 读出来是空的。

修法：所有 Win32 调用都声明 `argtypes` / `restype`，句柄类一律用
`wintypes.HANDLE`（`c_void_p`）。

### 开关打开 ≠ 监听在跑

监听线程之前是「启动那一刻设置已经开着才起」。从设置页或 Windows 托盘
把开关打开 → 设置写对了，**线程没跑**。

**根治办法是让线程常驻**，而不是给每个入口补一次 `start()`：入口会
越加越多，补一次漏一个。常驻之后「开不开」由线程每轮读设置决定
（`_capture_enabled` 本来就是这么设计的，只是没人保证线程在跑）。

### 教训：失败要出声

读失败原来只有一条 **debug** 级日志。Windows 用户默认日志级别是
warning，那条他们根本看不到 —— 功能不工作 + 没有错误信息 = 无从查起。

后台功能（剪贴板、扩展派单、通知）的失败一律 **warning**，并且要节流
（30 秒一条），不然每 0.5 秒一次轮询能刷几千行把真正的错误淹掉。

### 验证方式

- `tests/test_clipboard.py`——macOS 用的命令不是坏写法（源码级断言）、
  真读一次剪贴板拿得到文本、Windows 的 `restype` 是 `HANDLE`、
  64 位句柄读得出文本、剪贴板被占用/没有文本时不抛异常、
  `CloseClipboard` 一定被调、监听线程无条件起、开关后来打开会开始检查、
  bridge 统一出口会推 `settings_updated`、托盘走 bridge、失败是
  warning 级且被节流
- **反向验证**：把 Win32 声明去掉 → `test_windows_reads_text_with_a_64bit_handle` 红；
  把命令换回 `osascript -e "pbpaste"` → macOS 那两条红
- **真机端到端**：把一个 `.dmg` 链接放进剪贴板，监听器真的收到了候选

## 教训：Windows CI 挂死 18 分钟，四个根因

v2.2.3 的第一次 CI 在 Windows 上挂死了（`test_resume_continuity.py` 的第 4 个
用例，18 分钟没有任何输出，最后被 20 分钟超时杀掉）。macOS / Ubuntu 全绿。

**教训一：跨平台的坑只在 Windows 上炸，而且「挂死」比「报错」难查一百倍。**
报错至少有栈；挂死只有一行日志。

**教训二：自己另写一份测试服务器 = 把仓库里已经踩过的坑重新踩一遍。**
`tests/range_server.py` 里那套 `QuietErrorMixin` + `BoundedThreadJoinMixin`
就是为此存在的（Windows 上处理线程持有文件句柄 → 删不掉 → 整条测试被判失败；
客户端中途断开 → 标准库往 stderr 打 traceback → 撞上解释器关闭 → 进程 abort）。
新写的服务器**必须复用它们**，别复制一份。

**教训三：「盘上残留的文件」当成「已经做好的东西」，后果是静默损坏。**
分片临时文件被当成「这个分片已经下好了这么多字节」→ 新下载跳过那个分片
（卡死）→ 或者合并出「旧内容 + 新内容」（文件大小看着是对的，内容是乱的）。

**靠删除来清理是不可靠的**——Windows 上文件被句柄占着就删不掉。
**靠截断才可靠**：文件开着也能截。

**教训四：状态写在 `except` 分支、`finally` 在之后，中间的窗口用户能撞上。**
用户在那个窗口里点「继续下载」，实现直接 `return` —— 等于什么都没做，
任务停在「等待中」永远不动。判「还在跑吗」不能只看 `live.task.done()`，
要区分「真在跑」和「只是收尾」。

**教训五：无限等待必须有上限。**
「拿不到活就等着」是长尾修复的一部分，但它依赖一个前提：总会有别的 worker
切出新分片、或总有在途分片在推进。前提不成立时就是**永远空转**——
下载假装在跑，一个字节都不动。宁可失败（30 秒没进展且没有在途分片就报错），
也不要永远假装在下载。

**教训六：CI 挂死时，pytest 的输出可能是「旧的快照」。**
紧凑模式（`-q`）下那一行点号是上一次 flush 时的状态，不一定反映
「最后跑完的是哪个用例」。别把它当成确凿证据。

**教训七：`-q` 会把命令行上的 `-v` 抵掉。**
`pyproject.toml` 里写了 `addopts = "-q"`，workflow 里写 `pytest -v`——
两边一加减，净结果是**默认**输出（每个文件一行点号）。于是挂死时
日志里只有一行点号，看不出是哪个用例。CI 改用 `-vv`（两个 `-v` 抵掉
一个 `-q`）之后逐个用例一行，挂在哪一目了然。
**教训：CI 的日志格式本身就是排障工具，别让某个 `addopts` 把它废掉。**

**教训八：看门狗自己不能挂死——`asyncio.run` 在 Python 3.11 上会无限等。**
`asyncio.run` 退出时要等默认线程池里的线程结束
（`loop.shutdown_default_executor()`）。**Python 3.11 那个调用没有超时**
（3.12 才有 `THREAD_JOIN_TIMEOUT = 300`）。只要有一个线程卡住，
`asyncio.run` 就永远不返回。

而这种情况下**协程早就结束了**——挂在协程之外。任何基于
`asyncio.wait_for` 的看门狗都抓不到它：外层等的是一个已经返回的
协程，测试早就「通过」了。

**正解：看门狗把协程放到独立线程里跑，主线程 `join` 有上限。**
超时就把所有线程的栈转储出来判失败，泄漏的线程是 daemon，不挡退出。

**教训九：`gather(..., return_exceptions=True)` 会永远等不响应取消的任务。**
worker 卡在不可中断的地方（系统调用、没响应的 socket）时，它不响应
`cancel()`，`gather` 就一直等——**整个下载卡死**，用户看到的是「下载中」，
一个字节都不动，界面也没有任何提示。取消之后的收尾等待必须有上限
（`asyncio.wait(tasks, timeout=10)`）。

**教训十：日志里的证据要挑可信的那部分用。**
第二次 CI 的 Windows 3.11 作业日志里出现了 `.....F`——**第 6 个用例
失败了**，紧接着作业被取消（挂死）。3.12 那次是 `.....`（没有 F）。
两边卡住的位置一致（`test_resume_continuity.py`），但表现不同——
说明是**时序相关**的，不是某个用例的确定性问题。
「点号在哪一行」是 flush 时机的快照，「F 在第几个」才是真证据。

## 教训：Windows 挂死 12 分钟，真凶是「pytest 给 256KB 的数组算 diff」

v2.2.3 的第三次 CI 加上了看门狗，Windows 3.11 作业**没有再挂满 20 分钟**——
它在 120 秒时自己失败了，并甩出一份所有线程的栈。栈上写着：

```
File "test_resume_continuity.py", line 396 in _inner
  → _pytest/assertion/util.py  assertrepr_compare
  → difflib.py  SequenceMatcher.ratio → find_longest_match
```

**挂死的不是下载，是 pytest 在算差异。**

### 教训十一：断言失败时 pytest 会去算 diff，大数组上那是平方级的。

`assert dest.read_bytes() == changed` 失败时，pytest 要给出「哪里不一样」，
于是调 `difflib.SequenceMatcher` 比较两个序列。两个 256KB 的 bytes
就是 26 万个元素——`find_longest_match` 在这种规模上算不出来，
**整个 CI 作业挂死**，日志里一行有用的信息都没有。

**挂死掩盖了真正的失败**：那条断言本来就是失败的（Windows 上），
只是 pytest 卡在算 diff 上没来得及报出来。

**修法**：`conftest.py` 里接管 `pytest_assertrepr_compare`，
大数组直接报「长度 + sha256 前 8 位」，不碰 difflib。

（注意：hook 必须返回**字符串列表**——pytest 拿它当多行说明，
还要按行做截断。返回单个字符串会让截断那步直接抛
`TypeError: 'str' object does not support item assignment`。）

### 教训十二：真正的 bug 是「动态分段新切出来的分片」被当成续传。

Windows 上那条断言为什么失败？查下来是**真的内容损坏**：

1. 动态分段会把大分片对半切开，**新切出来的那一片有自己的分片文件**
   （id 更大）。
2. 这些新分片**不是流程层打开的**——流程层只打开初始那几片，
   而且它按 `chunk.bytes_done > 0` 判断该不该续传（对的）。
   新分片是**下载器**自己打开的，而下载器原来用的是 `resume=True`
   （默认值）：盘上同名文件里残留的字节被当成「已经下好的字节」，
   新字节**接在旧字节后面**写。
3. 合并出来的是「旧内容 + 新内容」的拼接，**长度看着差不多，内容全乱**。

**为什么只有 Windows 中招**：上一轮下载的分片文件在 Windows 上删不掉
（文件被句柄占着，`unlink` 抛 PermissionError），残留活到了下一次
下载。macOS 能删掉残留，所以不复现——**但这不是平台差异，是 Windows
上的真 bug**。

**修法**：下载器打开分片时一律 `resume=False`——走到那里的分片一定
是「从头开始」的（流程层已经把要续传的分片打开过了）。

**怎么在 macOS 上验证 Windows 的 bug**：把 `Path.unlink` 换成
「对 `.sdm.partial-` 抛 PermissionError」的假实现，模拟「删不掉」。
撤掉修复时正好 3 条测试变红（和 CI 上看到的 3 个 F 一一对应），
加上修复后全绿。

> **通用教训：平台差异是线索，不是借口。** 「只有 Windows 出问题」
> 往往说明**别的平台只是恰好躲过了**——这里的躲法是「能删掉文件」。
> 要问的是「什么条件下会出事」，而不是「为什么这里没事」。

## v2.2.3 的反向验证清单

**这份清单从 release-notes 里挪过来了。** release-notes 是给用户看的，
放「撤掉哪个修复会让哪条测试变红」这种内部依据既没意思又占篇幅；
但**这份依据不能丢**——它是「这些修复真的有效」的唯一硬证据。

每个修复单独撤掉，对应的测试必须变红：

| 撤掉的修复 | 变红的测试 |
|---|---|
| 轮询不刷新分片明细 | `test_detail_live_js.mjs` 的「轮询会刷新打开着的详情页的分片明细」 |
| 换链后不改写会话里的 URL | `test_relink_resumes_instead_of_redownloading`、`test_relink_rewrites_session_url` |
| 换链时不做字节认亲 | 6 条 `test_relink.py` 用例 |
| 弱 ETag 也拿来判「资源变了」 | `test_weak_etag_is_not_used_to_judge_staleness` |
| ETag 变了不做字节确认 | `test_rotating_etag_does_not_break_resume` |
| 会话过期了不清也不自动重来 | `test_changed_resource_clears_session_and_restarts` |
| 收尾期间调「继续下载」直接返回 | `test_resume_during_task_finalization_still_starts` |
| 残留的分片文件被当成已下好的字节 | `test_stale_partial_file_does_not_block_a_fresh_download` |
| 下载器把动态分段新切出来的分片当成续传 | `test_leftover_split_chunks_do_not_corrupt_a_new_download` |
| 撤掉 STALE_SESSION 的内部回退 | `test_stale_session_restarts_instead_of_failing`、`test_stale_session_detected_by_etag_restarts` |

**Windows 的那条怎么验**：macOS 能删掉打开的文件，所以「删不掉的残留」
在 macOS 上永远测不到。测试里把 `Path.unlink` 换成「对 `.sdm.partial-`
抛 PermissionError」的假实现来模拟。撤掉修复时正好 3 条变红
（和 CI 上看到的 3 个 F 一一对应），加上修复全绿。

**本地全量**：783 passed / 3 skipped；ruff 全绿；JS 用例 4/4。

## v2.2.3 换链接与续传

**「是不是同一个文件」用字节比对判，不用 ETag。**

ETag 靠不住——很多 CDN 每次请求都给不同的弱 ETag（`W/"..."`），同一个
文件两次请求 ETag 不同是常态。拿它判「换了文件」，用户的每一次换链
都会被误杀成「下不了」，而这正是用户报的问题本身。长度也靠不住——1MB
的安装包和 1MB 的壁纸长度一样。字节比对是内容级的，唯一的硬证据。

连带定下两条：

- **弱 ETag 不参与「资源变没变」的判断。** RFC 7232：弱校验器只保证
  语义等价，不保证字节一致，而且明确禁止用于 Range 请求（If-Range 只
  接受强 ETag）。
- **强 ETag 变了也不直接判死。** 长度一样时先用字节比对确认——内容一样
  就是服务器在轮换 ETag，照样能续。

**换链之后必须改写会话文件里的 URL。** 会话文件记着「这些字节属于哪个
URL」，流程层恢复时会检查「会话的 URL 跟本次下载的 URL 一致吗」，
不一致就判定「同名文件重新下载」，把整个会话丢掉、从零重下。这就是
「换链接之后变成重新下载」的根因。同理，判定通过后要同步新链接的
ETag / Last-Modified——不换的话恢复时的资源校验会拿旧 ETag 跟新链接比，
把刚续上的下载又打回重来。

**「资源真变了」不能死循环。** 会话文件跟服务器对不上时，那个会话永久
不可用。不清理的话用户每次点「重试」都撞同一个 stale 会话，永远失败。
现在失败时清掉会话和分片并**自动从头开始**，点一次继续就能恢复，界面
上写明「服务器上的文件已变化，已重新开始下载」。

**取样请求要能跟下载请求区分开。** 字节取样读的也是文件内容，服务器
分不出来。加了 `X-SDM-Verify: 1` 头——不只让服务器能识别，也让测试
能只统计「真正的下载字节」，否则「新链接有没有重下旧字节」这条断言会
被自己的校验请求搅浑。

**「续传」的判据是服务器发了多少字节、发的哪些区间，不是进度条涨不涨。**
从头重下也能把进度条涨满。

## 教训：验证「没重下」要盯区间，不能盯总量

「续传」类的 bug 有一个很隐蔽的形态：**总量看起来对，但重下了一部分。**
断言「服务器发的字节数 < 文件大小」这类总量指标，抓不住「重下了一小段
又补上了另一段」的情况。

正确做法是**区间级**的断言：记下失效前盘上已有的字节区间，再记下换链
之后服务器发过的所有区间，断言两者**不重叠**。

配套的两个细节：

- **探测请求和取样请求不能算进「下载区间」。** 探测是 `Range: bytes=0-0`
  （1 字节），取样带 `X-SDM-Verify` 头——把它们混进来，断言就废了。
- **测试里的「链接失效」要确定性触发。** 靠时序（等一会儿再切 403）
  在本地网上根本来不及——文件瞬间就下完了。改成「服务器只发前 N 字节，
  起点超过 N 的请求一律失败」，并且**等下面那段发完再判失效**：两个分片
  是并行下的，直接失败会把另一个分片连带取消，可能一个字节都没落盘，
  样本为空 → 判定退回 ETag → **测试随机红**。

## 教训：轮询式界面里，「详情」也要跟着轮询

详情面板每 1.5 秒被列表轮询重画一次（`render()` → `renderDetail()`）。
如果详情数据只在「打开详情」时取一次，面板就会一直重画一张**过期的**
数据——用户看到的现象是「首次点开不更新，关掉重开才更新」。

**规律：任何被轮询重画的界面，它显示的数据都必须跟着轮询刷新。**
要么数据随列表接口一起返回，要么轮询时顺带取一次详情。

顺带一条：轮询重画还要**保住滚动位置**——不然用户正看着表格，滚动条
每 1.5 秒就被弹回顶部。数据实时了，眼睛却跟不上。

## v2.2.2 动态分段的长尾

用户观察到的现象：「下载到 96% 的时候速度掉得很低，比刚开始低很多」。
这是长尾——下载末尾的活只剩一两条连接在爬。

### 三个根因叠在一起

**一、分片数封顶 = 目标分片数 = 连接数。**

`RangeStrategy` 里有两个数以前被搞混了：

- `target` —— **目标**分片数，实际上等于连接数
- `max_chunks` —— 分片数的**硬**上限

`split_largest()` 拿 `target` 当硬上限，于是分片数永远不超过连接数。
连接一下完，空闲 worker 想去切最大的未完成分片，切不动
（`len(chunks) >= target`）→ **worker 直接退出**。那条连接就永久没了。

下载末尾的活越来越少人干，最后一条连接一个人磨剩下的全部字节，
速度掉到 1/N。

**分片数必须能超过连接数**——多出来的分片就是给空闲连接准备的活干。
上限改用 `max_chunks`，并强制不低于「连接数 × 4」。

**二、最小可拆大小固定不变。**

固定 1MB 的话，下载到 90% 之后每个分片都不到 2MB，一片都拆不动。

改成**随剩余量自适应**：按「剩余总量 / 目标分片数」算出平均每片该多大，
再夹在硬地板和 `min_chunk_size` 之间。剩得越少，切得越细——这正是
末尾需要的。

硬地板是 `min(min_split_bytes, min_chunk_size)`——**不能是绝对的 64KB**。
策略自己把 `min_chunk_size` 调小的时候（小文件、用户把分片调细），
地板也得跟着降，否则一片都拆不动。

**三、「找活干」占着连接名额。**

`governor.acquire()` 应该在**真正下载时**才调。「找活干」不占名额，
这样 governor 限的是「同时在传输的连接数」，不是「已经分好片的数量」。

### 附带修掉的：两个死设置

设置页的「初始连接数」和「分片上限」——**界面上能改，引擎压根不读**。
用户调完发现什么都没变，只能得出「这程序没有动态分段能力」的结论。

「存着但不生效」是最坑的形态：没有报错，界面上还显示保存成功了。
现在 `bridge.py` 的 `bootstrap()` 和 `save_settings()` 都调
`set_chunk_limits()`，真的接进引擎。

### 教训：长尾要测**结构**，不要测速度比值

「末尾速度掉了多少」是拿时间比值算的，CI 机器一忙就飘，阈值标不准
就是一条会随机红的 flaky 测试。

改测**结构性指标**：从服务器的并发时间轴上看，**尾段（后 20%）平均
并发 ÷ 峰值并发**。好的实现下载到最后都保持满并发，坏的一到最后只剩
一条连接在爬。这个比值跟机器快慢基本无关。

实测（32MB / 8 连接）：

```
修复前  0.38 ~ 0.50
修复后  0.91 ~ 0.94
```

阈值取 0.70。

**测服务器的并发时间轴时要注意**：`RangeFileHandler` 是多线程的，累计
计数要加锁；而且「平均并发」必须**时间加权**——采样点在忙的时候密、
闲的时候稀，算术平均会偏向忙的那段。

### 教训：配置参数也可能全是死的

「界面能改」不等于「引擎读了」。`initial_connections` 和
`max_chunk_count` 在设置页躺了很久，引擎一次都没读过。

**凡是设置页能改的东西，都得有一条测试证明它真的进到了引擎里。**
否则用户调完只能自己猜。

### 辅助文件为什么不放下载目录

早期版本把 sidecar（`.sdm.json`）、会话文件（`.sdm.session.json`）、
分片临时文件（`.sdm.partial-N`）全放在目标文件旁边。一个 16 分片的
下载会在用户的下载文件夹里留下 19 个文件，而且 `.sdm.partial-*`
这种名字用户完全看不懂——只会以为软件下坏了。

现在统一搬到 `~/Library/Application Support/SuperDownloadManager/downloads/`
（Windows 是 `%LOCALAPPDATA%\SuperDownloadManager\downloads\`，
Linux 是 `~/.local/share/SuperDownloadManager/downloads/`）。

**key 里要带目标绝对路径的短哈希。** 同名文件放在不同目录是不同文件，
sidecar 的作用是比对 etag / content_length 判断「还是不是同一个文件」——
共用一个 sidecar 会把新内容续写进旧文件的空洞里。

**升级前下的东西还在老位置**：读的时候把旧的搬过来（`adopt_legacy_*`），
正在下的下载不会凭空消失，续传也用不上。

**合并中的临时文件必须留在目标文件旁边**——`os.replace` 不能跨文件
系统，工作目录和下载目录分属两个卷时会直接失败。用点开头命名，
macOS/Linux 的文件管理器默认隐藏它。

### 命名跟系统一致

重名自动加编号，格式跟 macOS 一样：`movie 1.mkv`（**末尾加空格 + 编号，
编号在扩展名之前**），不是 `movie (1).mkv` 也不是 `movie-1.mkv`。

跟系统保持一致，用户不用适应第二套规则。

### 教训：flaky 测试的根治办法是「跟一个已知的坏实现比」

v2.2.2 的尾部速度测试第一次发版就**在 CI 上红了**。

最初用的是绝对阈值：「尾段平均并发 ÷ 峰值并发 ≥ 0.70」。本地跑 5 次
都在 0.81~0.87，看着余量很足。但 CI runner 上：

```
尾段平均并发只有峰值的 65%（5.9 / 9）——长尾没治
```

**峰值被算成了 9**（本地是 8）——多出来的那一次是连接爬坡时序造成的
瞬时峰值。分母一飘，比值就掉到阈值下面了。

后来又用「服务器慢一点」模拟 CI 环境复现：慢服务器下比值能掉到 0.66、
尾段连接数掉到 9 条。**绝对阈值标不准就是一条会随机红的测试。**

改成**差分比较**：同一个测试里跑两遍——一遍是现在的实现，一遍是
「把分片数封顶改回目标分片数」的旧行为——**同一台机器、同一时刻**，
然后比较。

```
快服务器   好 13 条 / 0.85   vs  坏 9 条 / 0.41
慢服务器   好 10 条 / 0.80   vs  坏 7 条 / 0.21
```

机器快慢在两边同时生效，抵消掉了。断言的是「现在的实现明显好于旧
行为」——这个**跟环境无关**。

配套的三条：

- **能测结构就别测时间。** 「没人提前下班」「worker 等过新分片」
  「分片数突破目标」这三条完全不涉及时间，零波动。
- **差分测试里怎么模拟旧行为**：临时把 `strategy.max_chunks` 压到
  `target`（`split_largest()` 的上限判断读的就是这个值），跑完还原。
  比改源码干净得多。
- **慢机器的模拟方式**：本机 macOS 没有 `os.sched_setaffinity`，
  改用「把测试服务器变慢」（加大 `chunk_delay`）来模拟。

### 教训：别用「峰值」当分母

峰值是所有采样点里的最大值，**对噪声最敏感**——多一个瞬时采样点就
能把分母抬高，比值整个掉下来。要比就跟「配置的连接数」比，或者
根本不比绝对值。

## 教训：下载出来的文件大小正常，内容全错

用户报的现象：SDM 下载的文件全部损坏，但**大小完全正常**。7z / APK /
DMG 三种格式的校验工具一致报「数据已损坏」，而每个分片的前 64KB
都等于**文件开头**。

### 根因：两个 worker 同时下载同一个分片

`DynamicPlanner.split_largest()` 把新切出来的分片**同时**：

1. 放进 `_pending` 队列——别的 worker 会 `take_pending()` 取走它
2. 通过返回值交给调用方——当前 worker 直接用它下载

于是两个 worker 同时下载同一个分片、写进同一个分片文件：

```
worker A：从分片开头写
worker B：从中途写（它看到盘上已经有字节了）
```

B 的写入**覆盖**掉 A 已经写好的部分，而 B 拿到的数据起点比 A 的靠后。
两个 worker 各写一半，合计**正好等于区间长度**——所以合并出来的文件
**大小完全正常**，内容全是错的。

实测：13MB 的 dmg，7 个分片内容全错，错位量正好是 64KB（一个数据
块）的整数倍。

### 定位方法：从「错位量」倒推

内容错位是**有规律的**——错位量总是 64KB 的整数倍。一开始以为是
服务器在骗人（响应体跟 Content-Range 对不上），绕了很久。

真正管用的三个探针：

1. **dump 分片文件**（合并前拷出来），逐字节跟服务器对应区间比对
   → 立刻看出「分片内部就错了」，排除了合并阶段
2. **打印 planner 事件流**（`take_pending` / `split_largest` /
   `mark_inflight` / `mark_finished`）→ 看到同一个 chunk id 被
   `mark_inflight` 了两次
3. **统计 `download_chunk` 的调用次数**→ `{0:1, 1:1, 2:2, ...}`，
   重复的 id 就是嫌疑

写单元测试模拟并发比读代码快：monkeypatch `download_chunk` 数调用
次数，`concurrent[chunk.id] > 1` 就是重叠。

### 修法：拆出来的新分片由**取到它的那个** worker 独占

新分片要进 `_pending`（尾段靠切新分片把并发拉满，这是规格 §1.2 的
核心，不进队列尾段并发会掉到 1）。但**调用方不能直接用
`split.chunk`**——改成从队列里取：

```python
chunk = planner.take_pending()      # 互斥（popleft），独占
```

顺带修掉的：`take_pending()` 原来遇到在途分片直接 `continue`，
那个 id 从队列里**消失**了 → 那一段区间永远没人下载 → 合并出来
是段零填充空洞。改成跳过但保留。

### 教训：「并发度高」不等于「吞吐高」

修之前那个尾段并发度指标是虚的——两个 worker 抢同一个分片，服务端
看到两条连接，真实吞吐只有一条。

实测对比（同一台机器，5 次取中位）：

| 指标 | 修之前 | 修之后 |
|---|---|---|
| 尾段并发度 | 0.732 | 0.766 |
| 下载耗时 | 12.74s | 12.57s |
| 差分测试比值 | 3.81 倍 | 1.89 倍 |

比值从 3.81 掉到 1.89，是因为「旧行为」那一档也变好了（分片不再
被丢弃）。门槛是 1.5，还有余量。**修 bug 之后指标变差，先确认指标
本身是不是虚的。**

### 教训：测「字节数对不对」要用非周期数据

早期用 `bytes(range(256)) * N` 当测试数据——周期 256 字节。后果：
「每段都返回文件开头」和「正确的 Range 响应」产生**同样的字节
序列**，测试假绿。

改成 SHA-256 派生的非周期数据才测出真问题。同理，用 `find()` 定位
错位位置时，周期数据会匹配到**任意**位置，得到的偏移全是假的。

## 安装体积：辅助程序共享 GUI 的 Python runtime

**问题**：.app 有 162MB。三个辅助程序（`sdm-cli` / `sdmd-daemon` /
`native-host`）各带一份完整的 Python runtime，46 + 45 + 40 = 131MB。

**做法**：辅助程序的 `_internal/` 换成指向 `../../Frameworks` 的
**相对**软链，四个程序共用 GUI 那一份 runtime。

**必须用相对路径**：.app 会被拷进 `/Applications`、塞进 DMG、换机器，
绝对路径一换地方就断。

**结果**：162MB → 98MB。三个辅助程序 131MB → 15MB。

**验证**（打包后实测，不是推算）：

| 程序 | 结果 |
|---|---|
| `sdm` | 能跑，正确报「未知子命令 `--version`」 |
| `sdmd`（`SDM_DAEMON=1`） | 能跑，正常打印「监听中: .../sdmd.sock」 |
| `sdmd-native-host` | 能跑，喂 ping 帧回 `{"ok": true, "pong": true}` |

**共享的前提是 GUI 的 runtime 覆盖 helper 需要的一切。** 三个 helper 的
`base_library.zip` 都是 155 个条目，跟 `Frameworks/base_library.zip`
完全一致（缺 0 个）。`_internal` 的顶层条目只有
`base_library.zip` / `libcrypto.3.dylib` / `libssl.3.dylib` / `Python` /
`Python.framework` / `python3.11`，`Frameworks` 里除了
`Python.framework` 全都有——而 PyInstaller 6 实际用
`libpython3.11.dylib`，不用 `Python.framework`，所以三个程序都能跑。

**这个前提会失效。** 以后有人给 CLI 加了个 GUI 用不到的依赖，软链
就会在**运行时**才炸（`ModuleNotFoundError` / dlopen 失败）。
`_verify_shared_runtime()` 在打包阶段逐文件比对，缺文件直接让构建
失败——把运行时故障提前成构建失败。

## 内存：pywebview 的回调表只增不减

**症状**：常驻几天后内存涨上去。

**根因**（pywebview 6.2.1，`webview/window.py:449-450`）：

```python
unique_id = uuid1().hex
self._callbacks[unique_id] = callback
```

每次 `evaluate_js` 都往 `window._callbacks` 塞一条。**同步路径
（不带 callback）永远不会删它**——只有 `util.py:318` 的
`pywebviewAsyncCallback`（异步 promise 回调回来时）才会 `del`。

实测代价：`_callbacks` 字典 246,000 条 = 26.3MB，**每条 112 字节**
（32 字符的 uuid 十六进制串 + dict 条目），永不回收。

推送循环 0.7 秒一轮 = 123,429 次/天 = **13.8MB/天**；前端 1.5 秒
轮询一次任务列表也走同一条路（`util.js_bridge_call` 内部也调
`evaluate_js`），一天又是 5 万多条。合计**约 20MB/天**。

**修法**：推送走 `run_js`（同一条 cocoa 通路，但不碰 `_callbacks`，
也没有返回值——推送本来就不需要返回值）。前端轮询那条在
pywebview 内部，改不了，所以推送循环里顺手调
`_prune_pywebview_callbacks()`：**只删 value 为 None 的**（同步路径
的特征），异步 promise 的回调存的是真函数，一根手指都不碰。

**验证**：用真实 pywebview `Window` 类跑，不是模拟——

| 场景 | `_callbacks` 条数 |
|---|---|
| 5 万次 `evaluate_js` | 50,000（只增不减） |
| 5 万次 `run_js` | 0 |

**没有复现出「两天 1GB」。** 同一台机器上跑满 4 天的实例，
`vmmap` physical footprint 稳定在 186.3 → 186.9MB（34 分钟采样，
约 25MB/天），`leaks` 只报 19 处 / 2,656 字节的传统泄漏。按
20MB/天算，两天涨 40MB，**不是 1GB 量级**。

所以这个泄漏是真的、该修，但它**不是 1GB 那个数字的解释**。
要么那个观察来自更早的版本，要么量的是别的东西。下次要复现得
先问清楚：哪个进程、用什么工具量的、当时在不在下载。

## v2.2.6：多任务并发时的连接预算

**症状**：一个任务的时候速度正常，同时开三个任务反而更慢，服务器
开始返回 429，三个任务一起失败。

**根因**：`TaskQueue` 这个类**以前是死代码**——引擎压根不读它。每个
任务自己拿满 `parallelism_cap`（默认 32）条连接。三个任务就是 96 条
连接，五个任务 160 条。服务器看到这种连接风暴开始限流，然后每个任务
都因为限流而失败。**任务越多越下不动。**

### 两个机制，不是一个

**份额（软上限）**：`TaskQueue.available_slots()` 告诉引擎「这个任务
现在能分到几个连接」。n 个任务一起跑，每个分到 `cap // n`；一个任务
独占时还是拿满 `cap`（速度不打折）。份额是动态的——任务开始和结束都
要重算。

**硬池（硬上限）**：`ConnectionBudget` 让所有任务从**同一个**连接池
拿名额。全局上限就是 `parallelism_cap`，不会因为任务变多而线性膨胀。

**为什么需要两个。** 份额解决「分得公平」，硬池解决「份额切换的那
一瞬间」。第一个任务独占时已经开了 32 条连接，第二个任务进来后它的
份额降到 16——但**已经在传的连接砍不断**（砍了就白下了）。没有硬池
的话，这一瞬间总连接数会冲到 32 + 16 = 48。硬池保证**同时在传的连接
数**永远不超过 `cap`。

### 份额下限 4 条

9 个任务抢 32 条时按比例分只有 3 条多——再挤一点某个任务就分到 0 条，
它会完全卡死。所以每个任务**至少 4 条**（上限仍然是 `cap`）。抢过头的
那部分由硬池裁掉。

### 错误回退与冷却

遇到 429 / 5xx / timeout / 网络错误时：

1. 立即把连接数减半（至少留 1 条——降到 0 就永远卡住了）。
2. 进入 5 秒冷却期，期间 `_ramp_connections` 不放开连接。

**之前只涨不跌。** 连接数只往上加，从不收回——服务器已经在报错了还
继续加连接，只会让它更糟。

### 变的和没变的

- 变的：`DownloadEngine` 现在真的用 `TaskQueue` 了；`DownloadFlow` 多
  了一个 `budget` 参数；`ConnectionGovernor` 的 maximum 改成任务自己
  想要的（不是当前份额，否则份额缩水后涨不回去）。
- 没变的：单个任务的下载行为、协议、IPC、i18n 键名、Swift 版的分段
  策略。`TaskQueue` 的份额算法本来就是照 Swift 版写的，只是以前没接上。

### 验证

`tests/test_shared_budget.py`（28 个用例）覆盖份额分配、硬池上限、
预算归还、错误回退、冷却期。当时用一个脚本把实现改坏一遍，看测试会不会红
——**7 处改坏全部被抓住**。

## v2.2.6：Windows 上的命令行

**症状**：Windows 上装完之后，命令行用不了。

三个根因，逐个修的：

### 1. `.cmd` shim 在中文路径下写不出来

`%LOCALAPPDATA%` 里带用户名——中文用户名（`C:\Users\张三\...`）在中文
Windows 上很常见。shim 用 ASCII 编码写绝对路径会直接抛
`UnicodeEncodeError`，**整个 CLI 安装失败**，用户在 PATH 上根本没有
`sdm`。

**改用相对路径**（`%~dp0..\runtime\sdm\sdm.exe`）：`%~dp0` 是 shim 所在
目录（以 `\` 结尾），后面接相对路径，全程纯 ASCII，跟用户名无关。

**cmd 读 `.cmd` 按系统 ANSI 代码页**，里面塞非 ASCII 会被拆成乱码——
所以 shim 的内容必须是纯 ASCII，相对路径正好满足。

### 2. GUI 启动会杀掉正在跑的 daemon

原来的逻辑是每次启动都 `schtasks /Delete` 再重建。Delete 会**杀掉正在
跑的 daemon**——正在下载的文件被打断，用户得手动重试。GUI 每次启动
都这么干一次的话，开一次 GUI 断一次下载。

**改成幂等注册**：先查现有任务的 XML，看它是不是在跑我们要的那个
daemon exe。是就只 `/Run` 不重建。

**比的是完整路径，不是文件名。** 只比文件名的话，旧安装目录里同名的
`sdmd.exe` 会被当成「已经注册」——计划任务还指着那个早就被删掉的路径，
daemon 永远起不来。

### 3. PATH 写失败会连累 daemon 注册

`winreg` 是标准库但只在 Windows 上有。接住 `ImportError` 之后发现更深
一层的问题：原来 PATH 写失败时直接 `return`，**后面的 daemon 计划任务
注册根本不执行**。PATH 没配上只是命令行要手敲全路径，daemon 注册跟它
无关——两个都废了。

### 命令行的任务要在 GUI 里看得见

**原来 CLI 只连 daemon，daemon 有自己的引擎，GUI 也有自己的引擎。**
两个进程、两份任务表。命令行加的任务进了 daemon，GUI 的列表里**根本
看不到**——用户会以为命令没生效，然后再加一遍。

**现在 GUI 自己托管一个 IPC 端点**（`sdm/gui/ipc_host.py`），接的是
GUI 那个引擎。CLI 优先连它：连上了，命令行加的任务直接进 GUI 的引擎，
界面立刻可见。GUI 没跑的时候退回 daemon，命令照样能加任务。

端点跟 daemon 的**不是同一个**：

| | GUI 端点 | daemon 端点 | 扩展 dispatch |
|---|---|---|---|
| Unix | `sdm-gui.sock` | `sdmd.sock` | — |
| Windows | TCP 7957 | TCP 7956 | TCP 7955 |

7955 是给浏览器扩展用的回环 HTTP 服务（有 CORS 头、要配对 token），
协议完全不一样，别混。

**GUI 端点绑不上不能挡启动。** 端口被占、socket 路径太长、权限不够
——这些都不该让用户开不了窗口。CLI 会自动退回 daemon，功能不丢。

**请求要丢到引擎的事件循环上跑**（`run_coroutine_threadsafe`）。引擎的
方法有一半是协程，在别的循环里 await 会直接坏掉。

### 验证

`tests/test_windows_cli.py`（13 个用例）守住 shim 的纯 ASCII、计划任务
的幂等、端点优先级与回退。`tests/test_gui_ipc_endpoint.py`（8 个用例）
起真的 socket、真的客户端、真的引擎，验证「CLI 加的任务在 GUI 的
引擎里查得到」。

> **macOS 上这些路径大多不执行**，所以测试用 monkeypatch 强制走
> Windows 分支。CI 的 Windows runner 是最终裁判。

## v2.2.6：仪表盘改成首页

**原来**：仪表盘在侧栏「其它」分组里，应用的启动视图是下载列表。

**现在**：仪表盘是默认视图（`State.view = "dashboard"`），侧栏里排在
所有分组之前（「首页」组），并且**首页能直接添加下载任务**。

### 为什么首页要能直接加任务

用户打开下载管理器，八成的场景是「我要下一个东西」。让他先看到一份
空荡荡的下载列表、再去工具栏找「添加 URL」按钮，是多绕的一段路。

快速添加区**只有一个 URL 字段**——分类、目录、请求头、代理这些在
「添加任务」对话框里。首页要的是「贴个链接就走」。

### 统计卡能点

统计的意义是「看完之后去做点什么」。点「正在下载」就该看到那些任务，
点「今日完成」就该看到历史。不能点的统计卡只是一张图片。

分类条形图和「最近完成」的条目同理。从首页点进历史时**要高亮刚点的
那一行**——用户从首页点进来，眼睛找的是刚才点的那一行，不高亮的话得
在几十条历史里翻。

### 快速添加区的 DOM 是复用的

用户打了一半的链接，界面因为别的原因重画一次（统计刷新、切页面回来），
输入框里的字不能丢。所以整个页面共用一个 DOM 节点，render 时摘下来
再挂回去。

### 验证

`tests/test_dashboard_js.mjs`（10 个用例）跑在 Node 上——app.js 是浏览器
脚本，pytest 跑不了。假 DOM 里跑的是**真实现**（从 app.js 源码里抠出
被测函数），不是 mock。

> **假 DOM 必须模拟 `appendChild` 的「移动」语义。** 真实 DOM 里
> `appendChild` 是移动节点（旧的父亲里就没它了），不是复制。快速添加区
> 在「有数据」和「空态」之间换来换去，用的就是同一个 DOM 节点——假
> DOM 不模拟这个的话，节点会同时挂在两个父亲下，测试就测不出真实行为。

> **跨 realm 的对象不能直接 `deepEqual`。** 被测代码在 vm 里跑，它造的
> `{}` 的原型是 vm 那个 realm 的 `Object.prototype`，跟测试 realm 的不是
> 同一个——strict 版的 `deepEqual` 会因为原型不同而判不等，尽管结构
> 一模一样。

## 教训：分片文件句柄没关，测试报 ResourceWarning

`-W error` 跑测试时冒出 `ResourceWarning: unclosed file`。根因是
`DownloadFlow._run_once` 的 `finally` 里只写了会话文件，**分片文件的
句柄没人关**。

Windows 上不关就删不掉（`PermissionError`），macOS/Linux 上也是泄露
fd——进程退出前都不释放。`FileAssembler` 缓存句柄是为了同一分片的后续
写入不用反复 open，但**任务结束时必须显式关**。

顺带修的还有 `HistoryStore` 的 SQLite 连接：`DownloadEngine.aclose()`
现在会关它。

> **测试报 ResourceWarning 不一定是测试的问题。** 这次是实现真的漏了
> 清理。`-W error` 把警告变成错误之后才暴露出来——平时它就只是一行
> 没人看的警告。

## 教训：只在 macOS 上跑过的测试，Windows 上必炸

GUI IPC 那个测试文件，本地全绿就推了。CI 的 Windows job 红了 6 个，
全在 `test_gui_ipc_endpoint.py`。前后修了三轮才干净，每一轮都是
新问题：

**第一轮：`/tmp` 写死。** Windows 上没有这个目录，`tempfile` 建目录直接
`FileNotFoundError`。改用 `tempfile.gettempdir()`，量一下长度，太长再退
到 `/tmp`（Unix）或盘符根目录（Windows）。

**第二轮：`socket.AF_UNIX` 不存在。** 这个常量是 Python 3.13 才加到
Windows 的，3.11/3.12 根本没有。之前有个用例把 `is_windows` 强制成
False，然后真的去建 AF_UNIX socket——必炸。

**第三轮：我自己补的用例又犯了同样的错。** 加了个「绑失败不抛异常」的
用例，为了造一个 bind 失败，又把 `is_windows` 改成 False。改法是直接
把 `SocketServer` 换成会抛 OSError 的假实现，测的正是 `GUIIPCServer`
吞不吞这个异常本身。

**三个教训：**

1. **平台差异要用能力判断，不是靠改个开关。** 两个平台走的是不同传输
   （Unix 是 unix socket，Windows 是 TCP 回环）。测试里用一个抽象
   （`_Endpoint`）盖住差异，两边各走各的真实代码路径。把 Windows 硬拗成
   unix 分支，测出来的就是个假的东西——那个分支在 Windows 上根本走不到。

2. **「造一个失败的场景」在不同平台上机制不同。** Unix 上是「路径指向
   不存在的目录」，Windows 上是「端口已被占用」。硬造就得写两套。改成
   直接注入失败更稳，测的也更准。

3. **CI 抓到的失败值得逐个看。** 每次都以为是最后一个问题，实际后面还
   藏着下一个。Windows job 连续三轮红，每轮都只暴露一个——因为前面的
   失败把后面的测试挡在后面了（`ERROR at setup` 会中断夹具）。

> **顺带修了一个真 bug**：`paths.gui_socket_path()` 少了 `is_windows()`
> 判断，而 Windows 上根本没有 `os.getuid()`。配置目录路径长过 100 字节
> 时会走到那一行，直接 AttributeError。`socket_path()` 本来就有这个判断，
> 是漏了。

> **查 CI 日志别用 `gh run view --job`。** 同名的 job（`Test (Python
> 3.11)` 在三个 OS 上各有一个）返回的是同一份日志——我读了半天，看到
> 的「898 passed」其实是 macOS 的。正确做法是
> `gh api --allow-escape-sequences repos/<owner>/<repo>/actions/jobs/<id>/logs`，
> 用 job id 直接取。

## 连接爬坡：从「每条 +1」改成翻倍（v2.2.7）

现象：下载的时候详情面板里分片一块块亮起来，但**总有一块停在「排队中」
好一会儿**，往往还是别的分片都下完一批了才轮上。

### 量出来的事实

写了个探针盯两个时刻：分片被 worker 领走的时间、分片真的开始传的时间。
8 MB 文件、默认参数（32 线程）：

```
分片 31  领走 0.07s  开传 3.11s  等 3.04s
分片 30  领走 0.07s  开传 3.01s  等 2.94s
分片 29  领走 0.07s  开传 2.91s  等 2.84s
```

**35 个分片在 0.07 秒内全部被领走**——因为领分片不占连接名额（这是对的，
名额限制的是「同时在传的连接」而不是「分好片的数量」）。然后它们排队进场，
等待时间**严格按 0.1 秒递开**：3.04 / 2.94 / 2.84……

那个 0.1 秒就是爬坡间隔。原来 `_ramp_connections` 每 100 毫秒只放一条连接，
从 `initial_connections`（默认 2）爬到 32 要 **3 秒**。这 3 秒里那些分片
`bytes_done` 是 0，界面按规则显示「排队中」。

用户设的就是 32 线程。等 3 秒才用上自己设的数，观感上就是卡住了。

### 改动

之前每 100 毫秒 +1，现在每 100 毫秒翻倍：

```python
self._governor.set_limit(min(effective_max, self._governor.limit * 2))
```

2 → 4 → 8 → 16 → 32 是 0.4 秒，128 条也只要 0.6 秒。

**为什么不干脆一步开满。** 一上来就 32 条是连接风暴：服务器看到同一秒里
32 个新连接，容易直接限流。爬坡的价值在「前 100 毫秒只要 2 条」，让服务器
认得出这不是攻击。翻倍保留了这个克制，只去掉了后面的台阶。

**为什么不靠「加得慢」保护服务器。** 真出问题有错误冷却兜底：429 / 5xx /
timeout 立刻把连接数减半、停 5 秒不加。那才是对付异常服务器的机制，爬坡
只负责冷启动那一下。

### 顺带确认的事

- **任务队列的交接是好的**：3 个任务、并发上限 1，量出来「上一个完成 →
  下一个开始」是 0 毫秒。另外写了个不变式探针，持续检查「队列非空且活跃数
  没到上限」——1/2/3 个并发名额、3~6 个任务，违反次数都是 0。
  一开始怀疑是这里，因为 `_active_count()` 靠 `task.done()` 判断、而
  `_finish_task` 在任务自己的 `finally` 里调用，看着像会数错。实测不会：
  `self.live.pop(task_id)` 在 `_finish_task` 之前。
- **`set_slot_limit` 只降不升**是故意的：份额涨回来时靠爬坡重新涨上去。
  改成翻倍之后这段恢复时间从 3 秒降到 0.4 秒，问题消失，不用改这个设计。

### 测试

`tests/test_scheduler_handoff.py`：

- 任务队列交接（3 条）
- 爬坡半秒内要开到大半（修复前只到 6 条，红）
- 一开始仍然克制（≤ 8 条）
- 不越过任务份额
- 卡住时不加连接
- 冷却期内不加连接

改坏 5 处，全部被抓：退回 +1、一步开满、去掉进度门槛、去掉冷却门槛、
忽略份额上限。

### 没动的

- `initial_connections`（默认 2）没改。前 100 毫秒只要 2 条连接是刻意的。
- 分片领取仍然不占名额。「已分好片」和「正在传」是两件事，混起来的话
  连接数限制会变成「能开几个分片」，长尾反而更糟。

## CI 上的两个坑（v2.2.7 发版时踩到）

### 1. CI 装的 ruff 是「最新版」，不是 requirements 里钉的那个

`ci-python.yml` 里是 `pip install pytest ruff pyinstaller` —— **没钉版本**。
所以 CI 那份 ruff（0.13+）比 `requirements-dev.txt` 里钉的范围新，会报
本地跑不出来的规则。

这次撞的是 **RUF059**（解包出来的变量没用）：本地 0.12.12 说「All checks
passed」，CI 直接红在 `tests/test_scheduler_handoff.py:122`。

**教训：lint「绿」只有在版本对齐时才算数。** 推之前用两个版本各跑一遍：
仓库钉的那个版本 + 最新版。本地同时装两份：

```bash
python3.11 -m venv /tmp/rufflatest && /tmp/rufflatest/bin/pip -q install ruff
/tmp/rufflatest/bin/ruff check sdm tests scripts
```

顺手值得做但这次没做：把 workflow 里的 `ruff` 钉到跟 `requirements-dev.txt`
一致，否则这条坑会一直踩。

### 2. 扩展的 manifest 版本要跟着 version.py 走

`test_extension_manifest_versions_match` 会把四个扩展的 `manifest.json`
版本跟 `version.py` 对齐。改版本号时**五个地方**都要改：

- `pymain/sdm/version.py`（`__version__` + `BUILD_NUMBER`）
- `pymain/pyproject.toml`
- `Extensions/{Chrome,Edge,Firefox,Safari}/manifest.json`

用脚本批量改 json 会把格式重排（`["a"]` 变成多行数组），diff 立刻变成
几十行噪声。**只改那一行**——用定点替换，别 `json.dump` 整份写回去。

### 3. `test_chunk_layout_exceeds_target` 是台敏感的

这条（`chunks > CONNECTIONS`）在这个仓库里是个**绝对阈值**，同文件里其他
用例早就改成差分比较了，就它还留着绝对值。

v2.2.7 第一次跑 CI 时它红了（chunks 正好 8，要求 > 8），本地跑 4 次全绿；
同一份代码重新推一次就过了。**它本身是 flaky 的**，跟我改的爬坡没有确定
关系——我甚至把它改成「一步开满」在本地跑，它照样绿。

真要治的话，把它改成跟同文件其他用例一样的差分比较（跟
`legacy_cap=True` 那一档比）。这次没动，因为那要先确认差分比较在这种
快服务器下分母稳不稳，属于另一件事。

### 4. 爬坡改快之后，用「固定时长」等着的用例会提前下完

`test_windows_semantics.py` 里两条取消用例是这么写的：起一个 4MB、
每块 0.02 秒的服务器，**睡 0.35 秒**，然后断言盘上有 `.sdm.partial-*`
文件，再取消、断言分片被清干净。

爬坡改成翻倍之后，0.35 秒里连接已经开到 16 条，4MB 下完了，分片被
正常清理掉——第 195 行「没产生分片，测不到删除路径」当场红。**这不是
用例本身写错，是它的时间假设被改动了。**

改法：把服务器配成 32MB / 每块 0.05 秒，保证 0.35 秒时它还在下。
判据是「我要在下载中途取消」，不是「4MB 应该还没下完」。

**这类用例的通用规矩**：凡是靠 `await asyncio.sleep(固定值)` 制造
「事情还在进行中」的用例，都是拿机器速度当契约。测性能的地方没办法
（那就用差分比较），测状态的地方要把时间窗口做成「不可能提前完成」，
而不是「我猜它还没完成」。


## 分片预切 + 删掉两条「跟旧行为比」的断言（v2.2.8）

### 1. 领到活之后，队列空了就预切一份

v2.2.7 把爬坡改成翻倍之后，连接几乎同时开工、同时收工。分片数的增长
以前完全靠「worker 抢不到活才去切」——大家同时收工的时候，整段下载
里一次都没人切，分片数停在连接数上，长尾那套机制没机会发生。CI 抓到
过一次（`chunks` 正好 8，要求 > 8）。

改成：拿过分片之后，如果 `pending_count() == 0` 且还没下完，就顺手切
一份。

**记账不能省。** 第一次实现时漏了告诉 assembler 新的分片长度，合并时
直接报「分片 0 的长度不对：应为 16777216 字节，盘上是 2097152 字节」。
切分的目标很可能就是自己手上这块（`take_pending` 不标在途），所以
`set_chunk_length` / `shrink_chunk` 必须跟原来那段一样照走。

### 2. 删掉两条差分断言，理由是它们量的是机器不是机制

`test_tail_speed.py` 里原来有两条「跟旧行为比」的用例：

- 尾段连接数比旧行为多至少 2 条
- 尾段时间加权平均并发比旧行为高 1.5 倍

同一个实现、同一台机器、相隔几分钟，尾段连接数 **12 vs 7（差 5）**，
再跑一遍 **10 vs 9（差 1）**。「旧行为」那一侧的基线自己在漂：负载高
的时候它手上还留着好几条连接，负载低的时候就剩一两条。差 5 和差 1
跟长尾有没有治没有关系。

时间加权并发更糟：同一份代码本机 **3.96 倍**、CI 的 Windows runner 上
**1.38 倍**。慢机器上分母被拉高，比值必塌。这条第一次红在 CI 时我
一度以为是爬坡改坏的，做了对照实验（把爬坡临时改成一步开满，本地
照样过）才确认跟改动无关。

**留下的三条盯的是机制本身，不跟谁比、也不掐表：**

1. 分片数能突破连接数（能不能切）
2. 没有 worker 在活没干完时提前退出（切完有没有人接）
3. worker 拆不动的时候是等，不是下班（接不到会不会走人）

### 3. 一条 CI 才暴露的 lint 差异

`ci-python.yml` 装的是最新版 ruff（没钉版本），比 `requirements-dev.txt`
里的 `>=0.12,<0.13` 新，会报本地跑不出来的规则（这次是 RUF059）。推之前
两个版本各跑一遍。

### 5. Windows 上两个「看着像玄学」的 bug（v2.2.9）

**打开所在目录跳到「我的文档」。** 写的是 `["explorer", f"/select,{target}"]`。
explorer 的 `/select,` 后面按空格截断：路径里有空格就解析失败，**不报错**，
直接打开默认目录。正解是整体带引号 `f'/select,"{target}"'`，分隔符也要
换成反斜杠（`Path` 在字符串里可能留着 `/`）。

文件已经不在时退回它所在的目录，别返回 False——点了什么都没发生是最差的。

**托盘图标过一会儿消失。** Explorer 重启（崩溃、更新、手动重启资源管理器）
会把任务栏上所有第三方图标清掉，进程还在跑、pystray 也以为自己挂着。
判据不用轮询图标在不在（那要 Shell_NotifyIcon，还有副作用），查
`Shell_TrayWnd` 的窗口句柄就够：Explorer 一重启这个句柄就变。变了就把
`icon.visible` 置 False 再置 True（= NIM_DELETE + NIM_ADD），图标就回来了。

守卫不能少：句柄没变时**什么都别做**，否则每 5 秒抖一下图标。



## Windows 的命令行工具从来没装上过（v2.3.0）

不是没写，是**死代码**。`ensure_installed()` 的第一句是

```python
resources = bundle_resources()
if resources is None:
    return result          # ← Windows 永远走到这里
```

`bundle_resources()` 只认得 macOS `.app` 的 `Contents/Resources`：它靠
`sys.executable` 往上两级再拼 `Resources`。Windows 的 onefile 里没有这么个
目录，`sys._MEIPASS` 才是解包处，所以它返回 `None`，平台判断写在它后面
就永远轮不到——shim、PATH、daemon 计划任务、原生消息宿主一个都没执行，
**而且一句错误都不报**：用户看到的现象只是「终端里没有 sdm 这个命令」。

测试为什么没抓到：所有用例都直接调 `_ensure_windows()`，绕开了入口函数。
现在有一条用例从 `ensure_installed()` 进去，并且把 `bundle_resources` 钉成
`None`（Windows 的真实样子）。

## 升级不换文件（v2.3.0）

`_extract_zip_once()` 的标记文件里以前只写一个 `ok`：解过一次就永远跳过。
于是 GUI 换成新 exe 之后，`%LOCALAPPDATA%\...\runtime` 里的 CLI 和 daemon
还是上一版——用户升级完发现命令行行为没变，谁也想不到是这里。

现在标记里存 zip 的**大小 + mtime**（重新打包才会变），指纹变了就整目录
换掉。重新解之前会先 `schtasks /End` 停掉正在跑的 daemon：它的 exe 是锁住
的，不停就删不掉、也覆盖不了，最后留下一半新一半旧的目录，计划任务拉起来
的还是那个旧 exe。

## PATH 写完要广播（v2.3.0）

注册表写完，**已经运行的进程和新开的终端都看不到新 PATH**，除非有人广播
`WM_SETTINGCHANGE`。没有这一步，用户装完打开终端敲 `sdm` 得到「不是内部或
外部命令」，只有注销重登才好——那个体验跟「没装」没有区别。现在写完就广播
（`SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment")`）。

另外 PATH 比较做了归一化（尾部分隔符、引号、正斜杠、大小写），否则「已经
在里面了」永远判不出来，每次启动都往里追加一条，PATH 越滚越长。

## 双击 exe 开出第二个窗口（v2.3.2）

### 现象

Windows 上程序已经开着，再双击 exe：任务栏多一个窗口，托盘多一个同名图标。
两个进程各有一份引擎和任务表，加的下载在哪个窗口里看到不确定，下载可能跑两遍，
关掉一个另一个还在。

### 根因

GUI 启动时没有单实例判断。第二次启动就是完整的第二套 GUI。

### 改法

`gui/single_instance.py`：锁文件 `config_dir()/gui.lock`，写两行——进程号和
进程启动时间。**只看进程号不够**：Windows 回收号码很快，一个被杀掉的进程留下
的锁，过一会儿就指向一个碰巧活着的无关进程，第二个 GUI 会以「已经有一个了」
为由自己不开窗口，用户看到「双击没反应」。

第二个进程抢不到锁时，走 GUI 自己的 IPC 端点（`GUI_CLI_PORT_WINDOWS` = 7957）
发 `showWindow`，请已经跑着的那个把窗口叫到前面来，然后退出。
`showWindow` 只给 GUI 控制用，不进面向命令行的 `ALL_METHODS` 白名单。

**叫不醒也要能打开。** 主人还活着但界面卡死（webview 线程死了）时，第二个进程
既叫不醒它、又不能接管锁，程序就彻底打不开了——只有去任务管理器结束进程。
所以叫了没人应答就强制接管，代价是可能短暂出现两个图标。

**URL scheme 要先交地址再叫窗口。** 浏览器唤起时命令行带着下载地址，这个进程
可能是被链接唤起的。先叫窗口的话那个窗口里没有任务，用户以为链接白点了。
地址交不出去也不算「已转交」，不能就此退出。

### 托盘图标：只盯句柄不够

原来的看门狗只比 `Shell_TrayWnd` 的句柄。Explorer 好好地跑着、图标却被系统
回收（Win11 把它塞进折叠区）时句柄不变，看门狗永远发现不了——这正是用户报的
那种。现在每一拍用 `Shell_NotifyIconGetRect` 问一次图标在不在。

**问不出来（None）时不动手。** 「问不了」和「不在」是两回事，混起来会让图标
每五秒闪一次。**uID 必须传 0**：pystray 拼 `NOTIFYICONDATAW` 时传的是
`hID=id(self)`，而字段叫 `uID`，ctypes 把陌生关键字当普通属性收下，真正的字段
保持默认 0——按 `id()` 查永远查不到。

### 验证

- 978 通过、0 失败、4 跳过
- 反向验证 19/19 全抓（单实例 14 条、托盘看门狗 5 条）
- 真机（192.168.1.32）装 v2.3.2 之后的双击、托盘、Explorer 重启未验

## 2026-11-26 · 变异测试移出测试流程

**变异测试（把实现改坏，看测试会不会红）从流程里移出，两个脚本全部删除：**

- `pymain/scripts/mutation_check.py`
- `pymain/scripts/mutation_single_instance.py`

**为什么移出**：维护成本高，实际收益有限。

成本是实打实的：脚本靠**按字面片段替换**源码来「改坏」实现——源码里那一行
改了字、挪了位置、重构了一次，脚本就找不到片段了，得跟着改一遍。改一次源码
要改两处，量具自己在慢慢腐化。还原逻辑还得单独写进 `finally`，一旦漏了，
改坏的代码就留在仓库里。

收益有限：它证明的是**「测试不是摆设」**，不是**「需求被覆盖」**。断言会红
只说明断言没写空；需求本身有没有测到，它答不了。

**留下的**：`pymain/tests/` 下的 pytest 一条没动，CI 也照旧跑。真正的覆盖
来自那些用例——每个行为一条断言，直接对着实现写，不需要先把源码改坏一遍
才知道断言有没有写空。

## 2026-12-19 · 引擎重做：单文件直写（SSD 保护）、自适应退避、六个缺陷

### 1. 落盘模型：每分片一文件 + 收尾合并 → 单文件共享直写

**旧模型的写放大是 3 倍。** 实测（32 MB 文件）：分片写 1.00×，收尾合并
还要读 1.00× 写 1.00×，合计磁盘 I/O 是文件大小的 **3.00 倍**。4 GB 的
大文件光是「下载完合并一下」就要白写 4 GB 到 SSD 上——SSD 的 TBW 有限，
这部分是无谓的磨损。

**新模型**：所有分片写进目标文件旁边的同一个预分配数据文件
`.<目标名>.sdm-part`（点开头、隐藏，与目标同目录——`os.replace`
不能跨卷），按**绝对偏移**写。收尾只做一次 `os.replace` 改名，不复制
任何字节。实测同文件：

| | 写 | 读 | 合计 |
|---|---|---|---|
| 旧模型 | 2.00× | 1.00× | 3.00× |
| 新模型 | 1.00× | 0.00× | 1.00× |

安全性的来源从「每片独立文件互不干扰」换成三条：

- 分片区间不重叠，按绝对偏移写；
- `append_limited` 按 `[chunk.start, chunk.start + 本分片长度)` **截断
  超出的字节**——写多了也盖不到邻居；
- 收尾前核对记账写入量 == 区间长度。

**续传真相从「分片文件大小」迁到会话文件。** 会话里每片记已落盘字节数
（`bytes_done`），靠「**先 fsync 数据文件，再写会话文件**」保证会话里的
数只会比盘上少，不会多。会话版本升到 2，多存一份数据文件的
`part_identity`（inode, dev）用来配对——文件被换掉了（比如用户手动改过）
就丢掉会话从头下。

动态拆分在新模型里**不能截断文件**（会毁邻居数据）：改成把记账长度
改小，并把 `_chunk_written` / `_chunk_durable` 压到新区间长度；与写分片
共用同一把 per-chunk 锁，不会一边写一边改边界。

旧模型遗留的 `partial_path`、`adopt_legacy_partial`、`merging_path`、
`PARTIAL_INFIX` 仅作识别/清理用，不再参与写入。

### 2. 自适应退避（代替固定 5 秒冷却）

**固定 5 秒会跟服务器故障周期对齐。** 对照实验（102 次正式实验之一）：
周期 5 秒的限流下，「减半 + 固定 5 秒」把完成时间从 11.70 秒拖到 55.14
秒（4.7 倍）；关掉退避的对照组虽然 429 更多，却快得多。

**新规则**（`DownloadFlow._on_transient_error`）：

- 连续错误越多冷却越长：1s → 2s → 4s → 8s → 16s，封顶 30 秒；
- 冷却时长加最多 25% 的随机抖动（避免所有分片同时解冻再撞一次）；
- 尊重服务器的 `Retry-After`（取 max）；
- 减半**按 1 秒时间窗口聚合**：32 个连接同时 429 只会减半一次，不会
  32→16→8→…→1；连接数 ≤ 2 时不再减半；
- 稳定 30 秒（有进度进来）则错误计数归零。

### 3. 六个缺陷（都有带 D 编号的回归测试，在 `tests/test_engine_defects.py`）

- **D1 暂停白占份额**：`TaskQueue.update_state()` 从来没有调用方。`pause()`
  现在同步 `update_state(task_id, "paused")` 并 `_rebalance_slots()`；重算时
  跳过 `live.paused` 的任务。以前暂停后要等 `_run_task` 的 finally 才把份额
  让出来，期间别的任务按 16 条被压着跑。
- **D2 改线程上限不重算份额**：`set_max_threads()` 末尾加
  `_rebalance_slots()`。以前调小后要等当前一批分片下完才降。
- **D12 `move_task` 未知 position**：`else` 分支以前是 `append`——传错值
  静默放到队尾。现在未知 position 直接返回，不动队列。
- **D5 `max_concurrent_tasks` 是死设置**：`bridge.bootstrap()` 和
  `save_settings()` 都没推给引擎。两处补 `_apply_engine_setting(
  "set_max_concurrent_tasks", ...)`。设置项现在真的改并发任务数了。
- **D6 `DynamicPlanner.restore()` 不校验会话布局**：会话文件是磁盘上的
  JSON，可能损坏或被改过。现在校验：id 不重复、`start < end`、
  `end <= content_length`、按 start 排序后从 0 首尾相接铺满、`bytes_done`
  在区间内。不合法抛 `InvalidSessionLayout`，`_prepare_planner` 捕获取消
  会话、从头重新下载。以前越界/重叠的布局会产出「大小正常、内容全错」。
- **D3 FIFO 名额池**：`ConnectionBudget` 和 `ConnectionGovernor` 以前各自
  实现「计数器 + 唤醒全部等待者」，醒来重抢、没有顺序。现在共用新的
  `sdm/engine/slot_pool.py`（`SlotPool`）：`release()` 直接把名额交给队首
  并先加 `used` 再 `set_result`；等待者取消时出队；若名额已交割则
  `release()` 还回去；`set_cap()` 调大按数量依次唤醒队首。

### 4. 顺带修掉

- `_collect_relink_samples` 还在用旧的 `adopt_legacy_partial` 按分片文件
  取样；改成按绝对偏移读共享数据文件，样本长度取会话里的 `bytes_done`。
- `_discard_partials` 补删共享数据文件；`summary.destination` 为空名时
  `part_path` 会 `ValueError`（`Path(".")`），加空名守卫。
- 测试里对「下载目录不许有辅助文件」的断言改成「不许有**可见的**辅助
  文件」——数据文件是点开头的隐藏文件。`_downloaded_regions` 这类按分片
  文件大小算进度的辅助函数改为读会话里的 `bytes_done`。

### 5. 测试与验证

- 全量：`pytest tests -q` 1002 条收集、3 条跳过，其余通过（exit 0）；`ruff check` 全过。
- 新增：`tests/test_write_amplification.py`（4 条）、
  `tests/test_engine_defects.py`（D1/D2/D12/D5/D6/D3/D4 共 14 条）。
- 改写的旧契约测试：`test_download_integrity`、`test_work_dir`、
  `test_chunk_elapsed`、`test_engine_e2e`、`test_concurrency`、
  `test_relink`、`test_resume_continuity`、`test_risk_acceptance`、
  `test_windows_semantics`。

### 6. 实验兼容开关（阶段 6）

默认开新行为，两个开关用来复现 v2.3.2 的实验数字：

- `fair_waiters=False`（`DownloadFlow` / `DownloadEngine` / `ConnectionBudget` /
  `ConnectionGovernor` / `SlotPool(fifo=False)`）：退回「释放时唤醒全部
  等待者重新抢」。
- `backoff_policy="fixed5"`（`DownloadFlow` / `DownloadEngine`）：退回
  「每次错误减半 + 固定 5 秒冷却、无抖动、无窗口聚合」。

### 7. 会话文件节流（最小间隔）与 SSD 保护设置项

- `_write_session` 加了**最小间隔 5 秒**：进度在变但没到间隔就先攒着；
  **布局变化（分片集合变了）立刻写**，不受间隔限制。
- `Settings.ssd_protection`（默认 `True`，键 `sdm.ssd_protection`）：
  关掉后每个 2 秒 tick 都写会话文件（退回旧行为）。`bridge` 的
  `bootstrap()` / `save_settings()` 都推到引擎；引擎
  `set_ssd_protection()` 会同步改已经在跑的任务。
- 设置页「默认」卡片加了开关；中英翻译键 `settingsSsdProtection` /
  `settingsSsdProtectionHint`。
- 新增 `tests/test_session_throttle.py`（4 条）与
  `tests/test_ssd_protection_settings.py`（6 条）。

### 8. 界面：退避冷却可见

- `TaskSummary.cooldown_remaining` 在 `snapshot()` 里从 flow 的
  `_error_backoff_until` 算出来，`to_dict` 带出去，bridge 的推送指纹
  也包含它（开始 / 结束冷却都会推一帧）。
- `app.js`：下载中且 `cooldown_remaining > 0` 时，状态徽标和速度格
  显示「冷却中」（i18n `stateCooldown`，中英都有）。

### 9. 已知未做 / 兼容性

- **升级后进行中的下载会从头重下**：旧分片文件不再采用（会漏在下载目录
  的隐藏文件也会被新的 `_prepare_planner` 当残留），只有带有共享数据文件
  身份字段的 v2 会话才续传。这是有意的升级代价。
- 设置页还没有「写放大」的展示（`bytes_written_total` 已经记在
  `FileAssembler`，界面没接）。
- 旧的 `tests/test_relink.py` 等不再依赖分片文件；`work_dir.adopt_legacy_partial`
  与 `merging_path` 仍留在代码里仅用于识别/清理遗留。

## 2026-12-19 · 自动更新

- 新增 `sdm/updater.py`：
  - `check_for_update(current, channel, ignore_ssl)` 拉
    `api.github.com/repos/Mofan2020/SuperDownloadManager/releases`，
    跳过 draft；`channel="stable"` 跳过 pre-release，`channel="pre"`
    连预发布一起看；按平台挑 `SuperDownloadManager-macOS.zip` /
    `-Windows.zip`，缺平台包的发布不选。
  - `download_update()` 流式下载并核对同名 `.sha256` 资产；
    **缺校验文件直接拒绝**，核对不上的包删掉并报 `UpdateError`。
  - `apply_update()`：macOS 用 `ditto -x -k` 解压（保留签名记录），
    把旧 `.app` 改名成 `.old` 再换新包，失败回滚；启动新实例放在
    `sh -c "sleep 2; open -n …"` 里延迟执行——旧进程还握着单实例锁，
    立刻拉起的新实例会被自己当成第二个实例退出。Windows 写一个
    `.bat`（每 2 秒试一次 `copy`，等旧 exe 的文件锁放开，成功后
    `start` 新 exe 并自删），以 `DETACHED_PROCESS | CREATE_NO_WINDOW`
    拉起。
- 两个开关都读设置页现有项：`update_channel`（`stable` / `pre`）与
  `network_ignore_ssl`（`httpx.Client(verify=not ignore_ssl)`）。
- bridge：`check_for_update()`（同步）、`start_update()`（后台线程 +
  `get_update_state()` 轮询 `stage/progress/error`）、`on_quit` 回调
  由 `main.py` 注入（macOS 走 `macos_status.run_on_main_thread`，
  销毁窗口必须回主线程）。
- 界面：「关于」卡片里加了检查更新 / 下载并安装按钮、进度与更新说明
  （状态存在 `State.update`，设置页重画不会把进度抹掉）；启动后自动
  查一次，有新版就弹 toast 并在卡片里显示。
- 测试：`tests/test_updater.py`（MockTransport 拦网络；版本比较、
  通道过滤、sha256 校验、macOS 换包、Windows 脚本、bridge 接线）。
- 已知未做：更新包只做 sha256 校验（不验签名）；Windows 的 `.bat`
  替换流程没有在真机跑过。

## v2.5 · 前后端分离、SwiftUI 客户端、油猴脚本（2026-12-30）

### 结构

- 后端 `sdmd` = 引擎 + `ServiceBridge`（`gui/bridge.py` 的 `GuiBridge` 子类，事件出口改 `EventHub`）+ `APIHTTPServer`（127.0.0.1:7958）+ 旧 IPC 端点 + dispatch 7955 + `ClipboardMonitor`。完整契约见 `docs/api-contract.md` §7。
- Windows GUI（`gui/main.py`）：只起窗口、托盘、目录对话框；引擎调用经 `gui/remote_bridge.py` 的 `RemoteBridge` → HTTP；SSE 事件转 `sdmEvent(kind, payload)`，主窗口不再带引擎。`single_instance.py` 的 `ask_running_to_show` → `request_show_window`、`hand_over_url` → `add_url`。
- Windows 皮肤：`assets/windows.css`，`index.html` 按平台加 `platform-windows` 类。所有规则限定在该类下，去渐变、去 `backdrop-filter`、实色表面 + 1px 边框、圆角收到 4–8px；macOS 的液态玻璃不动。Windows 用 `visible` 类也存在的时候注意流体玻璃类只对非 Windows 生效。
- macOS 客户端：`macos/`（XcodeGen，`project.yml`），target `SDM`，macOS 15+，Swift 5。`APIClient.swift`（token 读同一份 `api.token`；`URLSession.bytes(for:)` 读 SSE；`connectionProxyDictionary = [:]` 绕过系统代理）→ `AppModel`（轮询 1.5s + SSE 事件；快照首帧）→ SwiftUI 视图（概览、任务列表/详情、添加、历史、schema 驱动设置、浏览器接管/油猴、剪贴板独立 Window、MenuBarExtra、独立窗口关掉不退出）。图标沿用 `pymain/resources/AppIcon.icns`。构建：`xcodegen generate` + `xcodebuild -project SDM.xcodeproj -scheme SDM build`。
- 剪贴板候选：后端只保存候选并广播；主窗口不再弹对话框。Windows 预创建隐藏 `clipboard.html` 窗口由 `ClipboardWindowController` 显示；macOS 用独立 `Window(id: "clipboard")`。
- 油猴脚本 `Extensions/userscript/sdm-capture.user.js`：链接悬停按钮、下载链接点击接管（Alt 放行，失败回退浏览器导航）、fetch/XHR 附件响应嗅探、`GM_registerMenuCommand` 设置 token / 端口 / 开关 / 测试连接；经 `GM_xmlhttpRequest` 打 127.0.0.1:7955 `/add`。`get_userscript_info` / `save_userscript` 把 `__SDM_PAIR_TOKEN__` 换成当前配对 token。

### 已修

- `bootstrap()` 幂等（`_bootstrapped`）：daemon、`main.py` 的 `on_loaded`、页面 `boot()` 多次调用不再重复推设置；`main.py` 不再推 `onBootstrap`（页面自己 `api().bootstrap()` 取）。
- 终态通知从 `get_tasks()` 副作用移到 `_push_loop` 的 `_notify_terminal`（SSE-only 客户端不漏通知），并发 `task_terminal` 事件。
- SSE 新连接首帧 `snapshot`（app/tasks/settings/global_speed/clipboard_candidate/update_state）。
- `_set_update_state(stage="restarting")` 时发 `restarting` 事件。
- 扩展 `sniffer.js`（四份保持字节一致）：`closest("a[href]")`/`video,audio`、`download` 属性、URL 用 `URL().pathname` 匹配；按钮挂 `documentElement`（body 有 transform 时 fixed 会相对 body 定位）；右侧放不下翻左侧并夹视口；240ms 隐藏宽限 + 按钮 mouseenter 取消隐藏；scroll/resize 跟随。
- Windows 托盘驻留（两个独立故障）：① Win11 默认把新图标收进溢出区 → `win32_tray.promote_notification_icon` 写 `HKCU\Control Panel\NotifyIconSettings\<子键>\IsPromoted=1`（按 `ExecutablePath` 或 `InitialTooltip` 匹配），`TrayController._schedule_promote` 定时重试；② 登录时任务栏晚起导致装图标失败 → `_wanted` 保留，看门狗在 `notification_area_ready()` 为真时重装。另：菜单勾选状态每次现读 `get_settings()`；`update_menu` 加锁且状态行没变不刷新；托盘回调走 `RemoteBridge.call_with_timeout(3s)`。`pywebview` winforms 的 closing 事件返回 `False` 能取消关闭（`winforms.py:400-403` 已核对）。
- CLI 重写（859 行）：APIClient、24 个子命令、`--json`/非 TTY 自动 JSON、`--wait` 进度、`doctor/watch/status/settings/history`、ID 前缀解析；`console.py` 在 Windows 额外 `SetConsoleOutputCP(65001)`。
- 打包/发布流程：`build.py --mac` 走 XcodeGen + `xcodebuild` 打 SwiftUI 应用；Python helper 仍由 PyInstaller 打成 onedir，`sdmd` 的 `_internal` 作为共享 runtime（CLI 与 native host 的 `_internal` 是指向 `../sdmd-daemon/_internal` 的相对软链，装包前用 `_verify_helper_runtime` 校验文件清单与 base_library.zip 模块集合）；helper 放进 `Contents/Resources/{sdmd-daemon,sdm-cli,native-host}`，安装脚本、sdef、全部扩展（含 userscript）一起放进 Resources。release workflow 的 macOS job 增加 `brew install xcodegen`；`CFBundleIconFile` 用 `AppIcon.icns`。Swift App 启动后调用 `ensure_bundle_installed`，由后端在 `bundle_resources()` 认出 helper 布局（`Contents/Resources/sdmd-daemon/sdmd` 的上两级），安装 CLI 软链、LaunchAgent 与 native host。Swift app 的 AppleScript 字典走 `AppleScriptSupport.swift` 的 NSAppleEventManager 四个命令（add download / pause all / resume all / get download list），Info.plist 带 `OSAScriptingDefinition` 与 `NSAppleScriptEnabled`。

### 验证

- `pytest tests -o addopts="" -q`：1046 passed, 3 skipped；`ruff check sdm tests scripts`（0.12.12）通过；8 个 `.mjs` 套件全 PASS。
- 实测：单独起 daemon 后 `/api/health`、`sdm ping/status/doctor/settings`、`test_api_server.py` 端到端通过；Swift `APIClient` 探针（同源码编译）对真实后端跑通 health / get_settings / schema / get_tasks / create_task / dashboard / translations / get_userscript_info(token 注入) / SSE 首帧 snapshot；`AppModel` 探针跑通 start / saveSetting / refreshBrowserCapture / addTask / loadTaskDetail / cancel / remove / refreshHistory（settings 30、schema 8、translations 390、userscript 脚本含 token）；`xcodebuild` Debug 构建 `SDM` 成功。
- 打包验证：`build.py --mac` 真跑通过（48s，Swift app + 三个 helper，共享 runtime 校验通过，`codesign --verify --deep --strict` 通过）；从打包后的 app 里直接起 `sdmd-daemon/sdmd` 与 `sdm-cli/sdm ping/version` 跑通（临时端口 17960）。`build.py` 的 DMG 输出测试时写到临时 HOME，没有留在仓库。
- 未验证：Windows 真机的托盘提升、关窗驻留、pywebview 窗口启动与扁平皮肤；油猴脚本在真实 Tampermonkey 里的交互；SwiftUI 界面的实际点击（只做了编译、APIClient/AppModel 探针与打包）；Swift AppleScript 事件处理器未用 osascript 实发测试；`ensure_bundle_installed` 未在真打包版里调用（会写 LaunchAgent 与 /usr/local/bin）。

## v2.5.1 · SwiftUI 客户端补全、Dock 显示修复（2026-12-30）

### 改动

- macOS 侧边栏补齐 7 个分类、各状态与分类任务计数、计划任务与历史入口；任务状态过滤拆开 `downloading` 与 `queued`，新增按分类过滤、任务搜索与排序（默认/名称/进度/大小/速度）。分类与状态图标、卡片材质、胶囊标签统一由 `Theme.swift` 提供。
- 新增计划任务页（列表、新建、删除、相对时间）与站点规则设置页（主机名必填，Referer/UA/Cookie/Basic 用户名与密码，密码走钥匙串，单条删除与全部清除带确认）。设置左侧导航固定 9 项：通用/下载默认值/网络/分类/站点规则/浏览器接管/启动/日志/关于；通用等分区从 `get_settings_schema` 渲染并过滤 `platforms` 不含 `macos` 的项（如 `toolbar_show_labels`）；分类页按 F143 只读列出 7 类扩展名，并带自动分类总开关。
- 设置 schema 的标签与提示固定读 `zh-Hans`：`ServiceBridge.get_translations(locale="")` 支持覆盖语言（留空沿用设置语言），Swift 端调用时传 `zh-Hans`，避免系统语言英文时中文界面里混入英文标签。
- Dock 图标隐藏：`SDMAppDelegate` 监听 `NSWindow.didBecomeKey/willClose` 与 `.sdmDockVisibilitySettingChanged`（AppModel 在 `hide_dock_when_window_closed` 改变时发通知），按是否存在可见普通窗口在 `.regular` 与 `.accessory` 之间切换；延迟 0.15 秒处理，避免关窗瞬间 Dock 闪动；`showMainWindow()` 恢复 `.regular`。只统计 `level == .normal`、能成为 key、非 sheet、非 nonactivating 面板的窗口。
- 菜单栏与命令：状态区显示活动任务数与实时速度，新增计划任务、设置、在访达中显示下载目录、关于、快捷键 ⌘0/⌘N/⌘,、⌘Q；主菜单新增「前往」（⌘1–⌘5）与刷新（⌘R）。
- 界面重排：概览快速添加 + 4 张统计卡 + 活跃任务 + 最近完成 + 分类统计；任务行与详情卡片；添加下载与剪贴板窗口（表单校验、目录恢复默认、成功提示 0.8 秒后关闭）。
- 版本 2.5.1（`version.py`、`pyproject.toml`、四个扩展 manifest），`BUILD_NUMBER=18`。

### 验证

- `xcodebuild` Debug `BUILD SUCCEEDED`；offline 探针（同源码编译 `AppModel`）验证站点规则增查删清、计划任务增查删、`hide_dock_when_window_closed` 保存后模型与通知联动；`NSHostingView` 离屏截图核对概览、设置通用/分类/站点规则/浏览器接管、计划任务页渲染与中文字段（离屏截图不反映系统侧栏选中高亮与材质，不代表真机视觉已验证）。
- 新增 `tests/test_api_server.py::test_translations_locale_override` 覆盖 `get_translations` 语言覆盖与 schema 分区。
- 未验证：真机窗口关闭后 Dock 隐藏与菜单栏唤回（需要实际点击验证）；计划任务到点触发在 Swift 界面的刷新表现；Windows 侧未改动。

## v2.5.2 · 可编辑分类、更新进度、线程详情、油猴令牌与语言提示（2026-12-31）

### 分类持久化与判定

- 新增 `sdm/category_store.py`：分类存 `config_dir()/categories.json`（`paths.categories_path()`）。默认七个内置分类（`video/music/pictures/archives/documents/software/other`），用户可改内置分类的名称、目标文件夹与扩展名，可新增自定义分类（id 为 `custom-<8 位十六进制>`，插入在 `other` 之前），可删除任意分类（`other` 是未匹配文件的兜底分类，拒绝删除），可一键恢复默认。校验：名称/文件夹非空、文件夹长度与非法字符（`/\:*?"<>|`、`.`、`..`）、扩展名格式与跨分类冲突（同一扩展名只能属于一个分类）；写盘走临时文件 + `replace`。
- `sdm/engine/categories.py` 改为读取当前生效的分类定义，缓存按 `categories.json` 的路径、mtime、大小、inode 与 store 的写盘版本号失效。`DownloadCategory.folder_name` 动态取分类定义里的文件夹名（未配置时回退默认 `Video` 等）。`resolve_category_ref` 同时接受分类 id 与扩展名；自定义分类返回带 `.value` / `.folder_name` 的 `DynamicCategory`。`category_from_url` 未命中时回退到 `other`（若被删则取列表首个分类）。
- `download_engine._resolve_category_id` 改用 `resolve_category_id`（接受自定义分类 id，仍忽略 `auto`/空）；`ipc/dispatcher.py` 的分类目录解析改用 `resolve_category_ref`。`gui/bridge.py` 的 `_resolve_category`、`get_default_dir` 同步支持自定义分类；`_bootstrap_snapshot["categories"]` 返回当前生效的 id 列表。
- HTTP API 新增 `get_categories / save_category / delete_category / restore_default_categories`（`API_METHODS` 78 个），成功写操作广播 `categories_updated` 事件。相关说明见 `docs/api-contract.md` §7.2–7.4。
- macOS：`Models.swift` 新增 `CategoryDef`；`AppModel.categories` + `refreshCategories()/saveCategory/deleteCategory/restoreDefaultCategories`；`SidebarItem` 的分类改为 `.category(String)` 关联值，侧边栏、「分类统计」卡片、添加下载与剪贴板分类选择器、任务详情分类名全部按当前分类列表渲染。设置 → 分类页重写为可编辑列表：显示内置/自定义标签、编辑表单（名称、文件夹、扩展名）、添加、单项删除（带确认，`other` 禁用删除）、恢复默认（带确认）；错误（如扩展名冲突）显示在页首与编辑表单内。

### 更新进度与重启反馈

- 后端 `_set_update_state` 每次变更都广播 `update_state` 事件（完整状态对象），进入 `restarting` 时仍额外发一次 `restarting`。
- Swift `AboutSettingsView` 重写更新区：`downloading` 显示线性进度条与百分比，`installing`/`restarting` 显示阶段说明与加载指示，错误显示原因并可重试；点击更新走 `AppModel.startUpdate()`，立即进入「正在检查更新」并在授权失败时提示。收到 `restarting` 后延迟约 1.6 秒调用 `NSApp.terminate(nil)`，由 updater 拉起新实例。
- 进度数值是 0–100（后端 `round(min(percent, 100.0), 1)`），Swift 旧代码按 0–1 判断与渲染，导致进度条不出现；已统一按 0–100 展示。
- Windows `app.js` 的更新卡片在 `downloading`/`installing` 时新增 6px 进度条，保留百分比文字与 500ms 轮询。

### 语言切换提示

- `settingsLanguageHint` 改为“更改后需要重启应用生效。”/“Restart the app to apply this change.”；新增 `settingsLanguageRestart` 中英文案。
- Swift 设置页在保存 `locale` 后显示 toast，并根据启动时的语言与当前设置差异在页面顶部显示持久提示条「语言设置已保存 / 重启应用后生效。」；切回原语言后提示自动消失。
- Windows 设置页的 `locale` 下拉改为调用 `save_settings` 持久化并 `alert` 提示重新启动，不再当场替换翻译目录。

### 油猴脚本配对令牌

- 脚本顶部增加「用户配置」区块：`const SDM_PAIR_TOKEN = "__SDM_PAIR_TOKEN__";` 与 `const SDM_PORT = 7955;`，并写明两种填写方式（改脚本顶部或油猴菜单「设置 SDM 配对令牌」）。`get_userscript_info` / `save_userscript` 导出时照旧替换带引号的占位符。
- 关键修复：原脚本里 `INJECTED_TOKEN` 与哨兵 `LOOKUP_PLACEHOLDER` 同为带引号的 `"__SDM_PAIR_TOKEN__"`，导出注入会把两处一起换成同一个 token，`INJECTED_TOKEN !== LOOKUP_PLACEHOLDER` 永远为假，注入的令牌被判为无效。哨兵改为拼接字符串 `"__SDM_" + "PAIR_TOKEN__"`，不被替换；`validInjectedToken()` 恢复生效。
- `sendToSdm` 改用 `ensureToken()`：没配对时点击下载会直接弹出令牌输入框，输入后立刻继续提交；取消则提示从菜单或脚本顶部填写。油猴脚本版本 1.0.1。
- macOS「浏览器接管」页与脚本头部说明已同步，写明 SDM_PAIR_TOKEN 位置。

### 任务详情线程信息

- Swift `TaskChunk` 增加 `start/end/elapsedSeconds/idleSeconds` 解析（`optionalDouble`）、状态（已完成/下载中/排队中）、卡住判定（下载中且 `idle_seconds > 15`）、平均速率（`bytes_done / elapsed_seconds`）与字节范围。
- `TaskDetailView` 重写分片卡片为「线程详情」：去掉 64 个上限，渲染全部分片，表格式显示块号、状态（卡住标红）、进度条与「已下载 / 分片大小」、耗时、速率，行内 `.help` 显示分片编号、字节范围与状态。
- `AppModel.pollOnce` 在选中任务时以 `quiet: true` 刷新 `get_task_detail`，下载过程中分片明细每 1.5 秒更新且不闪烁加载指示；手动刷新按钮保留。

### 验证

- 后端：新增 `tests/test_custom_categories.py`（8 条：默认分类、内置修改与缓存失效、扩展名冲突、自定义分类判定、删除/恢复、校验、bridge 往返与事件、油猴令牌注入）与 `tests/test_updater.py::test_update_progress_emits_state_and_restarting_events`。`pytest -q` 全量退出码 0（新增 9 条包含在内）；`ruff check .` 在 0.12.12 与 0.17.8 下均通过；8 个 `pymain/tests/*.mjs` 脚本全部退出码 0。
- Swift：`xcodebuild` Debug `BUILD SUCCEEDED`。`AppModel` 探针连接真实 daemon（17962）：内置 `video` 改名「影片」/文件夹 `Movies`、新增自定义分类（`custom-…`，文件夹 `Ebooks`）、扩展名冲突拒绝、`other` 删除被拒、删除自定义分类后剩 7 项、恢复默认后回到「视频 / Video」。用本机支持 Range 的 HTTP 服务按自定义分类创建下载任务，落盘目录含 `Ebooks`，`get_task_detail` 返回 46 个分片，Swift `TaskChunk` 解析出 `elapsed_seconds=0.29`、平均速率与完成状态。
- 未验证：真机点击「下载并安装更新」到自动重启的完整链路（会替换应用并退出，无法在测试环境实际触发）；真机语言切换后重启的实际界面语言（Swift 客户端界面文案目前固定中文）；Windows 真实界面（本机为 macOS）；真实 Tampermonkey 中在 127.0.0.1 页面的注入行为。

## v2.5.3 · 动态分片最小可拆粒度按 max_chunks 计算（2027-01-01）

### 根因

`DynamicPlanner._min_split_size()` 用 `remaining_total // self.target` 当最小可拆大小，`split_largest()` 要求 `remaining >= 2 × min_split`。分片数涨到连接数（默认 32）且各片大小接近平均时，每片剩余量约为 `remaining_total / 32`，恰好小于 `2 × remaining_total / 32`，`split_largest()` 从此永远返回 `None`。先下完的 worker 拆不出新活，只能空等慢连接（例如 TLS 握手或 TTFB 较慢的连接）上的分片；进度条整段停住，线程详情里除了已完成的分片之外只剩 0 字节的分片，界面按 `bytes_done > 0` 判断就把它们全显示成「排队中」。

24 MiB / 32 线程 / `max_chunks=128` 时最清楚：32 片各 768 KiB，旧 `min_split = 24 MiB // 32 = 768 KiB`，每片都满足 `768 KiB < 2 × 768 KiB`，32 片之后一片都拆不动。

### 改动

- `range_planner._min_split_size()` 的除数从 `self.target` 改成 `self.strategy.max_chunks`，与「目标分片数不是硬上限」一致；硬地板 64KB 与 `min_chunk_size` 夹取不变。
- `download_flow._prepare_planner()` 在 `use_range=False`（单流回退）时用 `replace(self.strategy, max_chunks=1)` 构造规划器。单流只能有一片，否则拆片后每个请求都收到完整文件，长度校验报「服务器无视了 Range」。
- `get_task_detail` 的每个分片新增 `state`（`completed` / `downloading` / `queued`）；`_notify_chunk_progress` 按规划器的 inflight 集合与 `Chunk.complete` 给出真实状态，Swift `TaskChunk.statusText/statusKind` 与 Windows `app.js` 的 `chunkStatusKind` 优先使用它，旧后端没有该字段时仍按 `bytes_done` 回退。
- 版本 2.5.3（`version.py`、`pyproject.toml`、四个扩展 manifest、`macos/project.yml`），`BUILD_NUMBER=20`。

### 验证

- 新增 `tests/test_engine_spec.py::test_min_split_size_scales_with_max_chunks_not_target`：24 MiB / target=32 / max_chunks=128，拆到 32 片后 `split_largest()` 仍能切出第 33 片；旧实现返回 `None`。
- 新增 `tests/test_chunk_elapsed.py::test_chunk_state_marks_inflight_zero_byte_chunk_as_downloading`：`mark_inflight` 后 0 字节即报 `downloading`，`queued` 与 `completed` 转换正确。
- 确定性复现（本地 HTTP 服务器，24 MiB，32 连接，前 20 条连接延迟 2.2 秒发响应头）：修复前总耗时 9.42 秒、首次字节后最长停滞 2.06 秒，停滞点线程为 13 完成 / 19 个 0 字节（`chunks=32`）；修复后总耗时 7.28 秒，分片数 89，尾段仍有 1.48 秒等待 19 条慢连接剩余小片。GitHub Release 24 MiB 实测：修复前（安装的 v2.5.2）8.3 MiB 处停 3.18 秒（12 完成 / 20 个 0 字节，`chunks=32`）；修复后源码 daemon 8.33 秒完成，首字节后无 ≥0.5 秒停滞，`chunks` 从 33 涨到 91，快照中 32 个分片为 `downloading`（含 29 个 0 字节分片）、1 个 `queued`。
- `pytest tests -q` 全量退出码 0（3 skipped）；`ruff check .` 在 0.12.12 与 0.17.8 下全过；8 个 `tests/*.mjs` 全过；`xcodebuild` Debug `BUILD SUCCEEDED`。
- 未验证：真机 GUI 中该版本的线程详情状态与整段下载观感；Windows 真实界面（本机为 macOS）。

## v2.5.4 · 自动更新安装收尾与重启（2027-01-01）

### 根因

自动更新下载完成、替换应用包之后，后端调用 `_quit_after_update()`：`ServiceBridge` 没有 `on_quit` 回调，于是立刻 `os._exit(0)`。`restarting` 事件已经塞进 SSE 队列但还没发出去，进程就没了；macOS Swift 客户端只在事件回调里安排退出，因此旧窗口一直停在「正在安装更新」。`apply_update()` 紧接着立刻 `shutil.rmtree(backup)`，把旧 GUI 与旧后端正在运行的 `.app.old` 删掉；旧窗口没有退出路径，`sleep 2; open -n` 即便拉起新实例，也只留下旧窗口继续显示旧状态。新后端由 LaunchAgent 从替换后的路径拉起，但没有任何机制会关掉旧 GUI。

### 改动

- `updater.apply_update()` macOS：替换前校验更新包 `CFBundleIdentifier`、`CFBundleShortVersionString`（传了 `version` 时）与目标目录可写权限；替换完成后不再立即删除 `.old`，而是把退出看门狗脚本写到临时工作目录并派生。看门狗等旧 GUI 进程（`_macos_gui_pids()` 在替换前按 `Contents/MacOS` 路径采集，等不到时兜底按目标路径匹配）与旧后端 PID 退出，必要时 `TERM` 旧 GUI；随后删除 `.old`，等待 1 秒再 `open -n` 新应用，并把结果写到 `result_path`，最后清理工作目录。看门狗作为独立会话进程运行，不随旧后端退出而死。
- `GuiBridge._run_update()` 传 `wait_pid=os.getpid()`、`result_path=config_dir()/update-result.txt`、`version=info.version`。`_quit_after_update()` 在没有进程内 `on_quit` 回调时等待 `RESTART_EXIT_DELAY`（默认 2.5 秒）再 `os._exit(0)`，给 SSE 事件与客户端退出留时间；有回调的进程内路径保持原样。
- Swift `AppModel`：把安排退出的逻辑抽成 `scheduleRestartIfNeeded()`；SSE 的 `restarting` 与轮询 `get_update_state` 都走这里。轮询在更新阶段（`checking` / `downloading` / `installing` / `restarting`）即使离开设置页也继续查更新状态，作为 SSE 丢失时的兜底；退出安排只触发一次。
- Windows：`_windows_update_target()` 先找正在运行的 `SuperDownloadManager.exe`，再读 URL scheme 注册表里的命令路径，不再拿后端 `sdmd.exe` 的 `sys.executable` 当替换目标；找不到界面程序时直接报错要求手动替换。
- 版本 2.5.4（`version.py`、`pyproject.toml`、四个扩展 manifest、`macos/project.yml`），`BUILD_NUMBER=21`。

### 验证

- 新增 `tests/test_updater.py::test_macos_relaunch_waits_for_gui_and_backend_before_cleanup`：真实执行看门狗脚本，两个占位进程（GUI 0.4 秒、后端 0.9 秒）退出前 `update-result.txt` 不出现、`.old` 仍在；退出后结果为 `status=success version=2.5.4`，`.old` 与临时工作目录都已清理。
- 新增 `test_macos_update_rejects_wrong_version_before_replacing`、`test_quit_after_update_waits_before_exit_when_no_callback`、`test_windows_scheme_command_parses_quoted_exe`，并扩展 `test_start_update_runs_in_background_and_quits` 断言透传 `wait_pid`、`result_path` 与 `version`。
- `pytest tests -q` 全量退出码 0；`ruff check .` 在 0.12.12 下通过；`xcodebuild` Debug `BUILD SUCCEEDED`。
- 未验证：真机打包版点击「下载并安装更新」到旧窗口退出、新版本自动打开的完整链路（会替换 `/Applications` 下的应用，本机没有实跑）；Windows 真机。旧版 v2.5.3 及更早版本内置的仍是旧更新器，升级到 v2.5.4 需要手动下载安装一次，之后的应用内更新才走新逻辑。

## v2.6.0 · 移除浏览器扩展接管、油猴脚本自动更新与点击修复（2027-01-02）

### 根因

油猴脚本的点击拦截用 `resolveTarget(event.target)` 找目标，而它先
`closest("video,audio")` 再 `closest("a[href]")`。任何 `<video>` /
`<audio>` 元素上的点击（播放、暂停、拖进度条、点击原生控件）都被判成
可下载目标，脚本在捕获阶段 `preventDefault()` + `stopImmediatePropagation()`
把点击拿去做下载，视频反而放不出来。悬停按钮本来就该是媒体元素的手动
入口，点击拦截只该作用于文件链接。

附件嗅探同样把 `video/`、`audio/` 的响应按长度阈值当附件提示：播放器用
fetch/XHR 拉 HLS/DASH 分片（206 / Content-Range）时每片都会弹
「发现附件响应」，点下去只能拿到一个切片。

### 改动

- 移除浏览器扩展下载接管：删除 `Extensions/{Chrome,Edge,Firefox,Safari}`、
  `Extensions/native-messaging-host/`、`docs/extension-install.md`、
  `sdm/ipc/{browser_capture,extension_store,native_host}.py` 以及对应测试；
  `bootstrap.py` 不再安装原生消息宿主，`build.py` 不再打 `sdmd-native-host`；
  设置页与 macOS 设置页移除扩展列表、扩展目录、扩展管理页入口。
- 新增 `sdm/ipc/pair_token.py`（配对令牌存取与校验，沿用
  `browser_pair_token` 键与存档文件名）与 `sdm/ipc/userscript.py`（脚本定位、
  读取、占位符注入，兼容源码/ macOS .app / Windows onefile）。
- dispatch 服务新增 `GET /userscript.user.js`：无 token 或占位符返回原始脚本
  （不含凭据），带正确 token 返回注入当前 token 的版本，错误 token 返回 401。
- 油猴脚本：`@updateURL` / `@downloadURL` 指向
  `http://127.0.0.1:7955/userscript.user.js?token=__SDM_PAIR_TOKEN__`，
  `@version` 与 `version.py` 对齐；运行开始时把注入的 token 写进 GM 存储，
  自动更新覆盖脚本后不会丢令牌。
- 油猴脚本点击拦截只认 `a[href]`（有 `download` 属性或路径扩展名命中），
  目标位于 `video,audio` 内一律放行；媒体元素保留悬停按钮入口。
  `responseLooksLikeFile` 跳过 206 / Content-Range 与 `.m3u8/.mpd/.ts/.m4s`
  等流媒体路径；`video/`、`audio/` 类型还要求 URL 本身像下载文件。
- 设置页 section id 从 `browser_capture` 改为 `userscript`；i18n 删除 31 个
  `browserCapture*` 键，补 `userscriptToken*` / `userscriptAutoUpdateHint` 等键。
- 版本 2.6.0（`version.py`、`pyproject.toml`、`macos/project.yml`、油猴脚本
  `@version`），`BUILD_NUMBER=22`。

### 验证

- `pytest tests`（933 条，5 skipped）退出码 0；`ruff check .` 通过（0.12.12）；
  8 个 `tests/test_*_js.mjs` 全部退出码 0，新增
  `test_userscript_js.mjs` 用 Node vm 跑真脚本：点视频不拦截、视频内覆盖链接
  不拦截、zip 链接照常派单、206 视频分段不弹提示、附件响应仍弹提示。
- 新增 `tests/test_userscript.py`：令牌生成/镜像/重置、脚本 `@version` 与
  `@updateURL`/`@downloadURL`、注入替换、dispatch 端点（原始/注入/错误 token/
  占位符）、`get_userscript_info` / `save_userscript`、移除的扩展方法不在
  API 白名单与桥接层。
- `xcodebuild -project SDM.xcodeproj -scheme SDM -configuration Debug`：
  `BUILD SUCCEEDED`。
- 未验证：真 Tampermonkey 里自动更新与真实站点的视频播放点击（需要真浏览
  器与真实站点）；Windows 真机界面与打包。
