#!/usr/bin/env bash
set -euo pipefail

MODE="${1:---build-only}"
if [[ $# -gt 0 ]]; then shift; fi

BIND_PROFILE=""
PACKAGE_DMG=0
NOTARY_PROFILE="${KVM_BRIDGE_NOTARY_PROFILE:-}"
SPARKLE_ACCOUNT="${KVM_BRIDGE_SPARKLE_ACCOUNT:-kvm-bridge}"
GENERATE_APPCAST=0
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
    --notarize)
      NOTARY_PROFILE="${2:-}"
      PACKAGE_DMG=1
      shift 2
      ;;
    --generate-appcast)
      GENERATE_APPCAST=1
      PACKAGE_DMG=1
      shift
      ;;
    *)
      echo "usage: build_and_run.sh [--build-only|run|--verify] [--bind-profile /abs/path/device.json] [--package-dmg] [--notarize <profile>] [--generate-appcast]" >&2
      exit 2
      ;;
  esac
done

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="${KVM_BRIDGE_DIST_DIR:-$ROOT_DIR/dist}"
APP_BUNDLE="$DIST_DIR/KVM Bridge.app"
DMG_PATH="$DIST_DIR/KVM-Bridge.dmg"
SIGN_IDENTITY="${OPL_CODESIGN_IDENTITY:-${KVM_BRIDGE_SIGNING_IDENTITY:--}}"
SPARKLE_PUBLIC_KEY="${KVM_BRIDGE_SPARKLE_PUBLIC_KEY:-96L11PPDbTCE2neCsS4Oq3oZwXB19Emgc1sMu/+W0rY=}"
REPO_URL="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["identity"]["repository"].rstrip("/"))' "$ROOT_DIR/opl-package.json")"
FEED_URL="${REPO_URL}/releases/latest/download/appcast.xml"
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

SPARKLE_FRAMEWORK="$(find "$ROOT_DIR/macos/.build/artifacts" -path '*/macos-arm64_x86_64/Sparkle.framework' -print -quit)"
test -d "$SPARKLE_FRAMEWORK"
SPARKLE_TOOLS="$(find "$ROOT_DIR/macos/.build/artifacts" -path '*/Sparkle/bin' -type d -print -quit)"
if [[ -n "$SPARKLE_TOOLS" ]]; then
  mkdir -p "$ROOT_DIR/.build"
  ln -sfn "$ROOT_DIR/macos/.build/artifacts" "$ROOT_DIR/.build/artifacts"
  chmod +x "$SPARKLE_TOOLS/sign_update" "$SPARKLE_TOOLS/generate_appcast" "$SPARKLE_TOOLS/generate_keys" 2>/dev/null || true
fi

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
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Frameworks" "$APP_BUNDLE/Contents/Helpers" "$APP_BUNDLE/Contents/Resources"
merge_universal "$APP_BUNDLE/Contents/MacOS/KVMBridgeDesk" "${SWIFT_INPUTS[@]}"
merge_universal "$APP_BUNDLE/Contents/Helpers/kvm-bridge-daemon" "${RUST_DAEMON_INPUTS[@]}"
merge_universal "$APP_BUNDLE/Contents/Helpers/libkvm_frame_core.dylib" "${RUST_DYLIB_INPUTS[@]}"
/usr/bin/ditto "$SPARKLE_FRAMEWORK" "$APP_BUNDLE/Contents/Frameworks/Sparkle.framework"
cp "$ROOT_DIR/macos/Sources/KVMBridgeDesk/Resources/KVMBridgeLogo.png" "$APP_BUNDLE/Contents/Resources/KVMBridgeLogo.png"

ICONSET="$STAGING/AppIcon.iconset"
mkdir -p "$ICONSET"
for sz in 16 32 128 256 512; do
  /usr/bin/sips -z "$sz" "$sz" "$ROOT_DIR/macos/Sources/KVMBridgeDesk/Resources/KVMBridgeLogo.png" --out "$ICONSET/icon_${sz}x${sz}.png" >/dev/null
  /usr/bin/sips -z "$((sz * 2))" "$((sz * 2))" "$ROOT_DIR/macos/Sources/KVMBridgeDesk/Resources/KVMBridgeLogo.png" --out "$ICONSET/icon_${sz}x${sz}@2x.png" >/dev/null
done
/usr/bin/iconutil -c icns "$ICONSET" -o "$APP_BUNDLE/Contents/Resources/AppIcon.icns"

BUNDLE_VERSION="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["identity"]["version"])' "$ROOT_DIR/opl-package.json")"
BUNDLE_BUILD="$(awk -F. '{ print $1 * 1000000 + $2 * 10000 + $3 * 100 }' <<< "$BUNDLE_VERSION")"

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
<key>CFBundleVersion</key><string>${BUNDLE_BUILD}</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>NSPrincipalClass</key><string>NSApplication</string>
<key>NSHighResolutionCapable</key><true/>
<key>SUEnableAutomaticChecks</key><true/>
<key>SUFeedURL</key><string>${FEED_URL}</string>
<key>SUPublicEDKey</key><string>${SPARKLE_PUBLIC_KEY}</string>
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
sign_item() {
  codesign --force "$TS_ARG" ${RUNTIME_ARGS[@]+"${RUNTIME_ARGS[@]}"} --sign "$SIGN_IDENTITY" "$@"
}

