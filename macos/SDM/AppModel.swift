import AppKit
import Foundation

enum SidebarItem: Hashable {
    case dashboard
    case all
    case downloading
    case queued
    case paused
    case completed
    case failed
    case category(String)
    case history
    case schedule
    case settings

    static let stateItems: [SidebarItem] = [.all, .downloading, .queued, .paused, .completed, .failed]

    var title: String {
        switch self {
        case .dashboard: return "概览"
        case .all: return "全部下载"
        case .downloading: return "正在下载"
        case .queued: return "等待中"
        case .paused: return "已暂停"
        case .completed: return "已完成"
        case .failed: return "已失败"
        case .category: return "分类"
        case .history: return "历史记录"
        case .schedule: return "计划任务"
        case .settings: return "设置"
        }
    }

    var icon: String {
        switch self {
        case .dashboard: return "square.grid.2x2"
        case .all: return "tray.full"
        case .downloading: return "arrow.down.circle"
        case .queued: return "clock"
        case .paused: return "pause.circle"
        case .completed: return "checkmark.circle"
        case .failed: return "exclamationmark.triangle"
        case .category: return "folder"
        case .history: return "clock.arrow.circlepath"
        case .schedule: return "calendar.badge.clock"
        case .settings: return "gearshape"
        }
    }

    /// 分类筛选对应的任务 category 值；非分类项返回 nil。
    var categoryValue: String? {
        if case .category(let id) = self { return id }
        return nil
    }

    var isTaskFilter: Bool {
        switch self {
        case .all, .downloading, .queued, .paused, .completed, .failed:
            return true
        case .category:
            return true
        default:
            return false
        }
    }
}

extension Notification.Name {
    /// 设置页的「关闭所有窗口后隐藏 Dock 图标」发生改变。
    static let sdmDockVisibilitySettingChanged = Notification.Name("sdm.dockVisibilitySettingChanged")
}

@MainActor
final class AppModel: ObservableObject {
    let client: APIClient

    @Published var connected = false
    @Published var backendMessage: String?
    @Published var tasks: [TaskItem] = []
    @Published var summary = StatusSummary()
    @Published var settings: [String: Any] = [:]
    @Published var schema: [[String: Any]] = []
    @Published var translations: [String: String] = [:]
    @Published var dashboard: DashboardStats?
    @Published var history: [HistoryEntry] = []
    @Published var clipboardCandidate: ClipboardCandidate?
    @Published var clipboardOpenTrigger = 0
    @Published var selectedTaskID: String?
    @Published var view: SidebarItem = .dashboard
    @Published var showAddSheet = false
    @Published var toastMessage: String?
    @Published var toastIsError = false
    @Published var updateState: [String: Any] = [:]
    @Published var browserCapture: [String: Any] = [:]
    @Published var userscript: [String: Any] = [:]
    @Published var appVersion = ""
    @Published var taskDetails: [String: TaskDetail] = [:]
    @Published var loadingDetail: String?
    @Published var siteRules: [SiteRuleItem] = []
    @Published var schedules: [ScheduleItem] = []
    @Published var categories: [CategoryDef] = []
    @Published var localeRestartPending = false
    @Published var hideDockWhenClosed = false {
        didSet {
            guard oldValue != hideDockWhenClosed else { return }
            NotificationCenter.default.post(
                name: .sdmDockVisibilitySettingChanged,
                object: nil,
                userInfo: ["hide": hideDockWhenClosed]
            )
        }
    }

    weak var mainWindow: NSWindow?

    private var started = false
    private var pollTask: Task<Void, Never>?
    private var eventTask: Task<Void, Never>?
    private var toastTask: Task<Void, Never>?
    private var pollCounter = 0
    private var startupLocale: String?
    private var updateTerminationScheduled = false

    init(client: APIClient = APIClient()) {
        self.client = client
    }

    // MARK: - 启动与刷新

