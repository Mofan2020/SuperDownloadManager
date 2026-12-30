import AppKit
import SwiftUI

struct ClipboardView: View {
    @EnvironmentObject var model: AppModel
    @Environment(\.dismissWindow) private var dismissWindow
    @State private var category = "auto"
    @State private var saveDir = ""
    @State private var threads = "32"
    @State private var disableMonitor = false
    @State private var busy = false
    @State private var errorText = ""

    private let categories: [(String, String)] = [
        ("auto", "自动"), ("other", "其他"), ("video", "视频"), ("music", "音乐"), ("pictures", "图片"),
        ("archives", "压缩包"), ("documents", "文档"), ("software", "软件"),
    ]

    private var candidate: ClipboardCandidate? { model.clipboardCandidate }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("从剪贴板下载？")
                .font(.title3.weight(.semibold))
            if let candidate {
                Text(candidate.url)
                    .font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled)
                    .lineLimit(4)
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 6))
                    .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color.primary.opacity(0.12)))
                Form {
                    Picker("保存到分类", selection: $category) {
                        ForEach(categories, id: \.0) { item in
                            Text(item.1).tag(item.0)
                        }
                    }
                    HStack(spacing: 8) {
                        TextField("保存路径", text: $saveDir)
                        Button("选择…") {
                            if let path = pickDirectoryPath() { saveDir = path }
                        }
                    }
                    TextField("本下载的线程数", text: $threads)
                    Toggle("停止监听剪贴板", isOn: $disableMonitor)
                }
                if !errorText.isEmpty {
                    Text(errorText).font(.callout).foregroundStyle(.red)
                }
                HStack {
                    Spacer()
                    Button("跳过") { skip() }
                    Button("下载") { submit(candidate) }
                        .buttonStyle(.borderedProminent)
                        .disabled(busy)
                }
            } else {
                Text("当前没有待确认的剪贴板链接。")
                    .foregroundStyle(.secondary)
                HStack {
                    Spacer()
                    Button("关闭") { dismissWindow(id: "clipboard") }
                }
            }
        }
        .padding(20)
        .frame(width: 430)
        .onAppear { loadCandidate() }
        .onChange(of: model.clipboardCandidate?.url) { _, _ in loadCandidate() }
        .onChange(of: category) { _, _ in loadDefaultDir() }
    }

    private func loadCandidate() {
        guard let candidate else { return }
        errorText = ""
        if let cat = candidate.category, !cat.isEmpty { category = cat }
        threads = "\(candidate.defaultThreads)"
        loadDefaultDir()
    }

    private func loadDefaultDir() {
        Task {
            let res = await model.callDict("get_default_dir", [category])
            if let path = res["path"] as? String, !path.isEmpty { saveDir = path }
        }
    }

    private func skip() {
        Task {
            if disableMonitor {
                _ = await model.saveSetting("capture_clipboard", false)
            }
            _ = await model.callDict("dismiss_clipboard_candidate")
            model.clipboardCandidate = nil
            dismissWindow(id: "clipboard")
        }
    }

    private func submit(_ candidate: ClipboardCandidate) {
        errorText = ""
        var options: [String: Any] = ["category": category]
        if let name = candidate.filename, !name.isEmpty { options["filename"] = name }
        let dir = saveDir.trimmingCharacters(in: .whitespacesAndNewlines)
        if !dir.isEmpty { options["save_dir"] = dir }
        if let n = Int(threads.trimmingCharacters(in: .whitespaces)), n > 0 {
            options["max_threads"] = min(n, 128)
        }
        busy = true
        Task {
            let res = await model.callDict("create_task", [candidate.url, options])
            busy = false
            if boolVal(res["ok"]) == false {
                errorText = stringVal(res["error"] ?? "添加失败")
                return
            }
            if disableMonitor {
                _ = await model.saveSetting("capture_clipboard", false)
            }
            _ = await model.callDict("dismiss_clipboard_candidate")
            model.clipboardCandidate = nil
            model.view = .all
            await model.refreshTasks()
            dismissWindow(id: "clipboard")
        }
    }
}
