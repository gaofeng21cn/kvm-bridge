import Darwin
import Foundation
import XCTest
@testable import KVMBridgeDesk

final class OwnerProfileTests: XCTestCase {
    private let syntheticHome = URL(fileURLWithPath: "/synthetic/user")

    private func resolve(
        _ arguments: [String] = ["KVM Bridge"],
        environment: [String: String] = [:],
        bundle: Any? = nil
    ) throws -> OwnerProfile {
        try OwnerProfile.resolve(arguments: arguments, environment: environment, bundleProfile: bundle, home: syntheticHome)
    }

    func testGenericDefaultAndIsolatedCarrierPaths() throws {
        XCTAssertEqual(try resolve().url.path, "/synthetic/user/.config/kvm-bridge/device.json")
        let xdg = try resolve(environment: ["XDG_CONFIG_HOME": "/synthetic/xdg"])
        XCTAssertEqual(xdg.url.path, "/synthetic/xdg/kvm-bridge/device.json")
        let isolated = try resolve(environment: ["CODEX_HOME": "/synthetic/isolated"])
        XCTAssertEqual(isolated.url.path, "/synthetic/isolated/kvm-bridge/device.json")
        XCTAssertEqual(isolated.descriptorURL.path, "/synthetic/isolated/kvm-bridge/device.service.json")
    }

    func testExplicitAndEnvironmentPrecedence() throws {
        let env = ["KVM_BRIDGE_PROFILE": "/synthetic/env/device.json", "CODEX_HOME": "/synthetic/other"]
        XCTAssertEqual(try resolve(environment: env).url.path, "/synthetic/env/device.json")
        XCTAssertEqual(try resolve(environment: env, bundle: "/synthetic/bundle/device.json").url.path, "/synthetic/bundle/device.json")
        XCTAssertEqual(
            try resolve(["KVM Bridge", "--profile", "/synthetic/explicit/room.json"], environment: env, bundle: "/synthetic/bundle/device.json").url.path,
            "/synthetic/explicit/room.json"
        )
    }

    func testInvalidBindingsNeverFallBack() {
        for args in [
            ["KVM Bridge", "--profile"],
            ["KVM Bridge", "--profile="],
            ["KVM Bridge", "--profile", "relative.json"],
            ["KVM Bridge", "--profile", "/a.json", "--profile", "/b.json"],
        ] {
            XCTAssertThrowsError(try resolve(args, environment: ["KVM_BRIDGE_PROFILE": "/valid/device.json"]))
        }
    }

    func testKeyboardSynthesizedModifiersReleaseCleanly() {
        var kb = RemoteKeyboard()
        let down = kb.down("KeyC", modifiers: ["ControlLeft"])
        XCTAssertEqual(down, [RemoteKeyStroke(key: "ControlLeft", down: true), RemoteKeyStroke(key: "KeyC", down: true)])
        let up = kb.up("KeyC")
        XCTAssertEqual(up, [RemoteKeyStroke(key: "KeyC", down: false), RemoteKeyStroke(key: "ControlLeft", down: false)])
        XCTAssertTrue(kb.held.isEmpty)
    }

    func testCloudAndMockSkipDirectLanProbe() {
        XCTAssertFalse(LocalService.requiresDirectReachabilityProbe(transport: "cloud"))
        XCTAssertFalse(LocalService.requiresDirectReachabilityProbe(transport: "loopback_mock"))
        XCTAssertTrue(LocalService.requiresDirectReachabilityProbe(transport: "direct"))
        XCTAssertEqual(LocalService.controlTimeout(command: "connect"), 30)
        XCTAssertNil(LocalService.controlTimeout(command: "pause"))
    }

    @MainActor
    func testLocalServicePrepareDoesNotBlockMainActorAndReapsWedgedSubprocess() async throws {
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("kvm-bridge-test-\(UUID().uuidString)")
        let venvBin = tmpDir.appendingPathComponent("runtime/.venv/bin")
        try FileManager.default.createDirectory(at: venvBin, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        let profileURL = tmpDir.appendingPathComponent("device.json")
        try Data("{\"transport\":\"loopback_mock\"}".utf8).write(to: profileURL)

        let pythonStub = venvBin.appendingPathComponent("python")
        // First test: 250ms child allows concurrent MainActor tasks to progress freely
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
        XCTAssertGreaterThanOrEqual(mainActorTicks, 3, "MainActor must remain responsive while prepare() awaits subprocess")

        // Second test: SIGTERM-ignoring wedged subprocess is reaped via SIGKILL after deadline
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
            XCTFail("Expected prepare() to throw timeout error for wedged subprocess")
        } catch {
            XCTAssertTrue(error.localizedDescription.contains("超时"), "Unexpected error: \(error.localizedDescription)")
        }

        let pidText = try String(contentsOf: pidFile, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines)
        let wedgedPid = try XCTUnwrap(Int32(pidText))
        try await Task.sleep(nanoseconds: 100_000_000)
        XCTAssertNotEqual(kill(wedgedPid, 0), 0, "Wedged subprocess must be reaped via SIGKILL escalation")
    }
}
