package com.shirochi.npia.sources.kpage

import com.shirochi.npia.core.BookInfo
import com.shirochi.npia.core.ChapterContent
import com.shirochi.npia.core.ChapterRef
import com.shirochi.npia.core.ChapterResult
import com.shirochi.npia.core.ImageRef
import com.shirochi.npia.core.LogLevel
import com.shirochi.npia.core.PageOcrProviding
import com.shirochi.npia.core.SourceAdapter
import com.shirochi.npia.core.SourceContext
import com.shirochi.npia.core.SourceException
import com.shirochi.npia.core.SourceId
import com.shirochi.npia.core.SourceTier
import com.shirochi.npia.core.UnlockResult
import com.shirochi.npia.core.WebLoadState
import com.shirochi.npia.core.WebProfile
import com.shirochi.npia.core.evaluate
import com.shirochi.npia.core.waitFor
import com.shirochi.npia.core.withPage
import com.shirochi.npia.sources.websupport.WebHtml
import com.shirochi.npia.sources.websupport.WebRegex
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.delay
import com.shirochi.npia.core.parseConcurrently
import com.shirochi.npia.core.readWithRetries
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import java.net.URI

/** Hosts and endpoints for the kpage source (escaped so the provider name stays out of the repo). */
internal object KpageHosts {
    const val SITE_HOST = "page.\u006b\u0061\u006b\u0061\u006f.com"
    const val API_HOST = "bff-page.\u006b\u0061\u006b\u0061\u006f.com"
    const val SITE = "https://$SITE_HOST"
    const val API = "https://$API_HOST"

    const val USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

    fun apiHeaders(): Map<String, String> = mapOf(
        "User-Agent" to USER_AGENT,
        "Referer" to "$SITE/",
        "Origin" to SITE,
        "Accept" to "application/json, text/plain, */*",
    )
}

private class KpageBookPage(val html: String, val tags: List<String>)

private class KpageApiResult(val status: Int, val body: ByteArray)

/**
 * kpage: metadata from the rendered content page (web engine), episode list and viewer data from
 * the site's JSON gateway (plain HTTP, browser fallback), text chunks as JSON paragraph lists, and
 * image-only episodes as image pages. Paid episodes the account cannot open are refused. With auto
 * purchase on, `unlock` opens them with the account's free tickets first; nothing is ever paid for.
 */
class KpageAdapter : SourceAdapter {
    override val id = SourceId.KPAGE
    override val tier = SourceTier.LIGHT_BROWSER
    override val sites: Set<String> = setOf(KpageHosts.SITE_HOST)

    override fun matches(url: String): Boolean {
        val uri = runCatching { URI(url.trim()) }.getOrNull() ?: return false
        val scheme = uri.scheme?.lowercase() ?: return false
        if (scheme != "http" && scheme != "https") return false
        if ((uri.host ?: "").lowercase() != KpageHosts.SITE_HOST) return false
        return WebRegex.matches("^/content/\\d+", uri.path ?: "")
    }

    // Book

