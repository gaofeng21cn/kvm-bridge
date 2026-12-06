# Contributing to KVM Bridge

Thank you for contributing to `kvm-bridge`! We welcome new hardware backend adapters (IP-KVM devices, BMC/IPMI, hypervisor consoles), OCR improvements, and cross-platform console enhancements.

## Pre-Submission Checklist

1. **Zero Private Data**: Never include real device serial numbers, LAN IP addresses, company/hospital/institution names, third-party proprietary software screenshots, or personal filesystem paths (`/Users/<your-name>/...`). Use synthetic placeholders (`198.51.100.10`, `KVM-DEMO-01`, `/Users/example/...`).
2. **Offline Deterministic Tests**: Every backend or gateway change must include offline unit tests using mock transports without touching live hardware.
3. **Run All Verification Gates**:

```bash
uv run pytest -q
python3 scripts/public_release_check.py --clean-caches
```

On macOS, also verify the native console package tests when touching `macos/`:

```bash
swift test --package-path macos
```
