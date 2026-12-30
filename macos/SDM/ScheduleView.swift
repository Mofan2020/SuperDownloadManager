import SwiftUI

struct ScheduleView: View {
    @EnvironmentObject var model: AppModel
    @State private var url = ""
    @State private var note = ""
    @State private var fireAt = Date().addingTimeInterval(600)
    @State private var busy = false
    @State private var errorText = ""

    private var trimmedURL: String {
        url.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                addCard
                listCard
            }
            .padding(24)
            .frame(maxWidth: 920, alignment: .leading)
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .task { await model.refreshSchedules() }
    }

    private var addCard: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                IconBadge(systemName: "calendar.badge.plus", tint: .orange, size: 34)
                VStack(alignment: .leading, spacing: 2) {
                    Text("新建计划任务")
                        .font(.headline)
                    Text("到设定时间后自动把链接加入下载队列")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
            }
            HStack(spacing: 10) {
                TextField("https://example.com/file.zip", text: $url)
                    .textFieldStyle(.roundedBorder)
                DatePicker("", selection: $fireAt, in: Date()..., displayedComponents: [.date, .hourAndMinute])
                    .labelsHidden()
                    .frame(width: 190)
            }
            HStack(spacing: 10) {
                TextField("备注（可选）", text: $note)
                    .textFieldStyle(.roundedBorder)
                Button {
                    commit()
                } label: {
                    Label("添加计划", systemImage: "plus")
                }
                .buttonStyle(.borderedProminent)
                .disabled(trimmedURL.isEmpty || busy)
            }
            if !errorText.isEmpty {
                Text(errorText)
                    .font(.caption)
                    .foregroundStyle(.red)
            }
        }
        .sdmCard(padding: 18)
    }

    @ViewBuilder
    private var listCard: some View {
        if model.schedules.isEmpty {
            ContentUnavailableView(
                "暂无计划任务",
                systemImage: "calendar.badge.clock",
                description: Text("在上方填入链接和未来的时间，到点后会自动开始下载。")
            )
            .frame(maxWidth: .infinity)
            .padding(.vertical, 30)
        } else {
            VStack(alignment: .leading, spacing: 0) {
                HStack {
                    Text("待触发计划")
                        .font(.headline)
                    Spacer()
                    Text("\(model.schedules.count) 个")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .padding(.horizontal, 12)
                .padding(.top, 8)
                .padding(.bottom, 6)
                ForEach(Array(model.schedules.enumerated()), id: \.element.id) { idx, item in
                    ScheduleRow(item: item) {
                        Task { await model.removeSchedule(item.id) }
                    }
                    if idx < model.schedules.count - 1 {
                        Divider().padding(.leading, 56)
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 2)
            }
            .sdmCard(padding: 8)
        }
    }

    private func commit() {
        errorText = ""
        guard !trimmedURL.isEmpty else { return }
        busy = true
        Task {
            let ok = await model.addSchedule(url: trimmedURL, fireAt: fireAt, note: note)
            busy = false
            if ok {
                url = ""
                note = ""
                fireAt = Date().addingTimeInterval(600)
            } else {
                errorText = "添加失败，请检查链接格式和时间。"
            }
        }
    }
}

private struct ScheduleRow: View {
    let item: ScheduleItem
    let onRemove: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            IconBadge(systemName: "alarm", tint: .orange, size: 32)
            VStack(alignment: .leading, spacing: 3) {
                Text(item.url)
                    .font(.system(size: 13, weight: .medium))
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                HStack(spacing: 8) {
                    Text(formatDateTime(item.fireAt))
                        .monospacedDigit()
                    if !item.note.isEmpty {
                        Text(item.note)
                            .lineLimit(1)
                    }
                }
                .font(.caption)
                .foregroundStyle(.secondary)
            }
            Spacer(minLength: 10)
            PillLabel(text: relativeTime, tint: .orange)
            Button(action: onRemove) {
                Image(systemName: "trash")
                    .foregroundStyle(.secondary)
            }
            .buttonStyle(.borderless)
            .help("删除这个计划")
        }
        .padding(.vertical, 9)
    }

    private var relativeTime: String {
        let delta = item.fireAt - Date().timeIntervalSince1970
        if delta <= 0 { return "即将触发" }
        if delta < 60 { return "\(Int(delta)) 秒后" }
        if delta < 3600 { return "\(Int(delta / 60)) 分钟后" }
        if delta < 86400 {
            let hours = Int(delta / 3600)
            let minutes = Int(delta.truncatingRemainder(dividingBy: 3600) / 60)
            return minutes > 0 ? "\(hours) 小时 \(minutes) 分钟后" : "\(hours) 小时后"
        }
        return "\(Int(delta / 86400)) 天后"
    }
}
