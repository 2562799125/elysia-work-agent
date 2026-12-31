// swift-tools-version: 5.9

import PackageDescription

let package = Package(
    name: "ElysiaWorkAgent",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .executable(
            name: "ElysiaWorkAgent",
            targets: ["ElysiaWorkAgent"]
        )
    ],
    targets: [
        .executableTarget(
            name: "ElysiaWorkAgent"
        )
    ]
)
