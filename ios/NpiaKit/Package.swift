// swift-tools-version:5.10
import PackageDescription

let package = Package(
    name: "NpiaKit",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [
        .library(name: "NpiaCore", targets: ["NpiaCore"]),
        .library(name: "NpiaNet", targets: ["NpiaNet"]),
        .library(name: "NpiaWebEngine", targets: ["NpiaWebEngine"]),
        .library(name: "NpiaImages", targets: ["NpiaImages"]),
        .library(name: "NpiaOutput", targets: ["NpiaOutput"]),
        .library(name: "NpiaUpload", targets: ["NpiaUpload"]),
        .library(name: "NpiaSources", targets: ["NpiaSources"]),
        .library(name: "NpiaPipeline", targets: ["NpiaPipeline"]),
        .library(name: "NpiaUpdate", targets: ["NpiaUpdate"]),
    ],
    dependencies: [
        .package(url: "https://github.com/weichsel/ZIPFoundation.git", exact: "0.9.19"),
        .package(url: "https://github.com/scinfu/SwiftSoup.git", from: "2.7.0"),
        .package(url: "https://github.com/SDWebImage/libwebp-Xcode.git", exact: "1.5.0"),
        .package(url: "https://github.com/w20labs/onnxruntime-swift-package-manager", exact: "1.24.2"),
    ],
    targets: [
        // Models, settings, secrets, and the protocols every other module implements.
        .target(name: "NpiaCore"),
        // URLSession client with retries, pacing, and the shared cookie jar.
        .target(name: "NpiaNet", dependencies: ["NpiaCore"]),
        // Offscreen WKWebView pages that replace the desktop Playwright/CDP driver.
        // The catalog bridge and page translator scripts ship as resources (Resources/).
        .target(name: "NpiaWebEngine", dependencies: ["NpiaCore", .product(name: "onnxruntime", package: "onnxruntime-swift-package-manager")],
                resources: [.copy("Resources")]),
        // Image recompression: ImageIO decode, JPEG/PNG/GIF encode, libwebp for WebP.
        .target(name: "NpiaImages", dependencies: ["NpiaCore", .product(name: "libwebp", package: "libwebp-Xcode")]),
        // EPUB, TXT, and PDF writers.
        .target(name: "NpiaOutput", dependencies: ["NpiaCore", "NpiaImages", "ZIPFoundation"]),
        // Share-link hosts (temp.sh, gofile, Google Drive, ...).
        .target(name: "NpiaUpload", dependencies: ["NpiaCore", "ZIPFoundation"]),
        // One adapter per source codename.
        .target(name: "NpiaSources", dependencies: ["NpiaCore", "SwiftSoup", "ZIPFoundation"],
                resources: [.copy("Reader/Resources"), .copy("Hard/HardResources"), .copy("Kpage/Picture")]),
        // The app's own updates: build number, release manifest, check, and verified download.
        .target(name: "NpiaUpdate"),
        // Download queue that wires sources, images, writers, and uploads together.
        .target(
            name: "NpiaPipeline",
            dependencies: ["NpiaCore", "NpiaNet", "NpiaWebEngine", "NpiaImages", "NpiaOutput", "NpiaUpload", "NpiaSources"]
        ),
        .testTarget(name: "NpiaCoreTests", dependencies: ["NpiaCore"]),
        .testTarget(name: "NpiaNetTests", dependencies: ["NpiaNet", "NpiaCore"]),
        .testTarget(name: "NpiaSourcesTests", dependencies: ["NpiaSources", "NpiaCore", "NpiaWebEngine"]),
        .testTarget(name: "NpiaOutputTests", dependencies: ["NpiaOutput", "NpiaCore", "ZIPFoundation"]),
        .testTarget(name: "NpiaUploadTests", dependencies: ["NpiaUpload", "NpiaCore", "ZIPFoundation"]),
        .testTarget(name: "NpiaWebEngineTests", dependencies: ["NpiaWebEngine", "NpiaCore", "NpiaSources"]),
        .testTarget(name: "NpiaImagesTests", dependencies: ["NpiaImages", "NpiaCore"]),
        .testTarget(name: "NpiaPipelineTests", dependencies: ["NpiaPipeline", "NpiaImages", "NpiaCore", "NpiaOutput"]),
        .testTarget(name: "NpiaUpdateTests", dependencies: ["NpiaUpdate"]),
    ]
)
