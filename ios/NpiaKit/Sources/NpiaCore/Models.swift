import Foundation

/// Source codenames. Raw values match the desktop scraper's method prefixes.
public enum SourceID: String, Codable, CaseIterable, Sendable {
    case npia
    case globalNpia = "global_npia"
    case mpia
    case kpage
    case sfc
    case nweb
    case jara
    case rbooks
    case ntk
    case floo
    case qdn
    case fenrir
    case xiyuwx
    case yeduji
    case maru
    case kobo
    case comix
    case mangak
    case bilicomic
    /// Generic sites driven by `rules-lib.js`.
    case reader
}

/// How much browser automation a source needs.
public enum SourceTier: String, Codable, Sendable {
    /// Plain HTTP; no web view.
    case http
    /// A web view for login or a few page evaluations.
    case lightBrowser
    /// Rendering-dependent extraction (decryption, viewers, glyph decoding).
    case heavyBrowser
}

public struct ChapterRef: Codable, Sendable, Hashable, Identifiable {
    public var id: String
    /// 1-based position in the book's reading order; used for ranges and numbering.
    public var index: Int
    public var title: String
    public var url: URL?
    public var isPaid: Bool
    public var isNotice: Bool

    public init(id: String, index: Int, title: String, url: URL? = nil, isPaid: Bool = false, isNotice: Bool = false) {
        self.id = id
        self.index = index
        self.title = title
        self.url = url
        self.isPaid = isPaid
        self.isNotice = isNotice
    }
}

public struct BookInfo: Codable, Sendable, Hashable {
    public var source: SourceID
    public var id: String
    public var url: URL
    public var title: String
    public var author: String?
    public var synopsis: String?
    public var coverURL: URL?
    public var tags: [String]
    public var status: String?
    public var language: String
    public var chapters: [ChapterRef]
    public var notices: [ChapterRef]

    public init(
        source: SourceID, id: String, url: URL, title: String, author: String? = nil,
        synopsis: String? = nil, coverURL: URL? = nil, tags: [String] = [], status: String? = nil,
        language: String = "ko", chapters: [ChapterRef] = [], notices: [ChapterRef] = []
    ) {
        self.source = source
        self.id = id
        self.url = url
        self.title = title
        self.author = author
        self.synopsis = synopsis
        self.coverURL = coverURL
        self.tags = tags
        self.status = status
        self.language = language
        self.chapters = chapters
        self.notices = notices
    }
}

public struct ImageRef: Codable, Sendable, Hashable {
    public var url: URL
    /// File name inside the output (e.g. `images/0001_03.webp`).
    public var filename: String
    /// Bytes when the source already holds them (decrypted or rendered images).
    public var data: Data?

    public init(url: URL, filename: String, data: Data? = nil) {
        self.url = url
        self.filename = filename
        self.data = data
    }
}

public struct ChapterContent: Codable, Sendable, Hashable {
    public var ref: ChapterRef
    /// XHTML body fragment; images reference `ImageRef.filename`.
    public var html: String
    public var images: [ImageRef]
    /// A chapter read by OCR (kpage): its original page images, in order. The EPUB, TXT, PDF and HTML
    /// outputs use the text in `html`; the Folder, ZIP and CBZ outputs write these pages as they are
    /// (see `pageView`), under `pagesTitle`.
    public var pages: [ImageRef]
    /// The chapter's name from the episode list, for the page images (nil: the chapter's own title).
    public var pagesTitle: String?

    public init(ref: ChapterRef, html: String, images: [ImageRef] = [], pages: [ImageRef] = [], pagesTitle: String? = nil) {
        self.ref = ref
        self.html = html
        self.images = images
        self.pages = pages
        self.pagesTitle = pagesTitle
    }

    private enum CodingKeys: String, CodingKey { case ref, html, images, pages, pagesTitle }

    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        ref = try values.decode(ChapterRef.self, forKey: .ref)
        html = try values.decode(String.self, forKey: .html)
        images = try values.decodeIfPresent([ImageRef].self, forKey: .images) ?? []
        pages = try values.decodeIfPresent([ImageRef].self, forKey: .pages) ?? []
        pagesTitle = try values.decodeIfPresent(String.self, forKey: .pagesTitle)
    }

    /// The chapter as the image outputs (Folder, ZIP, CBZ) write it: its pages, no text. Itself when it has no pages.
    public func pageView() -> ChapterContent {
        guard !pages.isEmpty else { return self }
        var view = self
        if let pagesTitle { view.ref.title = pagesTitle }
        view.html = ""
        view.images = pages
        view.pages = []
        view.pagesTitle = nil
        return view
    }

    /// Every image the chapter needs downloaded or encoded: its pages, then any picture not among them.
    public func everyImage() -> [ImageRef] {
        guard !pages.isEmpty else { return images }
        var seen = Set<String>()
        return (pages + images).filter { seen.insert($0.filename).inserted }
    }
}

public enum ChapterResult: Sendable {
    case content(ChapterContent)
    /// The account cannot read this chapter (unpaid, age gate, region).
    case refused(ChapterRef, reason: String)
    case failed(ChapterRef, message: String)

    public var ref: ChapterRef {
        switch self {
        case .content(let content): return content.ref
        case .refused(let ref, _), .failed(let ref, _): return ref
        }
    }
}

public enum SourceError: Error, Equatable, LocalizedError {
    case notImplemented(SourceID)
    case unsupportedURL(URL)
    case loginRequired(SourceID)
    case blocked(String)
    case parse(String)
    /// The site's owner asked the app to leave it alone (see `SiteOptOuts`).
    case siteDisabled

    public var errorDescription: String? {
        switch self {
        case .siteDisabled: return SiteOptOuts.message
        case .notImplemented(let id): return "\(id.rawValue) is not available in this build yet."
        case .unsupportedURL(let url): return "No source recognises \(url.absoluteString)."
        case .loginRequired(let id): return "Sign in to \(id.rawValue) first."
        case .blocked(let message): return "Blocked: \(message)"
        case .parse(let message): return "Could not read the page: \(message)"
        }
    }
}
