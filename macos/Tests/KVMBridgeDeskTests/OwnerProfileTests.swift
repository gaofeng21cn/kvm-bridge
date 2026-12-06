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
}
