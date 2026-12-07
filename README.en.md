<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/kvm-bridge-logo-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/kvm-bridge-logo.webp" />
    <img src="assets/branding/kvm-bridge-logo.webp" alt="KVM Bridge Logo" width="128" decoding="async" />
  </picture>
</p>

<p align="center"><strong>English</strong> | <a href="./README.md">中文</a></p>

<h1 align="center">KVM Bridge</h1>

<p align="center"><strong>A shared control bridge for AI agents, human operators, and physical IP-KVMs and VMs across vendors.</strong></p>

KVM Bridge gives you screen, keyboard, and mouse control over authorized hosts with no software installed on the target. Use it on its own for maintaining isolated hosts across network segments, working in BIOS or installing an operating system, and automating VMs. It also provides remote control for domain-specific agents in controlled networks. [Med Auto Practice](https://github.com/gaofeng21cn/med-autopractice)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/kvm-bridge-overview-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/kvm-bridge-overview.webp" />
    <img src="assets/branding/kvm-bridge-overview.webp" alt="KVM Bridge co-piloting architecture overview" width="100%" decoding="async" loading="lazy" />
  </picture>
</p>

## How it works

Backend drivers bring screen and input into a shared local gateway. AI agents use MCP, and human operators use a local console.

- **Unified drivers.** GLKVM, PiKVM, JetKVM, NanoKVM, TinyPilot, VNC, and Mock expose screen and input through one interface.
- **Local gateway.** The gateway listens only on `127.0.0.1` and coordinates agent input with a renewable 60-second single-writer lease. Each input is tied to a fresh frame. Before sending it, the gateway recaptures and compares the `guard_region` (or the observed region if omitted) and rejects the action if the change exceeds the threshold. The default `ocr_only` policy returns local OCR text and coordinates and keeps raw images out of the model context.
- **Shared control.** The browser preview and native macOS `KVM Bridge.app` share one connection. Operators can pause the agent or take over the keyboard and mouse at any time. Teaching capture exports sanitized OCR anchors and action events, with parameter placeholders for typed text.

## 30-second quickstart without hardware

With Git and `uv` installed, create a profile for the built-in `mock` desktop and check that it is ready. If a profile already exists, `init` preserves it. Check that `doctor` reports the `mock` backend before continuing.

```bash
git clone https://github.com/gaofeng21cn/kvm-bridge.git
cd kvm-bridge
uv sync
uv run kvm-bridge init --backend mock
uv run kvm-bridge doctor
```

Add the MCP server as shown below, call `kvm_connect`, and open the local preview link it returns. Try pausing the agent in the preview, clicking in the desktop yourself, and reading the on-screen text with `kvm_observe`.

## Installation and MCP setup

**OPL Software Center.** If **KVM Bridge** is available from your configured software sources, search for and install it, then use its MCP tools in a new conversation.

**Standard MCP clients.** Merge this entry into the `mcpServers` configuration in Claude Desktop, Gemini CLI, or Cursor. Replace both placeholders with the absolute paths to your `uv` executable and source checkout, then save and reload MCP.

```json
{
  "mcpServers": {
    "kvm-bridge": {
      "command": "/path/to/uv",
      "args": ["run", "--directory", "/path/to/kvm-bridge", "python", "server.py"]
    }
  }
}
```

Codex users can register the same stdio command from the terminal. Replace the placeholder with the absolute path to your checkout.

```bash
codex mcp add kvm-bridge -- uv run --directory /path/to/kvm-bridge python server.py
```

If the client and CLI use different configuration environments, set `KVM_BRIDGE_PROFILE` in the MCP server environment to the absolute profile path reported by `doctor`.

## Supported backends

Device profiles live outside Git, default to `~/.config/kvm-bridge/device.json`, and use `0600` file permissions. Credentials are referenced through environment variables or private sessions. Replace the placeholder domain `example.test` in the examples with your authorized target address. [Backend and profile setup](skills/kvm-control/references/backends-and-setup.md)

| Backend | Connection | Initialization command |
| --- | --- | --- |
| `mock` | Built-in synthetic desktop | `uv run kvm-bridge init --backend mock` |
| `glkvm` | GLKVM · Certificate-pinned direct connection or authorized cloud session | `uv run kvm-bridge init --backend glkvm --host kvm.example.test` |
| `pikvm` | PiKVM · `kvmd` HTTPS API | `uv run kvm-bridge init --backend pikvm --host https://kvm.example.test` |
| `jetkvm` | JetKVM · `kvmd` HTTPS API | `uv run kvm-bridge init --backend jetkvm --host https://kvm.example.test` |
| `nanokvm` | NanoKVM · `kvmd` HTTPS API | `uv run kvm-bridge init --backend nanokvm --host https://kvm.example.test` |
| `tinypilot` | TinyPilot · `kvmd` HTTPS API | `uv run kvm-bridge init --backend tinypilot --host https://kvm.example.test` |
| `vnc` | VM or other standard VNC/RFB server | `uv run kvm-bridge init --backend vnc --host 127.0.0.1 --port 5900` |

## MCP tools

| Tool | Responsibility |
| --- | --- |
| `kvm_status` | Check the connection, backend, control owner, lease, and recorder state without connecting to a device. |
| `kvm_connect` / `kvm_disconnect` | Acquire an agent lease and connect, or disconnect and release held keys and the lease. |
| `kvm_preview` | Get the local-only preview link for observation, takeover, and teaching capture. |
| `kvm_observe` / `kvm_locate` | Get a current frame ID and OCR text boxes, or find candidate coordinates for a visible label. |
| `kvm_click_text` / `kvm_click` | Click a unique text anchor or original-frame pixel coordinates after checking the screen. |
| `kvm_type_text` / `kvm_keys` | Enter validated ASCII text or key chords and release keys on error. |
| `kvm_scroll` / `kvm_drag` / `kvm_wait` | Scroll, drag within bounds, or wait locally for text, a region change, or a stable image. |
| `kvm_shot` | Save one capture to a private local `0600` file and return its path, SHA-256 digest, and optional OCR. |
| `kvm_recorder_events` | Read the OCR anchors, region hints, and actions collected during teaching capture. |

## Build the native macOS console (`KVM Bridge.app`)

On macOS, use the Swift toolchain to test and build the SwiftUI and AppKit console. The build produces `dist/KVM Bridge.app`.

```bash
swift test --package-path macos
./script/build_and_run.sh --build-only
```

## Security and license

Connect only to devices you are authorized to operate. Keep device configuration, session tokens, certificate pins, and screenshot evidence in private directories outside the repository. Use teaching events for local replay or adaptation, and review OCR anchors for sensitive content before sharing. [Security policy](SECURITY.md)

Run `python3 scripts/public_release_check.py --clean-caches` before committing. The project is open source under Apache-2.0. [License](LICENSE) · [Architecture](docs/architecture.md)
