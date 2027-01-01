import Foundation

func intVal(_ v: Any?) -> Int {
    if let n = v as? NSNumber { return n.intValue }
    if let i = v as? Int { return i }
    if let s = v as? String { return Int(s) ?? 0 }
    return 0
}

func optionalInt(_ v: Any?) -> Int? {
    if v == nil || v is NSNull { return nil }
    if let n = v as? NSNumber { return n.intValue }
    if let i = v as? Int { return i }
    return nil
}

func doubleVal(_ v: Any?) -> Double {
    if let n = v as? NSNumber { return n.doubleValue }
    if let d = v as? Double { return d }
    if let s = v as? String { return Double(s) ?? 0 }
    return 0
}

func optionalDouble(_ v: Any?) -> Double? {
    if v == nil || v is NSNull { return nil }
    if let n = v as? NSNumber { return n.doubleValue }
    if let d = v as? Double { return d }
    if let s = v as? String { return Double(s) }
    return nil
}

func boolVal(_ v: Any?) -> Bool {
    if let b = v as? Bool { return b }
    if let n = v as? NSNumber { return n.boolValue }
    if let s = v as? String { return ["true", "1", "yes"].contains(s.lowercased()) }
    return false
}

func stringVal(_ v: Any?) -> String {
    if let s = v as? String { return s }
    if let n = v as? NSNumber { return n.stringValue }
    return ""
}

struct TaskItem: Identifiable, Equatable {
    let id: String
    var url: String = ""
    var state: String = "queued"
    var bytesDone: Int = 0
    var totalBytes: Int?
    var speed: Double = 0
    var errorMessage: String?
    var destination: String = ""
    var filename: String = ""
    var category: String = "other"
    var chunkCount: Int = 0
    var completedChunks: Int = 0
    var activeConnections: Int = 0
    var connecting: Bool = false
    var cooldownRemaining: Double = 0
    var queuedPosition: Int = 0
    var startedAt: Double = 0
    var finishedAt: Double = 0
    var errorCategory: String?
    var staleRestarted: Bool = false

    init?(dict: [String: Any]) {
        guard let id = dict["id"] as? String, !id.isEmpty else { return nil }
        self.id = id
        url = stringVal(dict["url"])
        state = stringVal(dict["state"])
        bytesDone = intVal(dict["bytes_done"])
        totalBytes = optionalInt(dict["total_bytes"])
        speed = doubleVal(dict["speed_bytes_per_sec"])
        errorMessage = dict["error_message"] as? String
        destination = stringVal(dict["destination"])
        filename = stringVal(dict["filename"])
        category = stringVal(dict["category"])
        chunkCount = intVal(dict["chunk_count"])
        completedChunks = intVal(dict["completed_chunks"])
        activeConnections = intVal(dict["active_connections"])
        connecting = boolVal(dict["connecting"])
        cooldownRemaining = doubleVal(dict["cooldown_remaining"])
        queuedPosition = intVal(dict["queued_position"])
        startedAt = doubleVal(dict["started_at"])
        finishedAt = doubleVal(dict["finished_at"])
        errorCategory = dict["error_category"] as? String
        staleRestarted = boolVal(dict["stale_restarted"])
    }

    var displayName: String {
        if !filename.isEmpty { return filename }
        if let u = URL(string: url), !u.lastPathComponent.isEmpty { return u.lastPathComponent }
        return url
    }

    var fraction: Double {
        guard let total = totalBytes, total > 0 else { return 0 }
        return min(1, max(0, Double(bytesDone) / Double(total)))
    }

    var isActive: Bool { state == "downloading" || state == "queued" }

    var stateText: String {
        if state == "downloading" && connecting { return "连接中" }
        if state == "downloading" && cooldownRemaining > 0 {
            return "冷却 \(Int(cooldownRemaining))s"
        }
        switch state {
        case "queued": return "排队中"
        case "downloading": return "下载中"
        case "paused": return "已暂停"
        case "completed": return "已完成"
        case "failed": return "失败"
        case "cancelled": return "已取消"
        case "awaiting_new_link": return "等待新链接"
        default: return state
        }
    }

    var categoryText: String {
        switch category {
        case "video": return "视频"
        case "music": return "音乐"
        case "pictures": return "图片"
        case "archives": return "压缩包"
        case "documents": return "文档"
        case "software": return "软件"
        default: return "其他"
        }
    }
}

struct StatusSummary {
    var speed: Double = 0
    var activeCount: Int = 0
    var limit: Double = 0
    var progress: Double = 0

