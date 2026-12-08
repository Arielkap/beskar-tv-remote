// swift-tools-version: 6.4
import PackageDescription

let package = Package(
    name: "BeskarTVRemote",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .library(name: "BeskarTVCore", targets: ["BeskarTVCore"]),
        .executable(name: "BeskarTVRemote", targets: ["BeskarTVRemote"])
    ],
    targets: [
        .target(
            name: "BeskarTVCore",
            path: "Sources/BeskarTVCore"
        ),
        .executableTarget(
            name: "BeskarTVRemote",
            dependencies: ["BeskarTVCore"],
            path: "Sources/BeskarTVRemote"
        ),
        .testTarget(
            name: "BeskarTVRemoteTests",
            dependencies: ["BeskarTVCore"],
            path: "Tests/BeskarTVRemoteTests"
        )
    ]
)
