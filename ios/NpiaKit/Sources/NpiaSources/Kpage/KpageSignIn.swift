import Foundation
import NpiaCore

/// What a kpage sign-in asks of the person. Both are called from the sign-in's task.
public protocol KpageSignInPrompter: Sendable {
    /// The verification code the site sent, or nil when the person cancels.
    func code(_ prompt: String) async -> String?
    /// Tells the person to approve the sign-in on their phone; returns at once.
    func approve(_ prompt: String) async
}

/// The kpage login of Settings: signs the app's browser in to kpage with the saved account, in a page
/// nobody sees, the way the desktop app's Log in does for each browser profile. The cookies it gets
/// are the ones downloads use.
///
/// The site's own sign-in page is used, with "stay signed in" ticked so the sign-in lasts a month. An
/// account the browser remembers on the sign-in page is chosen with nothing typed. A verification step
/// goes to the prompter: the person types the code the site sent, or approves the sign-in on
/// their phone. A picture check is read in the hidden page; unclear images open for manual completion.
public enum KpageSignIn {
    private static var pictureScript: String {
        guard let url = Bundle.module.url(forResource: "picture", withExtension: "js", subdirectory: "Resources")
            ?? Bundle.module.url(forResource: "picture", withExtension: "js") else { return "" }
        return (try? String(contentsOf: url, encoding: .utf8)) ?? ""
    }
    public static let accountsHost = "accounts.\u{6b}\u{61}\u{6b}\u{61}\u{6f}.com"
    public static var signInURL: URL {
        let next = (KpageHosts.site + "/").addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? ""
        return URL(string: "https://\(accountsHost)/login/?continue=\(next)")!
    }

    /// `reason` is empty when the browser is signed in, `account` when the site says who.
    public struct Outcome: Sendable, Equatable {
        public var account: String
        public var reason: String
        public var signedIn: Bool { reason.isEmpty }
        public init(account: String, reason: String) {
            self.account = account
            self.reason = reason
        }
    }

    static let staySignedIn = #"input[name="saveSignedIn"], input[name="staySignedIn"]"#

