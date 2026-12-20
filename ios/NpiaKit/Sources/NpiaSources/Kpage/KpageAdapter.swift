import Foundation
import NpiaCore

/// Hosts and endpoints for the kpage source (escaped so the provider name stays out of the repo).
enum KpageHosts {
    static let siteHost = "page.\u{6b}\u{61}\u{6b}\u{61}\u{6f}.com"
    static let apiHost = "bff-page.\u{6b}\u{61}\u{6b}\u{61}\u{6f}.com"
    static let site = "https://" + siteHost
    static let api = "https://" + apiHost

    static let userAgent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

    static func apiHeaders() -> [String: String] {
        [
            "User-Agent": userAgent,
            "Referer": site + "/",
            "Origin": site,
            "Accept": "application/json, text/plain, */*",
        ]
    }
}

private struct KpageBookPage: Sendable {
    var html: String
    var tags: [String]
}

private struct KpageBrowserFetch: Decodable {
    var status: Int
    var text: String
}

/// One stretch of an OCR chapter: a picture kept as an image, or consecutive text pages.
private enum OcrBlock {
    case picture(ImageRef)
    case text([KpageOcr.PageText])
}

/// What reading one page gave: nothing decoded (a picture), a text page, or a failure (kept as a picture).
private struct OcrPageRead: Sendable {
    var print: String?
    var text: KpageOcr.PageText?
    var failure: String?

    init(print: String? = nil, text: KpageOcr.PageText? = nil, failure: String? = nil) {
        self.print = print
        self.text = text
        self.failure = failure
    }
}

/// OCR state shared by the chapters of one download: why OCR cannot run (said once) and each OCR
/// chapter's cover page (its first page, when that is a picture): fingerprint and file name.
private typealias KpageOcrReading = @Sendable () async -> ChapterResult

private final class KpageOcrState: @unchecked Sendable {
    private let lock = NSLock()
    private var reason: String?
    private var covers: [String: (print: String, filename: String)] = [:]
    private var readings: [String: KpageOcrReading] = [:]

    /// An OCR chapter whose pages are downloaded, its reading left to the background reader.
    func setReading(_ reading: @escaping KpageOcrReading, for id: String) {
        lock.lock()
        defer { lock.unlock() }
        readings[id] = reading
    }

    func takeReading(for id: String) -> KpageOcrReading? {
        lock.lock()
        defer { lock.unlock() }
        return readings.removeValue(forKey: id)
    }

    func reset() {
        lock.lock()
        defer { lock.unlock() }
        reason = nil
    }

    func unavailableReason() -> String? {
        lock.lock()
        defer { lock.unlock() }
        return reason
    }

    func markUnavailable(_ text: String) {
        lock.lock()
        defer { lock.unlock() }
        reason = text
    }

    func setCover(_ cover: (print: String, filename: String), for id: String) {
        lock.lock()
        defer { lock.unlock() }
        covers[id] = cover
    }

    func removeCover(for id: String) {
        lock.lock()
        defer { lock.unlock() }
        covers[id] = nil
    }

    func cover(for id: String) -> (print: String, filename: String)? {
        lock.lock()
        defer { lock.unlock() }
        return covers[id]
    }
}

/// kpage: metadata from the rendered content page (web engine), episode list and viewer data
/// from the site's JSON gateway (plain HTTP, browser fallback), text chunks as JSON paragraph
/// lists, and image-only episodes as image pages. Paid episodes the account cannot open are
/// refused. With auto purchase on, `unlock` opens them with the account's free tickets first;
/// nothing is ever paid for.
public struct KpageAdapter: SourceAdapter {
    public static let id: SourceID = .kpage
    public static let tier: SourceTier = .lightBrowser
    public static let sites: Set<String> = [KpageHosts.siteHost]

    /// What OCR keeps across the chapters of one download (a class: the adapter is a struct).
    private let ocrState = KpageOcrState()

    public init() {}

    public static func matches(_ url: URL) -> Bool {
        guard let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" else { return false }
        guard (url.host ?? "").lowercased() == KpageHosts.siteHost else { return false }
        return WebRegex.matches("^/content/\\d+", in: url.path)
    }

    // MARK: Book

