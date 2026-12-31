import AppKit
import SwiftUI

struct WindowCapture: NSViewRepresentable {
    let onWindow: (NSWindow?) -> Void

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        DispatchQueue.main.async { onWindow(view.window) }
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        DispatchQueue.main.async { onWindow(nsView.window) }
    }
}

struct RootView: View {
    @EnvironmentObject var model: AppModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        NavigationSplitView {
            sidebar
        } detail: {
            detailContent
                .navigationTitle(model.viewTitle(model.view))
                .navigationSubtitle(navigationSubtitle)
                .toolbar { toolbarContent }
        }
        .frame(minWidth: 920, minHeight: 580)
        .sheet(isPresented: $model.showAddSheet) {
            AddDownloadView().environmentObject(model)
        }
        .task { await model.start() }
        .onChange(of: model.clipboardOpenTrigger) { _, _ in
            openWindow(id: "clipboard")
            NSApp.activate(ignoringOtherApps: true)
        }
        .onOpenURL { url in
            Task { await model.handleOpenURL(url) }
        }
        .background(WindowCapture { window in
            model.mainWindow = window
        })
        .overlay(alignment: .top) { backendBanner }
        .overlay(alignment: .bottom) { toastOverlay }
    }

    private var sidebar: some View {
        List(selection: $model.view) {
            Section {
                SidebarRow(item: .dashboard, count: nil)
            }
            Section("下载") {
                ForEach(SidebarItem.stateItems, id: \.self) { item in
                    SidebarRow(item: item, count: model.count(for: item))
                }
            }
            Section("分类") {
                ForEach(model.categories) { category in
                    SidebarRow(
                        item: .category(category.id),
                        count: model.count(for: .category(category.id)),
                        titleOverride: category.name,
                        iconOverride: model.categoryIconName(category.id),
                        tintOverride: categoryTint(category.id)
                    )
                }
            }
            Section("其他") {
                SidebarRow(item: .history, count: nil)
                SidebarRow(item: .schedule, count: model.schedules.isEmpty ? nil : model.schedules.count)
            }
            Section {
                SidebarRow(item: .settings, count: nil)
            }
        }
        .listStyle(.sidebar)
        .navigationSplitViewColumnWidth(min: 205, ideal: 225, max: 270)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            sidebarFooter
        }
    }

    private var navigationSubtitle: String {
        switch model.view {
        case .dashboard:
            return "下载状态一览"
        case .history:
            return "\(model.history.count) 条记录"
        case .schedule:
            return model.schedules.isEmpty ? "定时自动开始下载" : "\(model.schedules.count) 个计划"
        case .settings:
            return "下载、外观与浏览器接管"
        default:
            if let count = model.count(for: model.view) {
                return "\(count) 个任务"
            }
            return ""
        }
    }

    @ViewBuilder
    private var detailContent: some View {
        switch model.view {
        case .dashboard:
            DashboardView()
        case .history:
            HistoryView()
        case .schedule:
            ScheduleView()
        case .settings:
            SettingsView()
        default:
            if model.view.isTaskFilter {
                TaskListView(filter: model.view)
            } else {
                DashboardView()
            }
        }
    }

    @ToolbarContentBuilder
    private var toolbarContent: some ToolbarContent {
        ToolbarItemGroup(placement: .primaryAction) {
            Button {
                model.showAddSheet = true
            } label: {
                Label("添加下载", systemImage: "plus")
            }
            .help("添加下载 (⌘N)")

            if model.view.isTaskFilter {
                Menu {
                    Button {
                        Task { await model.pauseAll() }
                    } label: {
                        Label("暂停全部", systemImage: "pause")
                    }
                    Button {
                        Task { await model.resumeAll() }
                    } label: {
                        Label("继续全部", systemImage: "play")
                    }
                    Divider()
                    Button {
                        Task { await model.clearCompleted() }
                    } label: {
                        Label("清空已完成", systemImage: "checkmark.circle")
                    }
                } label: {
                    Label("任务操作", systemImage: "ellipsis.circle")
                }
                .help("任务操作")
            }
        }
    }

    private var sidebarFooter: some View {
        VStack(spacing: 0) {
            Divider()
            HStack(spacing: 9) {
                ZStack {
                    Circle()
                        .fill((model.connected ? Color.green : Color.orange).opacity(0.16))
                        .frame(width: 26, height: 26)
                    Circle()
                        .fill(model.connected ? Color.green : Color.orange)
                        .frame(width: 8, height: 8)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text(model.connected ? "后台服务已连接" : "后台服务未连接")
                        .font(.caption.weight(.medium))
                    Text(model.summaryText)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .monospacedDigit()
                        .lineLimit(1)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 10)
        }
        .background(.bar)
    }

    @ViewBuilder
    private var backendBanner: some View {
        if let message = model.backendMessage {
            HStack(spacing: 10) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .foregroundStyle(.orange)
                Text(message)
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 8)
                Button("重试") {
                    Task { await model.reconnect() }
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(Color.orange.opacity(0.35), lineWidth: 1)
            )
            .shadow(color: .black.opacity(0.12), radius: 12, y: 4)
            .frame(maxWidth: 560)
            .padding(.top, 12)
        }
    }

    @ViewBuilder
    private var toastOverlay: some View {
        if let message = model.toastMessage {
            HStack(spacing: 8) {
                Image(systemName: model.toastIsError ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                    .foregroundStyle(model.toastIsError ? Color.red : Color.green)
                Text(message)
                    .font(.callout)
                    .lineLimit(2)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .strokeBorder(Color.primary.opacity(0.08), lineWidth: 1)
            )
            .shadow(color: .black.opacity(0.14), radius: 14, y: 5)
            .padding(.bottom, 18)
            .transition(.move(edge: .bottom).combined(with: .opacity))
        }
    }
}

