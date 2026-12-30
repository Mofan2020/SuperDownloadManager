import AppKit
import SwiftUI

struct SettingsView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                if model.schema.isEmpty {
                    ProgressView("读取设置项…").padding()
                }
                ForEach(Array(model.schema.enumerated()), id: \.offset) { _, section in
                    sectionView(section)
                }
            }
            .padding(24)
            .frame(maxWidth: 780, alignment: .leading)
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .task { await model.refreshSettings() }
    }

    @ViewBuilder
    private func sectionView(_ section: [String: Any]) -> some View {
        let id = stringVal(section["id"])
        let titleKey = stringVal(section["title_key"])
        VStack(alignment: .leading, spacing: 10) {
            Text(model.t(titleKey, fallbackTitle(id)))
                .font(.headline)
            switch id {
            case "categories":
                CategoriesSettingsView()
            case "browser_capture":
                BrowserCaptureSettingsView()
            case "about":
                AboutSettingsView()
            default:
                let fields = section["fields"] as? [[String: Any]] ?? []
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(fields.enumerated()), id: \.offset) { idx, field in
                        SettingRow(field: field)
                        if idx < fields.count - 1 { Divider() }
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 4)
                .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
                .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.08)))
            }
        }
    }

    private func fallbackTitle(_ id: String) -> String {
        switch id {
        case "general": return "通用"
        case "defaults": return "下载默认值"
        case "network": return "网络"
        case "categories": return "分类"
        case "browser_capture": return "浏览器接管"
        case "startup": return "启动"
        case "logs": return "日志"
        case "about": return "关于"
        default: return id
        }
    }
}

struct SettingRow: View {
    @EnvironmentObject var model: AppModel
    let field: [String: Any]

    private var key: String { stringVal(field["key"]) }
    private var type: String { stringVal(field["type"]) }
    private var label: String {
        if let explicit = field["label"] as? String, !explicit.isEmpty { return explicit }
        let k = stringVal(field["label_key"])
        return model.t(k, k.isEmpty ? key : k)
    }
    private var hint: String? {
        let k = stringVal(field["hint_key"])
        guard !k.isEmpty else { return nil }
        let value = model.t(k, "")
        return value.isEmpty ? nil : value
    }

    var body: some View {
        HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(label).font(.system(size: 13))
                if let hint {
                    Text(hint).font(.caption).foregroundStyle(.secondary)
                }
            }
            Spacer(minLength: 12)
            control
        }
        .padding(.vertical, 8)
    }

    @ViewBuilder
    private var control: some View {
        switch type {
        case "toggle":
            Toggle("", isOn: Binding(
                get: { boolVal(model.settings[key]) },
                set: { value in Task { await model.saveSetting(key, value) } }
            ))
            .labelsHidden()
            .toggleStyle(.switch)
        case "select":
            SelectControl(field: field, fieldKey: key)
        case "slider":
            SliderControl(field: field, fieldKey: key)
        case "bandwidth":
            BandwidthControl(fieldKey: key)
        case "number":
            NumberControl(fieldKey: key)
        case "text":
            TextControl(fieldKey: key)
        default:
            EmptyView()
        }
    }
}

struct SelectControl: View {
    @EnvironmentObject var model: AppModel
    let field: [String: Any]
    let fieldKey: String

    private var options: [[String: Any]] { field["options"] as? [[String: Any]] ?? [] }

    private func label(_ option: [String: Any]) -> String {
        if let explicit = option["label"] as? String { return explicit }
        let key = stringVal(option["label_key"])
        return model.t(key, key)
    }

    private func normalized(_ value: Any?) -> String {
        if let n = value as? NSNumber { return n.stringValue }
        if let s = value as? String { return s }
        return ""
    }

    var body: some View {
        let current = normalized(model.settings[fieldKey])
        Picker("", selection: Binding(
            get: { current },
            set: { chosen in
                guard let option = options.first(where: { normalized($0["value"]) == chosen }),
                      let value = option["value"] else { return }
                Task { await model.saveSetting(fieldKey, value) }
            }
        )) {
            ForEach(Array(options.enumerated()), id: \.offset) { _, option in
                Text(label(option)).tag(normalized(option["value"]))
            }
        }
        .labelsHidden()
        .frame(width: 190)
    }
}

struct NumberControl: View {
    @EnvironmentObject var model: AppModel
    let fieldKey: String
    @State private var text = ""
    @FocusState private var focused: Bool

    private var signature: String { stringVal(model.settings[fieldKey]) }

