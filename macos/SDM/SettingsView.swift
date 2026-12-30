import AppKit
import SwiftUI

enum SettingsSection: String, CaseIterable, Identifiable {
    case general, defaults, network, categories, siteRules, browserCapture, startup, logs, about

    var id: String { rawValue }

    var title: String {
        switch self {
        case .general: return "通用"
        case .defaults: return "下载默认值"
        case .network: return "网络"
        case .categories: return "分类"
        case .siteRules: return "站点规则"
        case .browserCapture: return "浏览器接管"
        case .startup: return "启动"
        case .logs: return "日志"
        case .about: return "关于"
        }
    }

    var subtitle: String {
        switch self {
        case .general: return "界面、剪贴板、通知与窗口行为"
        case .defaults: return "线程数、同时下载数量与保存位置"
        case .network: return "全局代理、限速与 SSL"
        case .categories: return "按文件类型自动分类的目录规则"
        case .siteRules: return "按站点附加 Referer、User-Agent、Cookie 与认证"
        case .browserCapture: return "浏览器扩展、原生消息宿主与油猴脚本"
        case .startup: return "开机启动与更新通道"
        case .logs: return "日志级别与保留策略"
        case .about: return "版本与自动更新"
        }
    }

    var icon: String {
        switch self {
        case .general: return "gearshape"
        case .defaults: return "slider.horizontal.3"
        case .network: return "network"
        case .categories: return "folder.badge.gearshape"
        case .siteRules: return "globe"
        case .browserCapture: return "puzzlepiece.extension"
        case .startup: return "power"
        case .logs: return "doc.text.magnifyingglass"
        case .about: return "info.circle"
        }
    }

    /// 这些分区的字段来自后端 `get_settings_schema`。
    var schemaID: String? {
        switch self {
        case .general: return "general"
        case .defaults: return "defaults"
        case .network: return "network"
        case .startup: return "startup"
        case .logs: return "logs"
        default: return nil
        }
    }
}

struct SettingsView: View {
    @EnvironmentObject var model: AppModel
    @State private var section: SettingsSection

    init(initialSection: SettingsSection = .general) {
        _section = State(initialValue: initialSection)
    }

