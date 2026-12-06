<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/kvm-bridge-logo-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/kvm-bridge-logo.png" />
    <img src="assets/branding/kvm-bridge-logo.png" alt="KVM Bridge Logo" width="128" />
  </picture>
</p>

<p align="center"><strong>English</strong> | <a href="./README.md">中文</a></p>

<h1 align="center">KVM Bridge</h1>

<p align="center"><strong>Universal hardware-agnostic IP-KVM & VM human-in-the-loop bridge for AI agents.</strong></p>

KVM Bridge enables AI agents and human operators to share safe, low-token, auditable control over air-gapped workstations and virtual machines without installing guest agents. One loopback gateway and MCP surface supports **GLKVM (GL-RM10 / Comet), PiKVM (v3/v4), JetKVM, NanoKVM, TinyPilot, standard VNC/RFB virtual machines**, and a zero-hardware **Mock Desktop** for instant onboarding.

## Key Capabilities

- **Multi-Hardware & VM Plugin Architecture**: Unified `KVMBackend` contract across IP-KVM hardware and hypervisor VNC consoles, plus an embedded `mock` workstation for CI and instant local trials.
- **OCR-First, Low-Context Footprint**: `kvm_observe`, `kvm_locate`, `kvm_wait`, and input actions return local OCR bounding boxes by default (`image_bytes=0`).
- **Pre-Action Visual Guard & Single-Writer Lease**: Every input verifies a fresh `frame_id` and re-captures `guard_region` to abort if pixels shifted; tasks hold a 60-second auto-renewing single-writer lease.
- **Outbound Vision Privacy Guard (`vision_policy`)**: Defaults to `ocr_only` to prevent raw screenshots from entering external cloud LLM contexts while keeping `0600` local file evidence via `kvm_shot`.
- **Instant Human Takeover & Teaching-Tap Recorder**: Browser preview and the native macOS SwiftUI console (`KVM Bridge.app`) share the single device session, allowing instant pause/manual takeover and sanitized OCR-anchored step recording (`/api/recorder/events`).

## 30-Second Zero-Hardware Quickstart

```bash
uv sync
uv run kvm-bridge init --backend mock
uv run kvm-bridge doctor
uv run pytest -q
```

## License

Apache-2.0. See [LICENSE](LICENSE) and [SECURITY.md](SECURITY.md).

[Architecture](docs/architecture.md)
