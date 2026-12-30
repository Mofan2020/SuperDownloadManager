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

    private let categories: [(String, String)] = [
        ("auto", "自动"), ("other", "其他"), ("video", "视频"), ("music", "音乐"), ("pictures", "图片"),
        ("archives", "压缩包"), ("documents", "文档"), ("software", "软件"),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("添加下载")
                .font(.title3.weight(.semibold))
            Form {
                TextField("下载链接", text: $url, prompt: Text("https://example.com/file.zip"))
                TextField("文件名（可选）", text: $filename)
                Picker("分类", selection: $category) {
                    ForEach(categories, id: \.0) { item in
                        Text(item.1).tag(item.0)
                    }
                }
                HStack(spacing: 8) {
                    TextField("保存目录", text: $saveDir)
                    Button("选择…") {
                        if let path = pickDirectoryPath() { saveDir = path }
                    }
                }
                TextField("线程数（可选，1–128）", text: $threads)
            }
            if !errorText.isEmpty {
                Text(errorText).font(.callout).foregroundStyle(.red)
            }
            HStack {
                Spacer()
                Button("取消") { dismiss() }
                Button("添加") { submit() }
                    .buttonStyle(.borderedProminent)
                    .disabled(submitting || url.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20)
        .frame(width: 500)
        .onAppear { loadDefaultDir() }
        .onChange(of: category) { _, _ in loadDefaultDir() }
    }

    private func loadDefaultDir() {
        Task {
            let res = await model.callDict("get_default_dir", [category])
            if let path = res["path"] as? String, !path.isEmpty {
                saveDir = path
            }
        }
    }

    private func submit() {
        let trimmedURL = url.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedURL.isEmpty else { return }
        errorText = ""
        var options: [String: Any] = ["category": category]
        let name = filename.trimmingCharacters(in: .whitespacesAndNewlines)
        if !name.isEmpty { options["filename"] = name }
        let dir = saveDir.trimmingCharacters(in: .whitespacesAndNewlines)
        if !dir.isEmpty { options["save_dir"] = dir }
        if let n = Int(threads.trimmingCharacters(in: .whitespacesAndNewlines)), n > 0 {
            options["max_threads"] = min(n, 128)
        }
        submitting = true
        Task {
            let ok = await model.addTask(url: trimmedURL, options: options)
            submitting = false
            if ok {
                model.view = .all
                dismiss()
            } else {
                errorText = "添加失败，请检查链接、保存目录或查看日志。"
            }
        }
    }
}
