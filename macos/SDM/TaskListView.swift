import SwiftUI

enum TaskSort: String, CaseIterable, Identifiable {
    case natural, name, progress, size, speed

    var id: String { rawValue }

    var title: String {
        switch self {
        case .natural: return "默认顺序"
        case .name: return "按名称"
        case .progress: return "按进度"
        case .size: return "按大小"
        case .speed: return "按速度"
        }
    }
}

struct TaskListView: View {
    @EnvironmentObject var model: AppModel
    let filter: SidebarItem

    @State private var searchText = ""
    @State private var sort: TaskSort = .natural

    private var items: [TaskItem] {
        let query = searchText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        var list = model.filteredTasks(for: filter)
        if !query.isEmpty {
            list = list.filter {
                $0.displayName.lowercased().contains(query)
                    || $0.url.lowercased().contains(query)
                    || $0.destination.lowercased().contains(query)
            }
        }
        switch sort {
        case .natural:
            break
        case .name:
            list.sort { $0.displayName.localizedCaseInsensitiveCompare($1.displayName) == .orderedAscending }
        case .progress:
            list.sort { $0.fraction > $1.fraction }
        case .size:
            list.sort { ($0.totalBytes ?? 0) > ($1.totalBytes ?? 0) }
        case .speed:
            list.sort { $0.speed > $1.speed }
        }
        return list
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            if items.isEmpty {
                emptyView
            } else {
                List(selection: $model.selectedTaskID) {
                    ForEach(items) { task in
                        TaskRow(task: task)
                            .tag(task.id)
                            .listRowInsets(EdgeInsets(top: 4, leading: 14, bottom: 4, trailing: 14))
                            .contextMenu { taskMenu(task) }
                    }
                }
                .listStyle(.inset)
            }
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .inspector(isPresented: Binding(
            get: { model.selectedTaskID != nil },
            set: { if !$0 { model.selectedTaskID = nil } }
        )) {
            if let id = model.selectedTaskID {
                TaskDetailView(taskID: id)
                    .environmentObject(model)
                    .inspectorColumnWidth(min: 300, ideal: 360, max: 460)
            }
        }
    }

