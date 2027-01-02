// swift-tools-version: 5.9

import PackageDescription

let package = Package(
    name: "AgentGuiBridge",
    platforms: [.macOS(.v14)],
    products: [
        .library(name: "AgentGuiBridgeCore", targets: ["AgentGuiBridgeCore"]),
        .executable(name: "AgentGuiBridge", targets: ["AgentGuiBridge"])
    ],
    targets: [
        .target(name: "AgentGuiBridgeCore"),
        .executableTarget(name: "AgentGuiBridge", dependencies: ["AgentGuiBridgeCore"]),
        .testTarget(name: "AgentGuiBridgeTests", dependencies: ["AgentGuiBridgeCore"])
    ]
)
