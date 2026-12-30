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
    @State private var successText = ""

    private let categories: [(String, String)] = [
        ("auto", "自动"), ("other", "其他"), ("video", "视频"), ("music", "音乐"), ("pictures", "图片"),
        ("archives", "压缩包"), ("documents", "文档"), ("software", "软件"),
    ]

    private var candidate: ClipboardCandidate? { model.clipboardCandidate }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            header
            if let candidate {
                urlCard(candidate)
                optionsCard
                if !errorText.isEmpty {
                    HStack(spacing: 6) {
                        Image(systemName: "exclamationmark.triangle.fill")
                        Text(errorText)
                    }
                    .font(.callout)
                    .foregroundStyle(.red)
                }
                if !successText.isEmpty {
                    HStack(spacing: 6) {
                        Image(systemName: "checkmark.circle.fill")
                        Text(successText)
                    }
                    .font(.callout)
                    .foregroundStyle(.green)
                }
                footer(candidate)
            } else {
                ContentUnavailableView(
                    "当前没有待确认的链接",
                    systemImage: "doc.on.clipboard",
                    description: Text("复制一个文件下载链接后，新的确认窗口会出现在这里。")
                )
                .frame(maxWidth: .infinity)
                .padding(.vertical, 18)
                HStack {
                    Spacer()
                    Button("关闭") { dismissWindow(id: "clipboard") }
                        .keyboardShortcut(.cancelAction)
                }
            }
        }
        .padding(20)
        .frame(width: 470)
        .background(Color(nsColor: .windowBackgroundColor))
        .onAppear { loadCandidate() }
        .onChange(of: model.clipboardCandidate?.url) { _, _ in loadCandidate() }
        .onChange(of: category) { _, _ in loadDefaultDir() }
    }

    private var header: some View {
        HStack(spacing: 12) {
            IconBadge(systemName: "doc.on.clipboard.fill", tint: .orange, size: 40)
            VStack(alignment: .leading, spacing: 2) {
                Text("从剪贴板下载？")
                    .font(.title3.weight(.semibold))
                Text(candidate == nil ? "剪贴板监听器没有待确认的链接" : "检测到可下载的链接，确认后加入队列")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
        }
    }

    private func urlCard(_ candidate: ClipboardCandidate) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "link")
                    .foregroundStyle(.secondary)
                Text(candidate.filename?.isEmpty == false ? candidate.filename! : "未命名文件")
                    .font(.system(size: 13, weight: .medium))
                    .lineLimit(1)
            }
            Text(candidate.url)
                .font(.system(.caption, design: .monospaced))
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
                .lineLimit(4)
                .truncationMode(.middle)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.08), lineWidth: 1)
        )
    }

    private var optionsCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            FormRow(label: "分类") {
                Picker("", selection: $category) {
                    ForEach(categories, id: \.0) { item in
                        Text(item.1).tag(item.0)
                    }
                }
                .labelsHidden()
                .frame(width: 170)
            }
            FormRow(label: "保存路径") {
                HStack(spacing: 8) {
                    TextField("默认目录", text: $saveDir)
                        .textFieldStyle(.roundedBorder)
                    Button("选择…") {
                        if let path = pickDirectoryPath() { saveDir = path }
                    }
                }
            }
            FormRow(label: "线程数") {
                HStack(spacing: 8) {
                    TextField("32", text: $threads)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 80)
                        .multilineTextAlignment(.trailing)
                    Text("1–128")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            Divider()
            Toggle(isOn: $disableMonitor) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("停止监听剪贴板")
                        .font(.system(size: 12))
                    Text("处理完这次之后不再自动弹出剪贴板窗口")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }
            .toggleStyle(.switch)
            .controlSize(.small)
        }
        .sdmCard(padding: 14)
    }

    private func footer(_ candidate: ClipboardCandidate) -> some View {
        HStack(spacing: 10) {
            Spacer()
            Button("跳过") { skip() }
                .keyboardShortcut(.cancelAction)
                .disabled(busy || !successText.isEmpty)
            Button {
                submit(candidate)
            } label: {
                if busy {
                    HStack(spacing: 6) {
                        ProgressView().controlSize(.small)
                        Text("正在添加…")
                    }
                } else {
                    Label("下载", systemImage: "arrow.down.circle.fill")
                }
            }
            .buttonStyle(.borderedProminent)
            .keyboardShortcut(.defaultAction)
            .disabled(busy || !successText.isEmpty)
        }
    }

    private func loadCandidate() {
        guard let candidate else { return }
        errorText = ""
        successText = ""
        if let cat = candidate.category, !cat.isEmpty { category = cat }
        threads = "\(candidate.defaultThreads)"
        loadDefaultDir()
    }

    private func loadDefaultDir() {
        let requested = category
        Task {
            let res = await model.callDict("get_default_dir", [requested])
            guard requested == category else { return }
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
        let threadText = threads.trimmingCharacters(in: .whitespacesAndNewlines)
        if !threadText.isEmpty {
            guard let n = Int(threadText), n >= 1, n <= 128 else {
                errorText = "线程数需要是 1 到 128 之间的整数。"
                return
            }
            options["max_threads"] = n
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
            successText = "已加入下载队列"
            model.showToast("已加入下载队列", error: false)
            try? await Task.sleep(nanoseconds: 800_000_000)
            dismissWindow(id: "clipboard")
        }
    }
}
