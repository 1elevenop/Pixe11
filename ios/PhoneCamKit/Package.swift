// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "PhoneCamKit",
    platforms: [.iOS(.v17), .macOS(.v13)],
    products: [.library(name: "PhoneCamKit", targets: ["PhoneCamKit"])],
    targets: [
        .target(name: "PhoneCamKit"),
        .testTarget(name: "PhoneCamKitTests", dependencies: ["PhoneCamKit"]),
    ]
)
