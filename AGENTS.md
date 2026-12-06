# KVM Bridge Maintenance Rules

This repository maintains the universal, hardware-agnostic IP-KVM and VM human-in-the-loop bridge (`kvm-bridge`), its MCP server, multi-hardware backends (`glkvm`, `pikvm`/`jetkvm`/`nanokvm`, `vnc`, `mock`), and the generic native macOS console (`KVM Bridge.app`).

- Keep all source code, tests, skills, and documentation 100% domain-neutral and free of any hospital names, clinical vendor/product names, real device hostnames/serials, private IP addresses, or developer home paths.
- Device profiles, tokens, certificate pins, screenshots, and control state live strictly outside Git (default `~/.config/kvm-bridge/`).
- Run `pytest -q` and `python3 scripts/public_release_check.py` before every commit; offline unit tests must never connect to real network devices.
- Preserve single-writer lease safety, pre-action `guard_region` visual change verification, guaranteed key/button release, persistent human pause/handoff state, and `vision_policy` outbound screenshot guards across all backends.
