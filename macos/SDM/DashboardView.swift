import SwiftUI

struct StatCard: View {
    let title: String
    let value: String
    let icon: String

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: icon)
                    .foregroundStyle(.secondary)
                Text(title)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Text(value)
                .font(.system(size: 22, weight: .semibold))
                .monospacedDigit()
                .lineLimit(1)
                .minimumScaleFactor(0.6)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.08)))
    }
}

struct DashboardView: View {
    @EnvironmentObject var model: AppModel
    @State private var quickURL = ""

    private var activeTasks: [TaskItem] {
        model.tasks.filter { $0.state == "downloading" || $0.state == "queued" }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                quickAdd
                statsGrid
                if !activeTasks.isEmpty { activeSection }
                recentSection
            }
            .padding(24)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .task { await model.refreshDashboard() }
    }

    private var quickAdd: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("快速添加")
                .font(.headline)
            HStack(spacing: 8) {
                TextField("粘贴下载链接，回车开始", text: $quickURL)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit { submitQuickAdd() }
                Button("下载") { submitQuickAdd() }
                    .buttonStyle(.borderedProminent)
                    .disabled(quickURL.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
    }

    private func submitQuickAdd() {
        let url = quickURL.trimmingCharacters(in: .whitespacesAndNewlines)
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
        return LazyVGrid(columns: [GridItem(.adaptive(minimum: 160), spacing: 12)], spacing: 12) {
            StatCard(title: "正在下载", value: "\(stats?.activeCount ?? model.summary.activeCount)", icon: "arrow.down.circle")
            StatCard(title: "当前速度", value: formatRate(model.summary.speed), icon: "speedometer")
            StatCard(title: "今日完成", value: "\(stats?.todayDownloads ?? 0) 个", icon: "checkmark.circle")
            StatCard(title: "今日流量", value: formatSize(stats?.todayBytes ?? 0), icon: "chart.bar")
            StatCard(title: "累计下载", value: "\(stats?.totalDownloads ?? model.history.count) 个", icon: "tray.full")
            StatCard(title: "累计流量", value: formatSize(stats?.totalBytes ?? 0), icon: "internaldrive")
        }
    }

    private var activeSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("正在下载")
                .font(.headline)
            VStack(spacing: 8) {
                ForEach(activeTasks.prefix(5)) { task in
                    HStack(spacing: 10) {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(task.displayName).lineLimit(1)
                            ProgressView(value: task.fraction)
                                .progressViewStyle(.linear)
                        }
                        VStack(alignment: .trailing, spacing: 2) {
                            Text(formatRate(task.speed)).font(.caption).monospacedDigit()
                            Text(task.stateText).font(.caption2).foregroundStyle(.secondary)
                        }
                        .frame(width: 96, alignment: .trailing)
                    }
                    .padding(10)
                    .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 8))
                }
            }
        }
    }

    @ViewBuilder
    private var recentSection: some View {
        let recent = model.dashboard?.recent ?? []
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("最近完成").font(.headline)
                Spacer()
                Button("查看全部") { model.view = .history }
                    .buttonStyle(.link)
            }
            if recent.isEmpty {
                Text("还没有完成的下载。")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .padding(.vertical, 8)
            } else {
                VStack(spacing: 6) {
                    ForEach(recent.prefix(6)) { item in
                        HStack(spacing: 10) {
                            Image(systemName: item.state == "completed" ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                                .foregroundStyle(item.state == "completed" ? Color.green : Color.orange)
                            Text(item.filename).lineLimit(1)
                            Spacer()
                            Text(formatSize(item.bytes))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .monospacedDigit()
                            Text(formatTime(item.finishedAt))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .monospacedDigit()
                        }
                        .padding(.vertical, 5)
                        .contentShape(Rectangle())
                        .onTapGesture { model.view = .history }
                    }
                }
                .padding(12)
                .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
                .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.08)))
            }
        }
    }
}
