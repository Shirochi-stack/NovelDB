import CoreGraphics
import ImageIO
import XCTest
import NpiaCore
import NpiaImages
import NpiaOutput
@testable import NpiaPipeline

private func makePNG(width: Int = 12, height: Int = 10) -> Data {
    let context = CGContext(
        data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
        space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
    )!
    context.setFillColor(CGColor(red: 0.2, green: 0.6, blue: 0.9, alpha: 1))
    context.fill(CGRect(x: 0, y: 0, width: width, height: height))
    let output = NSMutableData()
    let destination = CGImageDestinationCreateWithData(output, "public.png" as CFString, 1, nil)!
    CGImageDestinationAddImage(destination, context.makeImage()!, nil)
    CGImageDestinationFinalize(destination)
    return output as Data
}

/// Serves fixed bytes per URL and records how many requests overlap.
private final class StubHTTP: HTTPFetching, @unchecked Sendable {
    private let lock = NSLock()
    private var responses: [URL: (Int, Data)]
    private var active = 0
    private(set) var maxActive = 0
    private(set) var requests: [URL] = []

    init(_ responses: [URL: (Int, Data)]) {
        self.responses = responses
    }

    func send(_ request: HTTPRequest) async throws -> HTTPResponse {
        lock.withLock {
            active += 1
            maxActive = max(maxActive, active)
            requests.append(request.url)
        }
        try await Task.sleep(nanoseconds: 20_000_000)
        let (status, body) = lock.withLock { () -> (Int, Data) in
            active -= 1
            return responses[request.url] ?? (404, Data())
        }
        return HTTPResponse(url: request.url, status: status, headers: [:], body: body)
    }
}

private actor HeldChapterHTTP: HTTPFetching {
    let png: Data
    let secondRequest: XCTestExpectation
    private var released = false

    init(png: Data, secondRequest: XCTestExpectation) {
        self.png = png
        self.secondRequest = secondRequest
    }

    func send(_ request: HTTPRequest) async throws -> HTTPResponse {
        if request.url.lastPathComponent == "second" {
            secondRequest.fulfill()
            while !released { try await Task.sleep(nanoseconds: 10_000_000) }
        }
        return HTTPResponse(url: request.url, status: 200, headers: [:], body: png)
    }

    func release() { released = true }
}

final class ImageStageTests: XCTestCase {
    private func url(_ name: String) -> URL { URL(string: "https://img.example.com/\(name)")! }

    private func chapter(_ index: Int, images: [ImageRef]) -> ChapterContent {
        let html = images.map { "<p><img src=\"../\($0.filename)\" alt=\"\"/></p>" }.joined()
        return ChapterContent(ref: ChapterRef(id: "\(index)", index: index, title: "Ch \(index)"), html: html, images: images)
    }

    func testRenamesToWebPAndRewritesHTML() async throws {
        let png = makePNG()
        let http = StubHTTP([url("a"): (200, png), url("b"): (200, png)])
        let chapters = [
            chapter(1, images: [ImageRef(url: url("a"), filename: "images/0001_01.png")]),
            chapter(2, images: [ImageRef(url: url("b"), filename: "images/0002_01.png"), ImageRef(url: url("a"), filename: "images/0001_01.png")]),
        ]
        let output = try await ImageStage(http: http, settings: AppSettings(), source: .reader).run(chapters)

        XCTAssertEqual(Set(output.images.keys), ["images/0001_01.webp", "images/0002_01.webp"])
        XCTAssertEqual(output.failed, 0)
        XCTAssertEqual(output.chapters[0].images.map(\.filename), ["images/0001_01.webp"])
        XCTAssertTrue(output.chapters[0].html.contains("src=\"../images/0001_01.webp\""))
        XCTAssertTrue(output.chapters[1].html.contains("../images/0002_01.webp"))
        XCTAssertTrue(output.chapters[1].html.contains("../images/0001_01.webp"))
        XCTAssertFalse(output.chapters[1].html.contains(".png"))
        // The shared image is downloaded once.
        XCTAssertEqual(http.requests.filter { $0 == url("a") }.count, 1)
    }

