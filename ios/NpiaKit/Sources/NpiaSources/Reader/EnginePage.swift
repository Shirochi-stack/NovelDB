import Foundation
import NpiaCore

/// The engine found nothing to parse on this site (no rule, no parser), as opposed to failing
/// while reading it. It ranks below real failures when every engine fails.
struct EngineNoMatch: Error, LocalizedError {
    var message: String
    var errorDescription: String? { message }
}

/// The book page the JavaScript engines share. It loads on first use, so a book the script
/// engine can read never opens a web view, and the novel-downloader rules and the WebToEpub
/// parsers run in one page load. A failed load is remembered: the engines after it skip the page.
/// A load that times out is tried once more first: on a first visit nothing is cached, and the
/// second try usually finishes quickly.
///
/// A session that succeeds takes the page over (`handOff`) and closes it when the session ends;
/// otherwise `closeUnlessHandedOff` closes it when the attempts are over.
actor EnginePage {
    static let profile = "reader"
    /// The message handler the page's `__W2E_transport` calls.
    static let transportName = "npiaTransport"
    static let loadTimeout: TimeInterval = 30

    private let url: URL
    private let context: SourceContext
    private var page: (any WebPageDriving)?
    private var failure: Error?
    private var handedOff = false

    init(url: URL, context: SourceContext) {
        self.url = url
        self.context = context
    }

    /// The loaded page, loading it first when needed.
    func acquire() async throws -> any WebPageDriving {
        if let page { return page }
        if let failure { throw failure }
        do {
            let opened = try await context.web.newPage(profile: Self.profile)
            let http = context.http
            let web = context.web
            await opened.addMessageHandler(Self.transportName) { json in
                await EngineTransport.handle(json, http: http, web: web)
            }
            let host = url.host?.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: ".")) ?? ""
            let domain = "\u{62}\u{6f}\u{6f}\u{6b}\u{6b}\u{6f}\u{72}.com"
            if host == domain || host.hasSuffix("." + domain) {
                await opened.emulateDesktop(userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Safari/605.1.15", width: 1280, height: 800)
                await opened.addMessageHandler("npiaSymbolVision") { raw in
                    guard let request = (try? JSONSerialization.jsonObject(with: Data(raw.utf8))) as? [String: Any],
                          let data = request["data"] as? String, let count = request["count"] as? Int
                    else { return "{}" }
                    return await opened.symbolVision(data: data, count: count) ?? "{}"
                }
                await opened.addMainFrameInitScript("window.__npiaSymbolVision = async request => JSON.parse(await window.webkit.messageHandlers.npiaSymbolVision.postMessage(JSON.stringify(request)));")
            }
            do {
                do {
                    try await opened.load(url, until: .domContentLoaded, timeout: Self.loadTimeout)
                } catch WebEngineError.timeout(_) {
                    context.logger.log(.info, "The page took over \(Int(Self.loadTimeout)) s to load; trying once more.")
                    try await opened.load(url, until: .domContentLoaded, timeout: Self.loadTimeout)
                }
            } catch {
                await opened.close()
                throw error
            }
            page = opened
            return opened
        } catch {
            if !(error is CancellationError) { failure = error }
            throw error
        }
    }

    /// The session that parsed the book now owns the page.
    func handOff() {
        handedOff = true
    }

    /// Closes the page of a session that has ended.
    func finish() async {
        let open = page
        page = nil
        handedOff = false
        failure = CancellationError()
        await open?.close()
    }

    /// Closes the page when no session took it over.
    func closeUnlessHandedOff() async {
        guard !handedOff else { return }
        await finish()
    }
}

/// The network the WebToEpub bundle falls back to when the page's own `fetch` is refused (CORS):
/// `window.__W2E_transport(details)`. The request goes out through the app's HTTP client, which
/// has no such limit and carries the web view's cookies (the engine copies them to the shared
/// jar before each call).
///
/// The request is `{url, method, headers, data? | dataBase64?, responseType, timeout}`; the reply
/// is `{status, statusText, responseHeaders, finalUrl, responseBase64}` or `{error}`.
enum EngineTransport {
    static func handle(_ json: String, http: any HTTPFetching, web: (any WebEngineProviding)? = nil) async -> String {
        guard let object = (try? JSONSerialization.jsonObject(with: Data(json.utf8))) as? [String: Any] else {
            return encode(["error": "invalid request"])
        }
        if object["op"] as? String == "cookie" {
            return cookieReply(object)
        }
        if object["op"] as? String == "window" {
            return await windowScript(object, web: web)
        }
        guard let text = object["url"] as? String, let url = URL(string: text),
              let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https"
        else {
            return encode(["error": "invalid request"])
        }
        var headers: [String: String] = [:]
        if let given = object["headers"] as? [String: Any] {
            for (name, value) in given { headers[name] = String(describing: value) }
        }
        let body: Data?
        if let encoded = object["dataBase64"] as? String, let bytes = Data(base64Encoded: encoded) {
            body = bytes
        } else if let text = object["data"] as? String {
            body = Data(text.utf8)
        } else {
            body = nil
        }
        let milliseconds = (object["timeout"] as? NSNumber)?.doubleValue ?? 30000
        let request = HTTPRequest(
            url: url,
            method: ((object["method"] as? String) ?? "GET").uppercased(),
            headers: headers,
            body: body,
            timeout: max(1, milliseconds / 1000)
        )
        do {
            let response = try await http.send(request)
            return reply(status: response.status, url: response.url, headers: response.headers, body: response.body)
        } catch HTTPError.status(let status, let finalURL) {
            return reply(status: status, url: finalURL, headers: [:], body: Data())
        } catch {
            return encode(["error": error.localizedDescription])
        }
    }

