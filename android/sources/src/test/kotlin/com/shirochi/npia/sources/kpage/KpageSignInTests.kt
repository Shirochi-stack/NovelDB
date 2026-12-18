package com.shirochi.npia.sources.kpage

import com.shirochi.npia.core.WebEngineProviding
import com.shirochi.npia.core.WebLoadState
import com.shirochi.npia.core.WebPageDriving
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

private const val SITE = "page.\u006b\u0061\u006b\u0061\u006f.com"

/** The sign-in host as the sign-in sees it: `states` answer the state script in turn (the last repeats). */
private class SignInPage(vararg states: String) : WebPageDriving {
    private val states = states.toMutableList()
    val sent = mutableListOf<String>()
    var closed = false
    var pictureReads = 0

    override suspend fun load(url: String, until: WebLoadState, timeoutSeconds: Long) {}

    override suspend fun evaluateJson(functionBody: String): String {
        if (functionBody != KpageSignIn.STATE_SCRIPT) {
            sent += functionBody
            return "true"
        }
        return if (states.size > 1) states.removeAt(0) else states[0]
    }

    override suspend fun addInitScript(source: String) {}
    override suspend fun currentUrl(): String? = null
    override suspend fun html(): String = ""
    override suspend fun pictureSnapshot(): String? { pictureReads++; return "{}" }
    override suspend fun close() { closed = true }
}

private class Web(val page: SignInPage) : WebEngineProviding {
    override suspend fun newPage(profile: String): WebPageDriving = page
    override suspend fun presentLogin(url: String, profile: String, userAgentSuffix: String?) {}
}

private class Person(private vararg val codes: String?) : KpageSignIn.Prompter {
    val asked = mutableListOf<String>()
    var approvals = 0

    override suspend fun code(prompt: String): String? {
        asked += prompt
        return codes.getOrNull(asked.size - 1)
    }

    override suspend fun approve(prompt: String) {
        approvals++
    }
}

private val form = """{"host":"${KpageSignIn.ACCOUNTS_HOST}","path":"/login/","form":true}"""
private val waiting = """{"host":"${KpageSignIn.ACCOUNTS_HOST}","path":"/login/"}"""
private val codeStep = """{"host":"${KpageSignIn.ACCOUNTS_HOST}","path":"/login/verify","code":1,"prompt":"Enter the code we sent"}"""
private val approveStep = """{"host":"${KpageSignIn.ACCOUNTS_HOST}","path":"/login/talk","approve":true,"prompt":"Approve on your phone"}"""
private val signedIn = """{"host":"$SITE","path":"/","account":"name@example.com"}"""

class KpageSignInTests {
    private var clock = 0L

    private suspend fun signIn(page: SignInPage, person: Person, user: String = "name@example.com", password: String = "pw") =
        KpageSignIn.signIn(Web(page), user, password, person, now = { clock }, pause = { clock += it })

    @Test
    fun theFormIsFilledInWithStaySignedInTicked() = runTest {
        val page = SignInPage(form, waiting, signedIn)
        val outcome = signIn(page, Person())
        assertTrue(outcome.signedIn)
        assertEquals("name@example.com", outcome.account)
        assertTrue(page.sent.single().contains("\"name@example.com\"") && page.sent.single().contains("staySignedIn"))
        assertTrue(page.closed)
    }

    @Test
    fun aNoteTheFormShowedBeforeSendingIsNotARefusal() = runTest {
        // The site's tip for its own mail addresses shows before and after the form is sent.
        val tip = """{"host":"${KpageSignIn.ACCOUNTS_HOST}","path":"/login/","form":true,"error":"TIP Please enter your ID"}"""
        val page = SignInPage(tip, tip, tip, tip, tip, tip, tip, tip, tip, signedIn)
        assertTrue(signIn(page, Person()).signedIn)
    }

    @Test
    fun aVerificationCodeIsAskedForAndEntered() = runTest {
        val page = SignInPage(form, waiting, waiting, waiting, waiting, waiting, waiting, codeStep, codeStep, signedIn)
        val person = Person("123 456")
        assertTrue(signIn(page, person).signedIn)
        assertEquals(listOf("Enter the code we sent"), person.asked)
        assertTrue(page.sent.last().contains("\"123456\""))
    }

    @Test
    fun aCodeNobodyEntersEndsTheSignIn() = runTest {
        val page = SignInPage(form, waiting, waiting, waiting, waiting, waiting, waiting, codeStep)
        val outcome = signIn(page, Person(null))
        assertFalse(outcome.signedIn)
        assertTrue(outcome.reason.contains("not entered"))
    }

    @Test
    fun anApprovalOnThePhoneIsAnnouncedOnceAndWaitedFor() = runTest {
        val states = arrayOf(form) + Array(20) { approveStep } + signedIn
        val person = Person()
        assertTrue(signIn(SignInPage(*states), person).signedIn)
        assertEquals(1, person.approvals)
    }

    @Test
    fun withNothingSavedTheFormIsNotGuessed() = runTest {
        val page = SignInPage(form)
        val outcome = signIn(page, Person(), user = "", password = "")
        assertTrue(outcome.reason.contains("none is saved"))
        assertTrue(page.sent.isEmpty())
    }

    @Test
    fun aRememberedAccountIsChosenWithNothingTyped() = runTest {
        val simple = """{"host":"${KpageSignIn.ACCOUNTS_HOST}","path":"/login/simple/","remembered":["other@example.com","name@example.com Nick"],"others":3}"""
        val page = SignInPage(simple, waiting, signedIn)
        assertTrue(signIn(page, Person()).signedIn)
        assertTrue(page.sent.single().contains("links[1]"))
    }

    @Test
    fun aPictureCheckIsAttemptedInTheHiddenPage() = runTest {
        val picture = """{"host":"${KpageSignIn.ACCOUNTS_HOST}","path":"/login/verify","captcha":true}"""
        val page = SignInPage(form, waiting, waiting, waiting, waiting, waiting, waiting, picture, signedIn)
        assertTrue(signIn(page, Person()).signedIn)
        assertEquals(1, page.pictureReads)
        assertTrue(page.sent.any { it.contains("__npiaSolvePicture") })
    }
}