    // Where the sign-in stands: on the site (and who is signed in), or on the sign-in host (its form,
    // the accounts it remembers, a verification step, a captcha, an error). The code boxes of a
    // verification step are marked (data-nd-code) so they can be filled in.
    static let stateScript = #"""
    const shown = (element) => !!element && element.getClientRects().length > 0
        && getComputedStyle(element).visibility !== 'hidden';
    const out = { host: location.hostname, path: location.pathname };
    if (location.hostname.startsWith('page.')) {
        try {
            const api = 'https://bff-' + location.host + '/api/gateway/api/v1/user/get_profile';
            const response = await fetch(api, { method: 'POST', credentials: 'include' });
            let data = null;
            try { data = await response.json(); } catch (e) {}
            const seen = new Set();
            const find = (value) => {
                if (!value || typeof value !== 'object' || seen.has(value)) return null;
                seen.add(value);
                if (typeof value.email === 'string' || typeof value.nickname === 'string') return value;
                for (const child of Object.values(value)) { const found = find(child); if (found) return found; }
                return null;
            };
            const user = find(data) || {};
            out.account = String(user.email || user.nickname || '');
            out.signedOut = response.status === 401 || /authorize|login/i.test(String((data || {}).message_key || ''));
        } catch (e) {}
        return out;
    }
    out.form = !!document.querySelector('input[name="loginId"]');
    out.remembered = [...document.querySelectorAll('li:has(button.btn_delete) a.wrap_profile')]
        .map((link) => (link.innerText || '').trim());
    out.others = document.querySelectorAll('a.wrap_profile').length;
    // The picture puzzle (a map to tap) sits in a large frame in a pop-up; the form has no frames.
    out.captcha = [...document.querySelectorAll('iframe[src*="captcha" i], iframe[src*="kaptcha" i], iframe[title*="captcha" i], [class*="captcha" i], [class*="kaptcha" i], [id*="captcha" i], [id*="kaptcha" i]')].some(shown)
        || [...document.querySelectorAll('iframe')].filter(shown).some((frame) => frame.offsetWidth > 150 && frame.offsetHeight > 150);
    const skip = ['hidden', 'checkbox', 'radio', 'submit', 'button', 'password', 'email'];
    const looks = (input) => /one-time-code/i.test(input.autocomplete || '')
        || /numeric|tel/i.test(input.inputMode || '') || ['tel', 'number'].includes(input.type)
        || /code|otp|passcode|number|auth|cert|verif|인증|번호/i.test(
            [input.name, input.id, input.placeholder, input.getAttribute('aria-label') || ''].join(' '));
    const boxes = [...document.querySelectorAll('input')].filter(shown)
        .filter((input) => !skip.includes(input.type) && input.name !== 'loginId' && looks(input));
    document.querySelectorAll('[data-nd-code]').forEach((input) => input.removeAttribute('data-nd-code'));
    boxes.forEach((input, index) => input.setAttribute('data-nd-code', String(index)));
    out.code = boxes.length;
    out.digits = boxes.length > 1 && boxes.every((input) => input.maxLength === 1);
    const lines = [...document.querySelectorAll('h1, h2, h3, h4, p, strong, label, [class*="desc" i], [class*="tit" i]')]
        .filter(shown).map((element) => (element.innerText || '').trim()).filter(Boolean);
    out.prompt = [...new Set(lines)].slice(0, 6).join('\n').slice(0, 500);
    const text = document.body ? (document.body.innerText || '') : '';
    out.approve = !boxes.length && !out.form && /\uCE74\uCE74\uC624\uD1A1|Ka\u006baoTalk/i.test(text) && /승인|확인|인증|approve|confirm|verif/i.test(text);
    out.error = ([...document.querySelectorAll('.desc_error, [class*="error" i], [role="alertdialog"], .layer_body, .kc_layer_body')].filter(shown).filter((element) => !element.closest('[class*="tip" i]'))
        .map((element) => (element.innerText || '').trim()).filter(Boolean)[0] || '').slice(0, 160);
    return out;
    """#

    // Sets an input's value the way typing does, so the page's own scripts see it.
    static let setValue = #"""
    const setValue = (input, value) => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
    };
    """# + "\nconst keep = () => { for (const box of document.querySelectorAll('\(staySignedIn)')) if (!box.checked) box.click(); };\n"

    static func literal(_ text: String) -> String {
        let data = (try? JSONSerialization.data(withJSONObject: [text], options: [.fragmentsAllowed])) ?? Data("[\"\"]".utf8)
        let array = String(decoding: data, as: UTF8.self)
        return String(array.dropFirst().dropLast())
    }

    static func fillFormScript(user: String, password: String) -> String {
        setValue + """
        setValue(document.querySelector('input[name="loginId"]'), \(literal(user)));
        setValue(document.querySelector('input[name="password"]'), \(literal(password)));
        keep();
        const button = document.querySelector('button[type="submit"].submit') || document.querySelector('button[type="submit"]');
        if (button) button.click();
        return !!button;
        """
    }

    /// Chooses remembered account `index`, or with -1 "log in with a new account" (the last entry).
    static func chooseScript(_ index: Int) -> String {
        setValue + """
        keep();
        const links = \(index) >= 0 ? [...document.querySelectorAll('li:has(button.btn_delete) a.wrap_profile')]
            : [...document.querySelectorAll('a.wrap_profile')];
        const link = \(index) >= 0 ? links[\(index)] : links[links.length - 1];
        if (link) link.click();
        return !!link;
        """
    }

    static func enterCodeScript(_ code: String, digits: Bool) -> String {
        setValue + """
        const code = \(literal(code));
        const boxes = [...document.querySelectorAll('[data-nd-code]')];
        if (\(digits ? "true" : "false")) boxes.forEach((box, index) => setValue(box, code[index] || ''));
        else if (boxes[0]) setValue(boxes[0], code);
        const shown = (element) => element.getClientRects().length > 0;
        const button = [...document.querySelectorAll('button[type="submit"]')].find(shown)
            || [...document.querySelectorAll('button')].filter(shown)
                .find((element) => /확인|인증|다음|로그인|Confirm|Verify|Next|Log ?in/i.test(element.innerText || ''));
        if (button) button.click();
        else if (boxes[0] && boxes[0].form && boxes[0].form.requestSubmit) boxes[0].form.requestSubmit();
        return true;
        """
    }

    struct State {
        var host = "", path = "", account = "", prompt = "", error = ""
        var signedOut = false, form = false, captcha = false, digits = false, approve = false
        var remembered: [String] = []
        var others = 0, code = 0

        init(_ data: Data) {
            guard let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return }
            func text(_ key: String) -> String { json[key] as? String ?? "" }
            func flag(_ key: String) -> Bool { json[key] as? Bool ?? false }
            func number(_ key: String) -> Int { (json[key] as? NSNumber)?.intValue ?? 0 }
            host = text("host"); path = text("path"); account = text("account")
            prompt = text("prompt"); error = text("error")
            signedOut = flag("signedOut"); form = flag("form"); captcha = flag("captcha")
            digits = flag("digits"); approve = flag("approve")
            remembered = json["remembered"] as? [String] ?? []
            others = number("others"); code = number("code")
        }
    }

    /// Signs the browser in with `user` and `password` (either may be empty when the sign-in page
    /// remembers the account). `now` and `pause` are the clock, replaceable in tests.
    public static func signIn(
        web: any WebEngineProviding,
        profile: String,
        user: String,
        password: String,
        prompter: any KpageSignInPrompter,
        wait: TimeInterval = 40,
        now: @escaping @Sendable () -> TimeInterval = { Date().timeIntervalSince1970 },
        pause: @escaping @Sendable (TimeInterval) async -> Void = { seconds in
            _ = try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
        }
    ) async -> Outcome {
        let page: any WebPageDriving
        do {
            page = try await web.newPage(profile: profile)
        } catch {
            return Outcome(account: "", reason: "the browser did not open (\(error.localizedDescription))")
        }
        let outcome = await run(web, page, profile: profile, user: user.trimmingCharacters(in: .whitespaces), password: password,
                                prompter: prompter, wait: wait, now: now, pause: pause)
        await page.close()
        return outcome
    }

    private static func run(
        _ web: any WebEngineProviding, _ page: any WebPageDriving, profile: String,
        user: String, password: String, prompter: any KpageSignInPrompter,
        wait: TimeInterval, now: @Sendable () -> TimeInterval, pause: @Sendable (TimeInterval) async -> Void
    ) async -> Outcome {
        do {
            if !pictureScript.isEmpty { await page.addInitScript(pictureScript) }
            try await page.load(signInURL, until: .domContentLoaded, timeout: 0)
        } catch {
            return Outcome(account: "", reason: "the sign-in page did not open (\(String(error.localizedDescription.prefix(120))))")
        }
        var deadline = now() + wait
        var typed = false, picked = false, filled = false, approveSaid = false
        var submitted: TimeInterval = 0
        var asked = 0
        var pictureAttempts = 0
        var pictureAt: TimeInterval = 0
        var pictureSubmittedAt: TimeInterval = 0
        var manualShown = false
        // A note the form shows before anything is sent (the tip for the site's own mail addresses)
        // is not a refusal.
        var before = ""
        var last: State?
        while now() < deadline {
            if Task.isCancelled { return Outcome(account: "", reason: "stopped") }
            await pause(0.5)
            guard let data = try? await page.evaluateJSON(stateScript) else { continue } // the page moved on
            let state = State(data)
            last = state
            if state.host.hasPrefix("page.") {
                if !state.account.isEmpty { return Outcome(account: state.account, reason: "") }
                if typed && !state.signedOut { return Outcome(account: "", reason: "") }
                if state.signedOut && !typed { return Outcome(account: "", reason: "the sign-in page sent the browser back signed out") }
                continue
            }
            if state.host != accountsHost { continue }
            if !picked && state.path.hasPrefix("/login/simple") {
                if state.remembered.isEmpty {
                    if state.others == 0 { continue } // the list is not drawn yet
                    if user.isEmpty || password.isEmpty {
                        return Outcome(account: "", reason: "the sign-in page remembers no account for this browser")
                    }
                    _ = try? await page.evaluateJSON(chooseScript(-1))
                    picked = true
                    continue
                }
                var index = 0
                if !user.isEmpty, let found = state.remembered.firstIndex(where: { $0.range(of: user, options: .caseInsensitive) != nil }) {
                    index = found
                }
                _ = try? await page.evaluateJSON(chooseScript(index))
                picked = true
                typed = true
                submitted = now()
                continue
            }
            if !filled && state.form {
                if user.isEmpty || password.isEmpty {
                    return Outcome(account: "", reason: "the site asked for the account's password, and none is saved")
                }
                _ = try? await page.evaluateJSON(fillFormScript(user: user, password: password))
                before = state.error
                filled = true
                typed = true
                submitted = now()
                continue
            }
            if !filled && !picked { continue } // neither the account list nor the form is drawn yet
            if now() - submitted < 3 { continue }
            if state.code > 0 {
                if asked >= 3 { return Outcome(account: "", reason: "the site did not accept the verification code") }
                let prompt = asked > 0 && !state.error.isEmpty ? "\(state.error)\n\n\(state.prompt)" : state.prompt
                asked += 1
                let code = (await prompter.code(prompt))?.filter { !$0.isWhitespace } ?? ""
                if code.isEmpty { return Outcome(account: "", reason: "the verification code was not entered") }
                _ = try? await page.evaluateJSON(enterCodeScript(code, digits: state.digits))
                submitted = now()
                deadline = max(deadline, submitted + wait)
                continue
            }
            if state.approve {
                if !approveSaid {
                    approveSaid = true
                    await prompter.approve(state.prompt)
                    deadline = max(deadline, now() + 180)
                }
                continue
            }
            if state.captcha {
                if manualShown { return Outcome(account: "", reason: "the picture check was not completed") }
                if pictureSubmittedAt != 0 && now() - pictureSubmittedAt < 10 { continue }
                pictureSubmittedAt = 0
                if pictureAttempts < 3 && now() - pictureAt >= 1 {
                    pictureAttempts += 1
                    pictureAt = now()
                    var solved = false
                    if let snap = await page.pictureSnapshot(), !pictureScript.isEmpty,
                       let raw = String(data: snap, encoding: .utf8),
                       let result = try? await page.evaluateJSON("return await window.__npiaSolvePicture(\(literal(raw)));") {
                        solved = result == Data("true".utf8)
                    }
                    if solved {
                        submitted = now()
                        pictureSubmittedAt = submitted
                        deadline = max(deadline, submitted + wait)
                    }
                    continue
                }
                if pictureAttempts >= 3 && now() - pictureAt >= 1 {
                    try? await web.presentLogin(url: signInURL, profile: profile, userAgentSuffix: nil)
                    manualShown = true
                    try? await page.load(URL(string: KpageHosts.site + "/")!, until: .domContentLoaded, timeout: 0)
                    pictureAttempts = 0
                    deadline = max(deadline, now() + wait)
                }
                continue
            }
            if !state.error.isEmpty && state.form && state.error != before {
                return Outcome(account: "", reason: "the site stopped the sign-in: \(state.error)")
            }
        }
        let place = last.map { $0.host == accountsHost ? $0.path : $0.host } ?? ""
        return Outcome(account: "", reason: typed ? "the site wants another step (\(place))" : "the sign-in form did not come up")
    }
}
