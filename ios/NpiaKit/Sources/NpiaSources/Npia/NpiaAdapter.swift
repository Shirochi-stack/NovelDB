import Foundation
import NpiaCore

/// npia over plain HTTP, ported from `downloader_core.py` (`fetch_metadata`,
/// `fetch_chapter_list`, `download_chapter_content`, `fetch_notice_ids`) and `npia_auth.py`.
///
/// With `settings.npia.useBrowserFallback`, a chapter the HTTP payload cannot deliver is read from
/// its viewer page in a web view (`NpiaBrowserFallback`).
public struct NpiaAdapter: SourceAdapter {
    public static let id: SourceID = .npia
    public static let tier: SourceTier = .http
    public static let sites: Set<String> = [NpiaParser.host]

    var cookies: any NpiaCookieSetting
    /// Seconds to wait before retry `attempt` (1-based); tests pass zero.
    var retryDelay: @Sendable (Int) -> Double
    private let browser = NpiaBrowserFallback()
    private static let rateLimited = "HTTP 429 rate limit"

    public init() {
        self.init(cookies: SharedCookieStorageJar())
    }

    public init(cookies: any NpiaCookieSetting, retryDelay: @escaping @Sendable (Int) -> Double = { min(8, pow(2, Double($0 - 1))) }) {
        self.cookies = cookies
        self.retryDelay = retryDelay
    }

    public static func matches(_ url: URL) -> Bool {
        NpiaParser.novelID(from: url) != nil
    }

    public func parseBook(_ url: URL, context: SourceContext) async throws -> BookInfo {
        var book = try await openBook(url, context: context)
        book.chapters = try await fetchChapterList(book.id, context: context)
        guard !book.chapters.isEmpty else { throw SourceError.parse("no chapters found") }
        return book
    }

    func openBook(_ url: URL, context: SourceContext) async throws -> BookInfo {
        guard let novelID = NpiaParser.novelID(from: url) else { throw SourceError.unsupportedURL(url) }
        try await NpiaAuth.prepare(context: context, cookies: cookies)

        let pageURL = NpiaParser.novelURL(novelID)
        let page = try await context.http.send(HTTPRequest(url: pageURL, headers: NpiaAuth.headers()))
        guard page.status == 200 else { throw HTTPError.status(page.status, pageURL) }
        guard !page.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw SourceError.parse("empty novel page")
        }
        let meta = NpiaParser.parseMetadata(page.text, novelID: novelID)
        context.logger.log(.info, "Metadata acquired: \(meta.title) by \(meta.author)")

        var notices: [ChapterRef] = []
        if context.settings.npia.includeNotices {
            notices = NpiaParser.parseNotices(page.text).enumerated().map { offset, notice in
                ChapterRef(id: notice.id, index: offset + 1, title: notice.title, url: NpiaParser.viewerURL(notice.id), isNotice: true)
            }
        }