FW="$APP_BUNDLE/Contents/Frameworks/Sparkle.framework"
sign_item "$FW/Versions/B/Autoupdate"
sign_item "$FW/Versions/B/Updater.app"
while IFS= read -r -d '' xpc; do sign_item "$xpc"; done < <(find "$FW" -name '*.xpc' -type d -print0)
sign_item "$FW"
sign_item "$APP_BUNDLE/Contents/Helpers/libkvm_frame_core.dylib"
sign_item "$APP_BUNDLE/Contents/Helpers/kvm-bridge-daemon"
sign_item "$APP_BUNDLE"
codesign --verify --deep --strict "$APP_BUNDLE"

if [[ -n "$NOTARY_PROFILE" ]]; then
  APP_ZIP="$STAGING/KVM-Bridge-app.zip"
  /usr/bin/ditto -c -k --keepParent "$APP_BUNDLE" "$APP_ZIP"
  xcrun notarytool submit "$APP_ZIP" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$APP_BUNDLE"
  xcrun stapler validate "$APP_BUNDLE"
  /usr/sbin/spctl -a -vvv --type execute "$APP_BUNDLE"
fi

if [[ "$PACKAGE_DMG" -eq 1 ]]; then
  DMG_STAGE="$STAGING/dmg"
  mkdir -p "$DMG_STAGE"
  /usr/bin/ditto "$APP_BUNDLE" "$DMG_STAGE/KVM Bridge.app"
  ln -s /Applications "$DMG_STAGE/Applications"
  rm -f "$DMG_PATH" "$DMG_PATH.sha256"
  hdiutil create -quiet -format ULMO -volname "KVM Bridge" -srcfolder "$DMG_STAGE" "$DMG_PATH"
  codesign --force "$TS_ARG" --sign "$SIGN_IDENTITY" "$DMG_PATH"
  codesign --verify --strict "$DMG_PATH"
  if [[ -n "$NOTARY_PROFILE" ]]; then
    xcrun notarytool submit "$DMG_PATH" --keychain-profile "$NOTARY_PROFILE" --wait
    xcrun stapler staple "$DMG_PATH"
    xcrun stapler validate "$DMG_PATH"
    /usr/sbin/spctl -a -vvv --type open --context context:primary-signature "$DMG_PATH"
  fi
  (cd "$DIST_DIR" && shasum -a 256 "KVM-Bridge.dmg" > "KVM-Bridge.dmg.sha256")
fi

if [[ "$GENERATE_APPCAST" -eq 1 && -n "$SPARKLE_TOOLS" ]]; then
  FEED_DIR="$STAGING/feed"
  mkdir -p "$FEED_DIR"
  ln "$DMG_PATH" "$FEED_DIR/KVM-Bridge.dmg"
  if [[ -f "$DIST_DIR/sparkle-release-notes.md" ]]; then
    cp "$DIST_DIR/sparkle-release-notes.md" "$FEED_DIR/KVM-Bridge.md"
  fi
  RELEASES_URL="${REPO_URL}/releases"
  "$SPARKLE_TOOLS/generate_appcast" --account "$SPARKLE_ACCOUNT" \
    --embed-release-notes \
    --download-url-prefix "$RELEASES_URL/download/v${BUNDLE_VERSION}/" \
    --full-release-notes-url "$RELEASES_URL/tag/v${BUNDLE_VERSION}" \
    "$FEED_DIR"
  "$SPARKLE_TOOLS/sign_update" --account "$SPARKLE_ACCOUNT" "$FEED_DIR/appcast.xml"
  python3 - "$SPARKLE_PUBLIC_KEY" "$DMG_PATH" "$FEED_DIR/appcast.xml" <<'PY'
import base64, pathlib, re, subprocess, sys, tempfile
pub_b64, dmg_p, xml_p = sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
der = bytes.fromhex("302a300506032b6570032100") + base64.b64decode(pub_b64)
pem = "-----BEGIN PUBLIC KEY-----\n" + base64.b64encode(der).decode() + "\n-----END PUBLIC KEY-----\n"
xml_bytes = xml_p.read_bytes()
dmg_sig = base64.b64decode(re.search(rb'sparkle:edSignature="([^"]+)"', xml_bytes).group(1))
m_xml = re.search(rb"<!-- sparkle-signatures:\nedSignature: ([^\n]+)\nlength: (\d+)\n-->\s*$", xml_bytes)
xml_sig, xml_len = base64.b64decode(m_xml.group(1)), int(m_xml.group(2))
with tempfile.TemporaryDirectory() as td:
    td_p = pathlib.Path(td)
    (td_p / "pub.pem").write_text(pem)
    (td_p / "dmg.sig").write_bytes(dmg_sig)
    (td_p / "xml.sig").write_bytes(xml_sig)
    (td_p / "xml.payload").write_bytes(xml_bytes[:xml_len])
    subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(td_p / "pub.pem"), "-rawin", "-in", str(dmg_p), "-sigfile", str(td_p / "dmg.sig")], check=True, timeout=15)
    subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(td_p / "pub.pem"), "-rawin", "-in", str(td_p / "xml.payload"), "-sigfile", str(td_p / "xml.sig")], check=True, timeout=15)
PY
  cp "$FEED_DIR/appcast.xml" "$DIST_DIR/appcast.xml"
fi

case "$MODE" in
  --build-only) ;;
  run) open -n "$APP_BUNDLE" ;;
  --verify) open -n "$APP_BUNDLE"; sleep 1; pgrep -x KVMBridgeDesk >/dev/null ;;
esac
