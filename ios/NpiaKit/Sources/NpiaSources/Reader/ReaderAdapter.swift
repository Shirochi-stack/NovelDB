import Foundation
import NpiaCore

/// Generic sites driven by the desktop's `rules-lib.js` (novel-downloader rules) and by the
/// WebToEpub parsers.
///
/// The rules run in JavaScriptCore (`ReaderRuntime`) against a small DOM built from the fetched
/// page, the way `external_scraper.py` runs them in a browser page through `bridge.js`. A book
/// whose page the rules cannot read without the site's own scripts falls back to a web view
/// (`ReaderWebFallback`). The WebToEpub parsers need a real DOM, so they only run in a web view
/// (`WebToEpubSession`). `SiteEngineRouter` decides which engines a link goes through; this
/// adapter runs the enabled JavaScript engines in the user's order.
public struct ReaderAdapter: SourceAdapter {
    public static let id: SourceID = .reader
    public static let tier: SourceTier = .http

    public init() {}

    /// Asks the rules bundle whether a rule exists for the URL's host, and the WebToEpub bundle
    /// whether it registers a parser for it. This names the source of a link; links no list names
    /// can still be downloaded (`SiteEngineRouter.canTry`).
    public static func matches(_ url: URL) -> Bool {
        guard let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" else { return false }
        return ReaderRules.shared.supports(url) || EngineSites.lists(.webtoepub, url)
    }

    /// The JavaScript engines for a link opened outside the router: the enabled ones in the
    /// user's order, or both when only the built-in scrapers are on.
    static func scriptEngines(_ settings: AppSettings) -> [SiteEngine] {
        let enabled = settings.engines.enabled().filter { $0 != .native }
        return enabled.isEmpty ? [.novelDownloader, .webtoepub] : enabled
    }

    public func parseBook(_ url: URL, context: SourceContext) async throws -> BookInfo {
        if SiteOptOuts.matches(url) {
            context.logger.log(.error, SiteOptOuts.message)
            throw SourceError.siteDisabled
        }
        let url = Self.bookPageURL(url)
        await AgeChecks.answer(url, cookies: context.web.sessionCookies)
        return try await ReaderSessions.shared.open(url, context: context).book
    }

    /// A book's own page for a link to its chapter list or to one chapter. 69shuba.com (and .cx) keep a book at
    /// `/book/<id>.htm`, its list at `/book/<id>/` and chapters at `/txt/<id>/<chapter>`; the site's rules read
    /// the book page only.
    static func bookPageURL(_ url: URL) -> URL {
        let text = url.absoluteString
        let pattern = #"^(https?://(?:www\.)?69shuba\.(?:com|cx))/(?:book/(\d+)(?:/(?:index\.html?)?)?|txt/(\d+)/\d+/?)(?:[?#].*)?$"#
        guard let regex = try? NSRegularExpression(pattern: pattern, options: [.caseInsensitive]),
              let match = regex.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)),
              let origin = Range(match.range(at: 1), in: text) else { return url }
        let id = [2, 3].compactMap { Range(match.range(at: $0), in: text) }.map { String(text[$0]) }.first ?? ""
        return URL(string: "\(text[origin])/book/\(id).htm") ?? url
    }

    public func parseChapter(_ ref: ChapterRef, book: BookInfo, context: SourceContext) async throws -> ChapterResult {
        let session = try await ReaderSessions.shared.session(for: book, context: context)
        return try await session.chapter(ref)
    }

    /// Picture readers use all selected workers at once; other unknown sites space request starts.
    public func parseChapters(_ refs: [ChapterRef], book: BookInfo, context: SourceContext) async throws -> [ChapterResult] {
        if Self.needsSpacedStarts(book.url) {
            return try await parseChaptersSpaced(refs, book: book, context: context)
        }
        return try await parseChaptersParallel(refs, book: book, context: context)
    }

    static func needsSpacedStarts(_ url: URL) -> Bool {
        let domain = "\u{62}\u{6f}\u{6f}\u{6b}\u{6b}\u{6f}\u{72}.com"
        let host = url.host?.lowercased() ?? ""
        return host != domain && !host.hasSuffix(".\(domain)")
    }
}