    override suspend fun parseBook(url: String, context: SourceContext): BookInfo {
        val seriesId = KpageParsing.seriesId(url) ?: throw SourceException.UnsupportedUrl(url)
        context.logger.log(LogLevel.INFO, "[kpage] Navigating to: $url")
        claimed.remove(seriesId)  // a new download asks again for the book's gift and waiting tickets
        ocrUnavailable = null

        val aboutUrl: String? = runCatching {
            val uri = URI(url)
            URI(uri.scheme, uri.authority, uri.path, "tab_type=about", null).toString()
        }.getOrNull()

        val loaded: KpageBookPage = context.web.withPage(WebProfile.EXTERNAL) { page ->
            page.load(url, WebLoadState.DOM_CONTENT_LOADED, 30)
            // The page is a SPA; wait for the title block to render.
            try {
                page.waitFor(
                    "document.querySelector('h2') && document.querySelector('meta[property=\"og:title\"]')",
                    timeoutSeconds = 12.0,
                )
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // Keep going with whatever rendered.
            }
            delay(1000)
            val html = page.html()

            var tags: List<String> = emptyList()
            if (aboutUrl != null) {
                tags = try {
                    page.load(aboutUrl, WebLoadState.DOM_CONTENT_LOADED, 15)
                    delay(1500)
                    page.evaluate<List<String>>(TAG_SCRIPT)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    emptyList()
                }
            }
            KpageBookPage(html, tags)
        }

        val meta = KpageParsing.parseMetadata(loaded.html)
        if (meta.title.isEmpty()) throw SourceException.Parse("Could not extract the title")
        context.logger.log(LogLevel.INFO, "[kpage] Title: ${meta.title}, author: ${meta.author}")

        // Episode list: one request returns every episode.
        val listUrl = "${KpageHosts.API}/api/gateway/api/v2/content/product/list?series_id=$seriesId" +
            "&cursor_index=0&cursor_direction=ANCHOR&window_size=10000&sort_opt=asc"
        val listing = fetchApi(listUrl, url, context)
        val episodes = KpageParsing.parseEpisodes(listing.body)
        if (episodes.isEmpty()) {
            context.logger.log(LogLevel.WARNING, "[kpage] No episodes found (HTTP ${listing.status}).")
        }

        val chapters = episodes.mapIndexed { offset, episode ->
            val viewer = "${KpageHosts.SITE}/content/$seriesId/viewer/${episode.productId}"
            val title = if (episode.fullName.isEmpty()) episode.shortName else episode.fullName
            ChapterRef(
                id = episode.productId.toString(), index = offset + 1, title = title,
                url = viewer, isPaid = !episode.isAccessible,
            )
        }
        val rentedOrBought = episodes.count { it.isAccessible && !it.isFree }
        if (rentedOrBought > 0) {
            context.logger.log(LogLevel.INFO, "[kpage] Detected $rentedOrBought rented/purchased episode(s) as accessible.")
        }

        var coverText = meta.cover
        if (coverText.startsWith("//")) coverText = "https:$coverText"
        return BookInfo(
            source = id, id = seriesId, url = url, title = meta.title,
            author = meta.author.ifEmpty { null },
            synopsis = meta.description.ifEmpty { null },
            coverUrl = coverText.ifEmpty { null },
            tags = loaded.tags, language = "ko", chapters = chapters,
        )
    }

    // Chapters

    override suspend fun parseChapter(ref: ChapterRef, book: BookInfo, context: SourceContext): ChapterResult =
        readChapter(ref, book, context, 0)

    /** Concurrent like the default, plus the optional cross-chapter duplicate image removal. */
    override suspend fun parseChapters(refs: List<ChapterRef>, book: BookInfo, context: SourceContext): List<ChapterResult> {
        val options = context.settings.sources.kpage
        val leading = if (options.dedupeImages) options.dedupeLeadingImages.coerceIn(1, 10) else 0

        val read = if (options.ocrPages && context.ocr != null) {
            readReadingInBackground(refs, book, context, leading)
        } else {
            parseConcurrently(refs, context) { ref -> readChapter(ref, book, context, leading) }
        }
        // Every OCR episode starts with the book's cover: it stays in the first chapter only.
        val ordered = if (options.ocrPages) dropRepeatedCovers(read) else read
        if (leading <= 0) return ordered

        val contents = ordered.mapNotNull { (it as? ChapterResult.Content)?.content }
        val deduped = KpageParsing.removeDuplicateLeadingImages(contents, leading)
        var cursor = 0
        return ordered.map { result ->
            if (result is ChapterResult.Content && cursor < deduped.size) {
                ChapterResult.Content(deduped[cursor++])
            } else {
                result
            }
        }
    }

    /**
     * Like [parseConcurrently], but a chapter's OCR runs on one background worker while the next
     * chapter downloads and the rate-limit pause runs, instead of before them. At most two chapters
     * hold their pages at a time (one being read, one waiting), so pages do not pile up in memory.
     */
    private suspend fun readReadingInBackground(
        refs: List<ChapterRef>, book: BookInfo, context: SourceContext, leading: Int,
    ): List<ChapterResult> = coroutineScope {
        val shared = context.shared(id)
        val permits = Semaphore(shared.threads.coerceAtLeast(1))
        val slots = Semaphore(2)
        val reader = Mutex()
        val reading = java.util.concurrent.ConcurrentHashMap<String, suspend () -> ChapterResult>()
        val last = refs.lastOrNull()
        refs.map { ref ->
            async {
                val job: Deferred<ChapterResult> = permits.withPermit {
                    context.onChapterStarted(ref)
                    slots.acquire()
                    val first = try {
                        readWithRetries(ref, context) { readChapter(it, book, context, leading, reading) }
                    } catch (e: Throwable) {
                        slots.release()
                        throw e
                    }
                    val finish = reading.remove(ref.id)
                    val job = if (finish == null) {
                        slots.release()
                        val result = context.keep(first)
                        context.onChapter(result)
                        CompletableDeferred(result)
                    } else {
                        async(Dispatchers.Default) {
                            val result = try {
                                reader.withLock { finish() }
                            } finally {
                                slots.release()
                            }
                            context.keep(result).also { context.onChapter(it) }
                        }
                    }
                    if (ref !== last && first !is ChapterResult.Refused) shared.pauseBetweenChapters()
                    job
                }
                job.await()
            }
        }.awaitAll()
    }

