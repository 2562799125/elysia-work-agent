#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$SCRIPT_DIR/ElysiaWorkAgentMobile"
PROJECT="$PROJECT_DIR/ElysiaWorkAgentMobile.xcodeproj"
SCHEME="ElysiaWorkAgentMobile"
ICON_SOURCE="$SCRIPT_DIR/../native/assets/app_icon_source.jpg"
ICON_OUTPUT="$PROJECT_DIR/Sources/Assets.xcassets/AppIcon.appiconset/AppIcon.png"

if [[ ! -f "$ICON_SOURCE" ]]; then
    echo "Missing icon source: $ICON_SOURCE" >&2
    exit 1
fi

mkdir -p "$(dirname "$ICON_OUTPUT")"

# This host-side macOS helper deliberately creates an opaque RGB bitmap. It is
# kept out of the iOS target and uses NSBitmapImageRep only for icon generation.
/usr/bin/swift - "$ICON_SOURCE" "$ICON_OUTPUT" <<'SWIFT'
import AppKit
import CoreGraphics
import Foundation

let arguments = CommandLine.arguments
guard arguments.count == 3 else {
    fputs("usage: icon-generator SOURCE OUTPUT\n", stderr)
    exit(2)
}

let sourceURL = URL(fileURLWithPath: arguments[1])
let outputURL = URL(fileURLWithPath: arguments[2])
let canvasSize = 1024
let inset: CGFloat = 96
let innerSize = CGFloat(canvasSize) - inset * 2

guard let sourceData = try? Data(contentsOf: sourceURL),
      let source = NSBitmapImageRep(data: sourceData),
      source.pixelsWide > 0,
      source.pixelsHigh > 0,
      let sourceImage = source.cgImage,
      let colorSpace = CGColorSpace(name: CGColorSpace.sRGB) else {
    fputs("unable to create opaque RGB icon bitmap\n", stderr)
    exit(3)
}

let renderBytesPerRow = canvasSize * 4
let renderBuffer = UnsafeMutablePointer<UInt8>.allocate(capacity: renderBytesPerRow * canvasSize)
renderBuffer.initialize(repeating: 0, count: renderBytesPerRow * canvasSize)
defer {
    renderBuffer.deallocate()
}

guard let context = CGContext(
    data: renderBuffer,
    width: canvasSize,
    height: canvasSize,
    bitsPerComponent: 8,
    bytesPerRow: renderBytesPerRow,
    space: colorSpace,
    bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
) else {
    fputs("unable to create RGB drawing context\n", stderr)
    exit(3)
}

context.setFillColor(CGColor(red: 0, green: 0, blue: 0, alpha: 1))
context.fill(CGRect(x: 0, y: 0, width: canvasSize, height: canvasSize))
context.interpolationQuality = .high

let sourceAspect = CGFloat(source.pixelsWide) / CGFloat(source.pixelsHigh)
let targetAspect: CGFloat = 1
let drawSize: NSSize
if sourceAspect > targetAspect {
    drawSize = NSSize(width: innerSize, height: innerSize / sourceAspect)
} else {
    drawSize = NSSize(width: innerSize * sourceAspect, height: innerSize)
}
let drawRect = CGRect(
    x: (CGFloat(canvasSize) - drawSize.width) / 2,
    y: (CGFloat(canvasSize) - drawSize.height) / 2,
    width: drawSize.width,
    height: drawSize.height
)
context.draw(sourceImage, in: drawRect)

let rgbBytesPerRow = canvasSize * 3
let rgbBuffer = UnsafeMutablePointer<UInt8>.allocate(capacity: rgbBytesPerRow * canvasSize)
rgbBuffer.initialize(repeating: 0, count: rgbBytesPerRow * canvasSize)
defer {
    rgbBuffer.deallocate()
}
for y in 0 ..< canvasSize {
    for x in 0 ..< canvasSize {
        let sourceIndex = y * renderBytesPerRow + x * 4
        let destinationIndex = y * rgbBytesPerRow + x * 3
        rgbBuffer[destinationIndex] = renderBuffer[sourceIndex]
        rgbBuffer[destinationIndex + 1] = renderBuffer[sourceIndex + 1]
        rgbBuffer[destinationIndex + 2] = renderBuffer[sourceIndex + 2]
    }
}

var bitmapPlane: UnsafeMutablePointer<UInt8>? = rgbBuffer
guard let destination = NSBitmapImageRep(
    bitmapDataPlanes: &bitmapPlane,
    pixelsWide: canvasSize,
    pixelsHigh: canvasSize,
    bitsPerSample: 8,
    samplesPerPixel: 3,
    hasAlpha: false,
    isPlanar: false,
    colorSpaceName: .deviceRGB,
    bitmapFormat: [],
    bytesPerRow: rgbBytesPerRow,
    bitsPerPixel: 24
) else {
    fputs("unable to create opaque RGB bitmap\n", stderr)
    exit(3)
}

guard let png = destination.representation(using: .png, properties: [:]) else {
    fputs("unable to encode AppIcon.png\n", stderr)
    exit(4)
}
try png.write(to: outputURL, options: .atomic)
SWIFT

python3 "$SCRIPT_DIR/generate_project.py"

build_simulator() {
    xcodebuild \
        -project "$PROJECT" \
        -scheme "$SCHEME" \
        -configuration Debug \
        -sdk iphonesimulator \
        -destination 'generic/platform=iOS Simulator' \
        CODE_SIGNING_ALLOWED=NO \
        build
}

build_device() {
    xcodebuild \
        -project "$PROJECT" \
        -scheme "$SCHEME" \
        -configuration Debug \
        -sdk iphoneos \
        CODE_SIGNING_ALLOWED=NO \
        build
}

mode="${1:-all}"
case "$mode" in
sim)
    build_simulator
    ;;
device)
    build_device
    ;;
all)
    build_simulator
    build_device
    ;;
*)
    echo "Usage: $0 [sim|device|all]" >&2
    exit 64
    ;;
esac