/// Sites that show an age check unless a cookie says it was answered (the desktop's `AGE_COOKIES`):
/// syosetu's adult site (novel18) sends every visitor to nl.syosetu.com/redirect/ageauth without `over18`.
/// The cookie goes into the store the web views and the HTTP client share, before the engines read the book.
enum AgeChecks {
    /// fanfox and mangahere: MHNMM keeps a phone's web view on the desktop pages (their script sends it to the
    /// mobile site otherwise, whose chapters say "licensed", and the move stops the engine reading the page);
    /// isAdult answers their adult warning.
    static let dm5 = ["MHNMM": "1", "isAdult": "1"]
    /// webtoons.com: its age gate and consent questions, answered.
    static let webtoons = ["ageGatePass": "true", "needGDPR": "false", "needCCPA": "false", "needCOPPA": "false"]
    static let cookies: [String: [String: String]] = [
        "syosetu.com": ["over18": "yes"], "fanfox.net": dm5, "mangahere.cc": dm5, "mangahere.com": dm5,
        "webtoons.com": webtoons,
    ]

    static func answer(_ url: URL, cookies store: any SessionCookieAccess) async {
        guard let host = url.host?.lowercased(),
              let (domain, values) = cookies.first(where: { host == $0.key || host.hasSuffix("." + $0.key) })
        else { return }
        for (name, value) in values {
            await store.setCookie(name: name, value: value, url: url, domain: "." + domain)
        }
    }
}

// MARK: - Rule lookup

/// A shared runtime that only answers "is there a rule for this host?" and converts HTML to
/// blocks. It never touches the network.
final class ReaderRules: @unchecked Sendable {
    static let shared = ReaderRules()

    private let lock = NSLock()
    private var runtime: ReaderRuntime?
    private var unavailable = false
    private var hosts: [String: Bool] = [:]
    private var seenGeneration = -1

    /// Starts over, for example after the rules bundle changed.
    func reset() {
        lock.lock()
        defer { lock.unlock() }
        discardRuntime()
    }

    /// Lock held. A new rules bundle (an update, or a rejected one) needs a new runtime.
    private func discardRuntime() {
        runtime = nil
        unavailable = false
        hosts = [:]
        seenGeneration = EngineStore.shared.generation
    }

    /// Lock held.
    private func refreshIfNeeded() {
        if EngineStore.shared.generation != seenGeneration { discardRuntime() }
    }

    func supports(_ url: URL) -> Bool {
        guard let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = url.host?.lowercased(), !host.isEmpty
        else { return false }
        lock.lock()
        defer { lock.unlock() }
        refreshIfNeeded()
        if let known = hosts[host] { return known }
        guard let runtime = loadedRuntime() else { return false }
        let supported = (try? runtime.callSync("hasRule", [url.absoluteString])) == "true"
        hosts[host] = supported
        return supported
    }

    /// Splits chapter HTML into text and image blocks (`_reader_html_blocks`).
    func blocks(html: String, baseURL: URL, attachments: [String: String] = [:]) throws -> [RuleBlock] {
        lock.lock()
        defer { lock.unlock() }
        refreshIfNeeded()
        guard let runtime = loadedRuntime() else { throw ReaderRuntime.RuntimeError.loadFailed("rules unavailable") }
        let json = try runtime.callSync("htmlBlocks", [html, baseURL.absoluteString, attachments])
        return try RuleBlock.decodeList(json)
    }

    /// Lock held.
    private func loadedRuntime() -> ReaderRuntime? {
        if let runtime { return runtime }
        if unavailable { return nil }
        do {
            runtime = try ReaderRuntime(http: OfflineHTTP())
        } catch {
            unavailable = true
        }
        return runtime
    }