    /** `reading`: when given, an OCR chapter's reading is left there (keyed by chapter id) instead of done here. */
    private suspend fun readChapter(
        ref: ChapterRef, book: BookInfo, context: SourceContext, leadingImageBytes: Int,
        reading: MutableMap<String, suspend () -> ChapterResult>? = null,
    ): ChapterResult {
        if (context.shared(id).skipPaid && ref.isPaid) {
            return ChapterResult.Refused(ref, "Paid episode skipped (skip paid is on).")
        }
        val urlText = ref.url ?: return ChapterResult.Failed(ref, "Invalid viewer URL.")
        val ids = KpageParsing.viewerIds(urlText) ?: return ChapterResult.Failed(ref, "Invalid viewer URL.")
        val (series, product) = ids
        val viewerUrl = "${KpageHosts.API}/api/gateway/api/v1/viewer/data?series_id=$series&product_id=$product"
        val contentPage = "${KpageHosts.SITE}/content/$series"

        val response = fetchApi(viewerUrl, contentPage, context)
        return when (val outcome = KpageParsing.parseViewer(response.body, response.status)) {
            is KpageViewerOutcome.Locked ->
                ChapterResult.Refused(ref, "Not purchased or rentable with this account (${outcome.reason}). Nothing was bought.")

            is KpageViewerOutcome.Unavailable -> {
                if (response.status == 401 || response.status == 403) {
                    ChapterResult.Refused(ref, "Access denied (HTTP ${response.status}). Sign in with an account that owns this episode.")
                } else {
                    ChapterResult.Failed(ref, "Viewer data unavailable: ${outcome.reason} (HTTP ${response.status}).")
                }
            }

            is KpageViewerOutcome.Images -> {
                val built = KpageParsing.buildImageChapter(outcome.files, ref.title, ref.index, contentPage)
                    ?: return ChapterResult.Failed(ref, "No images in this episode.")
                val images = built.images.toMutableList()
                // Encrypted pages (December 2026) are fetched and decrypted here: the image stage
                // would save their encrypted bytes as they are.
                val encrypted = built.keys.indices.filter { built.keys[it].isNotEmpty() }
                if (encrypted.isNotEmpty()) {
                    val permits = Semaphore(4)
                    val decoded = coroutineScope {
                        encrypted.map { position ->
                            async {
                                permits.withPermit {
                                    val bytes = fetchImageBytes(images[position].url, context)
                                        ?: fetchImageBytes(images[position].url, context)
                                    position to bytes?.let { KpageParsing.decodeImage(it, built.keys[position]) }
                                }
                            }
                        }.awaitAll()
                    }
                    val missing = decoded.count { it.second == null }
                    if (missing > 0) {
                        return ChapterResult.Failed(ref, "$missing of ${images.size} encrypted images could not be downloaded or decrypted.")
                    }
                    for ((position, bytes) in decoded) images[position] = images[position].copy(data = bytes)
                }
                val asImages: suspend () -> ChapterResult = {
                    if (leadingImageBytes > 0) {
                        for (position in 0 until minOf(leadingImageBytes, images.size)) {
                            if (images[position].data != null) continue
                            val bytes = fetchImageBytes(images[position].url, context)
                            if (bytes != null) images[position] = images[position].copy(data = bytes)
                        }
                    }
                    ChapterResult.Content(ChapterContent(ref, built.html, images))
                }
                val options = context.settings.sources.kpage
                val ocr = context.ocr
                if (options.ocrPages && ocr != null && !outcome.readType.equals("scroll", ignoreCase = true)) {
                    val read = ocrChapter(ref, book, images, context, ocr)
                    if (read != null) {
                        if (reading != null) {
                            reading[ref.id] = { read() ?: asImages() }
                            // Filled in by the background reader; this placeholder is never kept.
                            return ChapterResult.Content(ChapterContent(ref, "", emptyList()))
                        }
                        read()?.let { return it }
                    }
                }
                asImages()
            }

            is KpageViewerOutcome.Text -> {
                val chunks = mutableListOf<ByteArray>()
                for ((position, secure) in outcome.secureUrls.withIndex()) {
                    val chunkUrl = outcome.baseUrl + secure
                    try {
                        val chunk = context.http.get(
                            chunkUrl,
                            mapOf("User-Agent" to KpageHosts.USER_AGENT, "Referer" to "${KpageHosts.SITE}/"),
                        )
                        val contentType = chunk.headers.entries.firstOrNull { it.key.lowercase() == "content-type" }?.value ?: ""
                        if (chunk.status !in 200..299) continue
                        val key = outcome.keys.getOrElse(position) { "" }
                        chunks += KpageParsing.decodeChunk(chunk.body, contentType, key) ?: continue
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        continue
                    }
                }
                val options = context.settings.sources.kpage
                val paragraphs = KpageParsing.extractParagraphs(chunks, options.skipLastPage, options.keepFiller)
                if (paragraphs.isEmpty()) {
                    ChapterResult.Failed(ref, "No readable text in this episode.")
                } else {
                    val output = KpageParsing.buildOutput(paragraphs)
                    val titled = ref.copy(title = KpageParsing.headingTitle(paragraphs, ref.title))
                    ChapterResult.Content(ChapterContent(titled, output.html))
                }
            }
        }
    }