    func testImagesDownloadedWhileTheChaptersAreReadAreTakenByTheImageStep() async throws {
        let png = makePNG()
        let early = StubHTTP([url("a"): (200, png), url("b"): (200, png)])
        let prefetch = ImagePrefetch(http: early, workers: 2)
        defer { prefetch.close() }
        let content = chapter(1, images: [
            ImageRef(url: url("a"), filename: "images/0001_01.png"),
            ImageRef(url: url("b"), filename: "images/0001_02.png"),
            ImageRef(url: url("gone"), filename: "images/0001_03.png"),
        ])
        // A chapter that was just read: its images start at once; offered again, nothing starts twice.
        prefetch.offer(.content(content))
        prefetch.offer(.content(content))
        XCTAssertEqual(prefetch.started, 3)
        // The image step's own client: asked only for the image the early download could not get.
        let later = StubHTTP([url("gone"): (200, png)])
        var stage = ImageStage(http: later, settings: AppSettings(), source: .reader)
        stage.prefetch = prefetch
        let output = try await stage.run([content])
        XCTAssertEqual(output.failed, 0)
        XCTAssertEqual(output.images.count, 3)
        XCTAssertEqual(early.requests.count, 3)
        XCTAssertEqual(later.requests, [url("gone")])
        XCTAssertTrue(prefetch.brought("images/0001_01.png"))
        XCTAssertFalse(prefetch.brought("images/0001_03.png"))

        // An image its source downloaded itself counts too, and its line is not written again.
        prefetch.arrived(content.ref, position: 0, total: 1, filename: "images/0009_01.png", bytes: png.count, seconds: 0.5)
        XCTAssertTrue(prefetch.brought("images/0009_01.png"))
        XCTAssertEqual(prefetch.started, 4)

        // After a stop nothing new starts.
        prefetch.close()
        prefetch.offer(.content(chapter(2, images: [ImageRef(url: url("late"), filename: "images/0002_01.png")])))
        XCTAssertEqual(prefetch.started, 4)
    }

    func testKeepsNamesWhenExtensionMatches() async throws {
        let http = StubHTTP([url("a"): (200, makePNG())])
        var settings = AppSettings()
        settings.images.compress = false
        let output = try await ImageStage(http: http, settings: settings, source: .reader)
            .run([chapter(1, images: [ImageRef(url: url("a"), filename: "images/1.png")])])
        XCTAssertEqual(Array(output.images.keys), ["images/1.png"])
        XCTAssertTrue(output.chapters[0].html.contains("../images/1.png"))
    }

    func testExtensionlessNamesGainExtension() async throws {
        let http = StubHTTP([url("a"): (200, makePNG())])
        var settings = AppSettings()
        settings.images.compress = false
        let output = try await ImageStage(http: http, settings: settings, source: .reader)
            .run([chapter(1, images: [ImageRef(url: url("a"), filename: "images/1")])])
        XCTAssertEqual(Array(output.images.keys), ["images/1.png"])
        XCTAssertTrue(output.chapters[0].html.contains("../images/1.png"))
    }

    func testRenameCollisionGetsSuffix() {
        let processed = ["a.png": ProcessedImage(data: Data(), fileExtension: "webp")]
        let renames = ImageStage.renames(for: ["a.png", "a.webp"], processed: processed)
        XCTAssertEqual(renames, ["a.png": "a_2.webp"])
    }

    func testFailedDownloadsAreDroppedAndCounted() async throws {
        let http = StubHTTP([url("ok"): (200, makePNG())])
        let output = try await ImageStage(http: http, settings: AppSettings(), source: .reader).run([
            chapter(1, images: [ImageRef(url: url("ok"), filename: "1.png"), ImageRef(url: url("missing"), filename: "2.png")]),
        ])
        XCTAssertEqual(output.failed, 1)
        XCTAssertEqual(output.chapters[0].images.map(\.filename), ["1.webp"])
    }