        return BookInfo(
            source: .npia, id: novelID, url: pageURL, title: meta.title, author: meta.author,
            synopsis: meta.synopsis.isEmpty ? nil : meta.synopsis, coverURL: meta.coverURL,
            tags: meta.tags, status: meta.status, language: "ko", notices: notices
        )
    }

    func fetchChapterList(_ novelID: String, context: SourceContext) async throws -> [ChapterRef] {
        var chapters: [ChapterRef] = []
        var seen = Set<String>()
        for page in 0..<5000 {
            let added = try await chapterPage(novelID, page: page, count: chapters.count, seen: &seen, context: context)
            if added.isEmpty { break }
            chapters.append(contentsOf: added)
        }
        context.logger.log(.info, "Found \(chapters.count) chapters.")
        return chapters
    }

    func chapterPage(_ novelID: String, page: Int, count: Int, seen: inout Set<String>, context: SourceContext) async throws -> [ChapterRef] {
        try Task.checkCancellation()
        let url = URL(string: "https://\(NpiaParser.host)/proc/episode_list")!
        let headers = NpiaAuth.headers(referer: NpiaParser.novelURL(novelID).absoluteString, form: true)
        let body = NpiaAuth.formBody([("novel_no", novelID), ("sort", "DOWN"), ("page", String(page))])
        let response = try await context.http.send(HTTPRequest(url: url, method: "POST", headers: headers, body: body))
        guard response.status == 200 else {
            throw SourceError.parse("chapter list page \(page) returned HTTP \(response.status); stopping to avoid an incomplete book")
        }
        if response.text.contains("Authentication required") {
            if count == 0 { throw SourceError.loginRequired(.npia) }
            context.logger.log(.warning, "Authentication required during chapter scan; keeping \(count) chapters.")
            return []
        }
        let rows = NpiaParser.parseEpisodePage(response.text).filter { seen.insert($0.id).inserted }
        return rows.enumerated().map { index, row in
            ChapterRef(id: row.id, index: count + index + 1, title: row.title, url: NpiaParser.viewerURL(row.id), isPaid: row.isPaid)
        }
    }

    public func parseChapter(_ ref: ChapterRef, book: BookInfo, context: SourceContext) async throws -> ChapterResult {
        let direct = try await readDirectly(ref, context: context)
        guard context.settings.npia.useBrowserFallback else { return direct }
        switch direct {
        case .content: return direct
        // Asking again in a browser would only prolong a rate limit.
        case .failed(_, let message) where message == Self.rateLimited: return direct
        default: break
        }
        guard let text = try await browser.read(ref, bookID: book.id, context: context),
              case .success(let segments) = NpiaParser.validatePayload(text) else { return direct }
        let options = Self.renderOptions(ref, context: context)
        let rendered = NpiaParser.renderSegments(segments, options: options)
        return .content(ChapterContent(ref: ref, html: rendered.html, images: rendered.images))
    }

    private static func renderOptions(_ ref: ChapterRef, context: SourceContext) -> NpiaParser.RenderOptions {
        NpiaParser.RenderOptions(
            stripLeadingSpaces: context.settings.text.stripLeadingSpaces,
            removeNewlines: context.settings.text.removeNewlines,
            saveImageURLsOnly: context.settings.images.saveImageURLsOnly,
            fontMapping: FontMapping.load(),
            imagePrefix: (ref.isNotice ? "n" : "") + String(format: "%04d", ref.index)
        )
    }

    private func readDirectly(_ ref: ChapterRef, context: SourceContext) async throws -> ChapterResult {
        let url = URL(string: "https://\(NpiaParser.host)/proc/viewer_data/\(ref.id)")!
        let headers = NpiaAuth.headers(referer: NpiaParser.viewerURL(ref.id).absoluteString, form: true)
        let attempts = max(1, min(context.shared(for: .npia).maxRetries, 5))
        var lastProblem = ""

        for attempt in 1...attempts {
            try Task.checkCancellation()
            if attempt > 1 {
                let delay = retryDelay(attempt - 1)
                if delay > 0 { try await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000)) }
            }
            let response: HTTPResponse
            do {
                response = try await context.http.send(HTTPRequest(url: url, method: "POST", headers: headers, body: Data()))
            } catch is CancellationError {
                throw CancellationError()
            } catch {
                lastProblem = error.localizedDescription
                continue
            }
            if response.status == 429 { return .failed(ref, message: Self.rateLimited) }
            guard response.status == 200 else {
                lastProblem = "HTTP \(response.status)"
                continue
            }
            let text = response.text
            if text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                // The viewer answers unpurchased PLUS chapters with an empty body.
                if ref.isPaid { return .refused(ref, reason: "not purchased or no PLUS subscription") }
                lastProblem = "empty response body"
                continue
            }
            switch NpiaParser.validatePayload(text) {
            case .failure(.blocked(let reason)):
                return .refused(ref, reason: reason)
            case .failure(.invalid(let reason)):
                if ref.isPaid, attempt == attempts { return .refused(ref, reason: reason) }
                lastProblem = reason
                continue
            case .success(let segments):
                let rendered = NpiaParser.renderSegments(segments, options: Self.renderOptions(ref, context: context))
                return .content(ChapterContent(ref: ref, html: rendered.html, images: rendered.images))
            }
        }
        let accessHint = lastProblem == "empty response body" ? "; check whether this chapter opens in the site with the same account" : ""
        return .failed(ref, message: "failed after \(attempts) attempts (\(lastProblem)\(accessHint))")
    }
}