    private struct OfflineHTTP: HTTPFetching {
        func send(_ request: HTTPRequest) async throws -> HTTPResponse {
            throw URLError(.notConnectedToInternet)
        }
    }
}

// MARK: - Sessions

/// Open books. Rule modules keep the book page they loaded with, so each book keeps its own
/// runtime for its chapters.
actor ReaderSessions {
    static let shared = ReaderSessions()

    private struct Key: Hashable {
        let source: SourceID
        let url: URL
    }

    private var sessions: [Key: ReaderBookSession] = [:]
    private var recent: [ReaderBookSession] = []
    private var opening: [Key: Task<ReaderBookSession, Error>] = [:]
    private let limit = 2

    /// - Parameters:
    ///   - engines: the JavaScript engines to try in order; nil for the enabled ones in the user's order.
    ///   - page: the shared book page when the caller (the router) runs engines one by one.
    func open(_ url: URL, context: SourceContext, engines: [SiteEngine]? = nil, page: EnginePage? = nil) async throws -> ReaderBookSession {
        try await openSession(Key(source: .reader, url: url)) {
            try await ReaderBookSession.open(url, context: context, engines: engines, page: page)
        }
    }

    func openBuiltIn(_ url: URL, context: SourceContext, source: SourceID) async throws -> ReaderBookSession {
        try await openSession(Key(source: source, url: url)) {
            try await ReaderBookSession.openBuiltIn(url, context: context, source: source)
        }
    }

    private func openSession(_ key: Key, load: @escaping @Sendable () async throws -> ReaderBookSession) async throws -> ReaderBookSession {
        let task = Task { try await load() }
        opening[key] = task
        defer { if opening[key] == task { opening[key] = nil } }
        let session = try await task.value
        store(session, keys: [key, Key(source: key.source, url: session.book.url)])
        return session
    }

    func session(for book: BookInfo, context: SourceContext) async throws -> ReaderBookSession {
        let key = Key(source: book.source, url: book.url)
        if let session = sessions[key] { return session }
        if let task = opening[key] { return try await task.value }
        if book.source == .reader { return try await open(book.url, context: context) }
        return try await openBuiltIn(book.url, context: context, source: book.source)
    }

    private func store(_ session: ReaderBookSession, keys: [Key]) {
        for key in Set(keys) {
            if let old = sessions[key], old !== session { retire(old) }
            sessions[key] = session
        }
        recent.removeAll { $0 === session }
        recent.append(session)
        while recent.count > limit { retire(recent[0]) }
    }

    private func retire(_ session: ReaderBookSession) {
        sessions = sessions.filter { $0.value !== session }
        recent.removeAll { $0 === session }
        session.close()
    }
}

/// One opened book: its metadata, the rule's chapter list, and the engine that parsed it.
final class ReaderBookSession: @unchecked Sendable {
    enum Engine {
        case script(ReaderRuntime)
        case web(ReaderWebFallback)
        case webtoepub(WebToEpubSession)
        case page(PageScriptSession)
        /// lightnovel-crawler, FanFicFare or gallery-dl in the Python engines' page (`PythonEngines`).
        case python(PythonEngines.Module, SourceContext)
        /// A userscript the user added: each chapter read in a web view page of its own (`UserscriptEngine`).
        case userscript(CustomEngines.Info, SourceContext)
    }

    struct ChapterInfo {
        var url: String
        var name: String
        var isVIP: Bool
        var isPaid: Bool?
    }

    let book: BookInfo
    private let engine: Engine
    private let chapters: [String: ChapterInfo]

    init(book: BookInfo, engine: Engine, chapters: [String: ChapterInfo]) {
        self.book = book
        self.engine = engine
        self.chapters = chapters
    }

