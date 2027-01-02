// swift-tools-version: 5.9

import PackageDescription

let packageDependencies: [Package.Dependency] = [
    .package(path: "../../mac_gui_bridge")
]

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
    dependencies: packageDependencies,
    targets: [
        .executableTarget(
            name: "ElysiaWorkAgent",
            dependencies: [
                .product(name: "AgentGuiBridgeCore", package: "mac_gui_bridge")
            ]
        )
    ]
)
