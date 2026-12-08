#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_NAME="GitBot"
BUILD_DIR="$SCRIPT_DIR/build"
APP_BUNDLE="$BUILD_DIR/$APP_NAME.app"
CONTENTS_DIR="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"

echo "Building $APP_NAME.app..."
rm -rf "$APP_BUNDLE"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR"

# Compile native SwiftUI macOS binary
swiftc \
    -O \
    -parse-as-library \
    -framework SwiftUI \
    -framework AppKit \
    -o "$MACOS_DIR/$APP_NAME" \
    "$SCRIPT_DIR/Sources/GitBotApp.swift"

# Compile Icon Composer .icon bundle into Assets.car + AppIcon.icns
ICON_BUNDLE="$SCRIPT_DIR/AppIcon.icon"
if [[ -d "$ICON_BUNDLE" ]] && xcrun --find actool >/dev/null 2>&1; then
    xcrun actool "$ICON_BUNDLE" \
        --compile "$RESOURCES_DIR" \
        --output-format human-readable-text \
        --notices --warnings --errors \
        --output-partial-info-plist "$BUILD_DIR/icon-info.plist" \
        --app-icon AppIcon \
        --include-all-app-icons \
        --enable-on-demand-resources NO \
        --development-region en \
        --target-device mac \
        --minimum-deployment-target 14.0 \
        --platform macosx >/dev/null
    rm -f "$BUILD_DIR/icon-info.plist"
fi

# Embed the shell-based gitbot runner inside the Mac app bundle
cat > "$RESOURCES_DIR/gitbot-cli" <<EOF
#!/usr/bin/env bash
set -euo pipefail
export PATH="\$HOME/.local/bin:\$HOME/.gemini/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:\${PATH:-}"
exec "$PROJECT_ROOT/.venv/bin/gitbot" "\$@"
EOF
chmod +x "$RESOURCES_DIR/gitbot-cli"

# Write Info.plist
cat > "$CONTENTS_DIR/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleExecutable</key>
    <string>$APP_NAME</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIconName</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>com.muj.gitbot.app</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>$APP_NAME</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>0.2.0</string>
    <key>CFBundleVersion</key>
    <string>3</string>
    <key>LSMinimumSystemVersion</key>
    <string>14.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
EOF

# Ad-hoc sign so macOS allows smooth local launching
codesign --force --deep --sign - "$APP_BUNDLE" >/dev/null 2>&1 || true

echo "Built: $APP_BUNDLE"

if [[ "${1:-}" == "--install" ]]; then
    DEST="/Applications/$APP_NAME.app"
    rm -rf "$DEST"
    mv "$APP_BUNDLE" "$DEST"
    touch "$DEST"
    ln -sf "$DEST/Contents/Resources/gitbot-cli" "$HOME/.local/bin/gitbot"
    echo "Installed: $DEST"
    echo "Linked CLI: $HOME/.local/bin/gitbot -> $DEST/Contents/Resources/gitbot-cli"
fi