    func testInlineBytesSkipDownload() async throws {
        let http = StubHTTP([:])
        let output = try await ImageStage(http: http, settings: AppSettings(), source: .reader).run([
            chapter(1, images: [ImageRef(url: url("x"), filename: "1.png", data: makePNG())]),
        ])
        XCTAssertTrue(http.requests.isEmpty)
        XCTAssertNotNil(output.images["1.webp"])
        XCTAssertNil(output.chapters[0].images[0].data)
    }

    func testConcurrencyIsBoundedByImageWorkers() async throws {
        var responses: [URL: (Int, Data)] = [:]
        let png = makePNG(width: 2, height: 2)
        var refs: [ImageRef] = []
        for index in 0..<12 {
            responses[url("\(index)")] = (200, png)
            refs.append(ImageRef(url: url("\(index)"), filename: "\(index).png"))
        }
        let http = StubHTTP(responses)
        var settings = AppSettings()
        settings.shared.imageWorkers = 3
        let progress = ProgressLog()
        let output = try await ImageStage(http: http, settings: settings, source: .reader).run([chapter(1, images: refs)]) { done, total in
            progress.append(done, total)
        }
        XCTAssertEqual(output.images.count, 12)
        XCTAssertLessThanOrEqual(http.maxActive, 3)
        XCTAssertGreaterThan(http.maxActive, 1)
        XCTAssertEqual(progress.last?.0, 12)
        XCTAssertEqual(progress.last?.1, 12)
    }

    func testFirstChapterIsReadyWhileTheNextDownloadIsPending() async throws {
        let secondRequest = expectation(description: "next image request is in flight")
        let firstReady = expectation(description: "first chapter can be stitched")
        let png = makePNG()
        let http = HeldChapterHTTP(png: png, secondRequest: secondRequest)
        var settings = AppSettings()
        settings.images.compress = false
        settings.shared.imageWorkers = 1
        let stage = ImageStage(http: http, settings: settings, source: .reader)
        let chapters = [
            chapter(1, images: [ImageRef(url: url("first"), filename: "first.png")]),
            chapter(2, images: [ImageRef(url: url("second"), filename: "second.png")]),
        ]
        let result = Task {
            try await stage.run(chapters, onChapterReady: { chapter, bytes in
                if chapter.ref.index == 1 {
                    XCTAssertEqual(bytes, ["first.png": png])
                    firstReady.fulfill()
                }
            })
        }
        await fulfillment(of: [secondRequest, firstReady], timeout: 3)
        await http.release()
        let output = try await result.value
        XCTAssertEqual(output.images.count, 2)
    }

    func testSaveImageURLsOnlyPointsAtRemote() async throws {
        let http = StubHTTP([:])
        var settings = AppSettings()
        settings.images.saveImageURLsOnly = true
        let output = try await ImageStage(http: http, settings: settings, source: .reader)
            .run([chapter(1, images: [ImageRef(url: url("a"), filename: "images/1.png")])])
        XCTAssertTrue(http.requests.isEmpty)
        XCTAssertTrue(output.images.isEmpty)
        XCTAssertTrue(output.chapters[0].images.isEmpty)
        XCTAssertTrue(output.chapters[0].html.contains("src=\"https://img.example.com/a\""))
    }

    func testAsyncGateLimits() async {
        let gate = AsyncGate(limit: 2)
        let counter = ProgressLog()
        await withTaskGroup(of: Void.self) { group in
            for _ in 0..<6 {
                group.addTask {
                    await gate.acquire()
                    counter.enter()
                    try? await Task.sleep(nanoseconds: 10_000_000)
                    counter.leave()
                    await gate.release()
                }
            }
        }
        XCTAssertLessThanOrEqual(counter.peak, 2)
    }
}

private final class ProgressLog: @unchecked Sendable {
    private let lock = NSLock()
    private var entries: [(Int, Int)] = []
    private var active = 0
    private(set) var peak = 0

