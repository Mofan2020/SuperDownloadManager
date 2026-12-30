import SwiftUI

struct SiteRuleSettingsView: View {
    @EnvironmentObject var model: AppModel
    @State private var host = ""
    @State private var referer = ""
    @State private var userAgent = ""
    @State private var cookies = ""
    @State private var user = ""
    @State private var password = ""
    @State private var errorText = ""
    @State private var saving = false
    @State private var showClearConfirm = false

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            intro
            addCard
            listCard
        }
        .task { await model.refreshSiteRules() }
        .confirmationDialog("确定清空全部站点规则？", isPresented: $showClearConfirm, titleVisibility: .visible) {
            Button("全部清空", role: .destructive) {
                Task { await model.clearSiteRules() }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("站点规则和保存在钥匙串里的 Basic Auth 密码都会一并删除。")
        }
    }

    private var intro: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "info.circle")
                .foregroundStyle(.secondary)
                .padding(.top, 1)
            Text("为特定站点附加 Referer、User-Agent、Cookie 或 HTTP 基本认证。主机名按后缀匹配，密码保存在系统钥匙串里，不会写进规则文件。")
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.accentColor.opacity(0.06), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private var addCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 10) {
                IconBadge(systemName: "plus.circle", tint: .teal, size: 30)
                Text("添加规则")
                    .font(.headline)
                Spacer()
            }
            fieldRow("主机名", "example.com", text: $host)
            fieldRow("Referer", "https://example.com/page", text: $referer)
            fieldRow("User-Agent", "可留空，留空不覆盖", text: $userAgent)
            fieldRow("Cookie", "name=value; ...", text: $cookies)
            fieldRow("Basic 用户名", "可留空", text: $user)
            HStack(spacing: 10) {
                Text("Basic 密码")
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                    .frame(width: 88, alignment: .leading)
                SecureField("只保存到系统钥匙串", text: $password)
                    .textFieldStyle(.roundedBorder)
            }
            if !errorText.isEmpty {
                Text(errorText)
                    .font(.caption)
                    .foregroundStyle(.red)
            }
            HStack(spacing: 10) {
                Button {
                    commit()
                } label: {
                    Label("添加规则", systemImage: "plus")
                }
                .buttonStyle(.borderedProminent)
                .disabled(host.trimmingCharacters(in: .whitespaces).isEmpty || saving)
                Spacer()
            }
        }
        .sdmCard(padding: 16)
    }

    private func fieldRow(_ label: String, _ placeholder: String, text: Binding<String>) -> some View {
        HStack(spacing: 10) {
            Text(label)
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
                .frame(width: 88, alignment: .leading)
            TextField(placeholder, text: text)
                .textFieldStyle(.roundedBorder)
        }
    }

    private var listCard: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("已有规则")
                    .font(.headline)
                Spacer()
                Text("\(model.siteRules.count) 条")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                if !model.siteRules.isEmpty {
                    Button(role: .destructive) {
                        showClearConfirm = true
                    } label: {
                        Label("全部清除", systemImage: "trash")
                    }
                    .buttonStyle(.borderless)
                    .font(.caption)
                    .foregroundStyle(.red)
                }
            }
            .padding(.horizontal, 4)
            .padding(.bottom, 8)
            if model.siteRules.isEmpty {
                Text("还没有站点规则")
                    .foregroundStyle(.tertiary)
                    .padding(.vertical, 14)
                    .frame(maxWidth: .infinity, alignment: .center)
            } else {
                ForEach(Array(model.siteRules.enumerated()), id: \.element.id) { idx, rule in
                    SiteRuleRow(rule: rule) {
                        Task { await model.removeSiteRule(rule.id) }
                    }
                    if idx < model.siteRules.count - 1 {
                        Divider()
                    }
                }
            }
        }
        .sdmCard(padding: 16)
    }

    private func commit() {
        let trimmed = host.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            errorText = "主机名不能为空。"
            return
        }
        errorText = ""
        saving = true
        Task {
            let ok = await model.addSiteRule(
                host: trimmed,
                referer: referer.trimmingCharacters(in: .whitespacesAndNewlines),
                userAgent: userAgent.trimmingCharacters(in: .whitespacesAndNewlines),
                cookies: cookies.trimmingCharacters(in: .whitespacesAndNewlines),
                user: user.trimmingCharacters(in: .whitespacesAndNewlines),
                password: password
            )
            saving = false
            if ok {
                host = ""
                referer = ""
                userAgent = ""
                cookies = ""
                user = ""
                password = ""
            } else {
                errorText = "添加失败，请检查主机名。"
            }
        }
    }
}

private struct SiteRuleRow: View {
    let rule: SiteRuleItem
    let onDelete: () -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            IconBadge(systemName: "globe", tint: .teal, size: 32)
            VStack(alignment: .leading, spacing: 4) {
                Text(rule.host)
                    .font(.system(size: 13, weight: .semibold))
                    .textSelection(.enabled)
                if !rule.referer.isEmpty { detailLine("Referer", rule.referer) }
                if !rule.userAgent.isEmpty { detailLine("User-Agent", rule.userAgent) }
                if !rule.cookies.isEmpty { detailLine("Cookie", rule.cookies) }
                if !rule.basicAuthUser.isEmpty { detailLine("Basic", rule.basicAuthUser) }
            }
            Spacer(minLength: 8)
            Button(action: onDelete) {
                Image(systemName: "trash")
                    .foregroundStyle(.secondary)
            }
            .buttonStyle(.borderless)
            .help("删除这条规则")
        }
        .padding(.vertical, 8)
    }

    private func detailLine(_ label: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text(label)
                .font(.caption2.weight(.medium))
                .foregroundStyle(.secondary)
                .frame(width: 60, alignment: .leading)
            Text(value)
                .font(.caption)
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .truncationMode(.middle)
                .textSelection(.enabled)
        }
    }
}