    /// Answers a `chrome.cookies.get` read (op "cookie") from the web view's cookies, which the
    /// engine copies to the shared jar before each call, so a parser can read an httpOnly login or
    /// anti-bot cookie such as `cf_clearance` that `document.cookie` cannot see. Replies
    /// `{cookie: {name, value, domain}}` or `{cookie: null}`.
    private static func cookieReply(_ object: [String: Any]) -> String {
        guard let text = object["url"] as? String, let url = URL(string: text),
              let name = object["name"] as? String, !name.isEmpty,
              let cookie = HTTPCookieStorage.shared.cookies(for: url)?.first(where: { $0.name == name })
        else {
            return encode(["cookie": NSNull()])
        }
        return encode(["cookie": ["name": cookie.name, "value": cookie.value, "domain": cookie.domain]])
    }

    /// HaruNeko's FetchWindowScript (op "window"): opens `url` in a hidden page of its own, runs
    /// `preload` before the site's scripts, waits out a bot check and `delay` ms, then evaluates
    /// `script` like Electron's executeJavaScript (statements allowed, the last value returned,
    /// promises awaited). Replies `{value}` or `{error}`. An empty script is a warm-up visit: the
    /// app's pages already carry the site's cookies.
    static func windowScript(_ object: [String: Any], web: (any WebEngineProviding)?) async -> String {
        guard let text = object["url"] as? String, let url = URL(string: text) else {
            return encode(["error": "no address"])
        }
        let script = object["script"] as? String ?? ""
        if script.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return encode(["value": NSNull()]) }
        guard let web else { return encode(["error": "no web view for a page script"]) }
        do {
            let page = try await web.newPage(profile: EnginePage.profile)
            defer { Task { await page.close() } }
            let host = url.host?.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: ".")) ?? ""
            let domain = "\u{62}\u{6f}\u{6f}\u{6b}\u{6b}\u{6f}\u{72}.com"
            if host == domain || host.hasSuffix("." + domain) {
                await page.emulateDesktop(userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Safari/605.1.15", width: 1280, height: 800)
                await page.addMessageHandler("npiaSymbolVision") { raw in
                    guard let request = (try? JSONSerialization.jsonObject(with: Data(raw.utf8))) as? [String: Any],
                          let data = request["data"] as? String, let count = request["count"] as? Int
                    else { return "{}" }
                    return await page.symbolVision(data: data, count: count) ?? "{}"
                }
                await page.addMainFrameInitScript("window.__npiaSymbolVision = async request => JSON.parse(await window.webkit.messageHandlers.npiaSymbolVision.postMessage(JSON.stringify(request)));")
            }
            if let preload = object["preload"] as? String, !preload.isEmpty { await page.addInitScript(preload) }
            try await page.load(url, until: .domContentLoaded, timeout: 25)
            let deadline = Date().addingTimeInterval(25)
            while Date() < deadline {
                let data = (try? await page.evaluateJSON("return document.title || '';")) ?? Data()
                let title = (String(data: data, encoding: .utf8) ?? "").lowercased()
                if !title.contains("just a moment") && !title.contains("attention required") { break }
                try await Task.sleep(nanoseconds: 1_000_000_000)
            }
            let wait = min((object["delay"] as? NSNumber)?.doubleValue ?? 0, 30000)
            if wait > 0 { try await Task.sleep(nanoseconds: UInt64(wait * 1_000_000)) }
            let literal = String(decoding: try JSONSerialization.data(withJSONObject: [script]), as: UTF8.self)
            let data = try await page.evaluateJSON("return await (0, eval)(\(literal)[0]);")
            let value = (try? JSONSerialization.jsonObject(with: data, options: [.fragmentsAllowed])) ?? NSNull()
            return encode(["value": value])
        } catch {
            return encode(["error": String(error.localizedDescription.prefix(300))])
        }
    }

    static func reply(status: Int, url: URL, headers: [String: String], body: Data) -> String {
        let lines = headers.keys.sorted().map { "\($0): \(headers[$0] ?? "")" }
        return encode([
            "status": status,
            "statusText": HTTPURLResponse.localizedString(forStatusCode: status),
            "responseHeaders": lines.joined(separator: "\r\n"),
            "finalUrl": url.absoluteString,
            "responseBase64": body.base64EncodedString(),
        ])
    }

    private static func encode(_ object: [String: Any]) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: object) else { return "{\"error\":\"encoding\"}" }
        return String(decoding: data, as: UTF8.self)
    }
}