    func start() async {
        guard !started else { return }
        started = true
        if await client.health() == nil {
            backendMessage = "后台服务未运行，正在启动…"
            let ok = await BackendLauncher.ensureRunning(client: client)
            if !ok {
                backendMessage = "后台服务没有运行，也没有找到可启动的 sdmd。启动后台服务后点「重试」。"
                started = false
                return
            }
        }
        backendMessage = nil
        connected = true
        // 打包版首次启动：让后端的 sdmd 把 CLI 软链、LaunchAgent 和原生宿主装好。
        // 源码运行时后端会返回 not_bundle，这里静默忽略。
        _ = try? await client.call("ensure_bundle_installed")
        await refreshAll()
        startPolling()
        startEvents()
    }

    func reconnect() async {
        pollTask?.cancel()
        eventTask?.cancel()
        connected = false
        started = false
        await start()
    }

    func refreshAll() async {
        if let health = await client.health(), let version = health["version"] as? String {
            appVersion = version
        }
        await refreshTasks()
        await refreshSummary()
        await refreshSettings()
        await loadSchemaIfNeeded()
        await loadTranslationsIfNeeded()
        await refreshDashboard()
        await refreshSiteRules()
        await refreshSchedules()
        await refreshCategories()
        await refreshUpdateState()
    }

