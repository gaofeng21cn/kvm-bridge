// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "KVMBridgeDesk",
    platforms: [.macOS(.v14)],
    dependencies: [
        .package(url: "https://github.com/sparkle-project/Sparkle", from: "2.10.1"),
    ],
    targets: [
        .executableTarget(
            name: "KVMBridgeDesk",
            dependencies: [
                .product(name: "Sparkle", package: "Sparkle"),
            ],
            resources: [.process("Resources")],
            linkerSettings: [
                .unsafeFlags(["-Xlinker", "-rpath", "-Xlinker", "@executable_path/../Frameworks"]),
            ]
        ),
        .testTarget(
            name: "KVMBridgeDeskTests",
            dependencies: ["KVMBridgeDesk"]
        ),
    ]
)
