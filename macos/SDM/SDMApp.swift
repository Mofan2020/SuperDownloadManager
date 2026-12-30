import AppKit
import SwiftUI

final class SDMAppDelegate: NSObject, NSApplicationDelegate {
    private let appleScript = AppleScriptSupport()
    private var hideDockWhenClosed = false
    private var observers: [NSObjectProtocol] = []

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        appleScript.install()
        installObservers()
    }

    deinit {
        for token in observers {
            NotificationCenter.default.removeObserver(token)
        }
    }

    private func installObservers() {
        let nc = NotificationCenter.default
        observers.append(nc.addObserver(
            forName: NSWindow.didBecomeKeyNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.scheduleDockUpdate()
            }
        })
        observers.append(nc.addObserver(
            forName: NSWindow.willCloseNotification,
            object: nil,
            queue: .main
        ) { [weak self] note in
            MainActor.assumeIsolated {
                if let win = note.object as? NSWindow {
                    if win.isSheet || win.styleMask.contains(.nonactivatingPanel) {
                        return
                    }
                }
                self?.scheduleDockUpdate()
            }
        })
        observers.append(nc.addObserver(
            forName: .sdmDockVisibilitySettingChanged,
            object: nil,
            queue: .main
        ) { [weak self] note in
            MainActor.assumeIsolated {
                if let hide = note.userInfo?["hide"] as? Bool {
                    self?.hideDockWhenClosed = hide
                }
                self?.scheduleDockUpdate()
            }
        })
    }

    /// 关窗后留 0.15 秒宽限：cmd-W 后立刻点菜单栏图标重开时，Dock 不会闪一下。
    private func scheduleDockUpdate() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in
            MainActor.assumeIsolated {
                self?.updateDockVisibility()
            }
        }
    }

    private func updateDockVisibility() {
        if hideDockWhenClosed {
            let hasWindow = hasVisibleAppWindow()
            if hasWindow {
                if NSApp.activationPolicy() != .regular {
                    _ = NSApp.setActivationPolicy(.regular)
                }
            } else if NSApp.activationPolicy() != .accessory {
                _ = NSApp.setActivationPolicy(.accessory)
            }
        } else if NSApp.activationPolicy() != .regular {
            _ = NSApp.setActivationPolicy(.regular)
        }
    }

    /// 只数主窗口、剪贴板窗口这类普通窗口；面板、sheet、菜单栏弹出层不算。
    private func hasVisibleAppWindow() -> Bool {
        NSApp.windows.contains { win in
            guard win.isVisible, win.canBecomeKey, win.level == .normal else { return false }
            if win.isSheet || win.styleMask.contains(.nonactivatingPanel) { return false }
            return true
        }
    }
}

struct MenuBarContent: View {
    @EnvironmentObject var model: AppModel
    @Environment(\.openWindow) private var openWindow

    private func openMain(_ view: SidebarItem? = nil) {
        if let view { model.view = view }
        openWindow(id: "main")
        model.showMainWindow()
        // 窗口关闭后 SwiftUI 会重建 NSWindow，等它挂上来再激活一次。
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.18) {
            model.showMainWindow()
        }
    }

    var body: some View {
        Text(model.connected ? model.summaryText : "后台服务未连接")
        if model.connected {
            Text(summaryDetail)
        }
        Divider()
        Button("打开主窗口") { openMain() }
            .keyboardShortcut("0", modifiers: .command)
        Button("添加下载…") {
            openMain()
            model.showAddSheet = true
        }
        .keyboardShortcut("n", modifiers: .command)
        Button("计划任务…") { openMain(.schedule) }
        Button("设置…") { openMain(.settings) }
        Divider()
        Button("暂停全部") { Task { await model.pauseAll() } }
            .disabled(model.summary.activeCount == 0)
        Button("继续全部") { Task { await model.resumeAll() } }
        Divider()
        Button("在访达中显示下载目录") { revealDownloadsFolder() }
        Button("关于 Super Download Manager") {
            NSApp.orderFrontStandardAboutPanel(options: [
                .applicationName: "Super Download Manager",
                .applicationVersion: model.appVersion,
            ])
        }
        Divider()
        Button("退出 Super Download Manager") { NSApp.terminate(nil) }
            .keyboardShortcut("q", modifiers: .command)
    }

    private func revealDownloadsFolder() {
        Task {
            let res = await model.callDict("get_default_dir", ["auto"])
            let path = stringVal(res["path"])
            let folder = path.isEmpty
                ? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Downloads").path
                : path
            NSWorkspace.shared.open(URL(fileURLWithPath: folder))
        }
    }

    private var summaryDetail: String {
        if model.summary.activeCount > 0 {
            return "\(model.summary.activeCount) 个任务 · \(formatRate(model.summary.speed))"
        }
        return "当前没有下载任务"
    }
}

struct SDMCommands: Commands {
    @ObservedObject var model: AppModel
    @Environment(\.openWindow) private var openWindow

    var body: some Commands {
        CommandGroup(replacing: .newItem) {
            Button("添加下载…") {
                openWindow(id: "main")
                model.showMainWindow()
                model.showAddSheet = true
            }
            .keyboardShortcut("n", modifiers: .command)
        }
        CommandGroup(replacing: .appSettings) {
            Button("设置…") {
                model.view = .settings
                openWindow(id: "main")
                model.showMainWindow()
            }
            .keyboardShortcut(",", modifiers: .command)
        }
        CommandMenu("前往") {
            Button("概览") { go(.dashboard) }.keyboardShortcut("1", modifiers: .command)
            Button("全部下载") { go(.all) }.keyboardShortcut("2", modifiers: .command)
            Button("正在下载") { go(.downloading) }.keyboardShortcut("3", modifiers: .command)
            Button("历史记录") { go(.history) }.keyboardShortcut("4", modifiers: .command)
            Button("计划任务") { go(.schedule) }.keyboardShortcut("5", modifiers: .command)
            Divider()
            Button("刷新") {
                Task {
                    await model.refreshTasks()
                    await model.refreshDashboard()
                    await model.refreshSchedules()
                    await model.refreshSiteRules()
                }
            }
            .keyboardShortcut("r", modifiers: .command)
        }
    }

    private func go(_ view: SidebarItem) {
        model.view = view
        openWindow(id: "main")
        model.showMainWindow()
    }
}

@main
struct SDMApp: App {
    @NSApplicationDelegateAdaptor(SDMAppDelegate.self) private var appDelegate
    @StateObject private var model = AppModel()

    var body: some Scene {
        Window("Super Download Manager", id: "main") {
            RootView().environmentObject(model)
        }
        .defaultSize(width: 1140, height: 740)
        .commands {
            SDMCommands(model: model)
        }

        Window("从剪贴板下载？", id: "clipboard") {
            ClipboardView().environmentObject(model)
        }
        .windowResizability(.contentSize)
        .defaultPosition(.center)

        MenuBarExtra {
            MenuBarContent().environmentObject(model)
        } label: {
            HStack(spacing: 4) {
                Image(systemName: "arrow.down.circle")
                if model.summary.activeCount > 0 {
                    Text(formatRate(model.summary.speed))
                        .font(.caption)
                        .monospacedDigit()
                }
            }
        }
        .menuBarExtraStyle(.menu)
    }
}
