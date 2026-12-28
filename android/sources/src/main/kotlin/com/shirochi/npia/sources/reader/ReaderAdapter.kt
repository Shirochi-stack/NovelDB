package com.shirochi.npia.sources.reader

import com.shirochi.npia.core.BookInfo
import com.shirochi.npia.core.ChapterContent
import com.shirochi.npia.core.ChapterRef
import com.shirochi.npia.core.ChapterResult
import com.shirochi.npia.core.HttpFetching
import com.shirochi.npia.core.HttpRequest
import com.shirochi.npia.core.HttpResponse
import com.shirochi.npia.core.ImageRef
import com.shirochi.npia.core.LogLevel
import com.shirochi.npia.core.SourceAdapter
import com.shirochi.npia.core.SharedCookies
import com.shirochi.npia.core.SourceContext
import com.shirochi.npia.core.SourceException
import com.shirochi.npia.core.SourceId
import com.shirochi.npia.core.SiteEngine
import com.shirochi.npia.core.SourceTier
import com.shirochi.npia.core.parseConcurrently
import com.shirochi.npia.sources.engines.RuleEngine
import com.shirochi.npia.sources.engines.RuleEngines
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import java.io.IOException
import java.net.URI
import java.net.URL
import java.text.Normalizer
import java.util.Locale

/**
 * Generic sites read by the JavaScript site engines, in the order of Settings > Site engines: the
 * desktop's `rules-lib.js` (novel-downloader rules) and WebToEpub's parsers (`webtoepub-lib.js`).
 *
 * The rules run in QuickJS (`ReaderRuntime`) against a small DOM built from the fetched page,
 * the way `external_scraper.py` runs them in a browser page through `bridge.js`. A book whose
 * page the rules cannot read without the site's own scripts falls back to a web view
 * (`ReaderWebFallback`). The WebToEpub parsers need a real DOM, so they always run in a web view
 * (`WebToEpubEngine`). When one engine finds no chapters the next one is tried (`SiteEngineChain`),
 * and both web view paths share one loaded page.
 */
class ReaderAdapter : SourceAdapter {
    override val id = SourceId.READER
    override val tier = SourceTier.HTTP

    /** True when the novel-downloader rules or the WebToEpub parsers list the URL's site. */
    override fun matches(url: String): Boolean = ReaderRules.supports(url) || webToEpubLists(url)

    override suspend fun parseBook(url: String, context: SourceContext): BookInfo {
        val url = bookPageUrl(url)
        // The custom engines only when some were added (their Python page is not started for nothing).
        val steps = context.settings.engines.enabled().filter { it.runsScripts && (it != SiteEngine.CUSTOM || CustomEngines.any()) }
        if (steps.isEmpty()) {
            throw SourceException.Parse("Every site engine that runs scripts is switched off in Settings > Site engines.")
        }
        return SiteEngineChain(null, steps).parseBook(url, context)
    }

    override suspend fun parseChapter(ref: ChapterRef, book: BookInfo, context: SourceContext): ChapterResult =
        ReaderSessions.session(book, context).chapter(ref)

    /** Picture readers use all selected workers at once; other unknown sites space request starts. */
    override suspend fun parseChapters(refs: List<ChapterRef>, book: BookInfo, context: SourceContext): List<ChapterResult> =
        parseConcurrently(refs, context, spaced = readerNeedsSpacedStarts(book.url)) {
            ref -> parseChapter(ref, book, context)
        }

    private fun webToEpubLists(url: String): Boolean {
        val scheme = runCatching { URI(url.trim()).scheme }.getOrNull()?.lowercase()
        if (scheme != "http" && scheme != "https") return false
        return RuleEngines.store.current(RuleEngine.WEBTOEPUB)?.knows(url) == true
    }
}

internal fun readerNeedsSpacedStarts(url: String): Boolean {
    val domain = "\u0062\u006f\u006f\u006b\u006b\u006f\u0072.com"
    val host = runCatching { URI(url).host.orEmpty().lowercase() }.getOrDefault("")
    return host != domain && !host.endsWith(".$domain")
}

