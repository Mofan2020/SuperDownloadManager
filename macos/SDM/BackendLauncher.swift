import Foundation

/// 找后端可执行文件并在它没跑的时候拉起来。
///
/// 查找顺序：环境变量 `SDM_BACKEND_CMD`（空格分隔的命令行）→
/// 应用包里的 sdmd → `/usr/local/bin/sdmd` → `~/.local/bin/sdmd`。
enum BackendLauncher {
    static func backendCommand() -> (String, [String])? {
        let env = ProcessInfo.processInfo.environment
        if let raw = env["SDM_BACKEND_CMD"], !raw.trimmingCharacters(in: .whitespaces).isEmpty {
            let parts = raw.split(separator: " ").map(String.init)
            if let first = parts.first { return (first, Array(parts.dropFirst())) }
        }
        var candidates: [String] = []
        if let bundled = Bundle.main.url(forResource: "sdmd", withExtension: nil) {
            candidates.append(bundled.path)
        }
        if let res = Bundle.main.resourceURL {
            candidates.append(res.appendingPathComponent("sdmd/sdmd").path)
            candidates.append(res.appendingPathComponent("sdmd-daemon/sdmd").path)
        }
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        candidates.append("/usr/local/bin/sdmd")
        candidates.append(home + "/.local/bin/sdmd")
        for path in candidates where FileManager.default.isExecutableFile(atPath: path) {
            return (path, [])
        }
        return nil
    }

    static func ensureRunning(client: APIClient) async -> Bool {
        if await client.health() != nil { return true }
        guard let (executable, args) = backendCommand() else { return false }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = args
        var env = ProcessInfo.processInfo.environment
        env["SDM_DAEMON"] = "1"
        process.environment = env
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        do {
            try process.run()
        } catch {
            return false
        }
        for _ in 0..<30 {
            try? await Task.sleep(nanoseconds: 500_000_000)
            if await client.health() != nil { return true }
            if !process.isRunning { break }
        }
        return await client.health() != nil
    }
}