    init() {}
    init(dict: [String: Any]) {
        speed = doubleVal(dict["speed"])
        activeCount = intVal(dict["active_count"])
        limit = doubleVal(dict["limit"])
        progress = doubleVal(dict["progress"])
    }
}

struct GlobalSpeed {
    var bytesPerSec: Double = 0
    var limitBytesPerSec: Double = 0
    var activeCount: Int = 0
}

struct RecentItem: Identifiable {
    let id: String
    var filename: String = ""
    var category: String = "other"
    var bytes: Int = 0
    var state: String = "completed"
    var finishedAt: Double = 0
}

struct CategoryDef: Identifiable, Hashable {
    let id: String
    var name: String
    var folder: String
    var extensions: [String]
    var builtin: Bool

    init?(dict: [String: Any]) {
        let cid = stringVal(dict["id"]).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cid.isEmpty else { return nil }
        id = cid
        name = stringVal(dict["name"])
        folder = stringVal(dict["folder"])
        extensions = (dict["extensions"] as? [Any] ?? []).map { stringVal($0) }.filter { !$0.isEmpty }
        builtin = boolVal(dict["builtin"])
    }

    var extensionText: String {
        extensions.isEmpty ? "未指定扩展名" : extensions.joined(separator: "、")
    }
}

struct CategoryStat: Identifiable {
    let id: String
    var count: Int = 0
    var bytes: Int = 0
}

struct DashboardStats {
    var activeCount: Int = 0
    var activeSpeed: Double = 0
    var todayDownloads: Int = 0
    var todayBytes: Int = 0
    var totalDownloads: Int = 0
    var totalBytes: Int = 0
    var totalFailed: Int = 0
    var byCategory: [CategoryStat] = []
    var recent: [RecentItem] = []

    static func parse(_ raw: Any?) -> DashboardStats? {
        guard let d = raw as? [String: Any], (d["ok"] as? Bool) != false else { return nil }
        var out = DashboardStats()
        let active = d["active"] as? [String: Any] ?? [:]
        out.activeCount = intVal(active["count"])
        out.activeSpeed = doubleVal(active["speed"])
        let today = d["today"] as? [String: Any] ?? [:]
        out.todayDownloads = intVal(today["downloads"])
        out.todayBytes = intVal(today["bytes"])
        let totals = d["totals"] as? [String: Any] ?? [:]
        out.totalDownloads = intVal(totals["downloads"])
        out.totalBytes = intVal(totals["bytes"])
        out.totalFailed = intVal(totals["failed"])
        if let rows = totals["by_category"] as? [[String: Any]] {
            out.byCategory = rows.map { row in
                CategoryStat(
                    id: stringVal(row["id"]),
                    count: intVal(row["count"]),
                    bytes: intVal(row["bytes"])
                )
            }
        }
        if let recent = d["recent"] as? [Any] {
            out.recent = recent.compactMap { item -> RecentItem? in
                guard let dict = item as? [String: Any] else { return nil }
                let rid = stringVal(dict["id"])
                return RecentItem(
                    id: rid.isEmpty ? stringVal(dict["filename"]) : rid,
                    filename: stringVal(dict["filename"]),
                    category: stringVal(dict["category"]),
                    bytes: intVal(dict["bytes"]),
                    state: stringVal(dict["state"]),
                    finishedAt: doubleVal(dict["finished_at"])
                )
            }
        }
        return out
    }
}

struct HistoryEntry: Identifiable {
    let id: String
    var url: String = ""
    var filename: String = ""
    var totalBytes: Int?
    var state: String = "completed"
    var finishedAt: Double = 0
    var destination: String = ""

    init?(dict: [String: Any]) {
        let rawID = stringVal(dict["id"])
        let url = stringVal(dict["url"])
        let filename = stringVal(dict["filename"])
        let finished = doubleVal(dict["finished_at"])
        let computed = rawID.isEmpty ? "\(url)|\(finished)" : rawID
        guard !computed.isEmpty else { return nil }
        id = computed
        self.url = url
        self.filename = filename.isEmpty ? (URL(string: url)?.lastPathComponent ?? url) : filename
        totalBytes = optionalInt(dict["total_bytes"])
        state = stringVal(dict["state"])
        finishedAt = finished
        destination = stringVal(dict["destination_path"] ?? dict["destination"])
    }
}

struct ClipboardCandidate {
    var url: String = ""
    var filename: String?
    var category: String?
    var defaultThreads: Int = 32

    init?(dict: [String: Any]) {
        let u = stringVal(dict["url"])
        guard !u.isEmpty else { return nil }
        url = u
        filename = dict["filename"] as? String
        category = dict["category"] as? String
        defaultThreads = max(1, intVal(dict["default_threads"]) == 0 ? 32 : intVal(dict["default_threads"]))
    }
}

