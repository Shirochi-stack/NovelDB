import Foundation
import NpiaCore

/// Reads a chapter the direct request could not: opens its viewer page in a web view and takes the
/// `viewer_data` response the page itself receives (the desktop's `NpiaJob._read_in_browser`).
actor NpiaBrowserFallback {
    /// Chapters that are not bought fail the same way in the web view, a page load each.
    static let maxMisses = 3
    private static let wait: TimeInterval = 30

    /// Chapters in a row the web view could not read either, per book.
    private var misses: [String: Int] = [:]
    private var busy = false
    private var waiting: [CheckedContinuation<Void, Never>] = []

    /// The viewer's JSON, already checked with `NpiaParser.validatePayload`, or nil.
    func read(_ ref: ChapterRef, bookID: String, context: SourceContext) async throws -> String? {
        await enter()
        defer { leave() }
        try Task.checkCancellation()
        guard misses[bookID, default: 0] < Self.maxMisses else { return nil }
        context.logger.log(.info, "Browser fallback: opening \(ref.title) in the browser.")
        var reason = "viewer_data response was not captured"
        do {
            if let captured = try await Self.capture(ref, context: context) {
                if captured.status != 200 {
                    reason = "viewer_data returned HTTP \(captured.status)"
                } else if captured.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    reason = "viewer_data returned an empty body"
                } else {
                    switch NpiaParser.validatePayload(captured.body) {
                    case .success:
                        misses[bookID] = nil
                        context.logger.log(.info, "Browser fallback: read \(ref.title).")
                        return captured.body
                    case .failure(.blocked(let why)), .failure(.invalid(let why)):
                        reason = why
                    }
                }
            }
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            reason = String(describing: error)
        }
        let count = misses[bookID, default: 0] + 1
        misses[bookID] = count
        context.logger.log(.warning, "Browser fallback: could not read \(ref.title) (\(reason)).")
        if count >= Self.maxMisses {
            context.logger.log(.warning, "Browser fallback: \(count) chapters in a row could not be read; not using the browser for the rest of this book.")
        }
        return nil
    }

    /// The web view shares the session cookie `NpiaAuth.prepare` stored.
    private static func capture(_ ref: ChapterRef, context: SourceContext) async throws -> CapturedResponse? {
        let pattern = "/proc/viewer_data/\(ref.id)"
        return try await context.web.withPage(profile: WebProfile.external) { (page: any WebPageDriving) -> CapturedResponse? in
            await page.startCapture(patterns: [pattern])
            do {
                try await page.load(NpiaParser.viewerURL(ref.id), until: .domContentLoaded, timeout: Self.wait)
            } catch WebEngineError.timeout {
                // The chapter may have arrived although the page is still loading.
            }
            return try await page.waitForResponse(containing: pattern, timeout: Self.wait)
        }
    }

    // One page at a time, whatever the threads.

    private func enter() async {
        if !busy {
            busy = true
            return
        }
        await withCheckedContinuation { waiting.append($0) }
    }

    private func leave() {
        if waiting.isEmpty {
            busy = false
        } else {
            waiting.removeFirst().resume()
        }
    }
}