    /// Opens the book with the JavaScript engines in order until one finds chapters. The engines
    /// share one book page, loaded only when an engine needs it (see `EnginePage`).
    static func open(_ url: URL, context: SourceContext, engines: [SiteEngine]? = nil, page: EnginePage? = nil) async throws -> ReaderBookSession {
        let list = (engines ?? ReaderAdapter.scriptEngines(context.settings)).filter { $0 != .native }
        let shared = page ?? EnginePage(url: url, context: context)
        var errors: [(engine: SiteEngine, error: Error)] = []
        for (position, engine) in list.enumerated() {
            do {
                switch engine {
                case .novelDownloader: return try await openNovelDownloader(url, context: context, page: shared)
                case .webtoepub: return try await openWebToEpub(url, context: context, page: shared)
                case .lnreader: return try await openPageScript(url, script: .lnreader, context: context, page: shared)
                case .haruneko: return try await openPageScript(url, script: .haruneko, context: context, page: shared)
                case .generic: return try await openPageScript(url, script: .generic, context: context, page: shared)
                case .custom:
                    // The user's userscripts that read this link come before their Python engines.
                    if let script = CustomEngines.userscripts(for: url).first {
                        let payload = try await UserscriptEngine.openBook(script, url: url, context: context)
                        return try make(payload, requested: url, engine: .userscript(script, context))
                    }
                    guard !CustomEngines.python().isEmpty else { throw EngineNoMatch(message: "No custom engine reads this site.") }
                    return try await openPython(url, engine: engine, context: context)
                case .lncrawl, .fanficfare, .gallerydl, .mangapeak, .tako:
                    return try await openPython(url, engine: engine, context: context)
                case .native: continue
                }
            } catch is CancellationError {
                if page == nil { await shared.closeUnlessHandedOff() }
                throw CancellationError()
            } catch {
                errors.append((engine, error))
                if position + 1 < list.count {
                    context.logger.log(.info, "[Reader] \(engine.title) found nothing (\(error.localizedDescription)); trying \(list[position + 1].title) next.")
                }
            }
        }
        if page == nil { await shared.closeUnlessHandedOff() }
        throw sourceError(SiteEngineRouter.surface(errors))
    }

    /// The rules in JavaScriptCore, then the same rules in a web view.
    private static func openNovelDownloader(_ url: URL, context: SourceContext, page shared: EnginePage) async throws -> ReaderBookSession {
        let runtime = try ReaderRuntime(http: context.http, logger: context.logger)
        let scriptError: Error
        do {
            let json = try await runtime.call("openBook", [url.absoluteString, NSNull(), NSNull(), [String: Any]()], timeout: 900)
            let payload = try ReaderBookPayload.decode(json)
            if !payload.chapters.isEmpty {
                return try make(payload, requested: url, engine: .script(runtime))
            }
            scriptError = SourceError.parse("The reader rules found no chapters on \(url.absoluteString).")
        } catch is CancellationError {
            runtime.close()
            throw CancellationError()
        } catch {
            scriptError = error
        }
        runtime.close()
        context.logger.log(.info, "[Reader] Script engine failed (\(scriptError.localizedDescription)); trying a web view.")
        do {
            let (payload, web) = try await ReaderWebFallback.openBook(url, context: context, page: shared)
            if !payload.chapters.isEmpty {
                await shared.handOff()
                return try make(payload, requested: url, engine: .web(web))
            }
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            context.logger.log(.debug, "[Reader] Web view fallback failed: \(error.localizedDescription)")
        }
        throw engineError(scriptError)
    }

    /// A Python engine: it fetches the book itself, so the book's own page is not needed.
    private static func openPython(_ url: URL, engine: SiteEngine, context: SourceContext) async throws -> ReaderBookSession {
        guard let name = PythonEngines.name(engine) else { throw EngineNoMatch(message: "The Python engine is unavailable.") }
        let module = PythonEngines.Module(name: name, title: engine.title)
        let payload = try await PythonEngines.shared.openBook(engine, module: module, url: url, context: context)
        return try pythonSession(payload, url: url, module: module, context: context, source: .reader)
    }

