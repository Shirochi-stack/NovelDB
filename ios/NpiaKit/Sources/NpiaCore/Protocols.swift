import Foundation

// MARK: - HTTP

public struct HTTPRequest: Sendable {
    public var url: URL
    public var method: String
    public var headers: [String: String]
    public var body: Data?
    /// The least this request waits for the server; 0 leaves it to the app's request timeout, which also wins when longer.
    public var timeout: TimeInterval
    /// Error statuses the caller expects and handles itself, so they are not logged (sfc's rejected signatures).
    public var quietStatuses: Set<Int>

    public init(url: URL, method: String = "GET", headers: [String: String] = [:], body: Data? = nil, timeout: TimeInterval = 0, quietStatuses: Set<Int> = []) {
        self.url = url
        self.method = method
        self.headers = headers
        self.body = body
        self.timeout = timeout
        self.quietStatuses = quietStatuses
    }
}

public struct HTTPResponse: Sendable {
    public var url: URL
    public var status: Int
    public var headers: [String: String]
    public var body: Data

    public init(url: URL, status: Int, headers: [String: String], body: Data) {
        self.url = url
        self.status = status
        self.headers = headers
        self.body = body
    }

    public var text: String { String(decoding: body, as: UTF8.self) }

    public func json<T: Decodable>(_ type: T.Type) throws -> T {
        try JSONDecoder().decode(type, from: body)
    }
}

public enum HTTPError: Error, Equatable {
    case status(Int, URL)
    case invalidResponse(URL)
}

/// Implemented by `NpiaNet.URLSessionHTTPClient`; tests use stubs.
public protocol HTTPFetching: Sendable {
    func send(_ request: HTTPRequest) async throws -> HTTPResponse
}

public extension HTTPFetching {
    func get(_ url: URL, headers: [String: String] = [:]) async throws -> HTTPResponse {
        try await send(HTTPRequest(url: url, headers: headers))
    }

    func post(_ url: URL, body: Data, headers: [String: String] = [:]) async throws -> HTTPResponse {
        try await send(HTTPRequest(url: url, method: "POST", headers: headers, body: body))
    }
}

// MARK: - Web engine

public enum WebLoadState: Sendable {
    case domContentLoaded
    case load
}

/// One browser tab. Replaces a Playwright `Page` from the desktop scraper.
public protocol WebPageDriving: Sendable {
    /// Loads `url`, waiting at least `timeout` (the app's page load wait wins when longer).
    func load(_ url: URL, until state: WebLoadState, timeout: TimeInterval) async throws
    /// The app's page load wait: `waitFor` and `waitForResponse` on this page last at least this long.
    var minimumWait: TimeInterval { get }
    /// Runs an async JavaScript function body and returns its result encoded as JSON.
    /// `return document.title` yields `"\"...\""`; decode with `JSONDecoder`.
    func evaluateJSON(_ functionBody: String) async throws -> Data
    /// Registers a script that runs at document start in every frame (fetch/XHR hooks).
    func addInitScript(_ source: String) async
    /// Lets page scripts call into Swift: `await window.webkit.messageHandlers[name].postMessage(text)`
    /// sends a string and resolves with the string `handler` returns. Add it before loading the
    /// page; the page's cookies are copied to `HTTPCookieStorage.shared` before each call, so the
    /// handler can make requests with them. Only the top frame is answered; frames inside the page
    /// are refused. Pages that cannot message ignore this.
    func addMessageHandler(_ name: String, handler: @escaping @Sendable (String) async -> String) async
    /// Like `addInitScript`, but only for the page's own document, not for frames inside it. Sites
    /// that fill a page with ads should not run a large script in every ad frame.
    func addMainFrameInitScript(_ source: String) async
    /// Presents the page as a desktop browser: `userAgent` (nil keeps the web view's own) and a layout
    /// viewport of `width` x `height` CSS pixels. Call it before `load`; it applies to every later load of
    /// this page. Sites that serve a phone layout (or no reader at all) to a phone need it. The default
    /// ignores the request.
    func emulateDesktop(userAgent: String?, width: Int, height: Int) async
    /// Answers this page's requests to `LocalResponse.scheme` addresses itself: `handler` gets the
    /// path and the query (nil is "not found"). The Python engines' page is served this way, its
    /// synchronous requests to its `transport` address included. Pages that cannot ignore it.
    func serveLocal(_ handler: @escaping @Sendable (String, String) async -> LocalResponse?) async
    func currentURL() async -> URL?
    func html() async throws -> String
    /// A private bitmap and recognized text for a picture check in this page, if available.
    func pictureSnapshot() async -> Data?
    /// Scores preprocessed illustrated check images with the bundled reader model.
    func symbolVision(data: String, count: Int) async -> String?
    func close() async
}

public extension WebPageDriving {
    var minimumWait: TimeInterval { 0 }

    func pictureSnapshot() async -> Data? { nil }

    func symbolVision(data: String, count: Int) async -> String? { nil }

    func addMessageHandler(_ name: String, handler: @escaping @Sendable (String) async -> String) async {}

    func addMainFrameInitScript(_ source: String) async {
        await addInitScript(source)
    }

    func emulateDesktop(userAgent: String?, width: Int, height: Int) async {}

    func serveLocal(_ handler: @escaping @Sendable (String, String) async -> LocalResponse?) async {}
}

/// A response `WebPageDriving.serveLocal` gives the page.
public struct LocalResponse: Sendable {
    /// Every page answers this scheme's addresses with its `serveLocal` handler.
    public static let scheme = "noveldb-local"

    public var mimeType: String
    public var body: Data
    public var status: Int

    public init(mimeType: String, body: Data, status: Int = 200) {
        self.mimeType = mimeType
        self.body = body
        self.status = status
    }
}

public protocol WebEngineProviding: Sendable {
    /// Pages from the same profile share cookies and storage with each other and with `HTTPFetching`.
    func newPage(profile: String) async throws -> any WebPageDriving
    /// Presents a visible web view so the user can sign in; returns when they finish. `userAgentSuffix`
    /// is appended to the view's user agent (sfc appends its app token to try for an app session).
    func presentLogin(url: URL, profile: String, userAgentSuffix: String?) async throws
    /// The cookies the engine's pages share with the HTTP client, for sign-in status and the saved copy
    /// of a login. The default reads `HTTPCookieStorage.shared`; engines whose web views keep cookies
    /// elsewhere answer with a store that reads those too.
    var sessionCookies: any SessionCookieAccess { get }
}

public extension WebEngineProviding {
    var sessionCookies: any SessionCookieAccess { HTTPCookieStorageAccess() }

    /// Signs in with the browser's own user agent (qdn, rbooks, and the pipeline's login prompts).
    func presentLogin(url: URL, profile: String) async throws {
        try await presentLogin(url: url, profile: profile, userAgentSuffix: nil)
    }
}

public enum WebEngineError: Error, Equatable {
    case timeout(URL)
    case navigationFailed(String)
    case scriptFailed(String)
    case unavailable
}

// MARK: - Logging

public enum LogLevel: String, Codable, Sendable {
    case debug, info, warning, error
}

public protocol JobLogging: Sendable {
    func log(_ level: LogLevel, _ message: String)
}

public struct NullLogger: JobLogging {
    public init() {}
    public func log(_ level: LogLevel, _ message: String) {}
}
