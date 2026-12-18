import Foundation
import NpiaCore
@testable import NpiaSources
import XCTest

private let signInSite = "page.\u{6b}\u{61}\u{6b}\u{61}\u{6f}.com"

/// The sign-in host as the sign-in sees it: `states` answer the state script in turn (the last repeats).
private final class SignInFakePage: WebPageDriving, @unchecked Sendable {
    private let lock = NSLock()
    private var states: [String]
    private(set) var sent: [String] = []
    private(set) var closed = false
    private(set) var pictureReads = 0

    init(_ states: [String]) { self.states = states }

    func load(_ url: URL, until state: WebLoadState, timeout: TimeInterval) async throws {}

    func evaluateJSON(_ functionBody: String) async throws -> Data {
        lock.lock()
        defer { lock.unlock() }
        guard functionBody == KpageSignIn.stateScript else {
            sent.append(functionBody)
            return Data("true".utf8)
        }
        return Data((states.count > 1 ? states.removeFirst() : states[0]).utf8)
    }

    func addInitScript(_ source: String) async {}
    func currentURL() async -> URL? { nil }
    func html() async throws -> String { "" }
    func pictureSnapshot() async -> Data? { pictureReads += 1; return Data("{}".utf8) }
    func close() async { closed = true }
}

private struct SignInFakeWeb: WebEngineProviding {
    let page: SignInFakePage
    func newPage(profile: String) async throws -> any WebPageDriving { page }
    func presentLogin(url: URL, profile: String, userAgentSuffix: String?) async throws {}
}

private final class SignInPerson: KpageSignInPrompter, @unchecked Sendable {
    private let lock = NSLock()
    private let codes: [String?]
    private(set) var asked: [String] = []
    private(set) var approvals = 0

    init(_ codes: [String?] = []) { self.codes = codes }

    func code(_ prompt: String) async -> String? {
        lock.lock()
        defer { lock.unlock() }
        asked.append(prompt)
        return asked.count <= codes.count ? codes[asked.count - 1] : nil
    }

    func approve(_ prompt: String) async {
        lock.lock()
        approvals += 1
        lock.unlock()
    }
}

/// A clock the sign-in's pauses move forward.
private final class SignInClock: @unchecked Sendable {
    private let lock = NSLock()
    private var time: TimeInterval = 0
    var now: TimeInterval { lock.lock(); defer { lock.unlock() }; return time }
    func advance(_ seconds: TimeInterval) { lock.lock(); time += seconds; lock.unlock() }
}

private let form = #"{"host":"\#(KpageSignIn.accountsHost)","path":"/login/","form":true}"#
private let waiting = #"{"host":"\#(KpageSignIn.accountsHost)","path":"/login/"}"#
private let codeStep = #"{"host":"\#(KpageSignIn.accountsHost)","path":"/login/verify","code":1,"prompt":"Enter the code we sent"}"#
private let approveStep = #"{"host":"\#(KpageSignIn.accountsHost)","path":"/login/talk","approve":true,"prompt":"Approve"}"#
private let signedIn = #"{"host":"\#(signInSite)","path":"/","account":"name@example.com"}"#

final class KpageSignInTests: XCTestCase {
    private func signIn(_ page: SignInFakePage, _ person: SignInPerson,
                        user: String = "name@example.com", password: String = "pw") async -> KpageSignIn.Outcome {
        let clock = SignInClock()
        return await KpageSignIn.signIn(web: SignInFakeWeb(page: page), profile: "test", user: user, password: password,
                                        prompter: person, now: { clock.now }, pause: { clock.advance($0) })
    }

    func testTheFormIsFilledInWithStaySignedInTicked() async {
        let page = SignInFakePage([form, waiting, signedIn])
        let outcome = await signIn(page, SignInPerson())
        XCTAssertTrue(outcome.signedIn)
        XCTAssertEqual(outcome.account, "name@example.com")
        XCTAssertEqual(page.sent.count, 1)
        XCTAssertTrue(page.sent[0].contains("\"name@example.com\"") && page.sent[0].contains("staySignedIn"))
        XCTAssertTrue(page.closed)
    }

    func testANoteTheFormShowedBeforeSendingIsNotARefusal() async {
        // The site's tip for its own mail addresses shows before and after the form is sent.
        let tip = #"{"host":"\#(KpageSignIn.accountsHost)","path":"/login/","form":true,"error":"TIP Please enter your ID"}"#
        let outcome = await signIn(SignInFakePage(Array(repeating: tip, count: 9) + [signedIn]), SignInPerson())
        XCTAssertTrue(outcome.signedIn)
    }

    func testAVerificationCodeIsAskedForAndEntered() async {
        let page = SignInFakePage([form] + Array(repeating: waiting, count: 6) + [codeStep, codeStep, signedIn])
        let person = SignInPerson(["123 456"])
        let outcome = await signIn(page, person)
        XCTAssertTrue(outcome.signedIn)
        XCTAssertEqual(person.asked, ["Enter the code we sent"])
        XCTAssertTrue(page.sent.last?.contains("\"123456\"") ?? false)
    }

    func testACodeNobodyEntersEndsTheSignIn() async {
        let page = SignInFakePage([form] + Array(repeating: waiting, count: 6) + [codeStep])
        let outcome = await signIn(page, SignInPerson([nil]))
        XCTAssertFalse(outcome.signedIn)
        XCTAssertTrue(outcome.reason.contains("not entered"))
    }

    func testAnApprovalOnThePhoneIsAnnouncedOnceAndWaitedFor() async {
        let person = SignInPerson()
        let outcome = await signIn(SignInFakePage([form] + Array(repeating: approveStep, count: 20) + [signedIn]), person)
        XCTAssertTrue(outcome.signedIn)
        XCTAssertEqual(person.approvals, 1)
    }

    func testWithNothingSavedTheFormIsNotGuessed() async {
        let page = SignInFakePage([form])
        let outcome = await signIn(page, SignInPerson(), user: "", password: "")
        XCTAssertTrue(outcome.reason.contains("none is saved"))
        XCTAssertTrue(page.sent.isEmpty)
    }

    func testARememberedAccountIsChosenWithNothingTyped() async {
        let simple = #"{"host":"\#(KpageSignIn.accountsHost)","path":"/login/simple/","remembered":["other@example.com","name@example.com Nick"],"others":3}"#
        let page = SignInFakePage([simple, waiting, signedIn])
        let outcome = await signIn(page, SignInPerson())
        XCTAssertTrue(outcome.signedIn)
        XCTAssertTrue(page.sent.first?.contains("links[1]") ?? false)
    }

    func testAPictureCheckIsAttemptedInTheHiddenPage() async {
        let picture = #"{"host":"\#(KpageSignIn.accountsHost)","path":"/login/verify","captcha":true}"#
        let page = SignInFakePage([form] + Array(repeating: waiting, count: 6) + [picture, signedIn])
        let outcome = await signIn(page, SignInPerson())
        XCTAssertTrue(outcome.signedIn)
        XCTAssertEqual(page.pictureReads, 1)
        XCTAssertTrue(page.sent.contains { $0.contains("__npiaSolvePicture") })
    }
}
