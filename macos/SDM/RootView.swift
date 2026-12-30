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
            List(selection: $model.view) {
                Section("下载") {
                    ForEach([SidebarItem.dashboard, .all, .downloading, .completed, .failed], id: \.self) { item in
                        Label(item.title, systemImage: item.icon).tag(item)
                    }
                }
                Section("其他") {
                    ForEach([SidebarItem.history, .settings], id: \.self) { item in
                        Label(item.title, systemImage: item.icon).tag(item)
                    }
                }
            }
            .listStyle(.sidebar)
            .navigationSplitViewColumnWidth(min: 190, ideal: 210, max: 260)
            .safeAreaInset(edge: .bottom) { sidebarFooter }
        } detail: {
            detailContent
                .navigationTitle(model.view.title)
                .toolbar { toolbarContent }
        }
        .frame(minWidth: 820, minHeight: 540)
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

    @ViewBuilder
    private var detailContent: some View {
        switch model.view {
        case .dashboard:
            DashboardView()
        case .all, .downloading, .completed, .failed:
            TaskListView(filter: model.view)
        case .history:
            HistoryView()
        case .settings:
            SettingsView()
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
            Button {
                Task { await model.pauseAll() }
            } label: {
                Label("暂停全部", systemImage: "pause.fill")
            }
            .help("暂停全部")
            Button {
                Task { await model.resumeAll() }
            } label: {
                Label("继续全部", systemImage: "play.fill")
            }
            .help("继续全部")
        }
    }

    private var sidebarFooter: some View {
        VStack(alignment: .leading, spacing: 4) {
            Divider()
            HStack(spacing: 6) {
                Circle()
                    .fill(model.connected ? Color.green : Color.orange)
                    .frame(width: 7, height: 7)
                Text(model.connected ? "后台已连接" : "后台未连接")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Text(model.summaryText)
                .font(.caption)
                .foregroundStyle(.secondary)
                .monospacedDigit()
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder
    private var backendBanner: some View {
        if let message = model.backendMessage {
            HStack(spacing: 10) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .foregroundStyle(.orange)
                Text(message).font(.callout)
                Button("重试") {
                    Task { await model.reconnect() }
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 9)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 8))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.orange.opacity(0.4)))
            .padding(.top, 10)
        }
    }

    @ViewBuilder
    private var toastOverlay: some View {
        if let message = model.toastMessage {
            Text(message)
                .font(.callout)
                .foregroundStyle(.white)
                .padding(.horizontal, 14)
                .padding(.vertical, 9)
                .background(
                    (model.toastIsError ? Color.red.opacity(0.9) : Color.black.opacity(0.82)),
                    in: RoundedRectangle(cornerRadius: 8)
                )
                .padding(.bottom, 18)
                .transition(.opacity)
        }
    }
}

struct HistoryView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        Group {
            if model.history.isEmpty {
                ContentUnavailableView("还没有历史记录", systemImage: "clock", description: Text("下载完成或失败的任务会出现在这里。"))
            } else {
                List(model.history) { entry in
                    HStack(spacing: 10) {
                        Image(systemName: "doc")
                            .foregroundStyle(.secondary)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(entry.filename).lineLimit(1)
                            Text(entry.url)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                        }
                        Spacer()
                        Text(formatSize(entry.totalBytes))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .monospacedDigit()
                        Text(entry.state == "completed" ? "已完成" : entry.state)
                            .font(.caption)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Color.secondary.opacity(0.12), in: Capsule())
                        Text(formatTime(entry.finishedAt))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .monospacedDigit()
                    }
                    .contextMenu {
                        Button("复制链接") {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(entry.url, forType: .string)
                        }
                        Button("移除这条记录") {
                            Task {
                                _ = await model.callDict("remove_history_entry", [entry.id])
                                await model.refreshHistory()
                            }
                        }
                    }
                }
                .listStyle(.inset)
            }
        }
        .task { await model.refreshHistory() }
    }
}