/**
 * Sites that show an age check unless a cookie says it was answered (the desktop's `AGE_COOKIES`):
 * syosetu's adult site (novel18) sends every visitor to nl.syosetu.com/redirect/ageauth without `over18`.
 * The cookie goes into the store the web view and the HTTP client share, before the engines read the book.
 */
internal object AgeChecks {
    // fanfox and mangahere: MHNMM keeps a phone's web view on the desktop pages (their script sends it to the
    // mobile site otherwise, whose chapters say "licensed", and the move stops the engine reading the page);
    // isAdult answers their adult warning.
    private val dm5 = mapOf("MHNMM" to "1", "isAdult" to "1")
    // webtoons.com: its age gate and consent questions, answered.
    private val webtoons = mapOf("ageGatePass" to "true", "needGDPR" to "false", "needCCPA" to "false", "needCOPPA" to "false")
    private val cookies = mapOf(
        "syosetu.com" to mapOf("over18" to "yes"), "fanfox.net" to dm5, "mangahere.cc" to dm5, "mangahere.com" to dm5,
        "webtoons.com" to webtoons,
    )

    fun answer(url: String) {
        val host = runCatching { URI(url.trim()).host }.getOrNull()?.lowercase() ?: return
        val (domain, values) = cookies.entries.firstOrNull { host == it.key || host.endsWith("." + it.key) } ?: return
        val store = SharedCookies.store ?: return
        values.forEach { (name, value) -> store.setCookie(url, name, value, ".$domain") }
    }
}

// Rule lookup

/**
 * A shared runtime that only answers "is there a rule for this host?" and converts HTML to
 * blocks. It never touches the network.
 */
internal object ReaderRules {
    private var runtime: ReaderRuntime? = null
    private var unavailable = false
    private val hosts = HashMap<String, Boolean>()

    @Synchronized
    fun supports(url: String): Boolean {
        val uri = runCatching { URI(url.trim()) }.getOrNull() ?: return false
        val scheme = uri.scheme?.lowercase()
        if (scheme != "http" && scheme != "https") return false
        val host = uri.host?.lowercase()?.takeIf { it.isNotEmpty() } ?: return false
        hosts[host]?.let { return it }
        val runtime = loadedRuntime() ?: return false
        val supported = runCatching { runtime.callSync("hasRule", listOf(url.trim())) }.getOrNull() == "true"
        hosts[host] = supported
        return supported
    }

    /** Splits chapter HTML into text and image blocks (`_reader_html_blocks`). */
    suspend fun blocks(html: String, baseUrl: String, attachments: Map<String, String> = emptyMap()): List<RuleBlock> {
        val runtime = synchronized(this) { loadedRuntime() }
            ?: throw ReaderRuntime.ScriptError.loadFailed("rules unavailable")
        return RuleBlock.decodeList(runtime.call("htmlBlocks", listOf(html, baseUrl, attachments), 60))
    }

    /** Lock held. */
    private fun loadedRuntime(): ReaderRuntime? {
        runtime?.let { return it }
        if (unavailable) return null
        runtime = runCatching { ReaderRuntime.createBlocking(OfflineHttp) }.getOrElse {
            unavailable = true
            null
        }
        return runtime
    }

    private object OfflineHttp : HttpFetching {
        override suspend fun send(request: HttpRequest): HttpResponse = throw IOException("offline")
    }
}

// Sessions

/**
 * Open books. Rule modules keep the book page they loaded with, so each book keeps its own runtime
 * or web view page for its chapters.
 */
internal object ReaderSessions {
    private data class Key(val source: SourceId, val url: String)

    private const val LIMIT = 2
    private val mutex = Mutex()
    private val sessions = HashMap<Key, ReaderBookSession>()
    private val recent = ArrayList<ReaderBookSession>()
    private val opening = HashMap<Key, CompletableDeferred<ReaderBookSession>>()

    /** The engine that read each book, so a session that was retired can be reopened the same way. */
    private val engines = HashMap<String, SiteEngine>()

