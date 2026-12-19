#!/usr/bin/env bash
set -euo pipefail

MODE="${1:---build-only}"
if [[ $# -gt 0 ]]; then shift; fi

BIND_PROFILE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --bind-profile)
      BIND_PROFILE="${2:-}"
      shift 2
      ;;
    *)
      echo "usage: build_and_run.sh [--build-only|run|--verify] [--bind-profile /abs/path/device.json]" >&2
      exit 2
      ;;
  esac
done

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_BUNDLE="$ROOT_DIR/dist/KVM Bridge.app"

swift build --package-path "$ROOT_DIR/macos"
BUILD_DIR="$(swift build --package-path "$ROOT_DIR/macos" --show-bin-path)"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"
cp "$BUILD_DIR/KVMBridgeDesk" "$APP_BUNDLE/Contents/MacOS/KVMBridgeDesk"
cp "$ROOT_DIR/macos/Sources/KVMBridgeDesk/Resources/KVMBridgeLogo.png" "$APP_BUNDLE/Contents/Resources/KVMBridgeLogo.png"

BUNDLE_VERSION="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["identity"]["version"])' "$ROOT_DIR/opl-package.json")"

cat > "$APP_BUNDLE/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>KVMBridgeDesk</string>
<key>CFBundleIdentifier</key><string>dev.onepersonlab.kvm-bridge</string>
<key>CFBundleName</key><string>KVM Bridge</string>
<key>CFBundleDisplayName</key><string>KVM Bridge</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>${BUNDLE_VERSION}</string>
<key>CFBundleVersion</key><string>1</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>NSPrincipalClass</key><string>NSApplication</string>
<key>NSHighResolutionCapable</key><true/>
<key>NSLocalNetworkUsageDescription</key><string>KVM Bridge 需要连接你配置的本地网关或局域网 KVM 设备，以显示远程桌面并供你接管控制。</string>
<key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST

if [[ -n "$BIND_PROFILE" ]]; then
  /usr/libexec/PlistBuddy -c "Add :KVMBridgeProfilePath string $BIND_PROFILE" "$APP_BUNDLE/Contents/Info.plist"
fi

codesign --force --sign - "$APP_BUNDLE"

case "$MODE" in
  --build-only) ;;
  run) open -n "$APP_BUNDLE" ;;
  --verify) open -n "$APP_BUNDLE"; sleep 1; pgrep -x KVMBridgeDesk >/dev/null ;;
esac
