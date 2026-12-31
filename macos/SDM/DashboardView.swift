import SwiftUI

struct StatCard: View {
    let title: String
    let value: String
    let subtitle: String
    let icon: String
    let tint: Color

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                IconBadge(systemName: icon, tint: tint, size: 28)
                Text(title)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(.secondary)
                Spacer(minLength: 0)
            }
            Text(value)
                .font(.system(size: 25, weight: .semibold, design: .rounded))
                .monospacedDigit()
                .lineLimit(1)
                .minimumScaleFactor(0.55)
            Text(subtitle)
                .font(.caption2)
                .foregroundStyle(.secondary)
                .lineLimit(1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .sdmCard(padding: 14)
    }
}

struct DashboardView: View {
    @EnvironmentObject var model: AppModel
    @State private var quickURL = ""

    private var activeTasks: [TaskItem] {
        model.tasks.filter { $0.state == "downloading" || $0.state == "queued" }
    }

    private var trimmedQuickURL: String {
        quickURL.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                quickAdd
                statsGrid
                if !activeTasks.isEmpty { activeCard }
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 310), spacing: 16)], spacing: 16) {
                    recentCard
                    categoryCard
                }
            }
            .padding(24)
            .frame(maxWidth: 1080, alignment: .leading)
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .task { await model.refreshDashboard() }
    }

    private var quickAdd: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 10) {
                IconBadge(systemName: "plus.circle.fill", tint: .accentColor, size: 34)
                VStack(alignment: .leading, spacing: 2) {
                    Text("快速添加")
                        .font(.headline)
                    Text("粘贴下载链接，回车或点「下载」开始")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
            }
            HStack(spacing: 10) {
                HStack(spacing: 8) {
                    Image(systemName: "link")
                        .foregroundStyle(.secondary)
                    TextField("https://example.com/file.zip", text: $quickURL)
                        .textFieldStyle(.plain)
                        .font(.system(size: 14))
                        .onSubmit { submitQuickAdd() }
                    if !quickURL.isEmpty {
                        Button {
                            quickURL = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.tertiary)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 10)
                .background(Color(nsColor: .textBackgroundColor).opacity(0.75), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                        .strokeBorder(Color.primary.opacity(0.08), lineWidth: 1)
                )
                Button {
                    submitQuickAdd()
                } label: {
                    Label("下载", systemImage: "arrow.down.circle.fill")
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(trimmedQuickURL.isEmpty)
            }
        }
        .sdmCard(padding: 18)
    }

    private func submitQuickAdd() {
        let url = trimmedQuickURL
        guard !url.isEmpty else { return }
        Task {
            if await model.addTask(url: url) {
                quickURL = ""
                model.view = .all
            }
        }
    }

    private var statsGrid: some View {
        let stats = model.dashboard
        let active = stats?.activeCount ?? model.summary.activeCount
        let todayBytes = stats?.todayBytes ?? 0
        let totalDownloads = stats?.totalDownloads ?? model.history.count
        let totalBytes = stats?.totalBytes ?? 0
        return LazyVGrid(columns: [GridItem(.adaptive(minimum: 170), spacing: 12)], spacing: 12) {
            StatCard(
                title: "正在下载",
                value: "\(active)",
                subtitle: model.summary.activeCount > 0 ? "共 \(model.tasks.count) 个任务" : "队列空闲",
                icon: "arrow.down.circle.fill",
                tint: .blue
            )
            StatCard(
                title: "当前速度",
                value: formatRate(model.summary.speed),
                subtitle: model.summary.limit > 0 ? "限速 \(formatRate(model.summary.limit))" : "不限速",
                icon: "speedometer",
                tint: .green
            )
            StatCard(
                title: "今日完成",
                value: "\(stats?.todayDownloads ?? 0)",
                subtitle: "今日下载 \(formatSize(todayBytes))",
                icon: "checkmark.circle.fill",
                tint: .teal
            )
            StatCard(
                title: "累计下载",
                value: "\(totalDownloads)",
                subtitle: "累计流量 \(formatSize(totalBytes))",
                icon: "tray.full.fill",
                tint: .indigo
            )
        }
    }

    private var activeCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("正在下载")
                    .font(.headline)
                Spacer()
                Text("\(activeTasks.count) 个任务")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Button("查看全部") {
                    model.view = .all
                }
                .buttonStyle(.link)
                .font(.caption)
            }
            VStack(spacing: 0) {
                ForEach(Array(activeTasks.prefix(5).enumerated()), id: \.element.id) { idx, task in
                    Button {
                        model.selectedTaskID = task.id
                        model.view = .all
                    } label: {
                        ActiveTaskRow(task: task)
                    }
                    .buttonStyle(.plain)
                    if idx < min(activeTasks.count, 5) - 1 {
                        Divider().padding(.leading, 44)
                    }
                }
            }
        }
        .sdmCard(padding: 16)
    }

    @ViewBuilder
    private var recentCard: some View {
        let recent = model.dashboard?.recent ?? []
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("最近完成")
                    .font(.headline)
                Spacer()
                Button("查看全部") {
                    model.view = .history
                }
                .buttonStyle(.link)
                .font(.caption)
            }
            if recent.isEmpty {
                VStack(spacing: 8) {
                    Image(systemName: "clock.arrow.circlepath")
                        .font(.system(size: 28))
                        .foregroundStyle(.tertiary)
                    Text("还没有完成的下载")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 26)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(recent.prefix(6).enumerated()), id: \.element.id) { idx, item in
                        Button {
                            model.view = .history
                        } label: {
                            HStack(spacing: 9) {
                                IconBadge(systemName: "checkmark", tint: .green, size: 24)
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(item.filename)
                                        .font(.system(size: 12.5, weight: .medium))
                                        .lineLimit(1)
                                    Text(model.categoryName(item.category))
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                }
                                Spacer(minLength: 6)
                                VStack(alignment: .trailing, spacing: 1) {
                                    Text(formatSize(item.bytes))
                                        .font(.caption)
                                        .monospacedDigit()
                                    Text(formatTime(item.finishedAt))
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                        .monospacedDigit()
                                }
                            }
                            .padding(.vertical, 7)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        if idx < min(recent.count, 6) - 1 {
                            Divider().padding(.leading, 33)
                        }
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .sdmCard(padding: 16)
    }

    private var categoryCard: some View {
        let stats = Dictionary(uniqueKeysWithValues: (model.dashboard?.byCategory ?? []).map { ($0.id, $0) })
        let fallback = Dictionary(uniqueKeysWithValues: model.categoryStats.map { ($0.id, $0) })
        let maxBytes = max(1, model.categories.map { cat in
            (stats[cat.id] ?? fallback[cat.id])?.bytes ?? 0
        }.max() ?? 1)
        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("分类统计")
                    .font(.headline)
                Spacer()
                Button("管理分类") { model.view = .settings }
                    .buttonStyle(.plain)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            ScrollView {
                VStack(spacing: 10) {
                    ForEach(model.categories) { cat in
                        let key = cat.id
                        let row = stats[key] ?? fallback[key]
                        let bytes = row?.bytes ?? 0
                        let count = row?.count ?? 0
                        Button {
                            model.view = .category(key)
                        } label: {
                            HStack(spacing: 9) {
                                IconBadge(systemName: model.categoryIconName(key), tint: categoryTint(key), size: 24)
                                Text(cat.name)
                                    .font(.system(size: 12.5))
                                    .lineLimit(1)
                                    .frame(width: 60, alignment: .leading)
                                GeometryReader { geo in
                                    ZStack(alignment: .leading) {
                                        Capsule().fill(Color.primary.opacity(0.06))
                                        Capsule()
                                            .fill(categoryTint(key).opacity(0.75))
                                            .frame(width: max(bytes > 0 ? 4 : 0, geo.size.width * CGFloat(bytes) / CGFloat(maxBytes)))
                                    }
                                }
                                .frame(height: 6)
                                Text("\(count)")
                                    .font(.caption)
                                    .monospacedDigit()
                                    .foregroundStyle(.secondary)
                                    .frame(width: 24, alignment: .trailing)
                                Text(formatSize(bytes))
                                    .font(.caption)
                                    .monospacedDigit()
                                    .foregroundStyle(.secondary)
                                    .frame(width: 56, alignment: .trailing)
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .sdmCard(padding: 16)
    }
}

private struct ActiveTaskRow: View {
    let task: TaskItem

    var body: some View {
        HStack(spacing: 11) {
            IconBadge(systemName: categoryIcon(task.category), tint: categoryTint(task.category), size: 32)
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    Text(task.displayName)
                        .font(.system(size: 13, weight: .medium))
                        .lineLimit(1)
                    Spacer(minLength: 6)
                    Text(String(format: "%.0f%%", task.fraction * 100))
                        .font(.caption)
                        .monospacedDigit()
                        .foregroundStyle(.secondary)
                }
                ProgressView(value: task.fraction)
                    .progressViewStyle(.linear)
                    .tint(taskStateTint(task.state, connecting: task.connecting))
            }
            VStack(alignment: .trailing, spacing: 2) {
                Text(formatRate(task.speed))
                    .font(.caption)
                    .monospacedDigit()
                Text(task.stateText)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            .frame(width: 76, alignment: .trailing)
        }
        .padding(.vertical, 8)
        .contentShape(Rectangle())
    }
}