    /** Opens `url` with one script engine; `page` is the web view page shared with the other script engines, if any. */
    suspend fun open(
        url: String,
        context: SourceContext,
        engine: SiteEngine = SiteEngine.NOVEL_DOWNLOADER,
        page: SharedBookPage? = null,
    ): ReaderBookSession = openSession(Key(SourceId.READER, url), engine) {
        ReaderBookSession.open(url, context, engine, page)
    }

    suspend fun openBuiltIn(url: String, context: SourceContext, source: SourceId): ReaderBookSession =
        openSession(Key(source, url)) { ReaderBookSession.openBuiltIn(url, context, source) }

    private suspend fun openSession(
        key: Key, engine: SiteEngine? = null, load: suspend () -> ReaderBookSession,
    ): ReaderBookSession {
        val pending = CompletableDeferred<ReaderBookSession>()
        mutex.withLock { opening[key] = pending }
        try {
            val session = load()
            mutex.withLock {
                if (engine != null) {
                    engines[key.url] = engine
                    engines[session.book.url] = engine
                }
                store(session, setOf(key, Key(key.source, session.book.url)))
            }
            pending.complete(session)
            return session
        } catch (e: Throwable) {
            pending.completeExceptionally(e)
            throw e
        } finally {
            mutex.withLock { if (opening[key] === pending) opening.remove(key) }
        }
    }

    suspend fun session(book: BookInfo, context: SourceContext): ReaderBookSession {
        val key = Key(book.source, book.url)
        val (waiting, engine) = mutex.withLock {
            sessions[key]?.let { return it }
            opening[key] to (engines[book.url] ?: SiteEngine.NOVEL_DOWNLOADER)
        }
        return waiting?.await() ?: if (book.source == SourceId.READER) open(book.url, context, engine)
            else openBuiltIn(book.url, context, book.source)
    }

    /** Lock held. */
    private fun store(session: ReaderBookSession, keys: Set<Key>) {
        for (key in keys) {
            sessions[key]?.takeIf { it !== session }?.let(::retire)
            sessions[key] = session
        }
        recent.removeAll { it === session }
        recent += session
        while (recent.size > LIMIT) retire(recent[0])
    }

    /** Lock held. */
    private fun retire(session: ReaderBookSession) {
        sessions.entries.removeAll { it.value === session }
        recent.removeAll { it === session }
        session.close()
    }
}

