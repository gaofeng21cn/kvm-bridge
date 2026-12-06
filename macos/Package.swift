// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "KVMBridgeDesk",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(
            name: "KVMBridgeDesk",
            resources: [.process("Resources")]
        ),
        .testTarget(
            name: "KVMBridgeDeskTests",
            dependencies: ["KVMBridgeDesk"]
        ),
    ]
)