    public func parseBook(_ url: URL, context: SourceContext) async throws -> BookInfo {
        guard let seriesId = KpageParsing.seriesID(from: url.absoluteString) else {
            throw SourceError.unsupportedURL(url)
        }
        context.logger.log(.info, "[kpage] Navigating to: \(url.absoluteString)")
        ocrState.reset()

        let aboutURL: URL? = {
            var components = URLComponents(url: url, resolvingAgainstBaseURL: false)
            components?.query = "tab_type=about"
            components?.fragment = nil
            return components?.url
        }()

        let loaded: KpageBookPage = try await context.web.withPage(profile: WebProfile.external) { page in
            try await page.load(url, until: .domContentLoaded, timeout: 30)
            // The page is a SPA; wait for the title block to render.
            _ = try? await page.waitFor(
                "document.querySelector('h2') && document.querySelector('meta[property=\"og:title\"]')",
                timeout: 12)
            try await Task.sleep(nanoseconds: 1_000_000_000)
            let html = try await page.html()

            var tags: [String] = []
            if let about = aboutURL {
                do {
                    try await page.load(about, until: .domContentLoaded, timeout: 15)
                    try await Task.sleep(nanoseconds: 1_500_000_000)
                    tags = try await page.evaluate([String].self, Self.tagScript)
                } catch is CancellationError {
                    throw CancellationError()
                } catch {
                    tags = []
                }
            }
            return KpageBookPage(html: html, tags: tags)
        }

        let meta = KpageParsing.parseMetadata(html: loaded.html)
        if meta.title.isEmpty { throw SourceError.parse("Could not extract the title") }
        context.logger.log(.info, "[kpage] Title: \(meta.title), author: \(meta.author)")

        // Episode list: one request returns every episode.
        guard let listURL = URL(string: "\(KpageHosts.api)/api/gateway/api/v2/content/product/list?series_id=\(seriesId)&cursor_index=0&cursor_direction=ANCHOR&window_size=10000&sort_opt=asc") else {
            throw SourceError.parse("Bad episode list URL")
        }
        let listing = try await fetchAPI(listURL, contentPage: url, context: context)
        let episodes = KpageParsing.parseEpisodes(json: listing.body)
        if episodes.isEmpty {
            context.logger.log(.warning, "[kpage] No episodes found (HTTP \(listing.status)).")
        }

        var chapters: [ChapterRef] = []
        for (offset, episode) in episodes.enumerated() {
            let viewer = URL(string: "\(KpageHosts.site)/content/\(seriesId)/viewer/\(episode.productId)")
            let title = episode.fullName.isEmpty ? episode.shortName : episode.fullName
            chapters.append(ChapterRef(
                id: String(episode.productId), index: offset + 1, title: title,
                url: viewer, isPaid: !episode.isAccessible))
        }
        let rentedOrBought = episodes.filter { $0.isAccessible && !$0.isFree }.count
        if rentedOrBought > 0 {
            context.logger.log(.info, "[kpage] Detected \(rentedOrBought) rented/purchased episode(s) as accessible.")
        }

        var coverText = meta.cover
        if coverText.hasPrefix("//") { coverText = "https:" + coverText }
        return BookInfo(
            source: Self.id, id: seriesId, url: url, title: meta.title,
            author: meta.author.isEmpty ? nil : meta.author,
            synopsis: meta.description.isEmpty ? nil : meta.description,
            coverURL: coverText.isEmpty ? nil : URL(string: coverText),
            tags: loaded.tags, language: "ko", chapters: chapters)
    }

    private static let tagScript = """
    const tags = [];
    const nodes = document.querySelectorAll('a, span, div');
    for (let i = 0; i < nodes.length; i++) {
      const t = (nodes[i].innerText || '').trim();
      if (t.startsWith('#') && t.length > 1 && t.length < 30) {
        const tag = t.substring(1);
        if (tags.indexOf(tag) === -1) tags.push(tag);
      }
    }
    return tags;
    """

    // MARK: Chapters

    public func parseChapter(_ ref: ChapterRef, book: BookInfo, context: SourceContext) async throws -> ChapterResult {
        try await readChapter(ref, book: book, context: context, leadingImageBytes: 0)
    }

