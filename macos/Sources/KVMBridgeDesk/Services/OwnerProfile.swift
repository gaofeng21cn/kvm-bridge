import Foundation

/// Generic device profile resolver with zero hardcoded developer machine paths.
struct OwnerProfile {
    let url: URL

    var root: URL { url.deletingLastPathComponent() }
    var descriptorURL: URL { url.deletingPathExtension().appendingPathExtension("service.json") }
    var pythonURL: URL { root.appendingPathComponent("runtime/.venv/bin/python") }
    var gatewayModuleArguments: [String] { ["-m", "kvm_bridge.gateway", "--ensure", "--profile", url.path] }
    var nativeDaemonArguments: [String] { ["--ensure", "--profile", url.path] }

    func configuredBackendKind() -> String {
        guard let data = try? Data(contentsOf: url),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let backend = obj["backend"] as? String else {
            return "mock"
        }
        return backend.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    func supportsNativeRustDaemon() -> Bool {
        let kind = configuredBackendKind()
        return kind != "glkvm" && kind != "glkvm_cloud"
    }

    func resolveNativeDaemonURL(
        bundleURL: URL = Bundle.main.bundleURL,
        environment: [String: String] = ProcessInfo.processInfo.environment,
        home: URL = FileManager.default.homeDirectoryForCurrentUser
    ) -> URL? {
        let fm = FileManager.default
        if let explicit = environment["KVM_BRIDGE_DAEMON_BIN"], !explicit.isEmpty {
            let url = URL(fileURLWithPath: explicit)
            if fm.isExecutableFile(atPath: url.path) { return url }
        }
        let candidates = [
            root.appendingPathComponent("runtime/bin/kvm-bridge-daemon"),
            bundleURL.appendingPathComponent("Contents/Helpers/kvm-bridge-daemon"),
            home.appendingPathComponent(".local/bin/kvm-bridge-daemon"),
        ]
        return candidates.first { fm.isExecutableFile(atPath: $0.path) }
    }

    static func resolve(
        arguments: [String] = CommandLine.arguments,
        environment: [String: String] = ProcessInfo.processInfo.environment,
        bundleProfile: Any? = Bundle.main.object(forInfoDictionaryKey: "KVMBridgeProfilePath"),
        home: URL = FileManager.default.homeDirectoryForCurrentUser
    ) throws -> OwnerProfile {
        var explicit: String?
        var index = 1
        while index < arguments.count {
            let argument = arguments[index]
            if argument == "--profile" || argument.hasPrefix("--profile=") {
                guard explicit == nil else {
                    throw DeskError.unavailable("设备登记参数重复；请只指定一个 --profile。")
                }
                if argument == "--profile" {
                    index += 1
                    guard index < arguments.count, !arguments[index].hasPrefix("--") else {
                        throw DeskError.unavailable("--profile 缺少设备登记路径；请指定登记文件的绝对路径。")
                    }
                    explicit = arguments[index]
                } else {
                    explicit = String(argument.dropFirst("--profile=".count))
                }
            }
            index += 1
        }

        let selected: String
        if let explicit {
            selected = explicit
        } else if let bundleProfile {
            guard let value = bundleProfile as? String, !value.trimmingCharacters(in: .whitespaces).isEmpty else {
                throw DeskError.unavailable("应用绑定的设备登记路径无效。")
            }
            selected = value
        } else if let profile = environment["KVM_BRIDGE_PROFILE"] ?? environment["GLKVM_PROFILE"] {
            selected = profile
        } else if let codexHome = environment["CODEX_HOME"] {
            let base = try absoluteURL(codexHome, home: home)
            selected = base.appendingPathComponent("kvm-bridge/device.json").path
        } else if let xdg = environment["XDG_CONFIG_HOME"], !xdg.trimmingCharacters(in: .whitespaces).isEmpty {
            let base = try absoluteURL(xdg, home: home)
            selected = base.appendingPathComponent("kvm-bridge/device.json").path
        } else {
            selected = home.appendingPathComponent(".config/kvm-bridge/device.json").path
        }
        return OwnerProfile(url: try absoluteURL(selected, home: home))
    }

    private static func absoluteURL(_ value: String, home: URL) throws -> URL {
        let expanded: String
        if value == "~" { expanded = home.path }
        else if value.hasPrefix("~/") { expanded = home.appendingPathComponent(String(value.dropFirst(2))).path }
        else { expanded = value }
        guard expanded.hasPrefix("/"), !expanded.contains("\0") else {
            throw DeskError.unavailable("设备登记路径必须是绝对路径。")
        }
        return URL(fileURLWithPath: expanded).standardizedFileURL
    }

    func requireAvailable() throws {
        var directory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: url.path, isDirectory: &directory),
              !directory.boolValue,
              FileManager.default.isReadableFile(atPath: url.path) else {
            throw DeskError.unavailable("指定的设备档案不存在：\(url.path)。可运行 `kvm-bridge init --backend mock` 初始化。")
        }
    }
}
