import AppKit
import SwiftUI

struct ContentView: View {
    @ObservedObject var store: DeskStore
    private var connected: Bool { store.status?.connected == true }

    var body: some View {
        VStack(spacing: 0) {
            if let error = store.error {
                HStack {
                    Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                    Text(error).font(.callout).lineLimit(2)
                    Spacer()
                    Button("重试") { store.retry() }.controlSize(.small)
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 8)
                .background(Color.orange.opacity(0.12))
            }

            ZStack {
                if let image = store.image {
                    Color.black
                    Image(nsImage: image)
                        .resizable()
                        .aspectRatio(contentMode: .fit)
                        .onTapGesture {
                            if store.mode == .manual { store.inputFocused = true }
                        }
                } else {
                    WelcomeView(store: store)
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .padding(16)
        }
        .frame(minWidth: 820, minHeight: 560)
        .toolbar {
            ToolbarItemGroup(placement: .automatic) {
                Picker("控制模式", selection: Binding(
                    get: { store.mode },
                    set: { store.select($0) }
                )) {
                    ForEach(ControlMode.allCases) { mode in
                        Label(mode.title, systemImage: mode.icon).tag(mode)
                    }
                }
                .pickerStyle(.segmented)
                .disabled(!connected || store.busy)

                Button {
                    store.toggleRecording()
                } label: {
                    Label(
                        store.recordingEnabled ? "录制中" : "教学打点",
                        systemImage: store.recordingEnabled ? "record.circle.fill" : "record.circle"
                    )
                }
                .disabled(!connected)

                if connected {
                    Button("断开") { store.command("handoff") }
                }
            }
        }
    }
}

struct WelcomeView: View {
    @ObservedObject var store: DeskStore
    private var connected: Bool { store.status?.connected == true }

    var body: some View {
        VStack(spacing: 14) {
            Image(systemName: "display.2")
                .font(.system(size: 36, weight: .medium))
                .foregroundStyle(Color.accentColor)
            Text(connected ? "正在接收远程画面" : "KVM Bridge 通用远程工作台")
                .font(.title2.weight(.semibold))
            Text("支持 GLKVM、PiKVM、JetKVM、NanoKVM、VNC 虚拟机与内置 Mock 桌面。")
                .font(.callout)
                .foregroundStyle(.secondary)
            if !connected && store.ready && !store.busy {
                Button {
                    store.command("connect")
                } label: {
                    Label("连接远程桌面", systemImage: "link")
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .padding(.top, 8)
            } else {
                ProgressView().controlSize(.small).padding(.top, 8)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}
