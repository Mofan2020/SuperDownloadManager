import SwiftUI

struct TaskListView: View {
    @EnvironmentObject var model: AppModel
    let filter: SidebarItem

    private var items: [TaskItem] { model.filteredTasks(for: filter) }

    var body: some View {
        Group {
            if items.isEmpty {
                ContentUnavailableView(emptyTitle, systemImage: filter.icon, description: Text(emptyHint))
            } else {
                List(selection: $model.selectedTaskID) {
                    ForEach(items) { task in
                        TaskRow(task: task)
                            .tag(task.id)
                            .contextMenu { taskMenu(task) }
                    }
                }
                .listStyle(.inset)
            }
        }
        .inspector(isPresented: Binding(
            get: { model.selectedTaskID != nil },
            set: { if !$0 { model.selectedTaskID = nil } }
        )) {
            if let id = model.selectedTaskID {
                TaskDetailView(taskID: id)
                    .environmentObject(model)
                    .inspectorColumnWidth(min: 280, ideal: 340, max: 440)
            }
        }
    }

    private var emptyTitle: String {
        switch filter {
        case .downloading: return "没有正在下载的任务"
        case .completed: return "还没有完成的任务"
        case .failed: return "没有失败的任务"
        default: return "还没有下载任务"
        }
    }

