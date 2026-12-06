import AppKit
import SwiftUI

@main
struct KVMBridgeDeskApp: App {
    @StateObject private var store = DeskStore()

    var body: some Scene {
        Window("KVM Bridge", id: "main") {
            ContentView(store: store)
                .onAppear { store.start() }
        }
        .defaultSize(width: 1120, height: 780)
        .windowToolbarStyle(.unified)
        .commands {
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
