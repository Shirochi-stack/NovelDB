package com.shirochi.npia.core

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import java.net.URI

/** Everything an adapter may use while scraping one job. */
class SourceContext(
    val http: HttpFetching,
    val web: WebEngineProviding,
    val secrets: SecretStore,
    val settings: AppSettings,
    val logger: JobLogging = NullLogger,
    val onChapterStarted: (ChapterRef) -> Unit = {},
    /**
     * Takes each finished chapter before it is kept for the book, from any thread: the pipeline moves
     * image bytes a source already holds to disk, so a long book of picture chapters fits in memory.
     */
    val keep: (ChapterResult) -> ChapterResult = { it },
    /**
     * A source that downloads a chapter's images itself (addresses that run out before the image step)
     * reports each one as it arrives, from any thread: `position` in the chapter (from 0) of `total`,
     * its file name, size and the seconds it took. The pipeline writes the image's log line then (and
     * the chapter's progress lines), while the chapters are still being read; without the report the
     * image shows up only at the image step.
     */
    val onImage: (chapter: ChapterRef, position: Int, total: Int, filename: String, bytes: Int, seconds: Double) -> Unit =
        { _, _, _, _, _, _ -> },
    /** OCR for kpage novels served as page images; null where the platform has none. */
    val ocr: PageOcrProviding? = null,
    /**
     * Called once per chapter as soon as its result is known, from any thread. Adapters that
     * override `parseChapters` must call it too, or progress jumps from 0 to done at the end.
     */
    val onChapter: (ChapterResult) -> Unit = {},
) {
    fun shared(source: SourceId): SharedSettings = settings.effective(source)
}

/** What `SourceAdapter.unlock` did with one paid chapter. */
sealed class UnlockResult {
    /** The chapter is open to the account now; `with` says what paid for it ("a gift ticket"). */
    data class Unlocked(val with: String) : UnlockResult()

    /** Nothing the account holds opens it; nothing was bought. */
    data class NoTicket(val reason: String) : UnlockResult()

    /** The account is signed out, so no chapter of this book can be unlocked. */
    data object SignedOut : UnlockResult()

    /** This source has no purchase step. */
    data object Unsupported : UnlockResult()
}

/**
 * One source. Mirrors `_<source>_parse_book` / `_parse_chapter` / `_parse_chapter_batch` in the
 * desktop `external_scraper.py` (and `downloader_core.py` for npia), and `SourceAdapter` in the
 * iOS `NpiaKit`.
 */
interface SourceAdapter {
    val id: SourceId
    val tier: SourceTier

    fun matches(url: String): Boolean

    /**
     * Hosts of the sites this adapter downloads from, as a person browses them (no API or image
     * hosts), lower case. A host covers its subdomains. Empty for adapters that take any page the
     * script engines list (`reader`) and for sources that are not ported yet.
     */
    val sites: Set<String> get() = emptySet()

    /** True when `host` (lower case, no port) belongs to one of this adapter's sites. */
    fun ownsSite(host: String): Boolean = sites.any { host == it || host.endsWith(".$it") }

    /**
     * The address a matching link is read (and kept in the queue and link cart) under. Sites that serve
     * the same book from several hosts, such as a phone site next to the desktop one, answer with one
     * of them so a link found in the Browser tab downloads like any other. The default keeps the link.
     */
    fun canonicalUrl(url: String): String = url

    suspend fun parseBook(url: String, context: SourceContext): BookInfo

    suspend fun parseChapter(ref: ChapterRef, book: BookInfo, context: SourceContext): ChapterResult

    /**
     * The adapter that read `book`. An adapter that hands a URL over to other site engines when its
     * own parsing fails (the engine chain) names the one that succeeded, so the pipeline applies
     * that source's settings; every other adapter is its own owner.
     */
    fun owner(book: BookInfo): SourceAdapter = this