    static func openBuiltIn(_ url: URL, context: SourceContext, source: SourceID) async throws -> ReaderBookSession {
        switch source {
        case .comix:
            return try await openComix(url, context: context)
        case .mangak, .bilicomic:
            let module = source == .mangak ? PythonEngines.mangaK : PythonEngines.biliComic
            let payload = try await PythonEngines.shared.openBook(module, url: url, context: context)
            return try pythonSession(payload, url: url, module: module, context: context, source: source)
        default:
            throw SourceError.unsupportedURL(url)
        }
    }

    private static func pythonSession(_ payload: ReaderBookPayload, url: URL, module: PythonEngines.Module,
                                      context: SourceContext, source: SourceID) throws -> ReaderBookSession {
        guard !payload.chapters.isEmpty else {
            throw SourceError.parse("\(module.title) found no chapters on \(url.absoluteString).")
        }
        return try make(payload, requested: url, engine: .python(module, context), source: source)
    }

    /// A page-script engine (the LNReader plugins, the generic fallback) in the book's page.
    private static func openComix(_ url: URL, context: SourceContext) async throws -> ReaderBookSession {
        let candidates = PageScript.comixBookPages(url)
        guard !candidates.isEmpty else { throw EngineNoMatch(message: "This address is outside the Comix reader.") }
        var failure: Error = SourceError.parse("Comix could not open the title.")
        for address in candidates {
            let page = EnginePage(url: address, context: context)
            do {
                return try await openPageScript(url, script: .comix, context: context, page: page, source: .comix)
            } catch {
                await page.finish()
                if error is CancellationError { throw CancellationError() }
                failure = error
            }
        }
        throw failure
    }

    private static func openPageScript(_ url: URL, script: PageScript, context: SourceContext, page shared: EnginePage,
                                       source: SourceID = .reader) async throws -> ReaderBookSession {
        let (payload, session) = try await PageScriptSession.openBook(url, script: script, context: context, page: shared)
        guard !payload.chapters.isEmpty else {
            throw SourceError.parse("The \(script.title) found no chapters on \(url.absoluteString).")
        }
        await shared.handOff()
        return try make(payload, requested: url, engine: .page(session), source: source)
    }

    /// The WebToEpub parsers in the book's page.
    private static func openWebToEpub(_ url: URL, context: SourceContext, page shared: EnginePage) async throws -> ReaderBookSession {
        let (payload, session) = try await WebToEpubSession.openBook(url, context: context, page: shared)
        guard !payload.chapters.isEmpty else {
            throw SourceError.parse("WebToEpub found no chapters on \(url.absoluteString).")
        }
        await shared.handOff()
        return try make(payload, requested: url, engine: .webtoepub(session))
    }

    /// A rules failure that only says the site has no rule is a "no match", which ranks below real failures.
    private static func engineError(_ error: Error) -> Error {
        if error.localizedDescription.range(of: "Not Found Rule", options: .caseInsensitive) != nil {
            return EngineNoMatch(message: "The reader rules have no rule for this site.")
        }
        return sourceError(error)
    }

    static func make(_ payload: ReaderBookPayload, requested: URL, engine: Engine, source: SourceID = .reader) throws -> ReaderBookSession {
        let pageURL = payload.pageUrl.flatMap { URL(string: $0) } ?? requested
        let bookURL = payload.bookUrl.flatMap { URL(string: $0, relativeTo: pageURL)?.absoluteURL } ?? requested
        var refs: [ChapterRef] = []
        var infos: [String: ChapterInfo] = [:]
        for (offset, chapter) in payload.chapters.enumerated() {
            let index = offset + 1
            let raw = chapter.url ?? ""
            var id = raw.isEmpty ? "\(index)" : raw
            if infos[id] != nil { id += "#\(index)" }
            let name = chapter.name?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let title = name.isEmpty ? "Chapter \(index)" : name
            refs.append(ChapterRef(
                id: id,
                index: index,
                title: title,
                url: raw.isEmpty ? nil : URL(string: raw, relativeTo: pageURL)?.absoluteURL,
                isPaid: chapter.isVIP ?? false
            ))
            infos[id] = ChapterInfo(url: raw, name: name, isVIP: chapter.isVIP ?? false, isPaid: chapter.isPaid)
        }
        let book = BookInfo(
            source: source,
            id: bookURL.absoluteString,
            url: bookURL,
            title: payload.bookname?.trimmingCharacters(in: .whitespacesAndNewlines).nonEmpty ?? bookURL.absoluteString,
            author: payload.author?.trimmingCharacters(in: .whitespacesAndNewlines).nonEmpty,
            synopsis: payload.introduction?.trimmingCharacters(in: .whitespacesAndNewlines).nonEmpty,
            coverURL: payload.coverUrl.flatMap { URL(string: $0, relativeTo: pageURL)?.absoluteURL },
            tags: payload.tags ?? [],
            language: payload.language?.nonEmpty ?? "zh",
            chapters: refs
        )
        return ReaderBookSession(book: book, engine: engine, chapters: infos)
    }