    var body: some View {
        TextField("", text: $text)
            .textFieldStyle(.roundedBorder)
            .frame(width: 90)
            .multilineTextAlignment(.trailing)
            .focused($focused)
            .onAppear { text = "\(intVal(model.settings[fieldKey]))" }
            .onChange(of: signature) { _, new in
                if !focused { text = new.isEmpty ? "\(intVal(model.settings[fieldKey]))" : new }
            }
            .onSubmit { commit() }
    }

    private func commit() {
        let trimmed = text.trimmingCharacters(in: .whitespaces)
        guard let value = Int(trimmed) else {
            text = "\(intVal(model.settings[fieldKey]))"
            return
        }
        Task { await model.saveSetting(fieldKey, value) }
    }
}

struct BandwidthControl: View {
    @EnvironmentObject var model: AppModel
    let fieldKey: String
    @State private var text = ""
    @FocusState private var focused: Bool

    private var signature: String { "\(intVal(model.settings[fieldKey]))" }

    var body: some View {
        HStack(spacing: 6) {
            TextField("0", text: $text)
                .textFieldStyle(.roundedBorder)
                .frame(width: 90)
                .multilineTextAlignment(.trailing)
                .focused($focused)
                .onSubmit { commit() }
            Text("KB/s").font(.caption).foregroundStyle(.secondary)
        }
        .onAppear { text = "\(intVal(model.settings[fieldKey]) / 1024)" }
        .onChange(of: signature) { _, _ in
            if !focused { text = "\(intVal(model.settings[fieldKey]) / 1024)" }
        }
    }

    private func commit() {
        let trimmed = text.trimmingCharacters(in: .whitespaces)
        guard let kbps = Double(trimmed), kbps >= 0 else {
            text = "\(intVal(model.settings[fieldKey]) / 1024)"
            return
        }
        Task { await model.saveSetting(fieldKey, Int(kbps * 1024)) }
    }
}

struct TextControl: View {
    @EnvironmentObject var model: AppModel
    let fieldKey: String
    @State private var text = ""
    @FocusState private var focused: Bool

    private var current: String { stringVal(model.settings[fieldKey]) }

    var body: some View {
        TextField("", text: $text)
            .textFieldStyle(.roundedBorder)
            .frame(width: 260)
            .focused($focused)
            .onSubmit { Task { await model.saveSetting(fieldKey, text) } }
            .onAppear { text = current }
            .onChange(of: current) { _, new in
                if !focused { text = new }
            }
    }
}

struct SliderControl: View {
    @EnvironmentObject var model: AppModel
    let field: [String: Any]
    let fieldKey: String
    @State private var value: Double = 0
    @State private var dragging = false

    private var lower: Double { max(0, doubleVal(field["min"])) }
    private var upper: Double {
        let maxValue = doubleVal(field["max"])
        return maxValue > lower ? maxValue : lower + 1
    }

    var body: some View {
        HStack(spacing: 8) {
            Slider(value: $value, in: lower...upper, step: 1, onEditingChanged: { editing in
                dragging = editing
                if !editing {
                    Task { await model.saveSetting(fieldKey, Int(value)) }
                }
            })
            .frame(width: 170)
            Text("\(Int(value))")
                .font(.caption)
                .monospacedDigit()
                .frame(width: 34, alignment: .trailing)
        }
        .onAppear { value = doubleVal(model.settings[fieldKey]) }
        .onChange(of: doubleVal(model.settings[fieldKey])) { _, new in
            if !dragging { value = new }
        }
    }
}

struct CategoriesSettingsView: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("下载会自动按文件类型分到对应分类目录；分类开关和默认下载位置在「下载默认值 / 通用」里调。")
                .font(.caption)
                .foregroundStyle(.secondary)
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 110), spacing: 8)], alignment: .leading, spacing: 8) {
                ForEach(["视频", "音乐", "图片", "压缩包", "文档", "软件", "其他"], id: \.self) { name in
                    Text(name)
                        .font(.system(size: 13))
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 8)
                        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 6))
                }
            }
        }
        .padding(14)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.08)))
    }
}