    /**
     * Auto purchase: unlocks the paid chapter `ref` with what the account already holds (a gift or
     * wait-for-free ticket), never with money. The default has no purchase step.
     */
    suspend fun unlock(ref: ChapterRef, book: BookInfo, context: SourceContext): UnlockResult = UnlockResult.Unsupported

    /**
     * Defaults to `parseChapter` with `threads` concurrent workers, each pausing for the rate
     * limit after every chapter like the desktop scraper; override for batch APIs.
     */
    suspend fun parseChapters(refs: List<ChapterRef>, book: BookInfo, context: SourceContext): List<ChapterResult> =
        parseConcurrently(refs, context) { ref -> parseChapter(ref, book, context) }
}

/** Waits before each immediate retry of a chapter that failed on the network: 5 s, then 15 s. */
private val CHAPTER_RETRY_MILLIS = longArrayOf(5_000, 15_000)

/** A failure the network may not repeat: a lost connection, a timeout, a busy server (429, 5xx). */
private val TRANSIENT = Regex("connection|timed? ?out|timeout|reset|refused|unreachable|broken pipe|\\b(429|50[0234])\\b", RegexOption.IGNORE_CASE)

/**
 * One chapter: `read`, again after a pause when it failed on the network (the end-of-book retry passes
 * still follow for what fails here too). Exceptions become `Failed`.
 */
private suspend fun readWithRetries(ref: ChapterRef, context: SourceContext, read: suspend (ChapterRef) -> ChapterResult): ChapterResult {
    var attempt = 0
    while (true) {
        val result = try {
            read(ref)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            ChapterResult.Failed(ref, e.message ?: e.toString())
        }
        if (result !is ChapterResult.Failed || attempt >= CHAPTER_RETRY_MILLIS.size || !TRANSIENT.containsMatchIn(result.message)) return result
        val wait = CHAPTER_RETRY_MILLIS[attempt++]
        context.logger.log(LogLevel.WARNING, "Chapter ${ref.index}: ${result.message.take(160)}; retry $attempt of ${CHAPTER_RETRY_MILLIS.size} in ${wait / 1000} s")
        delay(wait)
    }
}

/**
 * Runs `read` over `refs` with `threads` workers. Each worker sleeps one rate-limit delay after a
 * chapter (except the last), reports it through `onChapter`, and failures become `Failed`.
 * `spaced`: the delay is between chapter starts across all workers instead (one chapter begins per
 * delay, whatever the threads), for sites no built-in scraper knows the limits of.
 */
suspend fun SourceAdapter.parseConcurrently(
    refs: List<ChapterRef>,
    context: SourceContext,
    spaced: Boolean = false,
    read: suspend (ChapterRef) -> ChapterResult,
): List<ChapterResult> = coroutineScope {
    val shared = context.shared(id)
    val permits = Semaphore(shared.threads.coerceAtLeast(1))
    val last = refs.lastOrNull()
    val gate = Mutex()
    var nextStart = 0L
    refs.map { ref ->
        async {
            permits.withPermit {
                if (spaced) {
                    // Take the next start time, then wait for it outside the lock.
                    val wait = gate.withLock {
                        val now = System.currentTimeMillis()
                        val start = maxOf(now, nextStart)
                        nextStart = start + (shared.chapterDelay() * 1000).toLong()
                        start - now
                    }
                    if (wait > 0) delay(wait)
                }
                context.onChapterStarted(ref)
                val result = context.keep(readWithRetries(ref, context, read))
                context.onChapter(result)
                if (!spaced && ref !== last && result !is ChapterResult.Refused) shared.pauseBetweenChapters()
                result
            }
        }
    }.awaitAll()
}

/** Lower-cased host without a leading `www.`, or "" when the URL has none. */
fun bareHost(url: String): String {
    val host = runCatching { URI(url.trim()).host }.getOrNull()?.lowercase() ?: return ""
    return host.removePrefix("www.")
}
