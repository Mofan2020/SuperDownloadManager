import Foundation

struct APIError: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

/// 后端（sdmd）的本机 HTTP API 客户端。
///
/// 端口默认 7958，`SDM_API_PORT` 可覆盖；凭据是配置目录下的 `api.token`
/// （0600）。不用 URLSession 的默认代理设置——本机回环直连，别被系统代理带走。
final class APIClient {
    let baseURL: URL
    private let session: URLSession
    private let tokenURL: URL

    init(port: Int? = nil) {
        let env = ProcessInfo.processInfo.environment
        let envPort = env["SDM_API_PORT"].flatMap { Int($0) }
        let resolved = port ?? envPort ?? 7958
        baseURL = URL(string: "http://127.0.0.1:\(resolved)")!
        var dir = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/SuperDownloadManager", isDirectory: true)
        if let override = env["SDM_CONFIG_DIR"], !override.isEmpty {
            dir = URL(fileURLWithPath: override, isDirectory: true)
        }
        tokenURL = dir.appendingPathComponent("api.token")
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 30
        config.timeoutIntervalForResource = 3600
        config.connectionProxyDictionary = [:]
        config.httpShouldSetCookies = false
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        session = URLSession(configuration: config)
    }

    func readToken() -> String {
        guard let raw = try? String(contentsOf: tokenURL, encoding: .utf8) else { return "" }
        return raw.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// 不带鉴权的健康检查。
    func health(timeout: TimeInterval = 2) async -> [String: Any]? {
        var request = URLRequest(url: baseURL.appendingPathComponent("api/health"))
        request.timeoutInterval = timeout
        do {
            let (data, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse, http.statusCode == 200,
                  let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  (obj["ok"] as? Bool) == true else { return nil }
            return obj
        } catch {
            return nil
        }
    }

    /// 调一个后端方法，返回 `result`。业务错误抛 APIError。
    func call(_ method: String, _ args: [Any] = []) async throws -> Any {
        let token = readToken()
        guard !token.isEmpty else { throw APIError(message: "找不到 API 凭据（api.token），请先启动后台服务") }
        var request = URLRequest(url: baseURL.appendingPathComponent("api/call"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.timeoutInterval = 30
        let body: [String: Any] = ["method": method, "args": args]
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch {
            throw APIError(message: "连不上后台服务：\(error.localizedDescription)")
        }
        guard let http = response as? HTTPURLResponse else { throw APIError(message: "后台没有响应") }
        if http.statusCode == 401 { throw APIError(message: "API token 不匹配") }
        guard let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw APIError(message: "后台返回格式不对（HTTP \(http.statusCode)）")
        }
        if (obj["ok"] as? Bool) == true {
            return obj["result"] ?? NSNull()
        }
        throw APIError(message: (obj["error"] as? String) ?? "后台返回错误（HTTP \(http.statusCode)）")
    }

    /// 同步调用：给 AppleScript 事件处理这种必须当场回结果的场合用。
    func callSync(_ method: String, _ args: [Any] = [], timeout: TimeInterval = 5) -> Any? {
        let token = readToken()
        guard !token.isEmpty else { return nil }
        var request = URLRequest(url: baseURL.appendingPathComponent("api/call"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.timeoutInterval = timeout
        guard let body = try? JSONSerialization.data(withJSONObject: ["method": method, "args": args]) else {
            return nil
        }
        request.httpBody = body
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = timeout
        config.timeoutIntervalForResource = timeout
        config.connectionProxyDictionary = [:]
        config.httpShouldSetCookies = false
        let syncSession = URLSession(configuration: config)
        let semaphore = DispatchSemaphore(value: 0)
        var outcome: Any?
        let task = syncSession.dataTask(with: request) { data, _, _ in
            if let data,
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               (obj["ok"] as? Bool) == true {
                outcome = obj["result"] ?? NSNull()
            }
            semaphore.signal()
        }
        task.resume()
        _ = semaphore.wait(timeout: .now() + timeout + 1)
        syncSession.invalidateAndCancel()
        return outcome
    }

    func dict(_ method: String, _ args: [Any] = []) async throws -> [String: Any] {
        let value = try await call(method, args)
        return (value as? [String: Any]) ?? [:]
    }

    func array(_ method: String, _ args: [Any] = []) async throws -> [[String: Any]] {
        let value = try await call(method, args)
        if let arr = value as? [Any] {
            return arr.compactMap { $0 as? [String: Any] }
        }
        return []
    }

    /// SSE 事件流（断线一秒后自动重连）。
    func events() -> AsyncThrowingStream<(String, Any), Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                while !Task.isCancelled {
                    do {
                        let token = self.readToken()
                        var comps = URLComponents(url: self.baseURL.appendingPathComponent("api/events"), resolvingAgainstBaseURL: false)
                        comps?.queryItems = [URLQueryItem(name: "token", value: token)]
                        guard let url = comps?.url else { throw APIError(message: "事件流地址无效") }
                        var request = URLRequest(url: url)
                        request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
                        request.timeoutInterval = 3600
                        let (bytes, response) = try await self.session.bytes(for: request)
                        if let http = response as? HTTPURLResponse, http.statusCode != 200 {
                            throw APIError(message: "事件流 HTTP \(http.statusCode)")
                        }
                        for try await line in bytes.lines {
                            if Task.isCancelled { break }
                            guard line.hasPrefix("data: ") else { continue }
                            let payload = String(line.dropFirst(6))
                            guard let data = payload.data(using: .utf8),
                                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                                  let kind = obj["kind"] as? String else { continue }
                            continuation.yield((kind, obj["payload"] ?? NSNull()))
                        }
                    } catch {
                        if Task.isCancelled { break }
                    }
                    if Task.isCancelled { break }
                    try? await Task.sleep(nanoseconds: 1_000_000_000)
                }
                continuation.finish()
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}