    func chapter(_ ref: ChapterRef) async throws -> ChapterResult {
        guard let info = chapters[ref.id] else {
            return .failed(ref, message: "Chapter \(ref.index) is not in the book's chapter list.")
        }
        let blocks: [RuleBlock]
        var imageData: [URL: Data] = [:]
        do {
            switch engine {
            case .script(let runtime):
                let isPaid: Any = info.isPaid.map { $0 as Any } ?? NSNull()
                let json = try await runtime.call("parseChapter", [info.url, info.name, info.isVIP, isPaid], timeout: 300)
                blocks = try ReaderChapterPayload.decode(json).blocks
            case .web(let web):
                blocks = try await web.chapter(info)
            case .webtoepub(let session):
                blocks = try await session.chapter(info)
            case .page(let session):
                let read = try await session.chapter(info)
                blocks = read.blocks
                imageData = read.images
            case .python(let engine, let context):
                blocks = try await PythonEngines.shared.chapter(engine, info: info, bookURL: book.url, context: context)
            case .userscript(let script, let context):
                let read = try await UserscriptEngine.chapter(script, info: info, context: context)
                blocks = read.blocks
                imageData = read.images
            }
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            if ref.isPaid {
                return .refused(ref, reason: "The site did not return this paid chapter for the signed-in account.")
            }
            throw Self.sourceError(error)
        }
        if let content = ReaderChapterBuilder.content(ref, blocks: blocks, imageData: imageData) {
            return .content(content)
        }
        if ref.isPaid {
            return .refused(ref, reason: "The site did not return this paid chapter for the signed-in account.")
        }
        return .failed(ref, message: "The chapter page had no text.")
    }

    func close() {
        switch engine {
        case .script(let runtime): runtime.close()
        case .web(let web): Task { await web.close() }
        case .webtoepub(let session): Task { await session.close() }
        case .page(let session): Task { await session.close() }
        case .python: break  // the page is shared, and closes itself when idle
        case .userscript: break  // each chapter's page closes when it is read
        }
    }

    static func sourceError(_ error: Error) -> Error {
        if error is SourceError { return error }
        let message = error.localizedDescription
        if message.hasPrefix("HTTP 401") || message.hasPrefix("HTTP 403") || message.hasPrefix("HTTP 429") {
            return SourceError.blocked(message)
        }
        return SourceError.parse(message)
    }
}

// MARK: - Payloads

/// `__ND_parseBook()` output from `bridge.js` (or `__W2E_parseBook()`), plus `pageUrl`/`charset` from `reader_host.js`.
struct ReaderBookPayload: Decodable {
    struct Chapter: Decodable {
        var url: String?
        var name: String?
        var number: Double?
        var sectionName: String?
        var isVIP: Bool?
        var isPaid: Bool?
    }

    var bookUrl: String?
    var bookname: String?
    var author: String?
    var introduction: String?
    var coverUrl: String?
    var tags: [String]?
    var language: String?
    var pageUrl: String?
    /// WebToEpub only: the parser class that matched, and what it noted while reading the book.
    var parser: String?
    var warnings: [String]?
    var chapters: [Chapter]

