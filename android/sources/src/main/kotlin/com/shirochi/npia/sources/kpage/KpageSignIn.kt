package com.shirochi.npia.sources.kpage

import com.shirochi.npia.core.WebEngineProviding
import com.shirochi.npia.core.WebLoadState
import com.shirochi.npia.core.WebPageDriving
import kotlinx.coroutines.delay
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonPrimitive
import java.net.URLEncoder

/**
 * The kpage login of Settings: signs the app's browser in to kpage with the saved account, in a page
 * nobody sees, the way the desktop app's Log in does for each browser profile. The cookies it gets
 * are the ones downloads use.
 *
 * The site's own sign-in page is used, with "stay signed in" ticked so the sign-in lasts a month. An
 * account the browser remembers on the sign-in page is chosen with nothing typed. A verification step
 * goes to [Prompter]: the person types the code the site sent, or approves the sign-in on their phone.
 * A picture check is read in the hidden page. If the image is unclear, the site opens for manual completion.
 */
object KpageSignIn {
    const val ACCOUNTS_HOST = "accounts.\u006b\u0061\u006b\u0061\u006f.com"
    val SIGN_IN_URL = "https://$ACCOUNTS_HOST/login/?continue=" + URLEncoder.encode("${KpageHosts.SITE}/", "UTF-8")
    private val pictureScript: String by lazy {
        KpageSignIn::class.java.getResourceAsStream("/com/shirochi/npia/sources/kpage/picture.js")
            ?.bufferedReader()?.use { it.readText() }.orEmpty()
    }

    /** What a sign-in asks of the person. Both are called from the sign-in's coroutine. */
    interface Prompter {
        /** The verification code the site sent, or null when the person cancels. */
        suspend fun code(prompt: String): String?

        /** Tells the person to approve the sign-in on their phone; returns at once. */
        suspend fun approve(prompt: String)
    }

    /** `reason` is empty when the browser is signed in, as `account` when the site says who. */
    data class Outcome(val account: String, val reason: String) {
        val signedIn: Boolean get() = reason.isEmpty()
    }

    private const val STAY_SIGNED_IN = """input[name="saveSignedIn"], input[name="staySignedIn"]"""

    // Where the sign-in stands: on the site (and who is signed in), or on the sign-in host (its form,
    // the accounts it remembers, a verification step, a captcha, an error). The code boxes of a
    // verification step are marked (data-nd-code) so they can be filled in.
    internal val STATE_SCRIPT = """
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
    """.trimIndent()

    // Sets an input's value the way typing does, so the page's own scripts see it.
    private const val SET_VALUE = """
        const setValue = (input, value) => {
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.dispatchEvent(new Event('change', { bubbles: true }));
        };
        const keep = () => { for (const box of document.querySelectorAll('$STAY_SIGNED_IN')) if (!box.checked) box.click(); };
    """

    private fun literal(text: String) = Json.encodeToString(JsonPrimitive.serializer(), JsonPrimitive(text))

    internal fun fillFormScript(user: String, password: String) = """
        $SET_VALUE
        setValue(document.querySelector('input[name="loginId"]'), ${literal(user)});
        setValue(document.querySelector('input[name="password"]'), ${literal(password)});
        keep();
        const button = document.querySelector('button[type="submit"].submit') || document.querySelector('button[type="submit"]');
        if (button) button.click();
        return !!button;
    """.trimIndent()

    /** Chooses remembered account `index`, or with -1 "log in with a new account" (the last entry). */
    internal fun chooseScript(index: Int) = """
        $SET_VALUE
        keep();
        const links = $index >= 0 ? [...document.querySelectorAll('li:has(button.btn_delete) a.wrap_profile')]
            : [...document.querySelectorAll('a.wrap_profile')];
        const link = $index >= 0 ? links[$index] : links[links.length - 1];
        if (link) link.click();
        return !!link;
    """.trimIndent()

    internal fun enterCodeScript(code: String, digits: Boolean) = """
        $SET_VALUE
        const code = ${literal(code)};
        const boxes = [...document.querySelectorAll('[data-nd-code]')];
        if (${if (digits) "true" else "false"}) boxes.forEach((box, index) => setValue(box, code[index] || ''));
        else if (boxes[0]) setValue(boxes[0], code);
        const shown = (element) => element.getClientRects().length > 0;
        const button = [...document.querySelectorAll('button[type="submit"]')].find(shown)
            || [...document.querySelectorAll('button')].filter(shown)
                .find((element) => /확인|인증|다음|로그인|Confirm|Verify|Next|Log ?in/i.test(element.innerText || ''));
        if (button) button.click();
        else if (boxes[0]) boxes[0].form?.requestSubmit?.();
        return true;
    """.trimIndent()

    private class State(raw: String) {
        private val json = runCatching { Json.parseToJsonElement(raw) as? JsonObject }.getOrNull() ?: JsonObject(emptyMap())
        private fun text(key: String) = json[key]?.jsonPrimitive?.contentOrNull.orEmpty()
        private fun flag(key: String) = (json[key] as? JsonPrimitive)?.booleanOrNull ?: false
        val host = text("host")
        val path = text("path")
        val account = text("account")
        val signedOut = flag("signedOut")
        val form = flag("form")
        val remembered = (json["remembered"] as? JsonArray)?.map { it.jsonPrimitive.contentOrNull.orEmpty() }.orEmpty()
        val others = (json["others"] as? JsonPrimitive)?.intOrNull ?: 0
        val captcha = flag("captcha")
        val code = (json["code"] as? JsonPrimitive)?.intOrNull ?: 0
        val digits = flag("digits")
        val approve = flag("approve")
        val prompt = text("prompt")
        val error = text("error")
    }

