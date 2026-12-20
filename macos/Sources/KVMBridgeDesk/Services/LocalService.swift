import Darwin
@preconcurrency import Dispatch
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
    private let prepareTimeout: TimeInterval
    private let sigkillGrace: TimeInterval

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

    init(
        ownerProfile: Result<OwnerProfile, Error> = Result { try OwnerProfile.resolve() },
        session: URLSession? = nil,
        prepareTimeout: TimeInterval = 15.0,
        sigkillGrace: TimeInterval = 1.0
    ) {
        self.ownerProfile = ownerProfile
        self.session = session ?? Self.makeSession()
        self.prepareTimeout = max(0.1, prepareTimeout)
        self.sigkillGrace = max(0.05, sigkillGrace)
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
        let fm = FileManager.default
        let bundledDaemon = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/kvm-bridge-daemon")
        let python = owner.pythonURL
        let runtimeSrc = owner.root.appendingPathComponent("runtime/src").path

        let executable: URL
        let args: [String]
        let pythonPath: String?
        if owner.supportsNativeRustDaemon(), fm.isExecutableFile(atPath: bundledDaemon.path) {
            executable = bundledDaemon
            args = owner.nativeDaemonArguments
            pythonPath = nil
        } else if fm.isExecutableFile(atPath: python.path) {
            executable = python
            args = owner.gatewayModuleArguments
            pythonPath = runtimeSrc
        } else if owner.supportsNativeRustDaemon(), let nativeDaemon = owner.resolveNativeDaemonURL() {
            executable = nativeDaemon
            args = owner.nativeDaemonArguments
            pythonPath = nil
        } else {
            throw DeskError.unavailable("本机控制服务尚未安装，请使用内置 KVM Bridge.app 或运行 python3 install.py --init-mock。")
        }

        let timeoutSeconds = prepareTimeout
        let graceSeconds = sigkillGrace

        let outcome = try await Self.launchProcessOffMainActor(
            executable: executable,
            arguments: args,
            pythonPath: pythonPath,
            timeoutSeconds: timeoutSeconds,
            sigkillGraceSeconds: graceSeconds
        )
        if outcome.timedOut {
            throw DeskError.unavailable("本机控制服务启动超时（超过 \(Int(ceil(timeoutSeconds))) 秒），已强制回收残留进程。")
        }
        if outcome.terminationStatus != 0 {
            throw DeskError.unavailable("本机控制服务启动失败（退出码 \(outcome.terminationStatus)）。")
        }
    }

    nonisolated private static func launchProcessOffMainActor(
        executable: URL,
        arguments: [String],
        pythonPath: String?,
        timeoutSeconds: TimeInterval,
        sigkillGraceSeconds: TimeInterval
    ) async throws -> (terminationStatus: Int32, timedOut: Bool) {
        try await withCheckedThrowingContinuation { continuation in
            let process = Process()
            process.executableURL = executable
            process.arguments = arguments
            var env = ProcessInfo.processInfo.environment
            if let pythonPath {
                env["PYTHONPATH"] = pythonPath
            }
            process.environment = env
            process.standardOutput = FileHandle.nullDevice
            process.standardError = FileHandle.nullDevice

            let state = PrepareProcessContinuationState(continuation: continuation)
            let killTimer = DispatchWorkItem {
                if process.isRunning {
                    let pid = process.processIdentifier
                    if pid > 0 {
                        _ = kill(pid, SIGKILL)
                    }
                }
            }
            let timeoutTimer = DispatchWorkItem {
                guard process.isRunning else { return }
                state.markTimedOut()
                process.terminate()
                DispatchQueue.global(qos: .utility).asyncAfter(
                    deadline: .now() + sigkillGraceSeconds,
                    execute: killTimer
                )
            }

            process.terminationHandler = { terminated in
                timeoutTimer.cancel()
                killTimer.cancel()
                let exitStatus = terminated.terminationReason == .exit ? terminated.terminationStatus : -1
                state.resumeSuccess(status: exitStatus)
            }

            DispatchQueue.global(qos: .userInitiated).async {
                do {
                    try process.run()
                    DispatchQueue.global(qos: .utility).asyncAfter(
                        deadline: .now() + timeoutSeconds,
                        execute: timeoutTimer
                    )
                } catch {
                    timeoutTimer.cancel()
                    killTimer.cancel()
                    state.resumeFailure(error)
                }
            }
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

private final class PrepareProcessContinuationState: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<(terminationStatus: Int32, timedOut: Bool), Error>?
    private var timedOut = false

    init(continuation: CheckedContinuation<(terminationStatus: Int32, timedOut: Bool), Error>) {
        self.continuation = continuation
    }

    func markTimedOut() {
        lock.lock()
        timedOut = true
        lock.unlock()
    }

    func resumeSuccess(status: Int32) {
        lock.lock()
        let cont = continuation
        let wasTimedOut = timedOut
        continuation = nil
        lock.unlock()
        cont?.resume(returning: (status, wasTimedOut))
    }

    func resumeFailure(_ error: Error) {
        lock.lock()
        let cont = continuation
        continuation = nil
        lock.unlock()
        cont?.resume(throwing: error)
    }
}