    // OCR

    /** Why OCR could not start in this download (said once), or null. */
    @Volatile
    private var ocrUnavailable: String? = null

    /** Each OCR chapter's cover page (its first page, when that is a picture): fingerprint and file name. */
    private val coverPages = java.util.concurrent.ConcurrentHashMap<String, Pair<String, String>>()

    /**
     * A novel chapter served as page images: downloads its pages, and returns the reading of them by
     * OCR (see [KpageOcr]), run by the caller, here or in the background. Text pages become
     * paragraphs; pictures stay images in their place, with their bytes. Null (here, or from the
     * reading) when OCR cannot run or no page held text: the chapter is then kept as images.
     */
    private suspend fun ocrChapter(
        ref: ChapterRef, book: BookInfo, pages: MutableList<ImageRef>, context: SourceContext, ocr: PageOcrProviding,
    ): (suspend () -> ChapterResult?)? {
        if (ocrUnavailable != null) return null
        val options = context.settings.sources.kpage
        val log = { text: String -> context.logger.log(LogLevel.INFO, text) }
        val recognizer = try {
            ocr.recognizer(options.ocrModel, options.ocrCustomModel, log)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            val reason = e.message ?: e.toString()
            ocrUnavailable = reason
            context.logger.log(LogLevel.WARNING, "[kpage] OCR is unavailable, so page images are kept: $reason")
            return null
        }
        for (position in pages.indices) {
            if (pages[position].data != null) continue
            val bytes = fetchImageBytes(pages[position].url, context) ?: fetchImageBytes(pages[position].url, context)
            if (bytes == null) {
                log("[kpage] OCR: page ${position + 1} of ${ref.title} could not be downloaded; the chapter is kept as images.")
                return null
            }
            pages[position] = pages[position].copy(data = bytes)
        }
        return { readPages(ref, book, pages, context, ocr, recognizer) }
    }