    private var emptyHint: String {
        switch filter {
        case .downloading: return "添加一个链接，或者从浏览器/油猴脚本把下载交给 SDM。"
        case .completed: return "完成的任务会出现在这里。"
        case .failed: return "失败的任务可以重试。"
        default: return "点工具栏的 + 添加下载。"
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

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: iconName)
                .font(.title3)
                .foregroundStyle(stateColor)
                .frame(width: 26)
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    Text(task.displayName)
                        .lineLimit(1)
                        .font(.system(size: 13, weight: .medium))
                    Spacer()
                    Text(task.stateText)
                        .font(.caption)
                        .foregroundStyle(stateColor)
                    Text(formatRate(task.speed))
                        .font(.caption)
                        .monospacedDigit()
                        .foregroundStyle(.secondary)
                        .frame(width: 78, alignment: .trailing)
                }
                ProgressView(value: task.fraction)
                    .progressViewStyle(.linear)
                    .tint(stateColor)
                HStack(spacing: 10) {
                    Text("\(formatSize(task.bytesDone)) / \(formatSize(task.totalBytes))")
                        .monospacedDigit()
                    if task.chunkCount > 0 {
                        Text("分片 \(task.completedChunks)/\(task.chunkCount)")
                    }
                    if task.activeConnections > 0 {
                        Text("连接 \(task.activeConnections)")
                    }
                    Spacer()
                    let eta = formatETA(task)
                    if !eta.isEmpty { Text("剩余 \(eta)") }
                }
                .font(.caption)
                .foregroundStyle(.secondary)
                if let message = task.errorMessage, !message.isEmpty {
                    Text(message)
                        .font(.caption)
                        .foregroundStyle(.red)
                        .lineLimit(1)
                }
            }
        }
        .padding(.vertical, 4)
    }

    private var iconName: String {
        switch task.category {
        case "video": return "film"
        case "music": return "music.note"
        case "pictures": return "photo"
        case "archives": return "archivebox"
        case "documents": return "doc.text"
        case "software": return "shippingbox"
        default: return "arrow.down.doc"
        }
    }

    private var stateColor: Color {
        switch task.state {
        case "downloading": return .accentColor
        case "completed": return .green
        case "failed", "awaiting_new_link": return .red
        case "paused", "cancelled": return .orange
        default: return .secondary
        }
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
                    progressBlock(task)
                    actionButtons(task)
                    infoBlock(task)
                    if let message = task.errorMessage, !message.isEmpty {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("错误").font(.headline)
                            Text(message).font(.callout).foregroundStyle(.red).textSelection(.enabled)
                        }
                    }
                    chunksBlock
                } else {
                    Text("任务已不在列表里")
                        .foregroundStyle(.secondary)
                        .padding()
                }
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .task(id: taskID) { await model.loadTaskDetail(taskID) }
    }

    private func header(_ task: TaskItem) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(task.displayName)
                .font(.headline)
                .lineLimit(2)
                .textSelection(.enabled)
            Text(task.url)
                .font(.caption)
                .foregroundStyle(.secondary)
                .lineLimit(2)
                .textSelection(.enabled)
        }
    }

    private func progressBlock(_ task: TaskItem) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            ProgressView(value: task.fraction).progressViewStyle(.linear)
            HStack {
                Text(task.stateText)
                Spacer()
                Text(String(format: "%.1f%%", task.fraction * 100))
                    .monospacedDigit()
            }
            .font(.caption)
            HStack {
                Text(formatRate(task.speed)).monospacedDigit()
                Spacer()
                Text("\(formatSize(task.bytesDone)) / \(formatSize(task.totalBytes))").monospacedDigit()
            }
            .font(.caption)
            .foregroundStyle(.secondary)
        }
    }

    private func actionButtons(_ task: TaskItem) -> some View {
        HStack(spacing: 8) {
            if task.state == "downloading" || task.state == "queued" {
                Button("暂停") { Task { await model.pause(task) } }
            }
            if task.state == "paused" || task.state == "failed" || task.state == "awaiting_new_link" {
                Button("继续") { Task { await model.resume(task) } }
            }
            if task.state == "failed" {
                Button("重试") { Task { await model.retry(task) } }
            }
            if task.state == "completed" {
                Button("打开") { Task { await model.openFile(task) } }
                Button("显示") { Task { await model.reveal(task) } }
            }
            Menu("更多") {
                Button("复制链接") { model.copyURL(task) }
                if task.state == "downloading" || task.state == "queued" || task.state == "paused" {
                    Button("取消") { Task { await model.cancel(task) } }
                }
                Button("移除") { Task { await model.remove(task) } }
            }
        }
        .buttonStyle(.bordered)
        .controlSize(.small)
    }

    private func infoBlock(_ task: TaskItem) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("详情").font(.headline)
            infoRow("保存到", task.destination)
            infoRow("分类", task.categoryText)
            infoRow("分片", "\(task.completedChunks) / \(task.chunkCount)")
            infoRow("连接数", "\(task.activeConnections)")
            if task.startedAt > 0 { infoRow("开始时间", formatTime(task.startedAt)) }
            if task.finishedAt > 0 { infoRow("结束时间", formatTime(task.finishedAt)) }
            infoRow("任务 ID", task.id)
        }
    }

    private func infoRow(_ label: String, _ value: String) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(width: 64, alignment: .leading)
            Text(value.isEmpty ? "—" : value)
                .font(.caption)
                .textSelection(.enabled)
                .lineLimit(3)
            Spacer(minLength: 0)
        }
    }

    @ViewBuilder
    private var chunksBlock: some View {
        let chunks = detail?.chunks ?? []
        if !chunks.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("分片").font(.headline)
                    Spacer()
                    if model.loadingDetail == taskID {
                        ProgressView().controlSize(.small)
                    } else {
                        Button("刷新") { Task { await model.loadTaskDetail(taskID) } }
                            .buttonStyle(.link)
                    }
                }
                VStack(spacing: 4) {
                    ForEach(chunks.prefix(64)) { chunk in
                        HStack(spacing: 8) {
                            Text("#\(chunk.id + 1)")
                                .font(.caption2)
                                .monospacedDigit()
                                .frame(width: 34, alignment: .leading)
                            ProgressView(value: chunk.fraction)
                                .progressViewStyle(.linear)
                            Text(formatSize(chunk.doneBytes))
                                .font(.caption2)
                                .monospacedDigit()
                                .foregroundStyle(.secondary)
                                .frame(width: 62, alignment: .trailing)
                        }
                    }
                }
                if chunks.count > 64 {
                    Text("只显示前 64 个分片，共 \(chunks.count) 个。")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }
}