    static func decode(_ json: String) throws -> ReaderBookPayload {
        do {
            return try JSONDecoder().decode(ReaderBookPayload.self, from: Data(json.utf8))
        } catch {
            throw SourceError.parse("Unexpected book data from the reader rules: \(error.localizedDescription)")
        }
    }
}

struct ReaderChapterPayload: Decodable {
    var chapterName: String?
    var blocks: [RuleBlock]

    static func decode(_ json: String) throws -> ReaderChapterPayload {
        try JSONDecoder().decode(ReaderChapterPayload.self, from: Data(json.utf8))
    }
}

/// One `('text'|'img', value)` pair from `reader_host.js`.
enum RuleBlock: Decodable, Equatable {
    case text(String)
    case image(URL)

    init(from decoder: Decoder) throws {
        var container = try decoder.unkeyedContainer()
        let kind = try container.decode(String.self)
        let value = try container.decode(String.self)
        if kind == "img", let url = URL(string: value) {
            self = .image(url)
        } else {
            self = .text(value)
        }
    }

    static func decodeList(_ json: String) throws -> [RuleBlock] {
        try JSONDecoder().decode([RuleBlock].self, from: Data(json.utf8))
    }
}

// MARK: - Chapter HTML

/// Builds chapter XHTML the way `_reader_chapter_result` does on the desktop.
enum ReaderChapterBuilder {
    static let cssClass = "reader-content"

    /// `imageData`: images the engine fetched itself (HaruNeko's pages), by address.
    static func content(_ ref: ChapterRef, blocks: [RuleBlock], imageData: [URL: Data] = [:]) -> ChapterContent? {
        var blocks = blocks
        if case .text(let first)? = blocks.first, normalizedTitle(first) == normalizedTitle(ref.title) {
            blocks.removeFirst()
        }
        var parts: [String] = []
        var images: [ImageRef] = []
        var filenames: [URL: String] = [:]
        var hasText = false
        for block in blocks {
            switch block {
            case .text(let text):
                hasText = true
                parts.append("<p>\(escape(text))</p>")
            case .image(let url):
                let filename: String
                if let known = filenames[url] {
                    filename = known
                } else {
                    filename = imageFilename(url, chapter: ref.index, number: images.count + 1)
                    filenames[url] = filename
                    images.append(ImageRef(url: url, filename: filename, data: imageData[url]))
                }
                parts.append("<p class=\"img\"><img src=\"\(escape(filename))\" alt=\"\"/></p>")
            }
        }
        guard hasText || !images.isEmpty else { return nil }
        let html = "<div class=\"\(cssClass)\">\n" + parts.joined(separator: "\n") + "\n</div>"
        return ChapterContent(ref: ref, html: html, images: images)
    }

    /// `_normalize_title_for_match`: NFKC, no whitespace, case-folded.
    static func normalizedTitle(_ value: String) -> String {
        value.precomposedStringWithCompatibilityMapping
            .components(separatedBy: .whitespacesAndNewlines).joined()
            .folding(options: [.caseInsensitive], locale: nil)
    }

    static func imageFilename(_ url: URL, chapter: Int, number: Int) -> String {
        let ext = url.pathExtension.lowercased()
        let known = ["jpg", "jpeg", "png", "gif", "webp", "avif", "bmp"].contains(ext) ? ext : "jpg"
        return String(format: "images/%04d_%02d.%@", chapter, number, known)
    }

    static func escape(_ text: String) -> String {
        var out = ""
        out.reserveCapacity(text.count)
        for character in text {
            switch character {
            case "&": out += "&amp;"
            case "<": out += "&lt;"
            case ">": out += "&gt;"
            case "\"": out += "&quot;"
            default: out.append(character)
            }
        }
        return out
    }
}

private extension String {
    var nonEmpty: String? { isEmpty ? nil : self }
}
