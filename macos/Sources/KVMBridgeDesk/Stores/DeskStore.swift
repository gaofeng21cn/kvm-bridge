import AppKit
import SwiftUI

@MainActor
final class DeskStore: ObservableObject {
    @Published var status: ConnectionStatus?
    @Published var image: NSImage?
    @Published var error: String?
    @Published var busy = false
    @Published var ready = false
    @Published var inputFocused = false
    @Published var frameSize = CGSize.zero
    @Published var recordingEnabled = false

    let service = LocalService()
    private var polling: Task<Void, Never>?
    private var draining: Task<Void, Never>?
    private var heartbeatTask: Task<Void, Never>?
    private var manualSession: String?
    private var events = [[String: Any]]()
    private var sequence = 0
    private var commandGeneration = 0
    private var started = false

    var mode: ControlMode {
        status?.controlMode == "agent" ? .agent : status?.controlMode == "manual" ? .manual : .watch
    }
    var canInput: Bool {
        status?.connected == true && mode == .manual && manualSession != nil && !busy
    }
    var subtitle: String {
        guard status?.connected == true else { return "尚未连接" }
        if mode == .manual { return inputFocused ? "键鼠已接管" : "点击画面以操作" }
        return mode == .agent ? "已允许 Agent 输入" : "所有输入已暂停"
    }

    func start() {
        guard !started else { return }
        started = true
        polling = Task {
            do {
                try await service.prepare()
                ready = true
            } catch {
                self.error = error.localizedDescription
                started = false
                return
            }
            heartbeatTask = Task {
                while !Task.isCancelled {
                    if let owner = manualSession {
                        do {
                            _ = try await service.request("/api/native/heartbeat", method: "POST", body: ["session": owner])
                        } catch {
                            if manualSession == owner {
                                manualSession = nil
                                events.removeAll()
                                inputFocused = false
                            }
                        }
                    }
                    try? await Task.sleep(for: .milliseconds(600))
                }
            }
            while !Task.isCancelled {
                let generation = commandGeneration
                do {
                    let next = try await service.status()
                    guard generation == commandGeneration && !busy else {
                        try? await Task.sleep(for: .milliseconds(500))
                        continue
                    }
                    status = next
                    if next.controlMode != "manual" {
                        manualSession = nil
                        events.removeAll()
                        inputFocused = false
                    }
                    if next.connected {
                        let data = try await service.request("/api/frame")
                        if generation == commandGeneration, let frame = NSImage(data: data), let rep = frame.representations.first {
                            image = frame
                            frameSize = CGSize(width: rep.pixelsWide, height: rep.pixelsHigh)
                        }
                    } else {
                        image = nil
                    }
                } catch {
                    if generation == commandGeneration && !busy {
                        self.error = error.localizedDescription
                        image = nil
                        inputFocused = false
                    }
                }
                try? await Task.sleep(for: .milliseconds(500))
            }
        }
    }

    func retry() {
        polling?.cancel()
        heartbeatTask?.cancel()
        started = false
        error = nil
        start()
    }

    func command(_ value: String) {
        guard !busy else { return }
        commandGeneration += 1
        busy = true
        error = nil
        events.removeAll()
        inputFocused = false
        Task {
            do {
                status = try await service.control(value)
                manualSession = status?.manualSession
                sequence = 0
                if value == "handoff" { image = nil }
            } catch {
                self.error = error.localizedDescription
            }
            busy = false
        }
    }

    func toggleRecording() {
        Task {
            do {
                let data = try await service.request(
                    "/api/recorder/toggle",
                    method: "POST",
                    body: ["enabled": !recordingEnabled]
                )
                if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                   let enabled = obj["recording_enabled"] as? Bool {
                    recordingEnabled = enabled
                }
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    func select(_ mode: ControlMode) {
        command(mode == .manual ? "manual" : mode == .agent ? "resume" : "pause")
    }

    func send(_ event: [String: Any]) {
        guard canInput else { return }
        if events.count >= 256 {
            command("pause")
            error = "输入响应较慢，已自动暂停以避免积压。"
            return
        }
        if event["kind"] as? String == "move", events.last?["kind"] as? String == "move" {
            events[events.count - 1] = event
        } else {
            events.append(event)
        }
        guard draining == nil else { return }
        draining = Task {
            defer { draining = nil }
            while !events.isEmpty, canInput, let owner = manualSession {
                let next = events.removeFirst()
                sequence += 1
                do {
                    _ = try await service.request(
                        "/api/native/input",
                        method: "POST",
                        body: ["session": owner, "sequence": sequence, "event": next]
                    )
                } catch {
                    events.removeAll()
                    let msg = error.localizedDescription
                    command("pause")
                    self.error = msg
                    break
                }
            }
        }
    }
}
