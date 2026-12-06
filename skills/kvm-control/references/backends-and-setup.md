# Supported Backends & Profile Setup

KVM Bridge stores device profiles outside Git at `~/.config/kvm-bridge/device.json` (or `$CODEX_HOME/kvm-bridge/device.json` in isolated environments). Credentials are referenced via environment variable names or existing vendor app caches—never stored as plaintext secrets in `device.json`.

## Quickstart with Mock Backend (Zero Hardware)

```bash
kvm-bridge init --backend mock
kvm-bridge doctor
```

The `mock` backend renders a deterministic 1280×720 synthetic desktop with interactive tabs (`Overview`, `Results`, `DraftEditor`, `SaveDraft`), pagination, and embedded OCR boxes so you can test MCP tools, `KVM Bridge.app`, human pause/takeover, and teaching-tap recording immediately.

## Hardware & VM Backend Matrix

| Backend ID | Target Hardware / Hypervisor | Transport & Auth |
| --- | --- | --- |
| `glkvm` | GL.iNet GL-RM10 / Comet IP-KVM | Direct HTTPS/WSS with SHA-256 certificate pin (`direct`) or ephemeral cloud relay (`cloud`) with hardware serial verification |
| `pikvm` | PiKVM v3 / v4 (`kvmd`) | HTTPS API (`/api/info`, `/api/streamer/snapshot`, `/api/hid/*`) using `KVM_BRIDGE_USER` / `KVM_BRIDGE_PASSWORD` or `KVM_BRIDGE_TOKEN` |
| `jetkvm` / `nanokvm` / `tinypilot` | kvmd-compatible IP-KVM devices | Same `kvmd` HTTPS contract with variant tagging and TLS verification |
| `vnc` | QEMU, Proxmox, VMware, Linux `x11vnc` | Pure-Python RFB 3.8 socket over loopback or SSH tunnel (`127.0.0.1:5900`) |

## Vision Policy Levels

- `ocr_only` (default): Blocks raw image bytes from being returned by MCP tools; `kvm_shot` still saves deliberate `0600` local evidence files. Recommended whenever screens may display confidential or regulated records.
- `cropped_region_only`: Allows bounded crops up to 35% of total screen area; blocks full-screen image dumps.
- `unrestricted`: Allows full-screen image output for trusted local vision models or non-sensitive test machines.