    /// Concurrent like the default, plus the optional cross-chapter duplicate image removal.
    public func parseChapters(_ refs: [ChapterRef], book: BookInfo, context: SourceContext) async throws -> [ChapterResult] {
        let shared = context.shared(for: Self.id)
        let limit = max(1, shared.threads)
        let options = context.settings.sources.kpage
        let leading = options.dedupeImages ? max(1, min(10, options.dedupeLeadingImages)) : 0

        var results = [ChapterResult?](repeating: nil, count: refs.count)
        var pending: [(offset: Int, element: ChapterRef)] = refs.enumerated().reversed()
        // OCR chapters: once a chapter's pages are downloaded, one reader reads them while the next
        // chapter downloads and its rate-limit pause runs. At most limit + 1 chapters hold their pages
        // (downloading, waiting to be read, being read), so pages do not pile up in memory.
        let deferReading = options.ocrPages && context.ocr != nil
        var downloading = 0
        var started = 0
        var waiting: [(Int, KpageOcrReading)] = []
        var readingNow = false
        try await withThrowingTaskGroup(of: (Int, ChapterResult, Bool).self) { group in
            while downloading < limit, downloading + waiting.count + (readingNow ? 1 : 0) < limit + 1,
                  let item = pending.popLast() {
                let delay: SharedSettings? = started < limit ? nil : shared
                started += 1
                downloading += 1
                group.addTask {
                    let (position, result) = try await self.chapterTask(
                        item.offset, item.element, book: book, context: context, leading: leading, delay: delay,
                        deferReading: deferReading)
                    return (position, result, false)
                }
            }
            while let (position, result, wasReading) = try await group.next() {
                if wasReading {
                    readingNow = false
                    results[position] = result
                    context.onChapter(result)
                } else {
                    downloading -= 1
                    if let reading = ocrState.takeReading(for: refs[position].id) {
                        waiting.append((position, reading))
                    } else {
                        results[position] = result
                        context.onChapter(result)
                    }
                }
                if !readingNow, !waiting.isEmpty {
                    let (next, reading) = waiting.removeFirst()
                    readingNow = true
                    group.addTask { (next, await reading(), true) }
                }
                while downloading < limit, downloading + waiting.count + (readingNow ? 1 : 0) < limit + 1,
                      let item = pending.popLast() {
                    let delay: SharedSettings? = started < limit ? nil : shared
                    started += 1
                    downloading += 1
                    group.addTask {
                        let (position, result) = try await self.chapterTask(
                            item.offset, item.element, book: book, context: context, leading: leading, delay: delay,
                            deferReading: deferReading)
                        return (position, result, false)
                    }
                }
            }
        }
        var ordered: [ChapterResult] = results.compactMap { $0 }
        // Every OCR episode starts with the book's cover: it stays in the first chapter only.
        if options.ocrPages { ordered = dropRepeatedCovers(ordered) }
        if leading > 0 {
            var contents: [ChapterContent] = []
            for result in ordered {
                if case .content(let content) = result { contents.append(content) }
            }
            let deduped = KpageParsing.removeDuplicateLeadingImages(contents, maxPositions: leading)
            var cursor = 0
            var rebuilt: [ChapterResult] = []
            for result in ordered {
                if case .content = result, cursor < deduped.count {
                    rebuilt.append(.content(deduped[cursor]))
                    cursor += 1
                } else {
                    rebuilt.append(result)
                }
            }
            ordered = rebuilt
        }
        return ordered
    }

    private func chapterTask(_ position: Int, _ ref: ChapterRef, book: BookInfo, context: SourceContext, leading: Int,
                             delay: SharedSettings?, deferReading: Bool = false) async throws -> (Int, ChapterResult) {
        if let delay { try await delay.sleepChapterDelay() }
        let started = ProcessInfo.processInfo.systemUptime
        defer { context.recordChapterTiming(ref, since: started) }
        do {
            return (position, try await readChapter(ref, book: book, context: context, leadingImageBytes: leading,
                                                    deferReading: deferReading))
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            return (position, .failed(ref, message: error.localizedDescription))
        }
    }

