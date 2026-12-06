---
name: kvm-control
description: Operate an enrolled IP-KVM device (GLKVM, PiKVM, JetKVM, NanoKVM, TinyPilot) or VNC virtual machine via KVM Bridge using OCR-first observations, visual change guards, single-writer leases, and human takeover.
---

# KVM Bridge Control Skill

Use the `kvm-bridge` MCP server to inspect and operate an enrolled remote desktop without installing software inside the target machine. Native `KVM Bridge.app` and the local `127.0.0.1` preview window share the same single connection and allow instant human takeover or teaching-tap recording.

For backend setup and profile templates, read [Backends & Profile Setup](references/backends-and-setup.md); for session leases, timeouts, and error recovery, read [Session & Lease Recovery](references/session-recovery.md); for Windows/Linux desktop applications without accessibility trees (tables, dense grids, collapsible trees, hidden modals), read [Desktop Client Operations](references/desktop-client-operations.md); for context token discipline on multi-step runs, read [Context Budget](references/context-budget.md).

## Session Lifecycle & Single-Writer Lease

1. Call `kvm_status` first (`readOnlyHint=true`; never auto-connects). Close any vendor KVM web/app remote console before calling `kvm_connect`.
2. Call `kvm_connect`, then `kvm_observe` to obtain a fresh `frame_id` and OCR word boxes.
3. Agent actions hold a **60-second auto-renewing single-writer lease**. If a human clicks **Pause Agent** or switches to **Manual Control** in the preview or native console, `control_mode` changes immediately, invalidating the Agent lease. Never attempt to bypass or overwrite human pause state.
4. Call `kvm_disconnect` when finished so human operators or vendor tools can take over cleanly.

## OCR-First, Low-Token Observation & Vision Policy

- **Text-first by default**: `kvm_observe`, `kvm_wait`, `kvm_locate`, and all input actions return local OCR text boxes and metadata without image bytes (`image_bytes=0`).
- **Respect `vision_policy`**: Profiles configured with `vision_policy="ocr_only"` block outbound image bytes to protect sensitive screens from entering external model contexts. When visual evidence must be preserved locally, call `kvm_shot` to save a `0600` file on the host and receive its path and SHA-256 digest.
- **Click by visible text anchor**: Prefer `kvm_locate` + `kvm_click_text` over repeated screenshot coordinate guessing. `kvm_click_text` refuses to send input when zero or multiple candidates match—narrow `region` `[left, top, right, bottom]` in `original_size` pixels to disambiguate.
- **Poll locally with `kvm_wait`**: Use `kvm_wait(region=[...], condition="text"|"stable"|"changed")` so polling happens locally in the gateway rather than burning model turns.

## Pre-Action Visual Guard & Input Discipline

- Every `kvm_click`, `kvm_keys`, `kvm_type_text`, `kvm_scroll`, and `kvm_drag` requires a fresh unconsumed `frame_id` (default TTL 300s) and re-captures `guard_region` immediately before sending HID events. If pixels in `guard_region` changed by more than 0.5%, input is aborted—re-observe and verify focus.
- `kvm_type_text` accepts validated ASCII (`en-us` HID) and rejects unsupported characters upfront without partial typing. Verify Caps Lock (`caps_lock=false`) and active IME state before typing, and read back the target field afterward.
- Never auto-retry write actions after a transport timeout: observe the screen first to check whether the previous click or shortcut already took effect.

## Teaching-Tap Step Recording

When onboarding a new application workflow, ask the user to enable **Teaching-Tap Recording** in the preview window or `KVM Bridge.app` and click through the target screens once. Call `kvm_recorder_events` to retrieve sanitized, OCR-anchored demonstration steps (`target`, `region_hint`, parameterized `text_param` with zero typed plaintext or image bytes) ready to compile into declarative playbooks.
