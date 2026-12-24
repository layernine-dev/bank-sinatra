#!/bin/sh
# Build outside the source tree. Use an existing signing identity.
set -eu
cd "$(dirname "$0")"
: "${SIGN_IDENTITY:?Set SIGN_IDENTITY to a signing certificate fingerprint}"
[ "$SIGN_IDENTITY" != - ] || exit 1
out=$(mktemp -d)
trap 'rm -r "$out"' EXIT
app="$out/Bank Sinatra.app"
mkdir -p "$app/Contents/MacOS" "$out/src"
cp package.blood "$out/"
cp src/*.blood "$out/src/"
(cd "$out" && blood build . --emit staticlib --emit-header "$out/menu.h" -o "$out/menu.a")
clang -Os -fobjc-arc -mmacosx-version-min=15.0 -framework Cocoa -Wl,-dead_strip \
  -I"$out" main.m "$out/menu.a" -o "$app/Contents/MacOS/BankSinatra"
strip "$app/Contents/MacOS/BankSinatra"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>BankSinatra</string>
<key>CFBundleIdentifier</key><string>dev.layernine.bank-sinatra</string>
<key>CFBundleName</key><string>Bank Sinatra</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>1.0</string>
<key>CFBundleVersion</key><string>1</string>
<key>LSMinimumSystemVersion</key><string>15.0</string>
<key>LSUIElement</key><true/>
</dict></plist>
PLIST
codesign --sign "$SIGN_IDENTITY" "$app"
codesign --verify --strict "$app"
mkdir -p "$HOME/Applications"
ditto "$app" "$HOME/Applications/Bank Sinatra.app"