    private suspend fun readPages(
        ref: ChapterRef, book: BookInfo, pages: List<ImageRef>, context: SourceContext,
        ocr: PageOcrProviding, recognizer: com.shirochi.npia.core.LineRecognizer,
    ): ChapterResult? {
        val options = context.settings.sources.kpage
        val log = { text: String -> context.logger.log(LogLevel.INFO, text) }
        val started = System.nanoTime()
        var reported = started
        log("[kpage] OCR: reading ${pages.size} page(s) of ${ref.title}...")
        val blocks = mutableListOf<Any>()  // List<KpageOcr.PageText> runs and ImageRef pictures, in page order
        val pictures = mutableListOf<ImageRef>()
        var texts = 0
        var cover: Pair<String, String>? = null
        for ((index, page) in pages.withIndex()) {
            currentCoroutineContext().ensureActive()
            if (System.nanoTime() - reported >= 5_000_000_000L) {
                // Slow pages (a big model, a slow phone): show it is still going.
                reported = System.nanoTime()
                log("[kpage] OCR: ${ref.title}: page ${index + 1}/${pages.size} (${(reported - started) / 1_000_000_000}s)")
            }
            val picture = ocr.decode(page.data!!)
            val found = picture?.let {
                try {
                    KpageOcr.readPage(recognizer, it)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    log("[kpage] OCR failed on page ${index + 1} of ${ref.title} (${e.message}); it is kept as a picture.")
                    null
                }
            }
            if (found == null) {
                if (index == 0 && picture != null) cover = KpageOcr.pagePrint(picture) to page.filename
                pictures += page
                blocks.add(page)
            } else {
                texts++
                // Consecutive text pages are one run: a paragraph can go on over the page turn.
                @Suppress("UNCHECKED_CAST")
                val run = blocks.lastOrNull() as? MutableList<KpageOcr.PageText>
                if (run != null) run.add(found) else blocks.add(mutableListOf(found))
            }
        }
        if (texts == 0) return null
        val html = StringBuilder()
        var heading = ref.title
        var first = true
        for (block in blocks) {
            if (block is ImageRef) {
                html.append("<div class=\"kpage-image-page\" style=\"margin:0 auto 0.5rem\"><img src=\"")
                    .append(WebHtml.escape(block.filename)).append("\" alt=\"").append(WebHtml.escape(ref.title))
                    .append("\" style=\"display:block;max-width:100%;height:auto;margin:0 auto\"/></div>\n")
                continue
            }
            @Suppress("UNCHECKED_CAST")
            var paragraphs = KpageOcr.joinPages(block as List<KpageOcr.PageText>)
            if (first && options.ocrTitleCard) {
                // The title card the episode opens with ("<novel> 002화") goes. The chapter's own name
                // under it ("게임이 과연 돈이 될까 (1)", "프롤로그") becomes the chapter's title: its heading
                // and its name in the contents, in place of the list's name (often the card's words again).
                val card = KpageOcr.titleCard(paragraphs, book.title, listOf(ref.title))
                if (card > 0) {
                    paragraphs = paragraphs.drop(card)
                    val subtitle = paragraphs.firstOrNull()?.let { KpageOcr.chapterSubtitle(it) }.orEmpty()
                    if (subtitle.isNotEmpty()) {
                        heading = subtitle
                        paragraphs = paragraphs.drop(1)
                    }
                }
            }
            first = false
            for (paragraph in paragraphs) html.append("<p>").append(WebHtml.escape(paragraph)).append("</p>\n")
        }
        cover?.let { coverPages[ref.id] = it } ?: coverPages.remove(ref.id)
        log("[kpage] OCR: ${ref.title}: $texts text page(s), ${pictures.size} picture(s) (${(System.nanoTime() - started) / 1_000_000_000}s)")
        // The Folder, ZIP and CBZ outputs are the page images, as without OCR: the pages as they came
        // and the chapter's name from the list. The OCR text is the EPUB's, TXT's and PDF's.
        return ChapterResult.Content(ChapterContent(ref.copy(title = heading), html.toString(), pictures, pages = pages.toList(), pagesTitle = ref.title))
    }

    /** The cover page repeated at the start of later OCR chapters is removed from them (reading order). */
    private fun dropRepeatedCovers(results: List<ChapterResult>): List<ChapterResult> {
        val seen = mutableListOf<String>()
        return results.map { result ->
            val content = (result as? ChapterResult.Content)?.content ?: return@map result
            val (print, filename) = coverPages[content.ref.id] ?: return@map result
            if (seen.none { KpageOcr.samePrint(it, print) }) {
                seen += print
                return@map result
            }
            ChapterResult.Content(content.copy(
                html = KpageParsing.removeImagePage(content.html, filename),
                images = content.images.filter { it.filename != filename },
            ))
        }
    }

    // Auto purchase

    /** Ticket codes each book handed over on its first unlock of a download, tried first for its later chapters. */
    private val claimed = java.util.concurrent.ConcurrentHashMap<String, List<String>>()