    var body: some View {
        HStack(spacing: 0) {
            List(selection: $section) {
                ForEach(SettingsSection.allCases) { item in
                    HStack(spacing: 9) {
                        Image(systemName: item.icon)
                            .font(.system(size: 13))
                            .foregroundStyle(.secondary)
                            .frame(width: 18)
                        Text(item.title)
                            .font(.system(size: 13))
                        Spacer(minLength: 0)
                    }
                    .tag(item)
                }
            }
            .listStyle(.sidebar)
            .frame(width: 190)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(section.title)
                            .font(.system(size: 21, weight: .semibold))
                        Text(section.subtitle)
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    }
                    sectionContent
                }
                .padding(24)
                .frame(maxWidth: 760, alignment: .leading)
            }
            .frame(maxWidth: .infinity)
            .background(Color(nsColor: .windowBackgroundColor))
        }
        .task {
            await model.refreshSettings()
            await model.loadSchemaIfNeeded()
            await model.refreshSiteRules()
        }
    }

    @ViewBuilder
    private var sectionContent: some View {
        switch section {
        case .categories:
            CategoriesSettingsView()
        case .siteRules:
            SiteRuleSettingsView()
        case .browserCapture:
            BrowserCaptureSettingsView()
        case .about:
            AboutSettingsView()
        default:
            fieldsCard
        }
    }

    @ViewBuilder
    private var fieldsCard: some View {
        let fields = schemaFields(for: section)
        if fields.isEmpty {
            if model.schema.isEmpty {
                ProgressView("读取设置项…")
                    .frame(maxWidth: .infinity, alignment: .center)
                    .padding(.vertical, 40)
            } else {
                Text("这个分区暂时没有可调整的设置。")
                    .foregroundStyle(.secondary)
                    .padding(.vertical, 20)
            }
        } else {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(fields.enumerated()), id: \.offset) { idx, field in
                    SettingRow(field: field)
                    if idx < fields.count - 1 {
                        Divider()
                    }
                }
            }
            .sdmCard(padding: 14)
        }
    }

    private func schemaFields(for section: SettingsSection) -> [[String: Any]] {
        guard let id = section.schemaID,
              let entry = model.schema.first(where: { stringVal($0["id"]) == id }),
              let fields = entry["fields"] as? [[String: Any]] else { return [] }
        return fields.filter { field in
            if let platforms = field["platforms"] as? [String], !platforms.isEmpty {
                return platforms.contains("macos")
            }
            return true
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
                Text(label)
                    .font(.system(size: 13))
                if let hint {
                    Text(hint)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 12)
            control
        }
        .padding(.vertical, 10)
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
            .tint(.accentColor)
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
            Text("KB/s")
                .font(.caption)
                .foregroundStyle(.secondary)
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
    @EnvironmentObject var model: AppModel

    private struct CategoryRow: Identifiable {
        let id: String
        let title: String
        let folder: String
        let icon: String
        let tint: Color
        let extensions: String
    }

    private let rows: [CategoryRow] = [
        .init(id: "video", title: "视频", folder: "Video", icon: "film", tint: .blue,
              extensions: "mp4、mov、mkv、webm、avi、flv、m4v、wmv、ts"),
        .init(id: "music", title: "音乐", folder: "Music", icon: "music.note", tint: .pink,
              extensions: "mp3、flac、wav、aac、ogg、m4a、opus"),
        .init(id: "pictures", title: "图片", folder: "Pictures", icon: "photo", tint: .orange,
              extensions: "jpg、jpeg、png、gif、webp、heic、svg、bmp、tiff"),
        .init(id: "archives", title: "压缩包", folder: "Archives", icon: "archivebox", tint: .purple,
              extensions: "zip、7z、rar、tar、gz、bz2、xz、iso、tgz、tbz2、txz"),
        .init(id: "documents", title: "文档", folder: "Documents", icon: "doc.text", tint: .teal,
              extensions: "pdf、doc、docx、xls、xlsx、ppt、pptx、txt、md、epub、mobi、rtf、csv"),
        .init(id: "software", title: "软件", folder: "Software", icon: "shippingbox", tint: .indigo,
              extensions: "exe、msi、deb、rpm、apk、app、dmg、pkg"),
        .init(id: "other", title: "其他", folder: "Other", icon: "folder", tint: .gray,
              extensions: "未命中以上类型的文件"),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                IconBadge(systemName: "folder.badge.gearshape", tint: .accentColor, size: 32)
                VStack(alignment: .leading, spacing: 2) {
                    Text("自动分类")
                        .font(.system(size: 13, weight: .medium))
                    Text("按文件扩展名把下载保存到对应的分类目录；关闭后全部保存到同一目录。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 12)
                Toggle("", isOn: Binding(
                    get: { boolVal(model.settings["classify_enabled"]) },
                    set: { value in Task { await model.saveSetting("classify_enabled", value) } }
                ))
                .labelsHidden()
                .toggleStyle(.switch)
                .tint(.accentColor)
            }
            .sdmCard(padding: 14)

            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(rows.enumerated()), id: \.element.id) { idx, row in
                    HStack(spacing: 12) {
                        IconBadge(systemName: row.icon, tint: row.tint, size: 32)
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 8) {
                                Text(row.title)
                                    .font(.system(size: 13, weight: .medium))
                                Text(row.folder)
                                    .font(.system(size: 11, design: .monospaced))
                                    .foregroundStyle(.secondary)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 1)
                                    .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 4))
                            }
                            Text(row.extensions)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(2)
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 10)
                    if idx < rows.count - 1 {
                        Divider()
                    }
                }
            }
            .sdmCard(padding: 14)
        }
    }
}

