import Darwin
import Foundation
import Testing
@testable import KVMBridgeDesk

@Suite("OwnerProfile & LocalService")
struct OwnerProfileTests {
    private let syntheticHome = URL(fileURLWithPath: "/synthetic/user")

    private func resolve(
        _ arguments: [String] = ["KVM Bridge"],
        environment: [String: String] = [:],
        bundle: Any? = nil
    ) throws -> OwnerProfile {
        try OwnerProfile.resolve(arguments: arguments, environment: environment, bundleProfile: bundle, home: syntheticHome)
    }

    @Test func genericDefaultAndIsolatedCarrierPaths() throws {
        #expect(try resolve().url.path == "/synthetic/user/.config/kvm-bridge/device.json")
        let xdg = try resolve(environment: ["XDG_CONFIG_HOME": "/synthetic/xdg"])
        #expect(xdg.url.path == "/synthetic/xdg/kvm-bridge/device.json")
        let isolated = try resolve(environment: ["CODEX_HOME": "/synthetic/isolated"])
        #expect(isolated.url.path == "/synthetic/isolated/kvm-bridge/device.json")
        #expect(isolated.descriptorURL.path == "/synthetic/isolated/kvm-bridge/device.service.json")
    }

    @Test func explicitAndEnvironmentPrecedence() throws {
        let env = ["KVM_BRIDGE_PROFILE": "/synthetic/env/device.json", "CODEX_HOME": "/synthetic/other"]
        #expect(try resolve(environment: env).url.path == "/synthetic/env/device.json")
        #expect(try resolve(environment: env, bundle: "/synthetic/bundle/device.json").url.path == "/synthetic/bundle/device.json")
        #expect(
            try resolve(["KVM Bridge", "--profile", "/synthetic/explicit/room.json"], environment: env, bundle: "/synthetic/bundle/device.json").url.path ==
            "/synthetic/explicit/room.json"
        )
    }

    @Test(arguments: [
        ["KVM Bridge", "--profile"],
        ["KVM Bridge", "--profile="],
        ["KVM Bridge", "--profile", "relative.json"],
        ["KVM Bridge", "--profile", "/a.json", "--profile", "/b.json"],
    ])
    func invalidBindingsNeverFallBack(args: [String]) {
        #expect(throws: (any Error).self) {
            try resolve(args, environment: ["KVM_BRIDGE_PROFILE": "/valid/device.json"])
        }
    }

    @Test func keyboardSynthesizedModifiersReleaseCleanly() {
        var kb = RemoteKeyboard()
        let down = kb.down("KeyC", modifiers: ["ControlLeft"])
        #expect(down == [RemoteKeyStroke(key: "ControlLeft", down: true), RemoteKeyStroke(key: "KeyC", down: true)])
        let up = kb.up("KeyC")
        #expect(up == [RemoteKeyStroke(key: "KeyC", down: false), RemoteKeyStroke(key: "ControlLeft", down: false)])
        #expect(kb.held.isEmpty)
    }

    @Test func cloudAndMockSkipDirectLanProbe() {
        #expect(!LocalService.requiresDirectReachabilityProbe(transport: "cloud"))
        #expect(!LocalService.requiresDirectReachabilityProbe(transport: "loopback_mock"))
        #expect(LocalService.requiresDirectReachabilityProbe(transport: "direct"))
        #expect(LocalService.controlTimeout(command: "connect") == 30)
        #expect(LocalService.controlTimeout(command: "pause") == nil)
    }

    @Test @MainActor
    func localServicePrepareDoesNotBlockMainActorAndReapsWedgedSubprocess() async throws {
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("kvm-bridge-test-\(UUID().uuidString)")
        let venvBin = tmpDir.appendingPathComponent("runtime/.venv/bin")
        try FileManager.default.createDirectory(at: venvBin, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        let profileURL = tmpDir.appendingPathComponent("device.json")
        try Data("{\"transport\":\"loopback_mock\"}".utf8).write(to: profileURL)

        let pythonStub = venvBin.appendingPathComponent("python")
        try Data("#!/bin/sh\nsleep 0.25\nexit 0\n".utf8).write(to: pythonStub)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: pythonStub.path)

        let owner = try OwnerProfile.resolve(environment: ["KVM_BRIDGE_PROFILE": profileURL.path])
        let service = LocalService(ownerProfile: .success(owner), prepareTimeout: 2.0, sigkillGrace: 0.1)

        var mainActorTicks = 0
        let ticker = Task { @MainActor in
            while !Task.isCancelled {
                mainActorTicks += 1
                try? await Task.sleep(nanoseconds: 30_000_000)
            }
        }
        try await service.prepare()
        ticker.cancel()
        #expect(mainActorTicks >= 3)

        let pidFile = tmpDir.appendingPathComponent("wedged.pid")
        let wedgedScript = """
        #!/bin/sh
        trap '' TERM
        echo $$ > "\(pidFile.path)"
        sleep 30
        """
        try Data(wedgedScript.utf8).write(to: pythonStub)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: pythonStub.path)

        let fastTimeoutService = LocalService(ownerProfile: .success(owner), prepareTimeout: 0.25, sigkillGrace: 0.1)
        do {
            try await fastTimeoutService.prepare()
            Issue.record("Expected prepare() to throw timeout error for wedged subprocess")
        } catch {
            #expect(error.localizedDescription.contains("超时"))
        }

        let pidText = try String(contentsOf: pidFile, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
        let wedgedPid = try #require(Int32(pidText))
        try await Task.sleep(nanoseconds: 100_000_000)
        #expect(kill(wedgedPid, 0) != 0)
    }
}
