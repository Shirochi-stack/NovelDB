import XCTest
import NpiaCore
import ZIPFoundation
@testable import NpiaOutput

/// A kpage chapter read by OCR keeps its page images for the Folder, ZIP and CBZ outputs, under the
/// episode list's name, with no text file.
final class OcrPagesOutputTests: XCTestCase {
    private func page(_ number: Int) -> ImageRef {
        ImageRef(url: URL(string: "https://img.example/p\(number)")!, filename: String(format: "images/0001_%02d.png", number))
    }

    /// Pages 1 and 4 are pictures; 2 and 3 were text. The OCR title is the chapter's subtitle, the list name is "Episode 1".
    private func ocrChapter() -> ChapterContent {
        let pages = (1...4).map(page)
        let html = "<div><img src=\"images/0001_01.png\"/></div><p>OCR text.</p><div><img src=\"images/0001_04.png\"/></div>"
        return ChapterContent(ref: ChapterRef(id: "1", index: 1, title: "Subtitle"), html: html, images: [pages[0], pages[3]],
                              pages: pages, pagesTitle: "Episode 1")
    }

    private func bundle() -> BookBundle {
        var settings = AppSettings()
        settings.images.webtoonExport = false
        settings.images.compressAfterStitch = false
        var images: [String: Data] = [:]
        for number in 1...4 {
            images[String(format: "images/0001_%02d.png", number)] = Data([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, UInt8(number)])
        }
        let book = BookInfo(source: .kpage, id: "1", url: URL(string: "https://example.com/1")!, title: "Novel")
        return BookBundle(book: book, chapters: [ocrChapter()], images: images, settings: settings)
    }

    private func tempDir() -> URL {
        FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    }

    func testPageViewIsThePagesUnderTheListNameWithNoText() {
        let view = ocrChapter().pageView()
        XCTAssertEqual(view.ref.title, "Episode 1")
        XCTAssertEqual(view.html, "")
        XCTAssertEqual(view.images.map(\.filename), (1...4).map { String(format: "images/0001_%02d.png", $0) })
        XCTAssertTrue(view.pages.isEmpty)
        let plain = ChapterContent(ref: ChapterRef(id: "2", index: 2, title: "Two"), html: "<p>text</p>")
        XCTAssertEqual(plain.pageView(), plain)
        XCTAssertEqual(ocrChapter().everyImage().count, 4)
    }

    func testFolderWritesTheOriginalPagesAndNoText() async throws {
        let folder = try await FolderWriter(format: .folder).write(bundle(), baseName: "book", to: tempDir())
        let names = try FileManager.default.contentsOfDirectory(atPath: folder.path).sorted()
        XCTAssertEqual(names, ["001", "002", "003", "004"].map { "0001 Episode 1 - \($0).png" })
        XCTAssertFalse(names.contains { $0.hasSuffix(".txt") })
    }

    func testZipWritesTheOriginalPagesAndNoText() async throws {
        let file = try await FolderWriter(format: .zip).write(bundle(), baseName: "book", to: tempDir())
        let archive = try Archive(url: file, accessMode: .read, pathEncoding: nil)
        let names = archive.map(\.path).sorted()
        XCTAssertEqual(names, ["001", "002", "003", "004"].map { "0001 Episode 1 - \($0).png" })
    }

    func testCBZWritesTheOriginalPagesUnderTheListName() {
        let paths = CBZWriter.entries(for: bundle()).map(\.path).filter { $0.contains("/") }
        XCTAssertEqual(paths, (1...4).map { String(format: "0001_Episode 1/%04d.png", $0) })
        XCTAssertTrue(CBZWriter.chaptersWithoutImages(bundle()).isEmpty)
    }
}