    private func startPolling() {
        pollTask?.cancel()
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                await self?.pollOnce()
                try? await Task.sleep(nanoseconds: 1_500_000_000)
            }
        }
    }

    private func pollOnce() async {
        guard connected else { return }
        pollCounter += 1
        await refreshTasks()
        await refreshSummary()
        if pollCounter % 4 == 0 { await refreshSettings() }
        if view == .dashboard { await refreshDashboard() }
        if view == .history { await refreshHistory() }
        if view == .settings || updateStageIsActive { await refreshUpdateState() }
        if let selected = selectedTaskID {
            await loadTaskDetail(selected, quiet: true)
        }
    }

    func refreshTasks() async {
        guard connected else { return }
        do {
            let arr = try await client.array("get_tasks")
            tasks = arr.compactMap { TaskItem(dict: $0) }
        } catch {
            // 轮询失败保持旧数据，事件流会自动重连
        }
    }

    func refreshSummary() async {
        guard connected else { return }
        do {
            let dict = try await client.dict("get_status_summary")
            var next = StatusSummary(dict: dict)
            next.progress = doubleVal(dict["progress"])
            summary = next
        } catch {}
    }

    func refreshSettings() async {
        guard connected else { return }
        do {
            let next = try await client.dict("get_settings")
            settings = next
            syncDockSetting(from: next)
            syncLocaleStartup(from: next)
        } catch {}
    }

    private func syncDockSetting(from dict: [String: Any]) {
        let hide = boolVal(dict["hide_dock_when_window_closed"])
        if hide != hideDockWhenClosed { hideDockWhenClosed = hide }
    }

    private func syncLocaleStartup(from dict: [String: Any]) {
        let current = stringVal(dict["locale"])
        if startupLocale == nil { startupLocale = current }
        localeRestartPending = current != (startupLocale ?? current)
    }

    func loadSchemaIfNeeded() async {
        if !schema.isEmpty { return }
        do {
            let raw = try await client.dict("get_settings_schema")
            schema = (raw["sections"] as? [[String: Any]]) ?? []
        } catch {}
    }

    private func loadTranslationsIfNeeded() async {
        if !translations.isEmpty { return }
        do {
            // Swift 客户端界面固定中文，设置 schema 的文案也统一取简体中文，
            // 避免系统语言是英文时界面里混进一半英文标签。
            let raw = try await client.dict("get_translations", ["zh-Hans"])
            if let map = raw["translations"] as? [String: Any] {
                translations = map.compactMapValues { $0 as? String }
            }
        } catch {}
    }

    func refreshDashboard() async {
        guard connected else { return }
        do {
            let raw = try await client.call("get_dashboard_stats")
            dashboard = DashboardStats.parse(raw)
        } catch {}
    }

    func refreshHistory() async {
        guard connected else { return }
        do {
            let arr = try await client.array("get_history", [500])
            history = arr.compactMap { HistoryEntry(dict: $0) }
        } catch {}
    }

    func refreshSiteRules() async {
        guard connected else { return }
        do {
            let arr = try await client.array("get_site_rules")
            siteRules = arr.compactMap { SiteRuleItem(dict: $0) }
        } catch {}
    }

    @discardableResult
    func addSiteRule(
        host: String,
        referer: String,
        userAgent: String,
        cookies: String,
        user: String,
        password: String
    ) async -> Bool {
        let trimmedHost = host.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !trimmedHost.isEmpty else {
            showToast("主机名不能为空", error: true)
            return false
        }
        let res = await callDict("add_site_rule", [
            trimmedHost, referer, userAgent, cookies, user, password,
        ])
        if !boolVal(res["ok"]) {
            if let err = res["error"] as? String, !err.isEmpty, err != "操作失败" {
                showToast(err, error: true)
            }
            return false
        }
        await refreshSiteRules()
        showToast("已添加 \(trimmedHost) 的站点规则", error: false)
        return true
    }

    func removeSiteRule(_ id: String) async {
        _ = await callDict("remove_site_rule", [id])
        await refreshSiteRules()
    }

    func clearSiteRules() async {
        _ = await callDict("clear_site_rules", [])
        await refreshSiteRules()
    }

    func refreshSchedules() async {
        guard connected else { return }
        do {
            let arr = try await client.array("get_schedules")
            schedules = arr.compactMap { ScheduleItem(dict: $0) }
                .sorted { $0.fireAt < $1.fireAt }
        } catch {}
    }

    @discardableResult
    func addSchedule(url: String, fireAt: Date, note: String) async -> Bool {
        let trimmed = url.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.lowercased().hasPrefix("http://") || trimmed.lowercased().hasPrefix("https://") else {
            showToast("请输入有效的 http(s) 链接", error: true)
            return false
        }
        guard fireAt > Date().addingTimeInterval(-1) else {
            showToast("触发时间必须晚于现在", error: true)
            return false
        }
        let res = await callDict("add_schedule", [trimmed, fireAt.timeIntervalSince1970, note])
        if !boolVal(res["ok"]) {
            if let err = res["error"] as? String, !err.isEmpty, err != "操作失败" {
                showToast(err, error: true)
            }
            return false
        }
        await refreshSchedules()
        showToast("已添加计划任务", error: false)
        return true
    }

    func removeSchedule(_ id: String) async {
        _ = await callDict("remove_schedule", [id])
        await refreshSchedules()
    }

    func refreshCategories() async {
        guard connected else { return }
        do {
            let arr = try await client.array("get_categories")
            let parsed = arr.compactMap { CategoryDef(dict: $0) }
            if !parsed.isEmpty { categories = parsed }
        } catch {}
    }

    func categoryName(_ id: String) -> String {
        if let item = categories.first(where: { $0.id == id }) { return item.name }
        switch id {
        case "video": return "视频"
        case "music": return "音乐"
        case "pictures": return "图片"
        case "archives": return "压缩包"
        case "documents": return "文档"
        case "software": return "软件"
        case "other": return "其他"
        default: return id
        }
    }

    func categoryIconName(_ id: String) -> String {
        switch id {
        case "video": return "film"
        case "music": return "music.note"
        case "pictures": return "photo"
        case "archives": return "archivebox"
        case "documents": return "doc.text"
        case "software": return "shippingbox"
        case "other": return "folder"
        default: return "folder"
        }
    }

    func viewTitle(_ item: SidebarItem) -> String {
        if case .category(let id) = item { return categoryName(id) }
        return item.title
    }

    @discardableResult
    func saveCategory(_ payload: [String: Any]) async -> (Bool, String) {
        let res = await callDict("save_category", [payload])
        if !boolVal(res["ok"]) {
            return (false, stringVal(res["error"] ?? "保存分类失败"))
        }
        if let arr = res["categories"] as? [[String: Any]] {
            let parsed = arr.compactMap { CategoryDef(dict: $0) }
            if !parsed.isEmpty { categories = parsed }
        } else {
            await refreshCategories()
        }
        return (true, "")
    }

    @discardableResult
    func deleteCategory(_ id: String) async -> (Bool, String) {
        let res = await callDict("delete_category", [id])
        if !boolVal(res["ok"]) {
            return (false, stringVal(res["error"] ?? "删除分类失败"))
        }
        if let arr = res["categories"] as? [[String: Any]] {
            let parsed = arr.compactMap { CategoryDef(dict: $0) }
            if !parsed.isEmpty { categories = parsed }
        } else {
            await refreshCategories()
        }
        if view == .category(id) { view = .all }
        return (true, "")
    }

    @discardableResult
    func restoreDefaultCategories() async -> Bool {
        let res = await callDict("restore_default_categories")
        if !boolVal(res["ok"]) {
            return false
        }
        if let arr = res["categories"] as? [[String: Any]] {
            let parsed = arr.compactMap { CategoryDef(dict: $0) }
            if !parsed.isEmpty { categories = parsed }
        } else {
            await refreshCategories()
        }
        return true
    }

    func refreshUpdateState() async {
        guard connected else { return }
        do {
            let dict = try await client.dict("get_update_state")
            if !dict.isEmpty {
                updateState = dict
                scheduleRestartIfNeeded()
            }
        } catch {}
    }

    private var updateStageIsActive: Bool {
        let stage = stringVal(updateState["stage"])
        return stage == "checking" || stage == "downloading"
            || stage == "installing" || stage == "restarting"
    }

    private func scheduleRestartIfNeeded() {
        guard stringVal(updateState["stage"]) == "restarting" else { return }
        if updateTerminationScheduled { return }
        updateTerminationScheduled = true
        showToast("更新已安装，应用即将重启…", error: false)
        // SSE 丢失时靠轮询补上这一步；后端会等几秒再退出，给这里留出退出时间。
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: 1_600_000_000)
            if Task.isCancelled { return }
            _ = self
            NSApp.terminate(nil)
        }
    }

    @discardableResult
    func startUpdate() async -> Bool {
        updateState = [
            "stage": "checking",
            "progress": 0.0,
            "version": stringVal(updateState["version"]),
            "error": NSNull(),
        ]
        let res = await callDict("start_update")
        if !boolVal(res["ok"]) {
            let message = stringVal(res["error"] ?? "无法开始更新")
            if !message.isEmpty { showToast(message, error: true) }
            await refreshUpdateState()
            return false
        }
        return true
    }

    func loadTaskDetail(_ id: String, quiet: Bool = false) async {
        if !quiet { loadingDetail = id }
        defer { if !quiet && loadingDetail == id { loadingDetail = nil } }
        do {
            let raw = try await client.dict("get_task_detail", [id])
            taskDetails[id] = TaskDetail.parse(raw)
        } catch {}
    }

    // MARK: - 事件流

    private func startEvents() {
        eventTask?.cancel()
        eventTask = Task { [weak self] in
            guard let self else { return }
            do {
                for try await (kind, payload) in self.client.events() {
                    if Task.isCancelled { break }
                    self.handleEvent(kind, payload)
                }
            } catch {
                // 事件流断了有轮询兜底；重连由 stream 自己处理
            }
        }
    }

    private func upsert(_ task: TaskItem) {
        if let idx = tasks.firstIndex(where: { $0.id == task.id }) {
            tasks[idx] = task
        } else {
            tasks.append(task)
        }
    }

    func handleEvent(_ kind: String, _ payload: Any) {
        switch kind {
        case "task_updated":
            if let dict = payload as? [String: Any], let task = TaskItem(dict: dict) {
                upsert(task)
            }
        case "task_removed":
            if let dict = payload as? [String: Any], let id = dict["id"] as? String {
                tasks.removeAll { $0.id == id }
            }
        case "global_speed_updated":
            if let dict = payload as? [String: Any] {
                summary.speed = doubleVal(dict["bytes_per_sec"])
                summary.limit = doubleVal(dict["limit_bytes_per_sec"])
                summary.activeCount = intVal(dict["active_count"])
            }
        case "settings_updated":
            Task { await refreshSettings() }
        case "notice":
            if let dict = payload as? [String: Any] {
                showToast(stringVal(dict["message"]), error: stringVal(dict["level"]) == "error")
            }
        case "snapshot":
            if let dict = payload as? [String: Any] { applySnapshot(dict) }
        case "clipboard_candidate":
            if let dict = payload as? [String: Any], let candidate = ClipboardCandidate(dict: dict) {
                clipboardCandidate = candidate
                clipboardOpenTrigger += 1
            }
        case "clipboard_dismissed":
            clipboardCandidate = nil
        case "schedule_fired":
            Task {
                await refreshTasks()
                await refreshSchedules()
            }
        case "task_terminal":
            if view == .dashboard || view == .history {
                Task {
                    await refreshHistory()
                    await refreshDashboard()
                }
            }
        case "update_state":
            if let dict = payload as? [String: Any] {
                updateState = dict
            }
        case "categories_updated":
            if let arr = payload as? [[String: Any]] {
                let parsed = arr.compactMap { CategoryDef(dict: $0) }
                if !parsed.isEmpty { categories = parsed }
            } else {
                Task { await refreshCategories() }
            }
        case "restarting":
            updateState = ["stage": "restarting", "progress": 100.0, "version": updateState["version"] ?? NSNull(), "error": NSNull()]
            scheduleRestartIfNeeded()
        default:
            break
        }
    }

    private func applySnapshot(_ dict: [String: Any]) {
        if let app = dict["app"] as? [String: Any] {
            let v = stringVal(app["version"])
            if !v.isEmpty { appVersion = v }
        }
        if let arr = dict["tasks"] as? [Any] {
            tasks = arr.compactMap { item in
                guard let d = item as? [String: Any] else { return nil }
                return TaskItem(dict: d)
            }
        }
        if let s = dict["settings"] as? [String: Any] {
            settings = s
            syncDockSetting(from: s)
        }
        if let gs = dict["global_speed"] as? [String: Any] {
            summary.speed = doubleVal(gs["bytes_per_sec"])
            summary.limit = doubleVal(gs["limit_bytes_per_sec"])
            summary.activeCount = intVal(gs["active_count"])
        }
        if let c = dict["clipboard_candidate"] as? [String: Any] {
            clipboardCandidate = ClipboardCandidate(dict: c)
        } else if dict["clipboard_candidate"] is NSNull {
            clipboardCandidate = nil
        }
        if let us = dict["update_state"] as? [String: Any] {
            updateState = us
        }
    }

    // MARK: - 操作

    @discardableResult
    func perform(_ method: String, _ args: [Any] = [], success: String? = nil) async -> Bool {
        do {
            let res = try await client.call(method, args)
            if let dict = res as? [String: Any], let ok = dict["ok"] as? Bool, !ok {
                showToast(stringVal(dict["error"] ?? "操作失败"), error: true)
                return false
            }
            if let success { showToast(success, error: false) }
            return true
        } catch {
            showToast(error.localizedDescription, error: true)
            return false
        }
    }

    func callDict(_ method: String, _ args: [Any] = []) async -> [String: Any] {
        do {
            return try await client.dict(method, args)
        } catch {
            showToast(error.localizedDescription, error: true)
            return ["ok": false, "error": error.localizedDescription]
        }
    }

    @discardableResult
    func addTask(url: String, options: [String: Any] = [:]) async -> Bool {
        let trimmed = url.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            showToast("请输入下载链接", error: true)
            return false
        }
        do {
            let res = try await client.dict("create_task", [trimmed, options])
            if let ok = res["ok"] as? Bool, !ok {
                showToast(stringVal(res["error"] ?? "添加失败"), error: true)
                return false
            }
            await refreshTasks()
            return true
        } catch {
            showToast(error.localizedDescription, error: true)
            return false
        }
    }

    func pause(_ task: TaskItem) async {
        _ = await perform("pause_task", [task.id])
    }

    func resume(_ task: TaskItem) async {
        _ = await perform("resume_task", [task.id])
    }

    func cancel(_ task: TaskItem) async {
        _ = await perform("cancel_task", [task.id])
    }

    func retry(_ task: TaskItem) async {
        _ = await perform("retry_task", [task.id])
    }

    func remove(_ task: TaskItem, deleteFile: Bool = false) async {
        if await perform("remove_task", [task.id, deleteFile]) {
            if selectedTaskID == task.id { selectedTaskID = nil }
            await refreshTasks()
        }
    }

    func openFile(_ task: TaskItem) async {
        guard !task.destination.isEmpty else { return }
        _ = await perform("open_file", [task.destination])
    }

    func reveal(_ task: TaskItem) async {
        guard !task.destination.isEmpty else { return }
        _ = await perform("reveal_in_finder", [task.destination])
    }

    func copyURL(_ task: TaskItem) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(task.url, forType: .string)
        showToast("链接已复制", error: false)
    }

    func pauseAll() async {
        _ = await perform("pause_all", [], success: "已暂停全部任务")
        await refreshTasks()
    }

    func resumeAll() async {
        _ = await perform("resume_all", [], success: "已继续全部任务")
        await refreshTasks()
    }

    func clearCompleted() async {
        _ = await perform("clear_completed", [], success: "已清除已完成的任务")
        await refreshTasks()
    }

    @discardableResult
    func saveSetting(_ key: String, _ value: Any) async -> Bool {
        settings[key] = value
        do {
            let res = try await client.dict("save_settings", [[key: value]])
            if let ok = res["ok"] as? Bool, !ok {
                showToast(stringVal(res["error"] ?? "保存失败"), error: true)
                await refreshSettings()
                return false
            }
            await refreshSettings()
            return true
        } catch {
            showToast(error.localizedDescription, error: true)
            await refreshSettings()
            return false
        }
    }

    func refreshBrowserCapture() async {
        browserCapture = await callDict("get_browser_capture_info")
        userscript = await callDict("get_userscript_info")
    }

    func handleOpenURL(_ url: URL) async {
        guard url.scheme?.lowercased() == "superdownloadmanager" else { return }
        let comps = URLComponents(url: url, resolvingAgainstBaseURL: false)
        if let target = comps?.queryItems?.first(where: { $0.name == "url" })?.value, !target.isEmpty {
            _ = await addTask(url: target)
        }
    }

    // MARK: - 文案 / 提示

    func t(_ key: String, _ fallback: String) -> String {
        if let value = translations[key], !value.isEmpty { return value }
        return fallback
    }

    func showToast(_ text: String, error: Bool) {
        let cleaned = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return }
        toastMessage = cleaned
        toastIsError = error
        toastTask?.cancel()
        toastTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_500_000_000)
            if Task.isCancelled { return }
            self?.toastMessage = nil
        }
    }

    func showMainWindow() {
        NSApp.setActivationPolicy(.regular)
        if let window = mainWindow {
            window.makeKeyAndOrderFront(nil)
        }
        NSApp.activate(ignoringOtherApps: true)
    }

    var summaryText: String {
        if !connected { return "后台未连接" }
        let speed = formatRate(summary.speed)
        if summary.activeCount > 0 { return "↓ \(speed) · \(summary.activeCount) 个任务" }
        return "空闲"
    }

    func filteredTasks(for item: SidebarItem) -> [TaskItem] {
        switch item {
        case .downloading:
            return tasks.filter { $0.state == "downloading" }
        case .queued:
            return tasks.filter { $0.state == "queued" }
        case .paused:
            return tasks.filter { $0.state == "paused" }
        case .completed:
            return tasks.filter { $0.state == "completed" }
        case .failed:
            return tasks.filter { $0.state == "failed" || $0.state == "awaiting_new_link" }
        case .category(let category):
            return tasks.filter { $0.category == category }
        default:
            return tasks
        }
    }

    func count(for item: SidebarItem) -> Int? {
        switch item {
        case .dashboard, .history, .schedule, .settings:
            return nil
        case .all:
            return tasks.count
        default:
            if item.isTaskFilter {
                return filteredTasks(for: item).count
            }
            return nil
        }
    }

    var categoryStats: [CategoryStat] {
        let grouped = Dictionary(grouping: tasks, by: { $0.category })
        return categories.map { item in
            let list = grouped[item.id] ?? []
            return CategoryStat(id: item.id, count: list.count, bytes: list.reduce(0) { $0 + $1.bytesDone })
        }
    }
}
