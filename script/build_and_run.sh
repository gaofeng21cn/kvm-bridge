#!/usr/bin/env bash
set -euo pipefail

MODE="${1:---build-only}"
if [[ $# -gt 0 ]]; then shift; fi

BIND_PROFILE=""
PACKAGE_DMG=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --bind-profile)
      BIND_PROFILE="${2:-}"
      shift 2
      ;;
    --package-dmg)
      PACKAGE_DMG=1
      shift
      ;;
    *)
      echo "usage: build_and_run.sh [--build-only|run|--verify] [--bind-profile /abs/path/device.json] [--package-dmg]" >&2
      exit 2
      ;;
  esac
done

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="$ROOT_DIR/dist"
APP_BUNDLE="$DIST_DIR/KVM Bridge.app"
DMG_PATH="$DIST_DIR/KVM-Bridge.dmg"
SIGN_IDENTITY="${OPL_CODESIGN_IDENTITY:--}"
read -r -a BUILD_ARCHS <<< "${KVM_BRIDGE_MACOS_ARCHS:-arm64 x86_64}"

mkdir -p "$DIST_DIR"
STAGING="$(mktemp -d "$DIST_DIR/.staging.XXXXXX")"
trap 'rm -rf "$STAGING"' EXIT

SWIFT_INPUTS=()
RUST_DAEMON_INPUTS=()
RUST_DYLIB_INPUTS=()
for arch in "${BUILD_ARCHS[@]}"; do
  swift build -c release --package-path "$ROOT_DIR/macos" --arch "$arch"
  sdir="$(swift build -c release --package-path "$ROOT_DIR/macos" --arch "$arch" --show-bin-path)"
  cp "$sdir/KVMBridgeDesk" "$STAGING/KVMBridgeDesk-$arch"
  SWIFT_INPUTS+=("$STAGING/KVMBridgeDesk-$arch")

  case "$arch" in
    arm64) rtarget="aarch64-apple-darwin" ;;
    x86_64) rtarget="x86_64-apple-darwin" ;;
    *) echo "Unsupported arch: $arch" >&2; exit 1 ;;
  esac
  if command -v rustup >/dev/null 2>&1; then
    rustup target list --installed | grep -qx "$rtarget" || rustup target add "$rtarget"
  fi
  cargo build --release --manifest-path "$ROOT_DIR/native/kvm-frame-core/Cargo.toml" --target "$rtarget"
  rdir="$ROOT_DIR/native/kvm-frame-core/target/$rtarget/release"
  RUST_DAEMON_INPUTS+=("$rdir/kvm-bridge-daemon")
  RUST_DYLIB_INPUTS+=("$rdir/libkvm_frame_core.dylib")
done

merge_universal() {
  local out="$1"
  shift
  if [[ $# -eq 1 ]]; then
    install -m 755 "$1" "$out"
  else
    /usr/bin/lipo -create "$@" -output "$out"
    chmod 755 "$out"
  fi
  /usr/bin/strip -x "$out" 2>/dev/null || true
}

rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Helpers" "$APP_BUNDLE/Contents/Resources"
merge_universal "$APP_BUNDLE/Contents/MacOS/KVMBridgeDesk" "${SWIFT_INPUTS[@]}"
merge_universal "$APP_BUNDLE/Contents/Helpers/kvm-bridge-daemon" "${RUST_DAEMON_INPUTS[@]}"
merge_universal "$APP_BUNDLE/Contents/Helpers/libkvm_frame_core.dylib" "${RUST_DYLIB_INPUTS[@]}"
cp "$ROOT_DIR/macos/Sources/KVMBridgeDesk/Resources/KVMBridgeLogo.png" "$APP_BUNDLE/Contents/Resources/KVMBridgeLogo.png"

ICONSET="$STAGING/AppIcon.iconset"
mkdir -p "$ICONSET"
for sz in 16 32 128 256 512; do
  /usr/bin/sips -z "$sz" "$sz" "$ROOT_DIR/macos/Sources/KVMBridgeDesk/Resources/KVMBridgeLogo.png" --out "$ICONSET/icon_${sz}x${sz}.png" >/dev/null
  /usr/bin/sips -z "$((sz * 2))" "$((sz * 2))" "$ROOT_DIR/macos/Sources/KVMBridgeDesk/Resources/KVMBridgeLogo.png" --out "$ICONSET/icon_${sz}x${sz}@2x.png" >/dev/null
done
/usr/bin/iconutil -c icns "$ICONSET" -o "$APP_BUNDLE/Contents/Resources/AppIcon.icns"

BUNDLE_VERSION="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["identity"]["version"])' "$ROOT_DIR/opl-package.json")"

cat > "$APP_BUNDLE/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>KVMBridgeDesk</string>
<key>CFBundleIdentifier</key><string>dev.onepersonlab.kvm-bridge</string>
<key>CFBundleName</key><string>KVM Bridge</string>
<key>CFBundleDisplayName</key><string>KVM Bridge</string>
<key>CFBundleIconFile</key><string>AppIcon</string>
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

TS_ARG="--timestamp=none"
RUNTIME_ARGS=()
if [[ "$SIGN_IDENTITY" != "-" ]]; then
  TS_ARG="--timestamp"
  RUNTIME_ARGS=(--options runtime)
fi

codesign --force "$TS_ARG" ${RUNTIME_ARGS[@]+"${RUNTIME_ARGS[@]}"} --sign "$SIGN_IDENTITY" "$APP_BUNDLE/Contents/Helpers/libkvm_frame_core.dylib"
codesign --force "$TS_ARG" ${RUNTIME_ARGS[@]+"${RUNTIME_ARGS[@]}"} --sign "$SIGN_IDENTITY" "$APP_BUNDLE/Contents/Helpers/kvm-bridge-daemon"
codesign --force "$TS_ARG" ${RUNTIME_ARGS[@]+"${RUNTIME_ARGS[@]}"} --sign "$SIGN_IDENTITY" "$APP_BUNDLE"
codesign --verify --deep --strict "$APP_BUNDLE"

if [[ "$PACKAGE_DMG" -eq 1 ]]; then
  DMG_STAGE="$STAGING/dmg"
  mkdir -p "$DMG_STAGE"
  /usr/bin/ditto "$APP_BUNDLE" "$DMG_STAGE/KVM Bridge.app"
  ln -s /Applications "$DMG_STAGE/Applications"
  rm -f "$DMG_PATH"
  hdiutil create -quiet -format ULMO -volname "KVM Bridge" -srcfolder "$DMG_STAGE" "$DMG_PATH"
  codesign --force "$TS_ARG" --sign "$SIGN_IDENTITY" "$DMG_PATH"
  codesign --verify --strict "$DMG_PATH"
fi

case "$MODE" in
  --build-only) ;;
  run) open -n "$APP_BUNDLE" ;;
  --verify) open -n "$APP_BUNDLE"; sleep 1; pgrep -x KVMBridgeDesk >/dev/null ;;
esac
