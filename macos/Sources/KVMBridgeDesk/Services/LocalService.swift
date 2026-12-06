import Foundation

@MainActor
final class LocalService {
    nonisolated static func requiresDirectReachabilityProbe(transport: String?) -> Bool {
        guard let t = transport else { return true }
        return t != "cloud" && t != "loopback_mock"
    }

    nonisolated static func controlTimeout(command: String) -> TimeInterval? {
        command == "connect" ? 30 : nil
    }

    private var endpoint: LocalEndpoint?
    private let session: URLSession
    private let ownerProfile: Result<OwnerProfile, Error>

    private static func makeSession() -> URLSession {
        let c = URLSessionConfiguration.ephemeral
        c.timeoutIntervalForRequest = 12
        c.urlCache = nil
        c.requestCachePolicy = .reloadIgnoringLocalCacheData
        c.connectionProxyDictionary = [:]
        return URLSession(configuration: c)
    }

    private let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }()

    init(ownerProfile: Result<OwnerProfile, Error> = Result { try OwnerProfile.resolve() }, session: URLSession? = nil) {
        self.ownerProfile = ownerProfile
        self.session = session ?? Self.makeSession()
    }

    private func selectedOwner() throws -> OwnerProfile {
        let owner = try ownerProfile.get()
        try owner.requireAvailable()
        return owner
    }

    func prepare() async throws {
        let owner = try selectedOwner()
        if FileManager.default.fileExists(atPath: owner.descriptorURL.path) {
            if let _ = try? await status() { return }
        }
        let python = owner.pythonURL
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            throw DeskError.unavailable("本机控制服务尚未安装，请先运行 python3 install.py --init-mock。")
        }
        let process = Process()
        process.executableURL = python
        process.arguments = owner.gatewayModuleArguments
        var env = ProcessInfo.processInfo.environment
        env["PYTHONPATH"] = owner.root.appendingPathComponent("runtime/src").path
        process.environment = env
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
        process.waitUntilExit()
        if process.terminationStatus != 0 {
            throw DeskError.unavailable("本机控制服务启动失败（退出码 \(process.terminationStatus)）。")
        }
    }

    private func loadEndpoint() throws -> LocalEndpoint {
        let owner = try selectedOwner()
        guard let data = try? Data(contentsOf: owner.descriptorURL),
              let ep = try? decoder.decode(LocalEndpoint.self, from: data),
              let url = URL(string: ep.origin),
              url.scheme == "http", url.host == "127.0.0.1", url.port != nil else {
            throw DeskError.unavailable("本机控制服务尚未就绪。")
        }
        endpoint = ep
        return ep
    }

    func request(_ path: String, method: String = "GET", body: [String: Any]? = nil, timeout: TimeInterval? = nil) async throws -> Data {
        let ep = try endpoint ?? loadEndpoint()
        guard let url = URL(string: ep.origin + path) else {
            throw DeskError.unavailable("无效的本机服务路径。")
        }
        var req = URLRequest(url: url)
        req.httpMethod = method
        if let timeout { req.timeoutInterval = timeout }
        req.setValue("Bearer \(ep.token)", forHTTPHeaderField: "Authorization")
        if method == "POST" {
            req.setValue(ep.origin, forHTTPHeaderField: "Origin")
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body ?? [:])
        }
        let (data, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse else {
            throw DeskError.unavailable("本机控制服务无响应。")
        }
        if http.statusCode == 401 {
            endpoint = nil
            throw DeskError.unavailable("本地会话令牌已刷新，请重试。")
        }
        if http.statusCode != 200 {
            if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let message = obj["error"] as? String {
                throw DeskError.unavailable(message)
            }
            throw DeskError.unavailable("请求失败（HTTP \(http.statusCode)）。")
        }
        return data
    }

    func status() async throws -> ConnectionStatus {
        endpoint = try loadEndpoint()
        let data = try await request("/api/status")
        return try decoder.decode(ConnectionStatus.self, from: data)
    }

    func control(_ command: String) async throws -> ConnectionStatus {
        let path = command == "connect" || command == "manual" ? "/api/native/\(command)" : "/api/control/\(command)"
        let data = try await request(path, method: "POST", body: [:], timeout: Self.controlTimeout(command: command))
        return try decoder.decode(ConnectionStatus.self, from: data)
    }
}
