import AppKit
import Combine
import Sparkle
import SwiftUI

@MainActor
final class AppUpdater: ObservableObject {
    @Published private(set) var canCheckForUpdates = false
    private let controller: SPUStandardUpdaterController?
    private var cancellable: AnyCancellable?

    init() {
        guard Bundle.main.bundleURL.pathExtension == "app" else {
            self.controller = nil
            return
        }
        let ctrl = SPUStandardUpdaterController(
            startingUpdater: true,
            updaterDelegate: nil,
            userDriverDelegate: nil
        )
        self.controller = ctrl
        self.cancellable = ctrl.updater.publisher(for: \.canCheckForUpdates)
            .receive(on: RunLoop.main)
            .sink { [weak self] allowed in
                self?.canCheckForUpdates = allowed
            }
    }

    func checkForUpdates() {
        controller?.checkForUpdates(nil)
    }
}

@main
struct KVMBridgeDeskApp: App {
    @StateObject private var store = DeskStore()
    @StateObject private var updater = AppUpdater()

    var body: some Scene {
        Window("KVM Bridge", id: "main") {
            ContentView(store: store)
                .onAppear { store.start() }
        }
        .defaultSize(width: 1120, height: 780)
        .windowToolbarStyle(.unified)
        .commands {
            CommandGroup(after: .appInfo) {
                Button("检查更新…") {
                    updater.checkForUpdates()
                }
                .disabled(!updater.canCheckForUpdates)
            }
            CommandGroup(replacing: .newItem) {}
            CommandMenu("远程控制") {
                Button("仅观看") { store.select(.watch) }.keyboardShortcut("1", modifiers: [.command, .option])
                Button("人工控制") { store.select(.manual) }.keyboardShortcut("2", modifiers: [.command, .option])
                Button("Agent 控制") { store.select(.agent) }.keyboardShortcut("3", modifiers: [.command, .option])
                Divider()
                Button(store.recordingEnabled ? "停止教学打点录制" : "开启教学打点录制") {
                    store.toggleRecording()
                }.keyboardShortcut("r", modifiers: [.command, .option])
                Divider()
                Button("断开并交还控制权") { store.command("handoff") }.keyboardShortcut("d", modifiers: [.command, .shift])
            }
        }
    }
}