    /// `deferReading`: an OCR chapter's reading is left to the background reader (`ocrState`), and a
    /// placeholder that is never kept is returned.
    private func readChapter(_ ref: ChapterRef, book: BookInfo, context: SourceContext, leadingImageBytes: Int,
                             deferReading: Bool = false) async throws -> ChapterResult {
        if context.shared(for: Self.id).skipPaid && ref.isPaid {
            return .refused(ref, reason: "Paid episode skipped (skip paid is on).")
        }
        guard let urlText = ref.url?.absoluteString, let ids = KpageParsing.viewerIDs(from: urlText) else {
            return .failed(ref, message: "Invalid viewer URL.")
        }
        guard let viewerURL = URL(string: "\(KpageHosts.api)/api/gateway/api/v1/viewer/data?series_id=\(ids.series)&product_id=\(ids.product)"),
              let contentPage = URL(string: "\(KpageHosts.site)/content/\(ids.series)") else {
            return .failed(ref, message: "Invalid viewer URL.")
        }

        let response = try await fetchAPI(viewerURL, contentPage: contentPage, context: context)
        let outcome = KpageParsing.parseViewer(response.body, status: response.status)

        switch outcome {
        case .locked(let reason):
            return .refused(ref, reason: "Not purchased or rentable with this account (\(reason)). Nothing was bought.")

        case .unavailable(let reason):
            if response.status == 401 || response.status == 403 {
                return .refused(ref, reason: "Access denied (HTTP \(response.status)). Sign in with an account that owns this episode.")
            }
            return .failed(ref, message: "Viewer data unavailable: \(reason) (HTTP \(response.status)).")

        case .images(let files, let readType):
            guard var built = KpageParsing.buildImageChapter(
                files, chapterName: ref.title, chapterIndex: ref.index, baseURL: contentPage) else {
                return .failed(ref, message: "No images in this episode.")
            }
            // Encrypted pages (December 2026) are fetched and decrypted here: the image stage
            // would save their encrypted bytes as they are.
            let encrypted = built.keys.indices.filter { !built.keys[$0].isEmpty }
            if !encrypted.isEmpty {
                var missing = 0
                var start = 0
                while start < encrypted.count {
                    let batch = Array(encrypted[start..<min(start + 4, encrypted.count)])
                    start += batch.count
                    let images = built.images
                    let keys = built.keys
                    let decoded = await withTaskGroup(of: (Int, Data?).self) { group -> [(Int, Data?)] in
                        for position in batch {
                            group.addTask {
                                var bytes = await self.fetchImageBytes(images[position].url, context: context)
                                if bytes == nil {
                                    bytes = await self.fetchImageBytes(images[position].url, context: context)
                                }
                                return (position, bytes.flatMap { KpageParsing.decodeImage($0, key: keys[position]) })
                            }
                        }
                        var results: [(Int, Data?)] = []
                        for await result in group { results.append(result) }
                        return results
                    }
                    for (position, bytes) in decoded {
                        if let bytes { built.images[position].data = bytes } else { missing += 1 }
                    }
                }
                if missing > 0 {
                    return .failed(ref, message: "\(missing) of \(built.images.count) encrypted images could not be downloaded or decrypted.")
                }
            }
            // A webtoon (scroll reading) is never read as text.
            if context.settings.sources.kpage.ocrPages, let ocr = context.ocr, readType.lowercased() != "scroll" {
                if let read = try await ocrChapter(ref, book: book, pages: &built.images, context: context, ocr: ocr) {
                    if deferReading {
                        let html = built.html
                        let images = built.images
                        ocrState.setReading({ [self] in
                            if let chapter = try? await read() { return chapter }
                            return await self.imageChapter(ref, html: html, images: images, leading: leadingImageBytes, context: context)
                        }, for: ref.id)
                        return .content(ChapterContent(ref: ref, html: "", images: []))
                    }
                    if let chapter = try await read() { return chapter }
                }
            }
            return await imageChapter(ref, html: built.html, images: built.images, leading: leadingImageBytes, context: context)

        case .text(let baseURL, let secureURLs, let keys):
            var chunks: [Data] = []
            for (position, secure) in secureURLs.enumerated() {
                guard let chunkURL = URL(string: baseURL + secure) else { continue }
                do {
                    let chunk = try await context.http.get(chunkURL, headers: [
                        "User-Agent": KpageHosts.userAgent,
                        "Referer": KpageHosts.site + "/",
                    ])
                    let contentType = chunk.headers.first { $0.key.lowercased() == "content-type" }?.value ?? ""
                    guard (200..<300).contains(chunk.status) else { continue }
                    let key = position < keys.count ? keys[position] : ""
                    guard let decoded = KpageParsing.decodeChunk(chunk.body, contentType: contentType, key: key)
                    else { continue }
                    chunks.append(decoded)
                } catch is CancellationError {
                    throw CancellationError()
                } catch {
                    continue
                }
            }
            let options = context.settings.sources.kpage
            let paragraphs = KpageParsing.extractParagraphs(
                chunks, skipLastPage: options.skipLastPage, keepFiller: options.keepFiller)
            if paragraphs.isEmpty {
                return .failed(ref, message: "No readable text in this episode.")
            }
            let output = KpageParsing.buildOutput(paragraphs)
            var titled = ref
            titled.title = KpageParsing.headingTitle(paragraphs, fallback: ref.title)
            return .content(ChapterContent(ref: titled, html: output.html))
        }
    }