    /**
     * Signs the browser in with `user` and `password` (either may be empty when the sign-in page
     * remembers the account). `now` and `pause` are the clock, replaceable in tests.
     */
    suspend fun signIn(
        web: WebEngineProviding,
        user: String,
        password: String,
        prompter: Prompter,
        waitMillis: Long = 40_000,
        now: () -> Long = System::currentTimeMillis,
        pause: suspend (Long) -> Unit = { delay(it) },
    ): Outcome {
        val page = web.newPage("kpage")
        try {
            return run(web, page, user.trim(), password, prompter, waitMillis, now, pause)
        } finally {
            runCatching { page.close() }
        }
    }

    private suspend fun run(
        web: WebEngineProviding, page: WebPageDriving, user: String, password: String, prompter: Prompter,
        waitMillis: Long, now: () -> Long, pause: suspend (Long) -> Unit,
    ): Outcome {
        try {
            if (pictureScript.isNotEmpty()) page.addInitScript(pictureScript)
            page.load(SIGN_IN_URL, WebLoadState.DOM_CONTENT_LOADED)
        } catch (e: Exception) {
            if (e is kotlinx.coroutines.CancellationException) throw e
            return Outcome("", "the sign-in page did not open (${e.message.orEmpty().take(120)})")
        }
        var deadline = now() + waitMillis
        var typed = false
        var picked = false
        var filled = false
        // A note the form shows before anything is sent (the tip for the site's own mail
        // addresses) is not a refusal.
        var before = ""
        var submitted = 0L
        var asked = 0
        var approveSaid = false
        var pictureAttempts = 0
        var pictureAt = 0L
        var pictureSubmittedAt = 0L
        var manualShown = false
        var last: State? = null
        while (now() < deadline) {
            pause(500)
            val state = try {
                State(page.evaluateJson(STATE_SCRIPT))
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                continue // the page moved on while it was being read
            }
            last = state
            if (state.host.startsWith("page.")) {
                if (state.account.isNotEmpty()) return Outcome(state.account, "")
                if (typed && !state.signedOut) return Outcome("", "")
                if (state.signedOut && !typed) return Outcome("", "the sign-in page sent the browser back signed out")
                continue
            }
            if (state.host != ACCOUNTS_HOST) continue
            if (!picked && state.path.startsWith("/login/simple")) {
                if (state.remembered.isEmpty()) {
                    if (state.others == 0) continue // the list is not drawn yet
                    if (user.isEmpty() || password.isEmpty()) return Outcome("", "the sign-in page remembers no account for this browser")
                    page.evaluateJson(chooseScript(-1))
                    picked = true
                    continue
                }
                val index = state.remembered.indexOfFirst { user.isNotEmpty() && it.contains(user, ignoreCase = true) }
                page.evaluateJson(chooseScript(maxOf(0, index)))
                picked = true
                typed = true
                submitted = now()
                continue
            }
            if (!filled && state.form) {
                if (user.isEmpty() || password.isEmpty()) {
                    return Outcome("", "the site asked for the account's password, and none is saved")
                }
                page.evaluateJson(fillFormScript(user, password))
                before = state.error
                filled = true
                typed = true
                submitted = now()
                continue
            }
            if (!filled && !picked) continue // neither the account list nor the form is drawn yet
            if (now() - submitted < 3_000) continue
            if (state.code > 0) {
                if (asked >= 3) return Outcome("", "the site did not accept the verification code")
                val prompt = if (asked > 0 && state.error.isNotEmpty()) "${state.error}\n\n${state.prompt}" else state.prompt
                asked++
                val code = prompter.code(prompt)?.filterNot { it.isWhitespace() }
                if (code.isNullOrEmpty()) return Outcome("", "the verification code was not entered")
                page.evaluateJson(enterCodeScript(code, state.digits))
                submitted = now()
                deadline = maxOf(deadline, submitted + waitMillis)
                continue
            }
            if (state.approve) {
                if (!approveSaid) {
                    approveSaid = true
                    prompter.approve(state.prompt)
                    deadline = maxOf(deadline, now() + 180_000)
                }
                continue
            }
            if (state.captcha) {
                if (manualShown) return Outcome("", "the picture check was not completed")
                if (pictureSubmittedAt != 0L && now() - pictureSubmittedAt < 10_000) continue
                pictureSubmittedAt = 0L
                if (pictureAttempts < 3 && now() - pictureAt >= 1000) {
                    pictureAttempts++
                    pictureAt = now()
                    val snapshot = page.pictureSnapshot()
                    val solved = snapshot != null && pictureScript.isNotEmpty() && runCatching {
                        page.evaluateJson("return await window.__npiaSolvePicture(${literal(snapshot)});") == "true"
                    }.getOrDefault(false)
                    if (solved) {
                        submitted = now()
                        pictureSubmittedAt = submitted
                        deadline = maxOf(deadline, submitted + waitMillis)
                    }
                    continue
                }
                if (pictureAttempts >= 3 && now() - pictureAt >= 1000) {
                    // The image could not be matched confidently. Keep the same cookie store for manual completion.
                    web.presentLogin(SIGN_IN_URL, "kpage")
                    manualShown = true
                    page.load("${KpageHosts.SITE}/", WebLoadState.DOM_CONTENT_LOADED)
                    pictureAttempts = 0
                    deadline = maxOf(deadline, now() + waitMillis)
                }
                continue
            }
            if (state.error.isNotEmpty() && state.form && state.error != before) return Outcome("", "the site stopped the sign-in: ${state.error}")
        }
        val where = last?.let { if (it.host == ACCOUNTS_HOST) it.path else it.host }.orEmpty()
        return Outcome("", if (typed) "the site wants another step ($where)" else "the sign-in form did not come up")
    }
}
