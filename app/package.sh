#!/bin/bash
set -euo pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
ROOT="$( cd "$DIR/.." && pwd )"
cd "$DIR"

VERSION="${1:-1.0.0}"
APP_NAME="BeskarTVRemote.app"
APP_DIR="$DIR/$APP_NAME"
CONTENTS_DIR="$APP_DIR/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"
BUNDLE_DAEMON_DIR="$RESOURCES_DIR/daemon-bundle"

echo "🔨 Kompilacja BeskarTVRemote v${VERSION} (Release)..."
swift build -c release

echo "🐍 Budowanie samodzielnego daemona Python (PyInstaller)..."
WORK_DIR="/tmp/beskar_tv_pyinstaller"
DIST_DIR="/tmp/beskar_tv_dist"
rm -rf "$WORK_DIR" "$DIST_DIR"
(
  cd "$ROOT"
  uv sync --python 3.12 --group build >/dev/null
  uv run pyinstaller \
    --noconfirm \
    --onedir \
    --name beskar-tv-daemon \
    --collect-submodules pyatv \
    --collect-data pyatv \
    --collect-submodules zeroconf \
    --distpath "$DIST_DIR" \
    --workpath "$WORK_DIR" \
    --specpath "$WORK_DIR" \
    daemon/server.py >/dev/null
)

echo "📦 Tworzenie paczki $APP_NAME..."
rm -rf "$APP_DIR"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR"

cp .build/release/BeskarTVRemote "$MACOS_DIR/BeskarTVRemote"
chmod +x "$MACOS_DIR/BeskarTVRemote"

cp "$ROOT/cli/beskar_tv.py" "$MACOS_DIR/beskar-tv"
chmod +x "$MACOS_DIR/beskar-tv"

cp -R "$DIST_DIR/beskar-tv-daemon" "$BUNDLE_DAEMON_DIR"
rm -rf "$WORK_DIR" "$DIST_DIR"

cat << EOF > "$CONTENTS_DIR/Info.plist"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key>
    <string>BeskarTVRemote</string>
    <key>CFBundleIdentifier</key>
    <string>com.arielkap.BeskarTVRemote</string>
    <key>CFBundleName</key>
    <string>Beskar TV Remote</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>${VERSION}</string>
    <key>LSMinimumSystemVersion</key>
    <string>14.0</string>
    <key>LSUIElement</key>
    <true/>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSPrincipalClass</key>
    <string>NSApplication</string>
    <key>NSLocalNetworkUsageDescription</key>
    <string>Beskar TV Remote requires local network access to discover and control Apple TV devices over encrypted Companion and AirPlay protocols.</string>
</dict>
</plist>
EOF

SIGN_ID=$(security find-identity -v -p codesigning | grep -o '"Developer ID Application: [^"]*"' | head -n 1 || true)
if [ -z "$SIGN_ID" ]; then
    SIGN_ID=$(security find-identity -v -p codesigning | grep -o '"Apple Development: [^"]*"' | head -n 1 || true)
fi

sign_target() {
  if [ -n "$SIGN_ID" ]; then
    eval codesign --force --sign $SIGN_ID "\"$1\""
  else
    codesign --force --sign - "$1"
  fi
}

echo "✍️ Podpisywanie binarek i paczki $APP_NAME..."
while IFS= read -r -d '' bin; do
  sign_target "$bin" >/dev/null 2>&1 || true
done < <(find "$BUNDLE_DAEMON_DIR" -type f \( -name "*.dylib" -o -name "*.so" -o -perm -111 \) -print0)

sign_target "$MACOS_DIR/beskar-tv" >/dev/null 2>&1 || true
if [ -n "$SIGN_ID" ]; then
  eval codesign --force --deep --sign $SIGN_ID "\"$APP_DIR\""
else
  codesign --force --deep --sign - "$APP_DIR"
fi

INSTALL_DIR="$HOME/Applications"
mkdir -p "$INSTALL_DIR"
rm -rf "$INSTALL_DIR/$APP_NAME"
cp -R "$APP_DIR" "$INSTALL_DIR/$APP_NAME"
echo "✅ Zainstalowano lokalnie: $INSTALL_DIR/$APP_NAME"

DMG_NAME="BeskarTVRemote-${VERSION}-arm64.dmg"
DMG_PATH="$ROOT/$DMG_NAME"
DMG_STAGING="/tmp/beskar_tv_dmg_staging"
hdiutil detach "/Volumes/Beskar TV Remote" -force 2>/dev/null || true
rm -rf "$DMG_STAGING" "$DMG_PATH"
mkdir -p "$DMG_STAGING"
cp -R "$APP_DIR" "$DMG_STAGING/"
ln -s /Applications "$DMG_STAGING/Applications"
hdiutil create -volname "Beskar TV Remote" -srcfolder "$DMG_STAGING" -ov -format UDZO "$DMG_PATH" >/dev/null
rm -rf "$DMG_STAGING"

echo "💿 Gotowy DMG: $DMG_PATH"
shasum -a 256 "$DMG_PATH"