    /** Opens a paid episode with a free ticket or one the account holds (see `KpageTickets`); never buys. */
    override suspend fun unlock(ref: ChapterRef, book: BookInfo, context: SourceContext): UnlockResult {
        val ids = ref.url?.let(KpageParsing::viewerIds) ?: return UnlockResult.NoTicket("invalid viewer URL")
        val (series, product) = ids
        val seriesKey = series.toString()
        val first = !claimed.containsKey(seriesKey)
        val script = KpageTickets.script(seriesKey, product.toString(), first, claimed[seriesKey].orEmpty())
        val raw = context.web.withPage(WebProfile.EXTERNAL) { page ->
            page.load("${KpageHosts.SITE}/content/$series", WebLoadState.DOM_CONTENT_LOADED, 30)
            page.evaluateJson(script)
        }
        val answer = KpageTickets.parse(raw)
        if (answer.signedOut) return UnlockResult.SignedOut
        if (first) {
            claimed[seriesKey] = answer.claimed
            if (answer.claimed.isNotEmpty()) {
                context.logger.log(LogLevel.INFO, "[kpage] Received ${answer.claimed.size} free ticket${if (answer.claimed.size == 1) "" else "s"} for this book.")
            } else if (answer.giftError.isNotEmpty()) {
                context.logger.log(LogLevel.WARNING, "[kpage] Gift ticket not received: ${answer.giftError}")
            }
        }
        return if (answer.used.isNotEmpty()) UnlockResult.Unlocked(KpageTickets.describe(answer.used))
        else UnlockResult.NoTicket(answer.error.ifEmpty { "no ticket available" })
    }

    private suspend fun fetchImageBytes(url: String, context: SourceContext): ByteArray? = try {
        val response = context.http.get(url, mapOf("User-Agent" to KpageHosts.USER_AGENT, "Referer" to "${KpageHosts.SITE}/"))
        if (response.status in 200..299 && response.body.isNotEmpty()) response.body else null
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        null
    }

    // Gateway requests

    /**
     * GET a gateway JSON endpoint with plain HTTP; when that is refused or not JSON (the gateway
     * can reject requests without a page origin), repeat the request from inside the content page.
     */
    private suspend fun fetchApi(url: String, contentPage: String, context: SourceContext): KpageApiResult {
        var status = 0
        var body = ByteArray(0)
        try {
            val response = context.http.get(url, KpageHosts.apiHeaders())
            status = response.status
            body = response.body
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            status = 0
        }
        val needsFallback = status == 0 || status == 401 || status == 403 || !looksLikeJson(body)
        if (needsFallback) {
            val browser = try {
                browserFetch(url, contentPage, context)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                null
            }
            if (browser != null) {
                val bytes = browser.second.toByteArray(Charsets.UTF_8)
                if (looksLikeJson(bytes)) return KpageApiResult(browser.first, bytes)
            }
        }
        return KpageApiResult(status, body)
    }

    private suspend fun browserFetch(url: String, contentPage: String, context: SourceContext): Pair<Int, String> {
        val literal = jsLiteral(url)
        val script = """
            const response = await fetch($literal, { credentials: 'include' });
            const text = await response.text();
            return { status: response.status, text: text };
        """.trimIndent()
        return context.web.withPage(WebProfile.EXTERNAL) { page ->
            page.load(contentPage, WebLoadState.DOM_CONTENT_LOADED, 30)
            val raw = page.evaluateJson(script)
            val obj = Json.parseToJsonElement(raw) as? JsonObject ?: throw SourceException.Parse("Unexpected browser fetch result")
            val status = KpageJson.int(obj["status"])
            val text = (obj["text"] as? JsonPrimitive)?.content ?: throw SourceException.Parse("Unexpected browser fetch result")
            Pair(status, text)
        }
    }

    companion object {
        private val TAG_SCRIPT = """
            const tags = [];
            const nodes = document.querySelectorAll('a, span, div');
            for (let i = 0; i < nodes.length; i++) {
              const t = (nodes[i].innerText || '').trim();
              if (t.startsWith('#') && t.length > 1 && t.length < 30) {
                const tag = t.substring(1);
                if (tags.indexOf(tag) === -1) tags.push(tag);
              }
            }
            return tags;
        """.trimIndent()

        internal fun looksLikeJson(data: ByteArray): Boolean {
            val text = String(data, 0, minOf(data.size, 64), Charsets.UTF_8)
            val first = text.trim().firstOrNull()
            return first == '{' || first == '['
        }

        internal fun jsLiteral(text: String): String = Json.encodeToString(String.serializer(), text)
    }
}