    private var header: some View {
        HStack(spacing: 10) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .foregroundStyle(.secondary)
                TextField("搜索文件名或链接", text: $searchText)
                    .textFieldStyle(.plain)
                if !searchText.isEmpty {
                    Button {
                        searchText = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundStyle(.tertiary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(Color.primary.opacity(0.07), lineWidth: 1)
            )
            .frame(maxWidth: 320)

            Menu {
                Picker("排序方式", selection: $sort) {
                    ForEach(TaskSort.allCases) { mode in
                        Text(mode.title).tag(mode)
                    }
                }
            } label: {
                Label("排序", systemImage: "arrow.up.arrow.down")
            }
            .frame(width: 96)

            Spacer()
            Text("\(items.count) 个任务")
                .font(.caption)
                .foregroundStyle(.secondary)
                .monospacedDigit()
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 12)
    }

    private var emptyView: some View {
        ContentUnavailableView {
            Label(emptyTitle, systemImage: filter.icon)
        } description: {
            Text(emptyHint)
        } actions: {
            if !searchText.isEmpty {
                Button("清除搜索") { searchText = "" }
            } else if filter != .downloading {
                Button("添加下载") { model.showAddSheet = true }
                    .buttonStyle(.borderedProminent)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var emptyTitle: String {
        if !searchText.isEmpty { return "没有匹配的任务" }
        switch filter {
        case .downloading: return "没有正在下载的任务"
        case .queued: return "没有等待中的任务"
        case .paused: return "没有已暂停的任务"
        case .completed: return "还没有完成的任务"
        case .failed: return "没有失败的任务"
        case .video, .music, .pictures, .archives, .documents, .software, .other:
            return "这个分类下还没有任务"
        default: return "还没有下载任务"
        }
    }

    private var emptyHint: String {
        if !searchText.isEmpty { return "换一个关键词试试。" }
        switch filter {
        case .downloading: return "添加一个链接，或者从浏览器扩展、油猴脚本把下载交给 SDM。"
        case .queued: return "超过同时下载数量的任务会在这里排队。"
        case .paused: return "暂停的任务会出现在这里。"
        case .completed: return "完成的任务会出现在这里。"
        case .failed: return "失败的任务可以重试，或者替换成新的链接。"
        case .video, .music, .pictures, .archives, .documents, .software, .other:
            return "下载时会按文件类型自动归类，也可以在添加时手动选择分类。"
        default: return "点工具栏的 + 或者按 ⌘N 添加下载。"
        }
    }

    @ViewBuilder
    private func taskMenu(_ task: TaskItem) -> some View {
        if task.state == "downloading" || task.state == "queued" {
            Button { Task { await model.pause(task) } } label: { Label("暂停", systemImage: "pause") }
        }
        if task.state == "paused" || task.state == "failed" || task.state == "awaiting_new_link" {
            Button { Task { await model.resume(task) } } label: { Label("继续", systemImage: "play") }
        }
        if task.state == "failed" {
            Button { Task { await model.retry(task) } } label: { Label("重试", systemImage: "arrow.clockwise") }
        }
        if task.state == "completed" {
            Button { Task { await model.openFile(task) } } label: { Label("打开文件", systemImage: "doc") }
            Button { Task { await model.reveal(task) } } label: { Label("在访达中显示", systemImage: "folder") }
        }
        Button { model.copyURL(task) } label: { Label("复制链接", systemImage: "link") }
        Divider()
        if task.state == "downloading" || task.state == "queued" || task.state == "paused" {
            Button(role: .destructive) { Task { await model.cancel(task) } } label: { Label("取消", systemImage: "xmark") }
        }
        Button(role: .destructive) { Task { await model.remove(task) } } label: { Label("移除", systemImage: "trash") }
    }
}

struct TaskRow: View {
    let task: TaskItem

    private var tint: Color { taskStateTint(task.state, connecting: task.connecting) }

    var body: some View {
        HStack(spacing: 12) {
            IconBadge(systemName: categoryIcon(task.category), tint: categoryTint(task.category), size: 36)
            VStack(alignment: .leading, spacing: 6) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(task.displayName)
                        .lineLimit(1)
                        .font(.system(size: 13.5, weight: .medium))
                    let host = hostOf(task.url)
                    if !host.isEmpty {
                        Text(host)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 8)
                    Text(String(format: "%.1f%%", task.fraction * 100))
                        .font(.caption)
                        .monospacedDigit()
                        .foregroundStyle(.secondary)
                        .frame(width: 48, alignment: .trailing)
                }
                ProgressView(value: task.fraction)
                    .progressViewStyle(.linear)
                    .tint(tint)
                HStack(spacing: 8) {
                    PillLabel(text: task.stateText, tint: tint)
                    Text("\(formatSize(task.bytesDone)) / \(formatSize(task.totalBytes))")
                        .monospacedDigit()
                    if task.chunkCount > 0 {
                        Text("分片 \(task.completedChunks)/\(task.chunkCount)")
                    }
                    if task.activeConnections > 0 {
                        Text("连接 \(task.activeConnections)")
                    }
                    Spacer(minLength: 6)
                    if task.speed > 0 {
                        Text(formatRate(task.speed))
                            .monospacedDigit()
                    }
                    let eta = formatETA(task)
                    if !eta.isEmpty {
                        Text("剩余 \(eta)")
                    }
                }
                .font(.caption)
                .foregroundStyle(.secondary)
                if let message = task.errorMessage, !message.isEmpty {
                    HStack(spacing: 4) {
                        Image(systemName: "exclamationmark.triangle.fill")
                        Text(message).lineLimit(1)
                    }
                    .font(.caption)
                    .foregroundStyle(.red)
                }
            }
        }
        .padding(.vertical, 6)
        .contentShape(Rectangle())
    }
}

struct TaskDetailView: View {
    @EnvironmentObject var model: AppModel
    let taskID: String

    private var task: TaskItem? { model.tasks.first(where: { $0.id == taskID }) }
    private var detail: TaskDetail? { model.taskDetails[taskID] }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if let task {
                    header(task)
                    progressCard(task)
                    actionButtons(task)
                    if let message = task.errorMessage, !message.isEmpty {
                        errorCard(message)
                    }
                    infoCard(task)
                    chunksCard
                } else {
                    ContentUnavailableView("任务已不在列表里", systemImage: "tray", description: Text("它可能已经被移除或清空。"))
                        .padding(.top, 30)
                }
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .task(id: taskID) { await model.loadTaskDetail(taskID) }
    }

    private func header(_ task: TaskItem) -> some View {
        HStack(alignment: .top, spacing: 12) {
            IconBadge(systemName: categoryIcon(task.category), tint: categoryTint(task.category), size: 44)
            VStack(alignment: .leading, spacing: 4) {
                Text(task.displayName)
                    .font(.system(size: 15, weight: .semibold))
                    .lineLimit(2)
                    .textSelection(.enabled)
                Text(task.url)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                HStack(spacing: 6) {
                    PillLabel(
                        text: task.stateText,
                        tint: taskStateTint(task.state, connecting: task.connecting)
                    )
                    PillLabel(text: task.categoryText, tint: categoryTint(task.category))
                }
            }
        }
    }

    private func progressCard(_ task: TaskItem) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ProgressView(value: task.fraction)
                .progressViewStyle(.linear)
                .tint(taskStateTint(task.state, connecting: task.connecting))
            HStack {
                Text(String(format: "%.1f%%", task.fraction * 100))
                    .font(.system(size: 13, weight: .semibold))
                    .monospacedDigit()
                Spacer()
                Text(formatRate(task.speed))
                    .monospacedDigit()
            }
            .font(.caption)
            HStack {
                Text("\(formatSize(task.bytesDone)) / \(formatSize(task.totalBytes))")
                    .monospacedDigit()
                Spacer()
                let eta = formatETA(task)
                if !eta.isEmpty { Text("剩余 \(eta)") }
            }
            .font(.caption)
            .foregroundStyle(.secondary)
        }
        .sdmCard(padding: 14)
    }

    private func actionButtons(_ task: TaskItem) -> some View {
        HStack(spacing: 8) {
            if task.state == "downloading" || task.state == "queued" {
                Button { Task { await model.pause(task) } } label: {
                    Label("暂停", systemImage: "pause.fill")
                }
            }
            if task.state == "paused" || task.state == "failed" || task.state == "awaiting_new_link" {
                Button { Task { await model.resume(task) } } label: {
                    Label("继续", systemImage: "play.fill")
                }
            }
            if task.state == "failed" {
                Button { Task { await model.retry(task) } } label: {
                    Label("重试", systemImage: "arrow.clockwise")
                }
            }
            if task.state == "completed" {
                Button { Task { await model.openFile(task) } } label: {
                    Label("打开", systemImage: "doc")
                }
                Button { Task { await model.reveal(task) } } label: {
                    Label("显示", systemImage: "folder")
                }
            }
            Menu {
                Button("复制链接") { model.copyURL(task) }
                if task.state == "downloading" || task.state == "queued" || task.state == "paused" {
                    Button(role: .destructive) { Task { await model.cancel(task) } } label: {
                        Label("取消任务", systemImage: "xmark")
                    }
                }
                Button(role: .destructive) { Task { await model.remove(task) } } label: {
                    Label("移除任务", systemImage: "trash")
                }
            } label: {
                Label("更多", systemImage: "ellipsis")
            }
        }
        .buttonStyle(.bordered)
        .controlSize(.small)
    }

    private func errorCard(_ message: String) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(.red)
            VStack(alignment: .leading, spacing: 2) {
                Text("下载失败")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.red)
                Text(message)
                    .font(.callout)
                    .textSelection(.enabled)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(Color.red.opacity(0.08), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(Color.red.opacity(0.22), lineWidth: 1)
        )
    }

    private func infoCard(_ task: TaskItem) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("详情")
                .font(.subheadline.weight(.semibold))
            infoRow("保存到", task.destination)
            infoRow("分类", task.categoryText)
            infoRow("分片", "\(task.completedChunks) / \(task.chunkCount)")
            infoRow("连接数", "\(task.activeConnections)")
            if task.startedAt > 0 { infoRow("开始时间", formatTime(task.startedAt)) }
            if task.finishedAt > 0 { infoRow("结束时间", formatTime(task.finishedAt)) }
            infoRow("任务 ID", task.id)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .sdmCard(padding: 14)
    }

    private func infoRow(_ label: String, _ value: String) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(width: 60, alignment: .leading)
            Text(value.isEmpty ? "—" : value)
                .font(.caption)
                .textSelection(.enabled)
                .lineLimit(3)
            Spacer(minLength: 0)
        }
    }

    @ViewBuilder
    private var chunksCard: some View {
        let chunks = detail?.chunks ?? []
        if !chunks.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("分片")
                        .font(.subheadline.weight(.semibold))
                    Text("\(chunks.count) 个")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    if model.loadingDetail == taskID {
                        ProgressView().controlSize(.small)
                    } else {
                        Button("刷新") { Task { await model.loadTaskDetail(taskID) } }
                            .buttonStyle(.link)
                            .font(.caption)
                    }
                }
                VStack(spacing: 5) {
                    ForEach(chunks.prefix(64)) { chunk in
                        HStack(spacing: 8) {
                            Text("#\(chunk.id + 1)")
                                .font(.caption2)
                                .monospacedDigit()
                                .foregroundStyle(.secondary)
                                .frame(width: 32, alignment: .leading)
                            ProgressView(value: chunk.fraction)
                                .progressViewStyle(.linear)
                            Text(formatSize(chunk.doneBytes))
                                .font(.caption2)
                                .monospacedDigit()
                                .foregroundStyle(.secondary)
                                .frame(width: 58, alignment: .trailing)
                        }
                    }
                }
                if chunks.count > 64 {
                    Text("只显示前 64 个分片，共 \(chunks.count) 个。")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .sdmCard(padding: 14)
        }
    }
}
