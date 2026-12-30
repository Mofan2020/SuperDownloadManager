import AppKit
import SwiftUI

final class SDMAppDelegate: NSObject, NSApplicationDelegate {
    private let appleScript = AppleScriptSupport()

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        appleScript.install()
    }
}

struct MenuBarContent: View {
    @EnvironmentObject var model: AppModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        Text(model.summaryText)
        Divider()
        Button("打开主窗口") {
            openWindow(id: "main")
            model.showMainWindow()
        }
        Button("添加下载…") {
            openWindow(id: "main")
            model.showMainWindow()
            model.showAddSheet = true
        }
        Divider()
        Button("暂停全部") { Task { await model.pauseAll() } }
        Button("继续全部") { Task { await model.resumeAll() } }
        Divider()
        Button("退出") { NSApp.terminate(nil) }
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
        .defaultSize(width: 1120, height: 720)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("添加下载…") {
                    model.showAddSheet = true
                }
                .keyboardShortcut("n", modifiers: .command)
            }
        }

        Window("从剪贴板下载？", id: "clipboard") {
            ClipboardView().environmentObject(model)
        }
        .windowResizability(.contentSize)
        .defaultPosition(.center)

        MenuBarExtra {
            MenuBarContent().environmentObject(model)
        } label: {
            Image(systemName: "arrow.down.circle")
        }
        .menuBarExtraStyle(.menu)
    }
}