/** One opened book: its metadata, the engine's chapter list, and the engine that parsed it. */
internal class ReaderBookSession(
    val book: BookInfo,
    private val engine: Engine,
    private val chapters: Map<String, ChapterInfo>,
) {
    sealed class Engine {
        class Script(val runtime: ReaderRuntime) : Engine()
        class Web(val web: ReaderWebFallback) : Engine()
        class WebToEpub(val web: WebToEpubEngine) : Engine()
        class Page(val web: PageBundleEngine) : Engine()
        /** lightnovel-crawler, FanFicFare or gallery-dl in the Python engines' page (`PythonEngines`). */
        class Python(val module: PythonEngines.Module, val context: SourceContext) : Engine()
        /** A userscript the user added: each chapter read in a web view page of its own (`UserscriptEngine`). */
        class Userscript(val script: CustomEngines.Info, val context: SourceContext) : Engine()
    }

    data class ChapterInfo(val url: String, val name: String, val isVIP: Boolean, val isPaid: Boolean?)

    suspend fun chapter(ref: ChapterRef): ChapterResult {
        val info = chapters[ref.id]
            ?: return ChapterResult.Failed(ref, "Chapter ${ref.index} is not in the book's chapter list.")
        val blocks = try {
            when (engine) {
                is Engine.Script -> ReaderChapterPayload.decode(
                    engine.runtime.call("parseChapter", listOf(info.url, info.name, info.isVIP, info.isPaid), 300),
                ).blocks
                is Engine.Web -> engine.web.chapter(info)
                is Engine.WebToEpub -> engine.web.chapter(info)
                is Engine.Page -> engine.web.chapter(info)
                is Engine.Python -> PythonEngines.chapter(engine.module, info, book.url, engine.context)
                is Engine.Userscript -> UserscriptEngine.chapter(engine.script, info, engine.context)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (ref.isPaid) return ChapterResult.Refused(ref, PAID_REFUSAL)
            throw sourceError(e)
        }
        ReaderChapterBuilder.content(ref, blocks)?.let { return ChapterResult.Content(it) }
        if (ref.isPaid) return ChapterResult.Refused(ref, PAID_REFUSAL)
        return ChapterResult.Failed(ref, "The chapter page had no text.")
    }

    fun close() {
        when (engine) {
            is Engine.Script -> engine.runtime.close()
            is Engine.Web -> engine.web.closeLater()
            is Engine.WebToEpub -> engine.web.closeLater()
            is Engine.Page -> engine.web.closeLater()
            is Engine.Python -> Unit  // the page is shared, and closes itself when idle
            is Engine.Userscript -> Unit  // each chapter's page closes when it is read
        }
    }

    companion object {
        private const val PAID_REFUSAL = "The site did not return this paid chapter for the signed-in account."

        /**
         * Opens `url` with one script engine. `shared` is the web view page the script engines of one
         * book share; without it the engine loads a page of its own when it needs one.
         */
        suspend fun open(
            url: String,
            context: SourceContext,
            engine: SiteEngine = SiteEngine.NOVEL_DOWNLOADER,
            shared: SharedBookPage? = null,
        ): ReaderBookSession {
            require(engine.runsScripts) { "${engine.raw} is not a script engine" }
            if (engine == SiteEngine.CUSTOM) {
                // The user's userscripts that read this link come before their Python engines.
                CustomEngines.userscriptsFor(url).firstOrNull()?.let { script ->
                    val payload = UserscriptEngine.openBook(script, url, context)
                    return make(payload, url, Engine.Userscript(script, context), SourceId.READER)
                }
                if (CustomEngines.python().isEmpty()) throw EngineMissException("No custom engine reads this site.")
            }
            PythonEngines.name(engine)?.let { name ->
                // The Python engines fetch the book themselves: the book's own page is not needed.
                val module = PythonEngines.Module(name, engine.label)
                val payload = PythonEngines.openBook(engine, module, url, context)
                return pythonSession(payload, url, module, context, SourceId.READER)
            }
            val page = shared ?: SharedBookPage(url, context)
            try {
                return when (engine) {
                    SiteEngine.WEBTOEPUB -> openWebToEpub(url, context, page)
                    SiteEngine.NOVEL_DOWNLOADER -> openNovelDownloader(url, context, page)
                    else -> openPageScript(url, context, page, PageScript.of(engine)
                        ?: throw EngineMissException("${engine.label} are not in this build."))
                }
            } finally {
                if (shared == null) page.release()
            }
        }

        suspend fun openBuiltIn(url: String, context: SourceContext, source: SourceId): ReaderBookSession = when (source) {
            SourceId.COMIX -> openComix(url, context)
            SourceId.MANGAK, SourceId.BILICOMIC -> {
                val module = if (source == SourceId.MANGAK) PythonEngines.mangaK else PythonEngines.biliComic
                pythonSession(PythonEngines.openBook(module, url, context), url, module, context, source)
            }
            else -> throw SourceException.UnsupportedUrl(url)
        }

        private fun pythonSession(
            payload: ReaderBookPayload, url: String, module: PythonEngines.Module, context: SourceContext, source: SourceId,
        ): ReaderBookSession {
            if (payload.chapters.isEmpty()) throw SourceException.Parse("${module.label} found no chapters on $url.")
            return make(payload, url, Engine.Python(module, context), source)
        }

        private suspend fun openComix(url: String, context: SourceContext): ReaderBookSession {
            val candidates = PageScript.comixBookPages(url)
            if (candidates.isEmpty()) throw EngineMissException("This address is outside the Comix reader.")
            var failure: Exception? = null
            for (address in candidates) {
                val page = SharedBookPage(address, context)
                try {
                    return openPageScript(url, context, page, PageScript.COMIX, SourceId.COMIX)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    failure = e
                } finally {
                    page.release()
                }
            }
            throw failure ?: SourceException.Parse("Comix could not open the title.")
        }

        /** The novel-downloader rules: the script engine first, then the rules in a web view page. */
        private suspend fun openNovelDownloader(url: String, context: SourceContext, shared: SharedBookPage): ReaderBookSession {
            // No rule for the site: say so now, without fetching the page.
            if (!ReaderRules.supports(url)) throw EngineMissException("The novel-downloader rules have no rule for this site.")
            val scriptError: Exception = try {
                val runtime = ReaderRuntime.create(context.http, context.logger)
                try {
                    val payload = ReaderBookPayload.decode(
                        runtime.call("openBook", listOf(url, null, null, emptyMap<String, String>()), 900),
                    )
                    if (payload.chapters.isNotEmpty()) return make(payload, url, Engine.Script(runtime))
                    runtime.close()
                    SourceException.Parse("The reader rules found no chapters on $url.")
                } catch (e: Throwable) {
                    runtime.close()
                    throw e
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                e
            }
            context.logger.log(LogLevel.INFO, "[Reader] Script engine failed (${scriptError.message}); trying a web view.")
            try {
                val page = shared.page()
                val (payload, web) = ReaderWebFallback.openBook(page, url, context)
                if (payload.chapters.isNotEmpty()) {
                    shared.adopt()
                    return make(payload, url, Engine.Web(web))
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                context.logger.log(LogLevel.DEBUG, "[Reader] Web view fallback failed: ${e.message}")
            }
            throw sourceError(scriptError)
        }

        /** The WebToEpub parsers, which need a real DOM and so always run in a web view page. */
        private suspend fun openWebToEpub(url: String, context: SourceContext, shared: SharedBookPage): ReaderBookSession {
            val (payload, web) = WebToEpubEngine.openBook(shared.page(), context)
            if (payload.chapters.isEmpty()) throw SourceException.Parse("The WebToEpub parser found no chapters on $url.")
            shared.adopt()
            return make(payload, url, Engine.WebToEpub(web))
        }

        /** A page-script engine (the LNReader plugins, the generic fallback): its bundle in the book's web view page. */
        private suspend fun openPageScript(
            url: String, context: SourceContext, shared: SharedBookPage, script: PageScript, source: SourceId = SourceId.READER,
        ): ReaderBookSession {
            val (payload, web) = PageBundleEngine.openBook(shared.page(), url, script, context)
            if (payload.chapters.isEmpty()) throw SourceException.Parse("The ${script.title} found no chapters on $url.")
            shared.adopt()
            return make(payload, url, Engine.Page(web), source)
        }

        fun make(payload: ReaderBookPayload, requested: String, engine: Engine, source: SourceId = SourceId.READER): ReaderBookSession {
            val pageUrl = payload.pageUrl?.takeIf { it.isNotEmpty() } ?: requested
            val bookUrl = payload.bookUrl?.takeIf { it.isNotEmpty() }?.let { resolveUrl(pageUrl, it) } ?: requested
            val refs = ArrayList<ChapterRef>()
            val infos = LinkedHashMap<String, ChapterInfo>()
            payload.chapters.forEachIndexed { offset, chapter ->
                val index = offset + 1
                val raw = chapter.url ?: ""
                var id = raw.ifEmpty { "$index" }
                if (infos.containsKey(id)) id += "#$index"
                val name = chapter.name?.trim() ?: ""
                refs += ChapterRef(
                    id = id,
                    index = index,
                    title = name.ifEmpty { "Chapter $index" },
                    url = if (raw.isEmpty()) null else resolveUrl(pageUrl, raw),
                    // WebToEpub marks a chapter it cannot include (locked) with isPaid; novel-downloader's isPaid means bought.
                    isPaid = (chapter.isVIP ?: false) || (engine is Engine.WebToEpub && chapter.isPaid == true),
                )
                infos[id] = ChapterInfo(raw, name, chapter.isVIP ?: false, chapter.isPaid)
            }
            val book = BookInfo(
                source = source,
                id = bookUrl,
                url = bookUrl,
                title = payload.bookname?.trim()?.ifEmpty { null } ?: bookUrl,
                author = payload.author?.trim()?.ifEmpty { null },
                synopsis = payload.introduction?.trim()?.ifEmpty { null },
                coverUrl = payload.coverUrl?.takeIf { it.isNotEmpty() }?.let { resolveUrl(pageUrl, it) },
                tags = payload.tags.orEmpty().mapNotNull { (it as? JsonPrimitive)?.contentOrNull },
                language = payload.language?.ifEmpty { null } ?: "zh",
                chapters = refs,
            )
            return ReaderBookSession(book, engine, infos)
        }

        fun sourceError(error: Exception): Exception {
            if (error is SourceException) return error
            val message = error.message ?: error.toString()
            if (message.startsWith("HTTP 401") || message.startsWith("HTTP 403") || message.startsWith("HTTP 429")) {
                return SourceException.Blocked(message)
            }
            return SourceException.Parse(message)
        }
    }
}

/** `reference` resolved against `base`, like `URL(string:relativeTo:)`; `reference` itself when it cannot be resolved. */
private val SHUBA_PAGE = Regex(
    "^(https?://(?:www\\.)?69shuba\\.(?:com|cx))/(?:book/(\\d+)(?:/(?:index\\.html?)?)?|txt/(\\d+)/\\d+/?)(?:[?#].*)?$",
    RegexOption.IGNORE_CASE,
)

/**
 * A book's own page for a link to its chapter list or to one chapter. 69shuba.com (and .cx) keep a book at
 * `/book/<id>.htm`, its list at `/book/<id>/` and chapters at `/txt/<id>/<chapter>`; the site's rules read
 * the book page only.
 */
internal fun bookPageUrl(url: String): String {
    val match = SHUBA_PAGE.find(url.trim()) ?: return url
    val id = match.groupValues[2].ifEmpty { match.groupValues[3] }
    return "${match.groupValues[1]}/book/$id.htm"
}

internal fun resolveUrl(base: String, reference: String): String =
    runCatching { URL(URL(base), reference).toString() }.getOrDefault(reference)

// Payloads

private val payloadJson = Json {
    ignoreUnknownKeys = true
    coerceInputValues = true
    isLenient = true
    explicitNulls = false
}

/** `__ND_parseBook()` output from `bridge.js` (plus `pageUrl`/`charset` from `reader_host.js`), or `__W2E_parseBook()` output. */
@Serializable
internal data class ReaderBookPayload(
    val bookUrl: String? = null,
    val bookname: String? = null,
    val author: String? = null,
    val introduction: String? = null,
    val coverUrl: String? = null,
    val tags: List<JsonElement>? = null,
    val language: String? = null,
    val pageUrl: String? = null,
    val chapters: List<Chapter> = emptyList(),
    /** WebToEpub's `{error, noParser}` reply, and the parser it chose. */
    val error: String? = null,
    val noParser: Boolean? = null,
    val parser: String? = null,
    val match: String? = null,
    val warnings: List<String>? = null,
) {
    @Serializable
    data class Chapter(
        val url: String? = null,
        val name: String? = null,
        val number: Double? = null,
        val sectionName: String? = null,
        val isVIP: Boolean? = null,
        val isPaid: Boolean? = null,
    )

    companion object {
        fun decode(json: String): ReaderBookPayload = try {
            payloadJson.decodeFromString(serializer(), json)
        } catch (e: Exception) {
            throw SourceException.Parse("Unexpected book data from the reader rules: ${e.message}")
        }
    }
}

internal class ReaderChapterPayload(val chapterName: String?, val blocks: List<RuleBlock>) {
    companion object {
        fun decode(json: String): ReaderChapterPayload {
            val obj = payloadJson.parseToJsonElement(json) as? kotlinx.serialization.json.JsonObject
                ?: throw SourceException.Parse("Unexpected chapter data from the reader rules.")
            return ReaderChapterPayload(
                (obj["chapterName"] as? JsonPrimitive)?.contentOrNull,
                RuleBlock.decodeList(obj["blocks"] ?: JsonArray(emptyList())),
            )
        }
    }
}

/** One `('text'|'img', value)` pair from `reader_host.js`. */
internal sealed class RuleBlock {
    data class Text(val text: String) : RuleBlock()
    /** `data`: the image's bytes when the engine fetched it itself (HaruNeko's pages). */
    class Image(val url: String, val data: ByteArray? = null) : RuleBlock() {
        override fun equals(other: Any?) = other is Image && other.url == url && (other.data?.contentEquals(data) ?: (data == null))
        override fun hashCode() = url.hashCode()
        override fun toString() = "Image($url)"
    }

    companion object {
        fun decodeList(json: String): List<RuleBlock> = decodeList(payloadJson.parseToJsonElement(json))

        fun decodeList(element: JsonElement): List<RuleBlock> = (element as? JsonArray).orEmpty().mapNotNull { item ->
            val pair = item as? JsonArray ?: return@mapNotNull null
            val kind = (pair.getOrNull(0) as? JsonPrimitive)?.contentOrNull
            val value = (pair.getOrNull(1) as? JsonPrimitive)?.contentOrNull ?: return@mapNotNull null
            if (kind == "img" && (value.startsWith("http://", true) || value.startsWith("https://", true))) Image(value) else Text(value)
        }
    }
}

// Chapter HTML

/** Builds chapter XHTML the way `_reader_chapter_result` does on the desktop. */
internal object ReaderChapterBuilder {
    const val CSS_CLASS = "reader-content"
    private val imageExtensions = setOf("jpg", "jpeg", "png", "gif", "webp", "avif", "bmp")

    fun content(ref: ChapterRef, blocks: List<RuleBlock>): ChapterContent? {
        var list = blocks
        val first = list.firstOrNull()
        if (first is RuleBlock.Text && normalizedTitle(first.text) == normalizedTitle(ref.title)) list = list.drop(1)
        val parts = ArrayList<String>()
        val images = ArrayList<ImageRef>()
        val filenames = HashMap<String, String>()
        var hasText = false
        for (block in list) {
            when (block) {
                is RuleBlock.Text -> {
                    hasText = true
                    parts += "<p>${escape(block.text)}</p>"
                }
                is RuleBlock.Image -> {
                    val filename = filenames.getOrPut(block.url) {
                        imageFilename(block.url, ref.index, images.size + 1).also { images += ImageRef(block.url, it, block.data) }
                    }
                    parts += "<p class=\"img\"><img src=\"${escape(filename)}\" alt=\"\"/></p>"
                }
            }
        }
        if (!hasText && images.isEmpty()) return null
        val html = "<div class=\"$CSS_CLASS\">\n" + parts.joinToString("\n") + "\n</div>"
        return ChapterContent(ref, html, images)
    }

    /** `_normalize_title_for_match`: NFKC, no whitespace, case-folded. */
    fun normalizedTitle(value: String): String =
        Normalizer.normalize(value, Normalizer.Form.NFKC).filterNot { it.isWhitespace() }.lowercase(Locale.ROOT)

    fun imageFilename(url: String, chapter: Int, number: Int): String {
        val path = runCatching { URL(url).path }.getOrDefault("")
        val last = path.substringAfterLast('/')
        val ext = if (last.contains('.')) last.substringAfterLast('.').lowercase() else ""
        val known = if (ext in imageExtensions) ext else "jpg"
        return String.format(Locale.ROOT, "images/%04d_%02d.%s", chapter, number, known)
    }

    fun escape(text: String): String {
        val out = StringBuilder(text.length)
        for (c in text) {
            when (c) {
                '&' -> out.append("&amp;")
                '<' -> out.append("&lt;")
                '>' -> out.append("&gt;")
                '"' -> out.append("&quot;")
                else -> out.append(c)
            }
        }
        return out.toString()
    }
}