struct SidebarRow: View {
    let item: SidebarItem
    let count: Int?
    var titleOverride: String? = nil
    var iconOverride: String? = nil
    var tintOverride: Color? = nil

    var body: some View {
        HStack(spacing: 9) {
            Image(systemName: iconOverride ?? item.icon)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(tintOverride ?? item.tint)
                .frame(width: 19)
            Text(titleOverride ?? item.title)
                .font(.system(size: 13))
                .lineLimit(1)
            Spacer(minLength: 4)
            if let count {
                Text("\(count)")
                    .font(.system(size: 11).monospacedDigit())
                    .foregroundStyle(count > 0 ? Color.secondary : Color.secondary.opacity(0.45))
            }
        }
        .padding(.vertical, 1)
        .tag(item)
    }
}

struct HistoryView: View {
    @EnvironmentObject var model: AppModel
    @State private var searchText = ""

    private var filtered: [HistoryEntry] {
        let q = searchText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return model.history }
        return model.history.filter {
            $0.filename.lowercased().contains(q) || $0.url.lowercased().contains(q)
        }
    }

    var body: some View {
        VStack(spacing: 0) {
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
                            Image(systemName: "xmark.circle.fill").foregroundStyle(.tertiary)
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
                Spacer()
                if !model.history.isEmpty {
                    Button(role: .destructive) {
                        Task {
                            _ = await model.callDict("clear_history", [])
                            await model.refreshHistory()
                        }
                    } label: {
                        Label("清空历史", systemImage: "trash")
                    }
                    .controlSize(.small)
                }
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            Divider()
            if filtered.isEmpty {
                ContentUnavailableView(
                    searchText.isEmpty ? "还没有历史记录" : "没有匹配的记录",
                    systemImage: "clock.arrow.circlepath",
                    description: Text(searchText.isEmpty ? "下载完成或失败的任务会出现在这里。" : "换一个关键词试试。")
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                List(filtered) { entry in
                    HistoryRow(entry: entry)
                        .listRowInsets(EdgeInsets(top: 6, leading: 14, bottom: 6, trailing: 14))
                        .contextMenu {
                            Button("复制链接") {
                                NSPasteboard.general.clearContents()
                                NSPasteboard.general.setString(entry.url, forType: .string)
                            }
                            if !entry.destination.isEmpty {
                                Button("打开文件") {
                                    NSWorkspace.shared.open(URL(fileURLWithPath: entry.destination))
                                }
                                Button("在访达中显示") {
                                    NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: entry.destination)])
                                }
                            }
                            Divider()
                            Button(role: .destructive) {
                                Task {
                                    _ = await model.callDict("remove_history_entry", [entry.id])
                                    await model.refreshHistory()
                                }
                            } label: {
                                Label("移除这条记录", systemImage: "trash")
                            }
                        }
                }
                .listStyle(.inset)
            }
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .task { await model.refreshHistory() }
    }
}

private struct HistoryRow: View {
    let entry: HistoryEntry

    var body: some View {
        HStack(spacing: 12) {
            IconBadge(
                systemName: entry.state == "completed" ? "checkmark.circle.fill" : "exclamationmark.triangle.fill",
                tint: entry.state == "completed" ? .green : .orange,
                size: 32
            )
            VStack(alignment: .leading, spacing: 2) {
                Text(entry.filename)
                    .font(.system(size: 13, weight: .medium))
                    .lineLimit(1)
                Text(entry.url)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            Spacer(minLength: 12)
            Text(formatSize(entry.totalBytes))
                .font(.caption)
                .foregroundStyle(.secondary)
                .monospacedDigit()
            PillLabel(text: entry.state == "completed" ? "已完成" : entry.state, tint: entry.state == "completed" ? .green : .orange)
            Text(formatDateTime(entry.finishedAt))
                .font(.caption)
                .foregroundStyle(.secondary)
                .monospacedDigit()
                .frame(width: 86, alignment: .trailing)
        }
        .padding(.vertical, 2)
    }
}
