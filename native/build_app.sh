#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
OUT_APP="${OUT_APP:-/Applications/elysia work agent v2.04.app}"
BUILD_DIR="$SCRIPT_DIR/build"
STAGING_APP="$BUILD_DIR/elysia work agent v2.04.app"
SOURCE_IMAGE="$SCRIPT_DIR/assets/app_icon_source.jpg"
ICON_PNG="$BUILD_DIR/app_icon_1024.png"
ICONSET_DIR="$BUILD_DIR/AppIcon.iconset"

if [[ -z "$OUT_APP" || "$OUT_APP" == "/" ]]; then
    echo "OUT_APP must be a non-root application path" >&2
    exit 1
fi

cd "$SCRIPT_DIR/ElysiaWorkAgent"
if [[ -z "${SDKROOT:-}" && -d "/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk" && ! -d "/Applications/Xcode.app" ]]; then
    export SDKROOT="/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk"
fi
swift build -c release

BINARY_PATH="$SCRIPT_DIR/ElysiaWorkAgent/.build/release/ElysiaWorkAgent"
if [[ ! -x "$BINARY_PATH" ]]; then
    echo "release binary was not produced: $BINARY_PATH" >&2
    exit 1
fi
if [[ ! -f "$SOURCE_IMAGE" ]]; then
    echo "icon source was not found: $SOURCE_IMAGE" >&2
    exit 1
fi

rm -rf "$STAGING_APP" "$ICONSET_DIR" "$ICON_PNG"
mkdir -p "$STAGING_APP/Contents/MacOS" "$STAGING_APP/Contents/Resources" "$ICONSET_DIR"

swift - "$SOURCE_IMAGE" "$ICON_PNG" <<'SWIFT'
import AppKit
import Darwin
import Foundation

let arguments = CommandLine.arguments
guard arguments.count >= 3 else {
    fputs("usage: swift - source.jpg output.png\n", stderr)
    exit(2)
}

let sourcePath = arguments[1]
let outputPath = arguments[2]
let canvasSize = NSSize(width: 1024, height: 1024)
let squircleRect = NSRect(x: 100, y: 100, width: 824, height: 824)
let cornerRadius: CGFloat = 185
let bitmap = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: 1024,
    pixelsHigh: 1024,
    bitsPerSample: 8,
    samplesPerPixel: 4,
    hasAlpha: true,
    isPlanar: false,
    colorSpaceName: .deviceRGB,
    bytesPerRow: 0,
    bitsPerPixel: 0
)
guard let bitmap else {
    fputs("unable to create icon bitmap\n", stderr)
    exit(4)
}
guard let ctx = NSGraphicsContext(bitmapImageRep: bitmap) else {
    fputs("unable to create icon graphics context\n", stderr)
    exit(4)
}
NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = ctx

guard let source = NSImage(contentsOfFile: sourcePath), source.size.width > 0, source.size.height > 0 else {
    fputs("unable to read icon source\n", stderr)
    exit(3)
}

NSColor.clear.setFill()
NSRect(origin: .zero, size: canvasSize).fill()

let squircle = NSBezierPath(
    roundedRect: squircleRect,
    xRadius: cornerRadius,
    yRadius: cornerRadius
)
NSGraphicsContext.saveGraphicsState()
squircle.addClip()
NSColor.black.setFill()
squircleRect.fill()

let insetRect = squircleRect.insetBy(dx: 48, dy: 48)
let scale = min(insetRect.width / source.size.width, insetRect.height / source.size.height)
let drawSize = NSSize(width: source.size.width * scale, height: source.size.height * scale)
let drawRect = NSRect(
    x: insetRect.midX - drawSize.width / 2,
    y: insetRect.midY - drawSize.height / 2,
    width: drawSize.width,
    height: drawSize.height
)
source.draw(
    in: drawRect,
    from: NSRect(origin: .zero, size: source.size),
    operation: .sourceOver,
    fraction: 1.0
)
NSGraphicsContext.restoreGraphicsState()

let rim = NSBezierPath(
    roundedRect: squircleRect,
    xRadius: cornerRadius,
    yRadius: cornerRadius
)
rim.lineWidth = 2
NSColor(red: 0.79, green: 0.64, blue: 0.33, alpha: 0.32).setStroke()
rim.stroke()
NSGraphicsContext.restoreGraphicsState()

guard let png = bitmap.representation(using: .png, properties: [:]) else {
    fputs("unable to encode icon PNG\n", stderr)
    exit(4)
}
try png.write(to: URL(fileURLWithPath: outputPath))
SWIFT

for size in 16 32 128 256 512; do
    sips -z "$size" "$size" "$ICON_PNG" --out "$ICONSET_DIR/icon_${size}x${size}.png" >/dev/null
    double_size=$((size * 2))
    sips -z "$double_size" "$double_size" "$ICON_PNG" --out "$ICONSET_DIR/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET_DIR" -o "$STAGING_APP/Contents/Resources/AppIcon.icns"

cp "$BINARY_PATH" "$STAGING_APP/Contents/MacOS/ElysiaWorkAgent"
chmod +x "$STAGING_APP/Contents/MacOS/ElysiaWorkAgent"
cat > "$STAGING_APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>elysia work agent v2.04</string>
    <key>CFBundleDisplayName</key>
    <string>elysia work agent v2.04</string>
    <key>CFBundleExecutable</key>
    <string>ElysiaWorkAgent</string>
    <key>CFBundleIdentifier</key>
    <string>com.elysia.workagent.native</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>2.04</string>
    <key>CFBundleVersion</key>
    <string>10</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>LSMinimumSystemVersion</key>
    <string>14.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSPrincipalClass</key>
    <string>NSApplication</string>
</dict>
</plist>
PLIST

# Only the release executable, the generated icon, and Info.plist are staged.
if find "$STAGING_APP" \( -name ".env" -o -name "*.db" -o -name "*.sqlite" -o -name "*.log" -o -name ".venv" -o -name "venv" \) -print -quit | grep -q .; then
    echo "refusing to package environment files or runtime data" >&2
    exit 1
fi

rm -rf "$OUT_APP"
mkdir -p "$(dirname -- "$OUT_APP")"
ditto "$STAGING_APP" "$OUT_APP"
codesign --force --deep --sign - "$OUT_APP"
codesign --verify --deep --strict "$OUT_APP"

printf 'Built %s\n' "$OUT_APP"
printf 'Version: %s / %s\n' 'v2.04' '2.04 (build 10)'
printf 'Repository root: %s\n' "$REPO_ROOT"