struct BrowserCaptureSettingsView: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if let error = model.browserCapture["error"] as? String, !error.isEmpty {
                HStack(spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.red)
                    Text(error).font(.callout).foregroundStyle(.red)
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.red.opacity(0.08), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            }
            tokenCard
            browsersCard
            userscriptCard
        }
        .task { await model.refreshBrowserCapture() }
    }

    private var tokenCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                IconBadge(systemName: "key.horizontal.fill", tint: .orange, size: 30)
                VStack(alignment: .leading, spacing: 2) {
                    Text("配对令牌")
                        .font(.headline)
                    Text("原生消息宿主与油猴脚本用它把下载交给 SDM")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
            }
            HStack(spacing: 8) {
                TextField("配对 token", text: .constant(stringVal(model.browserCapture["token"])))
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled)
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
            Text("Chrome / Firefox 装好原生消息宿主后自动配对；Safari 与油猴脚本使用上面的令牌。")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .sdmCard(padding: 16)
    }

    private var browsersCard: some View {
        let browsers = model.browserCapture["browsers"] as? [[String: Any]] ?? []
        return VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 10) {
                IconBadge(systemName: "puzzlepiece.extension.fill", tint: .blue, size: 30)
                Text("浏览器扩展")
                    .font(.headline)
                Spacer()
                if browsers.isEmpty { ProgressView().controlSize(.small) }
            }
            .padding(.bottom, 6)
            if browsers.isEmpty {
                Text("没有读取到可用的浏览器配置。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .padding(.vertical, 10)
            } else {
                ForEach(Array(browsers.enumerated()), id: \.offset) { idx, browser in
                    browserRow(browser)
                    if idx < browsers.count - 1 {
                        Divider()
                    }
                }
            }
        }
        .sdmCard(padding: 16)
    }

    @ViewBuilder
    private func browserRow(_ browser: [String: Any]) -> some View {
        let id = stringVal(browser["id"])
        let installed = boolVal(browser["installed"])
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(stringVal(browser["label"]))
                    .font(.system(size: 13, weight: .medium))
                Text(installed ? "已安装原生消息宿主" : "未安装原生消息宿主")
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
        .padding(.vertical, 9)
    }

    private var userscriptCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                IconBadge(systemName: "scroll.fill", tint: .green, size: 30)
                VStack(alignment: .leading, spacing: 2) {
                    Text("油猴脚本")
                        .font(.headline)
                    Text("Tampermonkey / Violentmonkey，无需安装未签名扩展")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
            }
            Text("把脚本装进油猴管理器即可接管下载，脚本里已经填入当前配对令牌。")
                .font(.caption)
                .foregroundStyle(.secondary)
            HStack(spacing: 8) {
                Button("复制脚本") {
                    copyToPasteboard(stringVal(model.userscript["script"]))
                }
                .buttonStyle(.borderedProminent)
                Button("保存脚本文件…") { saveUserscript() }
                if boolVal(model.userscript["available"]) == false {
                    Text("找不到脚本文件")
                        .font(.caption)
                        .foregroundStyle(.red)
                }
                Spacer()
            }
        }
        .sdmCard(padding: 16)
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
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 14) {
                HStack(spacing: 14) {
                    Image(nsImage: NSApp.applicationIconImage)
                        .resizable()
                        .frame(width: 56, height: 56)
                    VStack(alignment: .leading, spacing: 3) {
                        Text("Super Download Manager")
                            .font(.system(size: 17, weight: .semibold))
                        Text("版本 \(model.appVersion.isEmpty ? "—" : model.appVersion)")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Text("Python 下载引擎与原生 SwiftUI 界面")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                HStack(spacing: 8) {
                    Button {
                        checkUpdate()
                    } label: {
                        Label("检查更新", systemImage: "arrow.triangle.2.circlepath")
                    }
                    .disabled(checking)
                    if checking { ProgressView().controlSize(.small) }
                    if boolVal(latest["available"]) {
                        Button {
                            Task { _ = await model.callDict("start_update") }
                        } label: {
                            Label("下载并安装更新", systemImage: "arrow.down.circle.fill")
                        }
                        .buttonStyle(.borderedProminent)
                    }
                    Spacer()
                }
                if let latestVersion = latest["latest"] as? String, boolVal(latest["available"]) {
                    Text("发现新版本：\(latestVersion)")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
                if let notes = latest["notes"] as? String, !notes.isEmpty {
                    Text(notes)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(8)
                        .textSelection(.enabled)
                }
                updateStateView
            }
            .sdmCard(padding: 18)
        }
    }

    @ViewBuilder
    private var updateStateView: some View {
        let stage = stringVal(model.updateState["stage"])
        if !stage.isEmpty && stage != "idle" {
            VStack(alignment: .leading, spacing: 6) {
                Text("更新状态：\(stageText(stage))")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                let progress = doubleVal(model.updateState["progress"])
                if progress > 0 && progress < 1 {
                    ProgressView(value: progress)
                }
                if let error = model.updateState["error"] as? String, !error.isEmpty {
                    Text(error).font(.caption).foregroundStyle(.red)
                }
            }
        }
    }

    private func stageText(_ stage: String) -> String {
        switch stage {
        case "checking": return "正在检查更新"
        case "found": return "已找到新版本"
        case "downloading", "download": return "正在下载更新"
        case "extracting", "unzipping": return "正在解压"
        case "installing": return "正在安装"
        case "restarting": return "正在重启"
        case "done": return "更新完成"
        case "error": return "更新失败"
        default: return stage
        }
    }

    private func checkUpdate() {
        checking = true
        Task {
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
}