    /// An image chapter as it is, with its first `leading` pages' bytes for the duplicate removal.
    private func imageChapter(_ ref: ChapterRef, html: String, images: [ImageRef], leading: Int,
                              context: SourceContext) async -> ChapterResult {
        var images = images
        if leading > 0 {
            for position in 0..<min(leading, images.count) where images[position].data == nil {
                if let bytes = await fetchImageBytes(images[position].url, context: context) {
                    images[position].data = bytes
                }
            }
        }
        return .content(ChapterContent(ref: ref, html: html, images: images))
    }

    // MARK: OCR

    /// A novel chapter served as page images: downloads its pages, and returns the reading of them by
    /// OCR (see `KpageOcr`), run by the caller, here or in the background. Text pages become
    /// paragraphs; pictures stay images in their place, with their bytes. Nil (here, or from the
    /// reading) when OCR cannot run or no page held text: the chapter is then kept as images.
    private func ocrChapter(_ ref: ChapterRef, book: BookInfo, pages: inout [ImageRef], context: SourceContext,
                            ocr: any PageOcrProviding) async throws -> (@Sendable () async throws -> ChapterResult?)? {
        if ocrState.unavailableReason() != nil { return nil }
        let options = context.settings.sources.kpage
        let logger = context.logger
        let log: @Sendable (String) -> Void = { logger.log(.info, $0) }
        let recognizer: any LineRecognizer
        do {
            recognizer = try await ocr.recognizer(model: options.ocrModel, customID: options.ocrCustomModel, log: log)
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            let reason = error.localizedDescription
            ocrState.markUnavailable(reason)
            logger.log(.warning, "[kpage] OCR is unavailable, so page images are kept: \(reason)")
            return nil
        }
        for position in pages.indices where pages[position].data == nil {
            try Task.checkCancellation()
            var fetched = await fetchImageBytes(pages[position].url, context: context)
            if fetched == nil { fetched = await fetchImageBytes(pages[position].url, context: context) }
            guard let bytes = fetched else {
                log("[kpage] OCR: page \(position + 1) of \(ref.title) could not be downloaded; the chapter is kept as images.")
                return nil
            }
            pages[position].data = bytes
        }
        let downloaded = pages
        return { [self] in
            try await self.readPages(ref, book: book, pages: downloaded, context: context, ocr: ocr, recognizer: recognizer)
        }
    }