struct TaskChunk: Identifiable {
    let id: Int
    var start: Int = 0
    var end: Int = 0
    var doneBytes: Int = 0
    var length: Int = 0
    var state: String = ""
    var speed: Double = 0
    var elapsedSeconds: Double?
    var idleSeconds: Double?

    init?(index: Int, dict: [String: Any]) {
        id = intVal(dict["id"]) != 0 || (dict["id"] is NSNumber) ? intVal(dict["id"]) : index
        start = intVal(dict["start"])
        end = intVal(dict["end"])
        doneBytes = intVal(dict["done_bytes"] ?? dict["bytes_done"] ?? dict["done"])
        let parsedLength = intVal(dict["length"] ?? dict["total_bytes"] ?? dict["size"])
        length = parsedLength > 0 ? parsedLength : max(0, end - start)
        state = stringVal(dict["state"] ?? dict["status"])
        speed = doubleVal(dict["speed"] ?? dict["speed_bytes_per_sec"])
        elapsedSeconds = optionalDouble(dict["elapsed_seconds"])
        idleSeconds = optionalDouble(dict["idle_seconds"])
    }

    var fraction: Double {
        guard length > 0 else { return 0 }
        return min(1, max(0, Double(doneBytes) / Double(length)))
    }

    var statusText: String {
        switch state {
        case "completed": return "已完成"
        case "downloading": return "下载中"
        case "queued": return "排队中"
        default: break
        }
        if length > 0 && doneBytes >= length { return "已完成" }
        if doneBytes > 0 { return "下载中" }
        return "排队中"
    }

    var statusKind: String {
        switch state {
        case "completed": return "done"
        case "downloading": return "downloading"
        case "queued": return "pending"
        default: break
        }
        if length > 0 && doneBytes >= length { return "done" }
        if doneBytes > 0 { return "downloading" }
        return "pending"
    }

    /// 下载中但距上次写入超过 15 秒：连接被掐或服务器卡住。
    var isStalled: Bool {
        statusKind == "downloading" && (idleSeconds ?? 0) > 15
    }

    /// 这个分片的平均速率 = 已下载字节 / 已花时间。
    var rate: Double? {
        guard let elapsed = elapsedSeconds, elapsed > 0, doneBytes > 0 else { return nil }
        return Double(doneBytes) / elapsed
    }

    var rangeText: String {
        if end > start { return "\(start) – \(end)" }
        return "—"
    }
}

struct SiteRuleItem: Identifiable, Equatable {
    let id: String
    var host: String = ""
    var referer: String = ""
    var userAgent: String = ""
    var cookies: String = ""
    var basicAuthUser: String = ""

    init?(dict: [String: Any]) {
        let rid = stringVal(dict["id"])
        let host = stringVal(dict["host"])
        guard !rid.isEmpty, !host.isEmpty else { return nil }
        id = rid
        self.host = host
        referer = stringVal(dict["referer"])
        userAgent = stringVal(dict["user_agent"])
        cookies = stringVal(dict["cookies"])
        basicAuthUser = stringVal(dict["basic_auth_user"])
    }
}

struct ScheduleItem: Identifiable, Equatable {
    let id: String
    var url: String = ""
    var fireAt: Double = 0
    var note: String = ""

    init?(dict: [String: Any]) {
        let rid = stringVal(dict["id"])
        let url = stringVal(dict["url"])
        guard !rid.isEmpty, !url.isEmpty else { return nil }
        id = rid
        self.url = url
        fireAt = doubleVal(dict["fire_at"])
        note = stringVal(dict["note"])
    }
}

struct TaskDetail {
    var task: TaskItem?
    var chunks: [TaskChunk] = []
    var errorText: String = ""
    var speedHistory: [Double] = []

    static func parse(_ raw: [String: Any]) -> TaskDetail {
        var out = TaskDetail()
        if let taskDict = raw["task"] as? [String: Any] {
            out.task = TaskItem(dict: taskDict)
        }
        if let chunks = raw["chunks"] as? [Any] {
            out.chunks = chunks.enumerated().compactMap { idx, item in
                guard let dict = item as? [String: Any] else { return nil }
                return TaskChunk(index: idx, dict: dict)
            }
        }
        if let err = raw["error"] as? [String: Any] {
            out.errorText = stringVal(err["message"] ?? err["detail"])
        }
        if let history = raw["speed_history"] as? [Any] {
            out.speedHistory = history.map { doubleVal($0) }
        }
        return out
    }
}
