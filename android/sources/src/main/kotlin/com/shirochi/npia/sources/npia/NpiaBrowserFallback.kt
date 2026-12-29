package com.shirochi.npia.sources.npia

import com.shirochi.npia.core.ChapterRef
import com.shirochi.npia.core.CapturedResponse
import com.shirochi.npia.core.LogLevel
import com.shirochi.npia.core.SecretKey
import com.shirochi.npia.core.SharedCookies
import com.shirochi.npia.core.SourceContext
import com.shirochi.npia.core.WebLoadState
import com.shirochi.npia.core.WebLoadTimeoutException
import com.shirochi.npia.core.WebProfile
import com.shirochi.npia.core.startCapture
import com.shirochi.npia.core.waitForResponse
import com.shirochi.npia.core.withPage
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.util.concurrent.ConcurrentHashMap

/**
 * Reads a chapter the direct request could not: opens its viewer page in a web view and takes the
 * `viewer_data` response the page itself receives (the desktop's `NpiaJob._read_in_browser`).
 */
internal class NpiaBrowserFallback {
    /** One page at a time, whatever the threads. */
    private val turn = Mutex()

    /** Chapters in a row the web view could not read either, per book. */
    private val misses = ConcurrentHashMap<String, Int>()

    fun reset(bookId: String) {
        misses.remove(bookId)
    }

    suspend fun read(ref: ChapterRef, bookId: String, context: SourceContext): NpiaParser.Payload.Segments? = turn.withLock {
        if ((misses[bookId] ?: 0) >= MISSES) return null
        context.logger.log(LogLevel.INFO, "Browser fallback: opening ${ref.title} in the browser.")
        val reason = try {
            val captured = capture(ref, context)
            val payload = captured?.takeIf { it.status == 200 }?.body
                ?.takeIf { it.isNotBlank() }?.let(NpiaParser::validatePayload)
            when (payload) {
                is NpiaParser.Payload.Segments -> {
                    misses.remove(bookId)
                    context.logger.log(LogLevel.INFO, "Browser fallback: read ${ref.title}.")
                    return payload
                }
                is NpiaParser.Payload.Blocked -> payload.reason
                is NpiaParser.Payload.Invalid -> payload.reason
                null -> when {
                    captured == null -> "viewer_data response was not captured"
                    captured.status != 200 -> "viewer_data returned HTTP ${captured.status}"
                    else -> "viewer_data returned an empty body"
                }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            e.message ?: e.toString()
        }
        val count = (misses[bookId] ?: 0) + 1
        misses[bookId] = count
        context.logger.log(LogLevel.WARNING, "Browser fallback: could not read ${ref.title} ($reason).")
        if (count >= MISSES) {
            context.logger.log(
                LogLevel.WARNING,
                "Browser fallback: $count chapters in a row could not be read; not using the browser for the rest of this book.",
            )
        }
        null
    }

    private suspend fun capture(ref: ChapterRef, context: SourceContext): CapturedResponse? {
        // Only an account's key: a guest key would hide a sign-in made in the web view.
        val key = context.secrets.get(SecretKey.NPIA_LOGIN_KEY)?.takeIf { it.isNotEmpty() }
        val site = "https://${NpiaParser.HOST}/"
        val store = SharedCookies.store
        val previous = store?.cookies(site)?.get(NpiaAuth.COOKIE_NAME)
        val swap = store != null && key != null && previous != key
        if (swap) {
            store!!.remove(site, NpiaAuth.COOKIE_NAME)
            store.setCookie(site, NpiaAuth.COOKIE_NAME, key!!, "." + NpiaParser.HOST)
        }
        try {
            val pattern = "/proc/viewer_data/${ref.id}"
            return context.web.withPage(WebProfile.EXTERNAL) { page ->
                page.startCapture(listOf(pattern))
                try {
                    page.load(NpiaParser.viewerUrl(ref.id), WebLoadState.DOM_CONTENT_LOADED, WAIT_SECONDS)
                } catch (e: WebLoadTimeoutException) {
                    // The chapter may have arrived although the page is still loading.
                }
                page.waitForResponse(pattern, WAIT_SECONDS.toDouble())
            }
        } finally {
            if (swap) {
                store!!.remove(site, NpiaAuth.COOKIE_NAME)
                if (previous != null) store.setCookie(site, NpiaAuth.COOKIE_NAME, previous, "." + NpiaParser.HOST)
            }
        }
    }

    companion object {
        /** Chapters that are not bought fail the same way in the web view, a page load each. */
        const val MISSES = 3
        private const val WAIT_SECONDS = 30L
    }
}