    private func readPages(_ ref: ChapterRef, book: BookInfo, pages: [ImageRef], context: SourceContext,
                           ocr: any PageOcrProviding, recognizer: any LineRecognizer) async throws -> ChapterResult? {
        let options = context.settings.sources.kpage
        let logger = context.logger
        let log: @Sendable (String) -> Void = { logger.log(.info, $0) }
        let started = ProcessInfo.processInfo.systemUptime
        var reported = started
        log("[kpage] OCR: reading \(pages.count) page(s) of \(ref.title)...")
        var blocks: [OcrBlock] = []  // runs of text pages and pictures, in page order
        var pictures: [ImageRef] = []
        var texts = 0
        var cover: (print: String, filename: String)?
        for (index, page) in pages.enumerated() {
            try Task.checkCancellation()
            let now = ProcessInfo.processInfo.systemUptime
            if now - reported >= 5 {
                // Slow pages (a big model, a slow phone): show it is still going.
                reported = now
                log("[kpage] OCR: \(ref.title): page \(index + 1)/\(pages.count) (\(Int(now - started))s)")
            }
            let data = page.data ?? Data()
            let wantsPrint = index == 0
            // Decoding and reading block for seconds: off the cooperative threads other chapters run on.
            let read = try await Self.offload { () -> OcrPageRead in
                guard let picture = ocr.decode(data) else { return OcrPageRead() }
                let print = wantsPrint ? KpageOcr.pagePrint(picture) : nil
                do {
                    return OcrPageRead(print: print, text: try KpageOcr.readPage(recognizer, picture))
                } catch {
                    return OcrPageRead(print: print, failure: error.localizedDescription)
                }
            }
            if let text = read.text {
                texts += 1
                // Consecutive text pages are one run: a paragraph can go on over the page turn.
                if let last = blocks.last, case .text(let run) = last {
                    blocks[blocks.count - 1] = .text(run + [text])
                } else {
                    blocks.append(.text([text]))
                }
            } else {
                if let failure = read.failure {
                    log("[kpage] OCR failed on page \(index + 1) of \(ref.title) (\(failure)); it is kept as a picture.")
                }
                if index == 0, let print = read.print { cover = (print, page.filename) }
                pictures.append(page)
                blocks.append(.picture(page))
            }
        }
        if texts == 0 { return nil }
        var html = ""
        var heading = ref.title
        var first = true
        for block in blocks {
            switch block {
            case .picture(let page):
                html += "<div class=\"kpage-image-page\" style=\"margin:0 auto 0.5rem\"><img src=\""
                    + WebHTML.escape(page.filename) + "\" alt=\"" + WebHTML.escape(ref.title)
                    + "\" style=\"display:block;max-width:100%;height:auto;margin:0 auto\"/></div>\n"
            case .text(let run):
                var paragraphs = KpageOcr.joinPages(run)
                if first && options.ocrTitleCard {
                    // The title card the episode opens with ("<novel> 002화") goes. The chapter's own name
                    // under it ("게임이 과연 돈이 될까 (1)", "프롤로그") becomes the chapter's title: its heading
                    // and its name in the contents, in place of the list's name (often the card's words again).
                    let card = KpageOcr.titleCard(paragraphs, novelTitle: book.title, chapterTitles: [ref.title])
                    if card > 0 {
                        paragraphs = Array(paragraphs.dropFirst(card))
                        let subtitle = paragraphs.first.map { KpageOcr.chapterSubtitle($0) } ?? ""
                        if !subtitle.isEmpty {
                            heading = subtitle
                            paragraphs = Array(paragraphs.dropFirst())
                        }
                    }
                }
                first = false
                for paragraph in paragraphs { html += "<p>" + WebHTML.escape(paragraph) + "</p>\n" }
            }
        }
        if let cover { ocrState.setCover(cover, for: ref.id) } else { ocrState.removeCover(for: ref.id) }
        log("[kpage] OCR: \(ref.title): \(texts) text page(s), \(pictures.count) picture(s) (\(Int(ProcessInfo.processInfo.systemUptime - started))s)")
        var named = ref
        named.title = heading
        // The Folder, ZIP and CBZ outputs are the page images, as without OCR: the pages as they came
        // and the chapter's name from the list. The OCR text is the EPUB's, TXT's and PDF's.
        return .content(ChapterContent(ref: named, html: html, images: pictures, pages: pages, pagesTitle: ref.title))
    }

    /// The cover page repeated at the start of later OCR chapters is removed from them (reading order).
    private func dropRepeatedCovers(_ results: [ChapterResult]) -> [ChapterResult] {
        var seen: [String] = []
        return results.map { (result: ChapterResult) -> ChapterResult in
            guard case .content(var content) = result, let cover = ocrState.cover(for: content.ref.id) else { return result }
            if !seen.contains(where: { KpageOcr.samePrint($0, cover.print) }) {
                seen.append(cover.print)
                return result
            }
            content.html = KpageParsing.removeImagePage(content.html, filename: cover.filename)
            content.images = content.images.filter { $0.filename != cover.filename }
            return .content(content)
        }
    }

