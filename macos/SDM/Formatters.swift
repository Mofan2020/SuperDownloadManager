import Foundation

func formatSize(_ bytes: Int?) -> String {
    guard let bytes, bytes > 0 else { return "—" }
    let units = ["B", "KB", "MB", "GB", "TB"]
    var value = Double(bytes)
    var index = 0
    while value >= 1024 && index < units.count - 1 {
        value /= 1024
        index += 1
    }
    if index == 0 { return "\(Int(value)) \(units[index])" }
    return String(format: "%.1f %@", value, units[index])
}

func formatRate(_ bytesPerSecond: Double) -> String {
    guard bytesPerSecond > 0 else { return "—" }
    return formatSize(Int(bytesPerSecond)) + "/s"
}

func formatETA(_ task: TaskItem) -> String {
    guard task.state == "downloading", let total = task.totalBytes, total > 0, task.speed > 0 else { return "" }
    let remain = max(0, Double(total - task.bytesDone) / task.speed)
    if remain < 1 { return "<1 秒" }
    if remain < 60 { return "\(Int(remain)) 秒" }
    if remain < 3600 { return "\(Int(remain / 60)) 分 \(Int(remain.truncatingRemainder(dividingBy: 60))) 秒" }
    return String(format: "%.1f 小时", remain / 3600)
}

func formatTime(_ timestamp: Double) -> String {
    guard timestamp > 0 else { return "—" }
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "zh_CN")
    formatter.dateFormat = "MM-dd HH:mm"
    return formatter.string(from: Date(timeIntervalSince1970: timestamp))
}

func formatCount(_ value: Int) -> String {
    let f = NumberFormatter()
    f.numberStyle = .decimal
    return f.string(from: NSNumber(value: value)) ?? "\(value)"
}

func formatDateTime(_ timestamp: Double) -> String {
    guard timestamp > 0 else { return "—" }
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "zh_CN")
    formatter.dateFormat = "M月d日 HH:mm"
    return formatter.string(from: Date(timeIntervalSince1970: timestamp))
}

func hostOf(_ url: String) -> String {
    URL(string: url)?.host?.replacingOccurrences(of: "www.", with: "") ?? ""
}
