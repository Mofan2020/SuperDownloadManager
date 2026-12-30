import AppKit
import SwiftUI

func pickDirectoryPath() -> String? {
    let panel = NSOpenPanel()
    panel.canChooseDirectories = true
    panel.canChooseFiles = false
    panel.allowsMultipleSelection = false
    panel.canCreateDirectories = true
    panel.prompt = "选择"
    return panel.runModal() == .OK ? panel.url?.path : nil
}

struct AddDownloadView: View {
    @EnvironmentObject var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var url = ""
    @State private var filename = ""
    @State private var category = "auto"
    @State private var saveDir = ""
    @State private var threads = ""
    @State private var submitting = false
    @State private var errorText = ""
    @State private var userPickedDir = false

    private let categories: [(String, String)] = [
        ("auto", "自动"), ("other", "其他"), ("video", "视频"), ("music", "音乐"), ("pictures", "图片"),
        ("archives", "压缩包"), ("documents", "文档"), ("software", "软件"),
    ]

    private var trimmedURL: String {
        url.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 12) {
                IconBadge(systemName: "plus.circle.fill", tint: .accentColor, size: 40)
                VStack(alignment: .leading, spacing: 2) {
                    Text("添加下载")
                        .font(.title3.weight(.semibold))
                    Text("填入链接，按需调整文件名、分类、保存位置与线程数")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
            }

            VStack(alignment: .leading, spacing: 11) {
                FormRow(label: "链接") {
                    TextField("https://example.com/file.zip", text: $url, axis: .vertical)
                        .lineLimit(1...3)
                        .textFieldStyle(.roundedBorder)
                        .onSubmit { submit() }
                }
                FormRow(label: "文件名") {
                    TextField("可选，覆盖从链接推断的名字", text: $filename)
                        .textFieldStyle(.roundedBorder)
                }
                FormRow(label: "分类") {
                    Picker("", selection: $category) {
                        ForEach(categories, id: \.0) { item in
                            Text(item.1).tag(item.0)
                        }
                    }
                    .labelsHidden()
                    .frame(width: 180)
                }
                FormRow(label: "保存目录") {
                    HStack(spacing: 8) {
                        TextField("默认目录", text: $saveDir)
                            .textFieldStyle(.roundedBorder)
                        Button("选择…") {
                            if let path = pickDirectoryPath() {
                                saveDir = path
                                userPickedDir = true
                            }
                        }
                        if userPickedDir {
                            Button("恢复默认") {
                                userPickedDir = false
                                loadDefaultDir()
                            }
                        }
                    }
                }
                FormRow(label: "线程数") {
                    HStack(spacing: 8) {
                        TextField("默认", text: $threads)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 88)
                            .multilineTextAlignment(.trailing)
                        Text("1–128，留空使用默认线程数")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .sdmCard(padding: 16)

            if !errorText.isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: "exclamationmark.triangle.fill")
                    Text(errorText)
                }
                .font(.callout)
                .foregroundStyle(.red)
            }

            HStack(spacing: 10) {
                Spacer()
                Button("取消") { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button {
                    submit()
                } label: {
                    if submitting {
                        HStack(spacing: 6) {
                            ProgressView().controlSize(.small)
                            Text("正在添加…")
                        }
                    } else {
                        Label("开始下载", systemImage: "arrow.down.circle.fill")
                    }
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .disabled(submitting || trimmedURL.isEmpty)
            }
        }
        .padding(22)
        .frame(width: 560)
        .background(Color(nsColor: .windowBackgroundColor))
        .onAppear { loadDefaultDir() }
        .onChange(of: category) { _, _ in
            if !userPickedDir { loadDefaultDir() }
        }
    }

    private func loadDefaultDir() {
        let requestedCategory = category
        Task {
            let res = await model.callDict("get_default_dir", [requestedCategory])
            guard requestedCategory == category, !userPickedDir else { return }
            if let path = res["path"] as? String, !path.isEmpty {
                saveDir = path
            }
        }
    }

    private func submit() {
        guard !trimmedURL.isEmpty else { return }
        errorText = ""
        var options: [String: Any] = ["category": category]
        let name = filename.trimmingCharacters(in: .whitespacesAndNewlines)
        if !name.isEmpty { options["filename"] = name }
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
        submitting = true
        Task {
            let ok = await model.addTask(url: trimmedURL, options: options)
            submitting = false
            if ok {
                model.view = .all
                dismiss()
            } else {
                errorText = "添加失败，请检查链接、保存目录或后台日志。"
            }
        }
    }
}

struct FormRow<Content: View>: View {
    let label: String
    @ViewBuilder let content: Content

    init(label: String, @ViewBuilder content: () -> Content) {
        self.label = label
        self.content = content()
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(label)
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
                .frame(width: 72, alignment: .leading)
            content
        }
    }
}