struct BrowserCaptureSettingsView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let error = model.browserCapture["error"] as? String, !error.isEmpty {
                Text(error).font(.caption).foregroundStyle(.red)
            }
            HStack(spacing: 8) {
                TextField("配对 token", text: .constant(stringVal(model.browserCapture["token"])))
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.caption, design: .monospaced))
                Button("复制") {
                    copyToPasteboard(stringVal(model.browserCapture["token"]))
                }
                Button("重置") {
                    Task {
                        let res = await model.callDict("reset_pair_token")
                        if boolVal(res["ok"]) { await model.refreshBrowserCapture() }
                    }
                }
            }
            Text("Chrome / Firefox 装好原生消息宿主后自动配对；Safari 和油猴脚本用这个 token。")
                .font(.caption)
                .foregroundStyle(.secondary)

            let browsers = model.browserCapture["browsers"] as? [[String: Any]] ?? []
            if !browsers.isEmpty {
                Divider()
                ForEach(Array(browsers.enumerated()), id: \.offset) { _, browser in
                    browserRow(browser)
                }
            }

            Divider()
            Text("油猴脚本（Tampermonkey / Violentmonkey）")
                .font(.system(size: 13, weight: .medium))
            Text("不想安装未签名扩展时，把脚本装进油猴管理器即可接管下载，脚本已填入当前 token。")
                .font(.caption)
                .foregroundStyle(.secondary)
            HStack(spacing: 8) {
                Button("复制脚本") {
                    copyToPasteboard(stringVal(model.userscript["script"]))
                }
                Button("保存脚本文件…") { saveUserscript() }
                if boolVal(model.userscript["available"]) == false {
                    Text("找不到脚本文件").font(.caption).foregroundStyle(.red)
                }
            }
        }
        .padding(14)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.08)))
        .task { await model.refreshBrowserCapture() }
    }

    @ViewBuilder
    private func browserRow(_ browser: [String: Any]) -> some View {
        let id = stringVal(browser["id"])
        let installed = boolVal(browser["installed"])
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(stringVal(browser["label"])).font(.system(size: 13, weight: .medium))
                Text(installed ? "已安装" : "未安装")
                    .font(.caption)
                    .foregroundStyle(installed ? Color.green : Color.secondary)
            }
            Spacer()
            Button("加载/更新扩展") {
                Task {
                    let res = await model.callDict("install_browser_extension", [id])
                    if boolVal(res["ok"]) {
                        _ = await model.callDict("open_browser_extension_folder", [id])
                        await model.refreshBrowserCapture()
                    }
                }
            }
            if !stringVal(browser["extensions_url"]).isEmpty {
                Button("扩展管理页") {
                    Task { _ = await model.callDict("open_browser_extensions_page", [id]) }
                }
            }
        }
    }

    private func copyToPasteboard(_ text: String) {
        guard !text.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        model.showToast("已复制到剪贴板", error: false)
    }

    private func saveUserscript() {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = "sdm-capture.user.js"
        if panel.runModal() == .OK, let url = panel.url {
            let dir = url.deletingLastPathComponent().path
            Task {
                let res = await model.callDict("save_userscript", [dir])
                if boolVal(res["ok"]) {
                    model.showToast("脚本已保存：\(stringVal(res["path"]))", error: false)
                } else {
                    model.showToast(stringVal(res["error"] ?? "保存失败"), error: true)
                }
            }
        }
    }
}

struct AboutSettingsView: View {
    @EnvironmentObject var model: AppModel
    @State private var checking = false
    @State private var latest: [String: Any] = [:]

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                Image(systemName: "arrow.down.circle.fill")
                    .font(.system(size: 34))
                    .foregroundStyle(.tint)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Super Download Manager").font(.headline)
                    Text("版本 \(model.appVersion.isEmpty ? "—" : model.appVersion)").font(.caption).foregroundStyle(.secondary)
                }
            }
            HStack(spacing: 8) {
                Button("检查更新") {
                    Task {
                        checking = true
                        let res = await model.callDict("check_for_update")
                        checking = false
                        if boolVal(res["available"]) {
                            latest = res
                            model.showToast("发现新版本 \(stringVal(res["latest"] ?? res["tag"]))", error: false)
                        } else if boolVal(res["ok"]) || res["ok"] == nil {
                            latest = [:]
                            model.showToast("已经是最新版本", error: false)
                        }
                    }
                }
                .disabled(checking)
                if checking { ProgressView().controlSize(.small) }
                if boolVal(latest["available"]) {
                    Button("下载并安装更新") {
                        Task { _ = await model.callDict("start_update") }
                    }
                    .buttonStyle(.borderedProminent)
                }
            }
            if let latestVersion = latest["latest"] as? String, boolVal(latest["available"]) {
                Text("最新版本：\(latestVersion)").font(.caption).foregroundStyle(.secondary)
            }
            if let notes = latest["notes"] as? String, !notes.isEmpty {
                Text(notes).font(.caption).foregroundStyle(.secondary).lineLimit(6)
            }
            let stage = stringVal(model.updateState["stage"])
            if !stage.isEmpty && stage != "idle" {
                Text("更新状态：\(stage)").font(.caption).foregroundStyle(.secondary)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.primary.opacity(0.08)))
    }
}
