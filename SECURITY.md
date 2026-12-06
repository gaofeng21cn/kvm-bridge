# Security Policy

## Scope & Safety Boundaries

`kvm-bridge` operates physical IP-KVM devices and virtual machine consoles on behalf of an authenticated local owner and authorized AI agents.

1. **Zero Credential Persistence in Git or Profiles**: Device profiles (`~/.config/kvm-bridge/device.json`) store only non-secret metadata, certificate SHA-256 pins, or environment variable names (`password_env` / `auth_token_env`). Never commit profiles, session descriptors (`*.service.json`), screenshots, or tokens.
2. **Loopback-Only Control Surface**: The shared gateway binds exclusively to `127.0.0.1` on an ephemeral port with `0600` service descriptors, constant-time Bearer token comparison, strict `Host`/`Origin` verification, and frame-ancestors `none` CSP.
3. **Human Takeover Supremacy**: Human pause, manual control, and handoff states persist across process restarts in `*.control.json` (`0600`) and cannot be overridden by MCP tools.
4. **Outbound Vision Guard (`vision_policy`)**: Profiles default to `ocr_only` when configured for sensitive environments, preventing raw full-screen captures from entering external LLM contexts.

## Reporting a Vulnerability

Please report security issues privately via GitHub Security Advisories on `gaofeng21cn/kvm-bridge` rather than opening public issues containing exploit details or device captures.