    var last: (Int, Int)? { lock.withLock { entries.last } }

    func append(_ done: Int, _ total: Int) {
        lock.withLock { entries.append((done, total)) }
    }

    func enter() {
        lock.withLock {
            active += 1
            peak = max(peak, active)
        }
    }

    func leave() {
        lock.withLock { active -= 1 }
    }
}

/// A kpage chapter read by OCR: its pages are encoded for the Folder, ZIP and CBZ outputs, which get them
/// under the list's name; the text outputs get the book without them.
final class OcrPagesStageTests: XCTestCase {
    private func url(_ name: String) -> URL { URL(string: "https://img.example.com/\(name)")! }

    private func ocrChapter(_ png: Data) -> ChapterContent {
        let pages = (1...3).map { ImageRef(url: url("p\($0)"), filename: "images/0001_0\($0).png", data: png) }
        return ChapterContent(
            ref: ChapterRef(id: "1", index: 1, title: "Subtitle"),
            html: "<p>text</p><div><img src=\"images/0001_01.png\"/></div>", images: [pages[0]],
            pages: pages, pagesTitle: "Episode 1")
    }

    func testThePagesAreEncodedAndTheFolderGetsTheirView() async throws {
        let ready = ReadyChapters()
        let stage = ImageStage(http: StubHTTP([:]), settings: AppSettings(), source: .kpage)
        let output = try await stage.run([ocrChapter(makePNG())], onChapterReady: { chapter, images in
            ready.append(chapter, images.count)
        })
        let (chapters, counts) = ready.snapshot
        XCTAssertEqual(chapters.count, 1)
        XCTAssertEqual(chapters[0].ref.title, "Episode 1")
        XCTAssertEqual(chapters[0].html, "")
        XCTAssertEqual(chapters[0].images.count, 3)
        XCTAssertEqual(counts, [3])
        // The chapter itself keeps its text, its picture and its pages.
        let chapter = try XCTUnwrap(output.chapters.first)
        XCTAssertEqual(chapter.ref.title, "Subtitle")
        XCTAssertEqual(chapter.images.map(\.filename), ["images/0001_01.webp"])
        XCTAssertEqual(chapter.pages.map(\.filename), (1...3).map { "images/0001_0\($0).webp" })
        XCTAssertTrue(chapter.html.contains("images/0001_01.webp"))
        XCTAssertEqual(output.images.count, 3)
        XCTAssertEqual(output.failed, 0)
    }

    func testTheTextOutputsGetTheBookWithoutThePageImages() async throws {
        let output = try await ImageStage(http: StubHTTP([:]), settings: AppSettings(), source: .kpage).run([ocrChapter(makePNG())])
        let book = BookInfo(source: .kpage, id: "1", url: url("book"), title: "Novel")
        let bundle = BookBundle(book: book, chapters: output.chapters, images: output.images, settings: AppSettings())
        let text = DownloadPipeline.withoutPageImages(bundle)
        XCTAssertEqual(Set(text.images.keys), ["images/0001_01.webp"])
        // The Folder, ZIP and CBZ outputs keep every page.
        XCTAssertEqual(bundle.images.count, 3)
        // Without pages the bundle is as it was.
        let plain = BookBundle(book: book, chapters: [ChapterContent(ref: ChapterRef(id: "2", index: 2, title: "Two"), html: "<p>x</p>")],
                               settings: AppSettings())
        XCTAssertEqual(DownloadPipeline.withoutPageImages(plain).chapters, plain.chapters)
    }
}

private final class ReadyChapters: @unchecked Sendable {
    private let lock = NSLock()
    private var chapters: [ChapterContent] = []
    private var counts: [Int] = []

    func append(_ chapter: ChapterContent, _ count: Int) {
        lock.withLock {
            chapters.append(chapter)
            counts.append(count)
        }
    }

    var snapshot: ([ChapterContent], [Int]) { lock.withLock { (chapters, counts) } }
}