    private static func offload<T: Sendable>(_ work: @escaping @Sendable () throws -> T) async throws -> T {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<T, Error>) in
            DispatchQueue.global(qos: .userInitiated).async {
                continuation.resume(with: Result { try work() })
            }
        }
    }

    // MARK: Auto purchase

    /// Opens a paid episode with a free ticket or one the account holds (see `KpageTickets`); never buys.
    public func unlock(_ ref: ChapterRef, book: BookInfo, context: SourceContext) async throws -> UnlockResult {
        guard let urlText = ref.url?.absoluteString, let ids = KpageParsing.viewerIDs(from: urlText),
              let contentPage = URL(string: "\(KpageHosts.site)/content/\(ids.series)") else {
            return .noTicket(reason: "invalid viewer URL")
        }
        let script = KpageTickets.script(series: "\(ids.series)", product: "\(ids.product)")
        let answer: KpageTicketAnswer = try await context.web.withPage(profile: WebProfile.external) { page in
            try await page.load(contentPage, until: .domContentLoaded, timeout: 30)
            return try await page.evaluate(KpageTicketAnswer.self, script)
        }
        if answer.login { return .signedOut }
        if !answer.claimed.isEmpty {
            context.logger.log(.info, "[kpage] Received \(answer.claimed.count) free ticket\(answer.claimed.count == 1 ? "" : "s") for this book.")
        } else if let giftError = answer.giftError, !giftError.isEmpty {
            context.logger.log(.warning, "[kpage] Gift ticket not received: \(giftError)")
        }
        if !answer.used.isEmpty { return .unlocked(with: KpageTickets.describe(answer.used)) }
        return .noTicket(reason: answer.error.isEmpty ? "no ticket available" : answer.error)
    }

    private func fetchImageBytes(_ url: URL, context: SourceContext) async -> Data? {
        do {
            let response = try await context.http.get(url, headers: [
                "User-Agent": KpageHosts.userAgent,
                "Referer": KpageHosts.site + "/",
            ])
            guard (200..<300).contains(response.status), !response.body.isEmpty else { return nil }
            return response.body
        } catch {
            return nil
        }
    }

    // MARK: Gateway requests

    private static func looksLikeJSON(_ data: Data) -> Bool {
        let text = String(decoding: data.prefix(64), as: UTF8.self)
        let first = text.trimmingCharacters(in: .whitespacesAndNewlines).first
        return first == "{" || first == "["
    }

    /// GET a gateway JSON endpoint with plain HTTP; when that is refused or not JSON (the gateway
    /// can reject requests without a page origin), repeat the request from inside the content page.
    private func fetchAPI(_ url: URL, contentPage: URL, context: SourceContext) async throws -> (status: Int, body: Data) {
        var status = 0
        var body = Data()
        do {
            let response = try await context.http.get(url, headers: KpageHosts.apiHeaders())
            status = response.status
            body = response.body
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            status = 0
        }
        let needsFallback = status == 0 || status == 401 || status == 403 || !Self.looksLikeJSON(body)
        if needsFallback {
            if let browser = try? await browserFetch(url, contentPage: contentPage, context: context),
               Self.looksLikeJSON(Data(browser.text.utf8)) {
                return (browser.status, Data(browser.text.utf8))
            }
        }
        return (status, body)
    }

    private func browserFetch(_ url: URL, contentPage: URL, context: SourceContext) async throws -> (status: Int, text: String) {
        let literal = Self.jsLiteral(url.absoluteString)
        let script = """
        const response = await fetch(\(literal), { credentials: 'include' });
        const text = await response.text();
        return { status: response.status, text: text };
        """
        return try await context.web.withPage(profile: WebProfile.external) { page in
            try await page.load(contentPage, until: .domContentLoaded, timeout: 30)
            let result = try await page.evaluate(KpageBrowserFetch.self, script)
            return (result.status, result.text)
        }
    }

    static func jsLiteral(_ text: String) -> String {
        guard let data = try? JSONEncoder().encode([text]) else { return "\"\"" }
        let encoded = String(decoding: data, as: UTF8.self)
        // `["..."]` -> `"..."`
        return String(encoded.dropFirst().dropLast())
    }
}
