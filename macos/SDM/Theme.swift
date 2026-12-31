import SwiftUI

extension SidebarItem {
    var tint: Color {
        switch self {
        case .dashboard: return .accentColor
        case .all: return .accentColor
        case .downloading: return .blue
        case .queued: return .gray
        case .paused: return .orange
        case .completed: return .green
        case .failed: return .red
        case .category(let id): return categoryTint(id)
        case .history: return .secondary
        case .schedule: return .orange
        case .settings: return .secondary
        }
    }
}

func categoryTint(_ category: String) -> Color {
    switch category {
    case "video": return .blue
    case "music": return .pink
    case "pictures": return .orange
    case "archives": return .purple
    case "documents": return .teal
    case "software": return .indigo
    case "other": return .gray
    default:
        let palette: [Color] = [.mint, .cyan, .indigo, .brown, .yellow, .purple]
        let scalar = category.unicodeScalars.reduce(0) { ($0 + Int($1.value)) % 997 }
        return palette[scalar % palette.count]
    }
}

func categoryIcon(_ category: String) -> String {
    switch category {
    case "video": return "film"
    case "music": return "music.note"
    case "pictures": return "photo"
    case "archives": return "archivebox"
    case "documents": return "doc.text"
    case "software": return "shippingbox"
    default: return "folder"
    }
}

func categoryTitle(_ category: String) -> String {
    switch category {
    case "video": return "视频"
    case "music": return "音乐"
    case "pictures": return "图片"
    case "archives": return "压缩包"
    case "documents": return "文档"
    case "software": return "软件"
    default: return "其他"
    }
}

func taskStateTint(_ state: String, connecting: Bool = false) -> Color {
    if state == "downloading" && connecting { return .orange }
    switch state {
    case "downloading": return .blue
    case "queued": return .gray
    case "paused": return .orange
    case "completed": return .green
    case "failed", "awaiting_new_link": return .red
    case "cancelled": return .secondary
    default: return .secondary
    }
}

extension View {
    /// 统一的卡片容器：薄材质 + 细描边 + 连续圆角。
    func sdmCard(padding: CGFloat = 16, radius: CGFloat = 14) -> some View {
        self
            .padding(padding)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: radius, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: radius, style: .continuous)
                    .strokeBorder(Color.primary.opacity(0.07), lineWidth: 1)
            )
    }
}

struct IconBadge: View {
    let systemName: String
    var tint: Color = .accentColor
    var size: CGFloat = 32

    var body: some View {
        Image(systemName: systemName)
            .font(.system(size: size * 0.44, weight: .semibold))
            .foregroundStyle(tint)
            .frame(width: size, height: size)
            .background(tint.opacity(0.13), in: RoundedRectangle(cornerRadius: size * 0.28, style: .continuous))
    }
}

struct PillLabel: View {
    let text: String
    var tint: Color = .secondary

    var body: some View {
        Text(text)
            .font(.caption.weight(.medium))
            .foregroundStyle(tint)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(tint.opacity(0.13), in: Capsule())
    }
}
