package com.shirochi.npia.pipeline

import com.shirochi.npia.core.AppSettings
import com.shirochi.npia.core.BookInfo
import com.shirochi.npia.core.ChapterContent
import com.shirochi.npia.core.ChapterRangeText
import com.shirochi.npia.core.ChapterRef
import com.shirochi.npia.core.ChineseScript
import com.shirochi.npia.core.UnlockResult
import com.shirochi.npia.core.ChapterResult
import com.shirochi.npia.core.HttpFetching
import com.shirochi.npia.core.HttpRequest
import com.shirochi.npia.core.HttpResponse
import com.shirochi.npia.core.ImageProcessing
import com.shirochi.npia.core.JobLogging
import com.shirochi.npia.core.LogLevel
import com.shirochi.npia.core.NullLogger
import com.shirochi.npia.core.OutputFormat
import com.shirochi.npia.core.PassthroughImages
import com.shirochi.npia.core.ProcessedImage
import com.shirochi.npia.core.SecretStore
import com.shirochi.npia.core.SharedSettings
import com.shirochi.npia.core.SiteOptOuts
import com.shirochi.npia.core.SourceAdapter
import com.shirochi.npia.core.SourceContext
import com.shirochi.npia.core.SourceId
import com.shirochi.npia.core.bareHost
import com.shirochi.npia.core.SourceException
import com.shirochi.npia.core.UnavailableWebEngine
import com.shirochi.npia.core.UploadSettings
import com.shirochi.npia.core.WebEngineProviding
import com.shirochi.npia.core.sniffImageExtension
import com.shirochi.npia.net.OkHttpFetcher
import com.shirochi.npia.output.BookBundle
import com.shirochi.npia.output.BookWriter
import com.shirochi.npia.output.FolderWriter
import com.shirochi.npia.output.OutputSkipped
import com.shirochi.npia.output.Writers
import com.shirochi.npia.sources.SourceCatalog
import com.shirochi.npia.upload.PlannedUpload
import com.shirochi.npia.upload.UploadContext
import com.shirochi.npia.upload.UploadItem
import com.shirochi.npia.upload.UploadListener
import com.shirochi.npia.upload.UploadOutcome
import com.shirochi.npia.upload.UploadResult
import com.shirochi.npia.upload.UploadStem
import com.shirochi.npia.upload.UploaderCatalog
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.async
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger
import kotlin.coroutines.coroutineContext

sealed class JobPhase {
    data object Queued : JobPhase()
    data object FetchingBook : JobPhase()
    data class FetchingChapters(val done: Int, val total: Int) : JobPhase()
    data class DownloadingImages(val done: Int, val total: Int) : JobPhase()
    data class Writing(val format: OutputFormat) : JobPhase()
    data class Uploading(val fileName: String) : JobPhase()
    /** Waiting for the user to sign in to `host` in the browser. */
    data class SigningIn(val host: String) : JobPhase()
    data object Finished : JobPhase()
    data class Failed(val message: String) : JobPhase()
}

data class JobOutcome(
    val book: BookInfo,
    val files: List<File>,
    val uploads: List<UploadResult>,
    /** Chapters that were refused or failed, with the reason. */
    val skipped: List<Pair<ChapterRef, String>>,
    val stopped: Boolean = false,
)

/**
 * Runs one download end to end: detect source, parse book, fetch chapters and images, write each
 * output format, and optionally upload. Mirrors the iOS `DownloadPipeline`.
 */
class DownloadPipeline(
    private val secrets: SecretStore,
    private val outputDirectory: File,
    private val web: WebEngineProviding = UnavailableWebEngine,
    private val images: ImageProcessing = PassthroughImages,
    private val logger: JobLogging = NullLogger,
    private val httpFactory: (SharedSettings) -> HttpFetching = { OkHttpFetcher(it) },
    /** The pause before the first retry pass over failed chapters; later passes wait longer. */
    private val retryPauseMillis: Long = 5_000,
    private val currentUploadSettings: (() -> UploadSettings)? = null,
    private val uploadContextFactory: (UploadSettings) -> UploadContext = { UploadContext(secrets, it) },
    private val generateOnStop: (() -> Boolean)? = null,
    private val onBook: ((List<ChapterRef>) -> Unit)? = null,
    private val onChapter: ((ChapterResult) -> Unit)? = null,
    /** OCR for kpage novels served as page images (the app's; none in tests). */
    private val ocr: com.shirochi.npia.core.PageOcrProviding? = null,
) {
    @Volatile
    private var outputStopped = false

    @Volatile
    private var outputBuild: Job? = null

    @Volatile
    private var earlyChapters: EarlyChapters? = null

    /**
     * A second Stop, pressed while files are generated from a stopped download ("Generate on stop"):
     * ends that build too, the stitching in progress included. Nothing is written.
     */
    fun stopOutput() {
        outputStopped = true
        earlyChapters?.close()
        outputBuild?.cancel()
    }

    suspend fun run(url: String, settings: AppSettings, onPhase: (JobPhase) -> Unit = {}): JobOutcome {
        // Image bytes wait in files until the book is written (see ImageStore).
        val store = ImageStore.create()
        try {
            return download(url, settings, onPhase, store)
        } finally {
            store.close()
        }
    }

    private fun skipChapterImages(settings: AppSettings, url: String): Boolean =
        settings.images.skipChapterImages && (settings.images.skipImagesAllSites || isBkr(url))

    /** A twkan.com book with Simplified Chinese chosen in Settings (the site itself serves Traditional). */
    private fun simplifiedChinese(settings: AppSettings, url: String): Boolean =
        settings.sources.twkanScript == ChineseScript.SIMPLIFIED && ChineseScript.isScriptHost(url)

    private fun simplified(ref: ChapterRef): ChapterRef = ref.copy(title = ChineseScript.toSimplified(ref.title))

    private fun simplified(book: BookInfo): BookInfo = book.copy(
        title = ChineseScript.toSimplified(book.title),
        author = book.author?.let(ChineseScript::toSimplified),
        synopsis = book.synopsis?.let(ChineseScript::toSimplified),
        chapters = book.chapters.map { simplified(it) },
        notices = book.notices.map { simplified(it) },
    )

    private fun isBkr(url: String): Boolean {
        val host = runCatching { java.net.URI(url).host }.getOrNull()?.lowercase()?.trimEnd('.') ?: return false
        val domain = "\u0062\u006f\u006f\u006b\u006b\u006f\u0072.com"
        return host == domain || host.endsWith(".$domain")
    }

    private suspend fun download(url: String, settings: AppSettings, onPhase: (JobPhase) -> Unit, store: ImageStore): JobOutcome {
        val started = System.nanoTime()
        if (SiteOptOuts.matches(url)) {
            logger.log(LogLevel.ERROR, SiteOptOuts.MESSAGE)
            throw SourceException.SiteDisabled(url)
        }
        val adapter = SourceCatalog.require(url, settings.engines)
        val requested = settings.effective(SourceCatalog.adapterFor(url)?.id ?: adapter.id)
        val http = httpFactory(settings.effective(adapter.id))
        val context = SourceContext(http, web, secrets, settings, logger, ocr = ocr)
        val first = settings.effective(adapter.id)
        val browserStatus = if (adapter.id == SourceId.NPIA) {
            ", browser fallback ${if (settings.npia.useBrowserFallback) "on" else "off"}"
        } else ""
        logger.log(LogLevel.INFO, "Starting ${adapter.id.raw} download: $url")
        logger.log(
            LogLevel.DEBUG,
            "Settings: formats ${first.formats.joinToString("/") { it.raw }}, ${first.threads} threads, " +
                "${first.maxRetries} retries, pause ${first.intervalRange.first}-${first.intervalRange.second} s, " +
                "cache ${if (first.useCache) "on" else "off"}$browserStatus",
        )

        onPhase(JobPhase.FetchingBook)
        val book = try {
            adapter.parseBook(url, context)
        } catch (e: SourceException.LoginRequired) {
            signIn(url, adapter.id, onPhase)
            onPhase(JobPhase.FetchingBook)
            adapter.parseBook(url, context)
        }
        logger.log(LogLevel.INFO, "${book.title}: ${book.chapters.size} chapters")

        // Keep the Add screen's range when another engine reads this source's book.
        val owner = adapter.owner(book)
        val shared = settings.effective(owner.id).copy(rangeFrom = requested.rangeFrom, rangeTo = requested.rangeTo)
        if (owner.id != adapter.id) logger.log(LogLevel.INFO, "Book read by the ${owner.id.raw} engine")
        val unlocked = autoPurchase(owner, book, shared, context)
        var selected = select(book.chapters.map { if (it.id in unlocked) it.copy(isPaid = false) else it }, shared)
        if (owner.id == SourceId.NPIA && settings.npia.includeNotices) selected = book.notices + selected
        onBook?.invoke(selected)
        val range = ChapterRangeText.named(shared.rangeFrom, shared.rangeTo, shared.rangeList).let { if (it.isEmpty()) "" else "chapters $it" }
        // Notices are not chapters of the book: counted apart, so the line never reads "157 of 154".
        val notices = selected.count { it.isNotice }
        logger.log(
            LogLevel.INFO,
            "Downloading ${selected.size - notices} of ${book.chapters.size} chapters" +
                (if (range.isNotEmpty()) " ($range)" else "") +
                (if (notices > 0) ", and $notices notice${if (notices == 1) "" else "s"}" else ""),
        )
        onPhase(JobPhase.FetchingChapters(0, selected.size))
        val completed = ConcurrentHashMap<String, ChapterResult>()
        // A chapter's images start downloading as soon as it is read, not after the last chapter (ImagePrefetch).
        val skipImages = skipChapterImages(settings, url)
        val prefetch = if (skipImages || settings.images.saveImageUrlsOnly) null
            else ImagePrefetch(http, store, shared.imageWorkers, coroutineContext, logger = logger)
        // A Folder or ZIP output: each chapter is prepared (and stitched) as soon as its images are in,
        // not after the last chapter is read (EarlyChapters).
        // Not for a book converted to Simplified Chinese: that happens once every chapter is in.
        val chapterExport = if (!skipImages && !settings.images.saveImageUrlsOnly && !simplifiedChinese(settings, url) &&
            shared.formats.any { it == OutputFormat.FOLDER || it == OutputFormat.ZIP }) {
            FolderWriter.Prepared(outputDirectory, settings.images, images)
        } else null
        val early = chapterExport?.let { prepared ->
            EarlyChapters(http, { client -> imageStage(client, settings, owner.id, shared, true, store, prefetch) }, prepared,
                preserveSources = settings.images.compressAfterStitch && otherImageOutputs(shared),
                stitching = settings.images.webtoonExport && settings.images.stitchImages, logger = logger)
        }
        earlyChapters = early
        val chapterRun = chapterContext(context, selected.size, onPhase, store, prefetch) { result ->
            completed[result.ref.id] = result
            prefetch?.offer(result)
            early?.offer(result)
        }
        // True once every chapter is read and the files are being made.
        var building = false
        try {
            val results = adapter.parseChapters(selected, book, chapterRun).toMutableList()
            retryFailed(adapter, book, chapterRun, results, shared.maxRetries)
            building = true
            return finishDownload(book, results, owner.id, shared, settings, http, url, store, started, onPhase,
                prefetch = prefetch, prepared = chapterExport, early = early)
        } catch (cancelled: CancellationException) {
            // A stop ends the image downloads on their way too; what already arrived is used below.
            prefetch?.close()
            // A Stop while the files are made ends the job at once (the stitching in progress too). It used
            // to start the whole build again, in a way no Stop could end. Only a Stop while the chapters
            // are read generates files from what was read.
            if (building) {
                early?.close()
                throw cancelled
            }
            if (!(generateOnStop?.invoke() ?: shared.generateOnStop) || completed.values.none { it is ChapterResult.Content }) {
                early?.close()
                throw cancelled
            }
            val results = selected.mapNotNull { completed[it.id] }
            logger.log(LogLevel.INFO, "Stopped: generating files from ${results.count { it is ChapterResult.Content }} downloaded chapters")
            // Use collected text and image bytes. A stop never starts another network request or upload.
            val offline = object : HttpFetching {
                override suspend fun send(request: HttpRequest) = HttpResponse(request.url, 404, emptyMap(), byteArrayOf())
            }
            return withContext(NonCancellable) {
                // A job of its own, so that a second Stop can end this build (`stopOutput`).
                val build = CoroutineScope(coroutineContext.minusKey(Job) + Job()).async {
                    finishDownload(book, results, owner.id, shared, settings.copy(upload = settings.upload.copy(autoUpload = false)),
                        offline, url, store, started, onPhase, stopped = true, prefetch = prefetch,
                        prepared = chapterExport, early = early)
                }
                outputBuild = build
                if (outputStopped) build.cancel()
                build.await()
            }
        } finally {
            prefetch?.close()
            early?.close()
            chapterExport?.close()
        }
    }

    private fun otherImageOutputs(shared: SharedSettings) =
        shared.formats.any { it == OutputFormat.EPUB || it == OutputFormat.CBZ || it == OutputFormat.PDF }

    /** The image step: with a Folder/ZIP export whose strips are compressed after stitching and no other image output, pages stay as they came. */
    private fun imageStage(
        http: HttpFetching, settings: AppSettings, source: SourceId, shared: SharedSettings, chapterExport: Boolean,
        store: ImageStore, prefetch: ImagePrefetch?,
    ): ImageStage {
        val compressAfter = chapterExport && settings.images.compressAfterStitch
        return ImageStage(http, settings, source,
            if (compressAfter && !otherImageOutputs(shared)) PassthroughImages else images, logger, store, prefetch)
    }

    /**
     * Auto purchase: unlocks the paid chapters that are in both the chapter range and the purchase
     * range, before they are downloaded. Returns the ids of the chapters that opened.
     */
    private suspend fun autoPurchase(adapter: SourceAdapter, book: BookInfo, shared: SharedSettings, context: SourceContext): Set<String> {
        if (!shared.autoPurchase) return emptySet()
        if (shared.purchaseRange == null) {
            logger.log(LogLevel.INFO, "Auto purchase is on but has no chapter range; nothing is purchased.")
            return emptySet()
        }
        val label = ChapterRangeText.named(shared.purchaseFrom, shared.purchaseTo, shared.purchaseList)
        val wanted = book.chapters.filter { it.isPaid && !it.isNotice && shared.purchasesChapter(it.index) && shared.keepsChapter(it.index) }
        if (wanted.isEmpty()) {
            logger.log(LogLevel.INFO, "Auto purchase ($label): no locked chapter in that range to unlock.")
            return emptySet()
        }
        logger.log(LogLevel.INFO, "Auto purchase ($label): ${wanted.size} locked chapter${if (wanted.size == 1) "" else "s"} to unlock with free tickets.")
        val opened = mutableSetOf<String>()
        for (ref in wanted) {
            coroutineContext.ensureActive()
            val result = try {
                adapter.unlock(ref, book, context)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                UnlockResult.NoTicket(e.message ?: e.toString())
            }
            when (result) {
                is UnlockResult.Unlocked -> {
                    opened += ref.id
                    logger.log(LogLevel.INFO, "Auto purchase: chapter ${ref.index} unlocked with ${result.with}.")
                }
                is UnlockResult.NoTicket ->
                    logger.log(LogLevel.WARNING, "Auto purchase: no ticket for chapter ${ref.index} (${result.reason}). Nothing was bought.")
                UnlockResult.SignedOut -> {
                    logger.log(LogLevel.WARNING, "Auto purchase needs a signed-in account. Sign in from the Browser tab, then download again.")
                    return opened
                }
                UnlockResult.Unsupported -> {
                    logger.log(LogLevel.WARNING, "Auto purchase ($label) is not available for ${adapter.id.raw} yet; the locked chapters stay locked.")
                    return opened
                }
            }
        }
        return opened
    }

    private suspend fun finishDownload(
        book: BookInfo, results: List<ChapterResult>, source: SourceId, shared: SharedSettings, settings: AppSettings,
        http: HttpFetching, url: String, store: ImageStore, started: Long, onPhase: (JobPhase) -> Unit,
        stopped: Boolean = false, prefetch: ImagePrefetch? = null,
        prepared: FolderWriter.Prepared? = null, early: EarlyChapters? = null,
    ): JobOutcome {
        // The chapter being prepared early is finished first; the ones still waiting are done below.
        early?.finish(stopped)

        if (!stopped && isBkr(url) && results.any { it is ChapterResult.Failed }) {
            throw SourceException.Parse("BKR: some chapters failed after retries. No partial book was written.")
        }
        val stripImages = if (skipChapterImages(settings, url))
            Regex("""(?is)<(?:img|image|source)\b[^>]*>|</?picture\b[^>]*>""") else null
        val toSimplified = simplifiedChinese(settings, url)
        if (toSimplified) logger.log(LogLevel.INFO, "Converting to Simplified Chinese")
        val chapters = mutableListOf<ChapterContent>()
        val skipped = mutableListOf<Pair<ChapterRef, String>>()
        // The page images of a chapter read by OCR are for the Folder, ZIP and CBZ outputs only.
        val wantsPages = shared.formats.any { it == OutputFormat.FOLDER || it == OutputFormat.ZIP || it == OutputFormat.CBZ }
        for (result in results) {
            when (result) {
                is ChapterResult.Content -> chapters += result.content.let { content ->
                    if (stripImages != null) {
                        content.copy(html = stripImages.replace(content.html, ""), images = emptyList(), pages = emptyList(), pagesTitle = null)
                    } else if (content.pages.isNotEmpty() && !wantsPages) {
                        content.pages.filter { page -> content.images.none { it.filename == page.filename } }
                            .forEach { store.dropHeld(it.filename) }
                        content.copy(pages = emptyList(), pagesTitle = null)
                    } else content
                }
                    .let {
                        if (toSimplified) it.copy(ref = simplified(it.ref), html = ChineseScript.toSimplified(it.html),
                            pagesTitle = it.pagesTitle?.let(ChineseScript::toSimplified)) else it
                    }
                is ChapterResult.Refused -> skipped += result.ref to result.reason
                is ChapterResult.Failed -> skipped += result.ref to result.message
            }
        }
        onPhase(JobPhase.FetchingChapters(results.size, results.size))
        logger.log(
            if (skipped.isEmpty()) LogLevel.INFO else LogLevel.WARNING,
            "Chapters: ${chapters.size} downloaded" + (if (skipped.isNotEmpty()) ", ${skipped.size} skipped or failed" else ""),
        )

        return writeOutputs(if (toSimplified) simplified(book) else book, chapters, skipped, source, shared, settings, http, url, store, started, onPhase, prepared, stopped,
            prefetch, early?.done.orEmpty())
    }

    private suspend fun writeOutputs(
        book: BookInfo, chapters: MutableList<ChapterContent>, skipped: List<Pair<ChapterRef, String>>,
        source: SourceId, shared: SharedSettings, settings: AppSettings, http: HttpFetching,
        url: String, store: ImageStore, started: Long, onPhase: (JobPhase) -> Unit,
        prepared: FolderWriter.Prepared?,
        stopped: Boolean,
        prefetch: ImagePrefetch? = null,
        /** Chapters the Folder/ZIP export already holds (EarlyChapters), by chapter id: their images are done. */
        earlier: Map<String, EarlyChapters.Done> = emptyMap(),
    ): JobOutcome {
        val compressAfter = prepared != null && settings.images.compressAfterStitch
        val otherImageOutputs = otherImageOutputs(shared)
        val stage = imageStage(http, settings, source, shared, prepared != null, store, prefetch)
        val all = chapters.toList()
        if (earlier.isNotEmpty()) {
            chapters.removeAll { it.ref.id in earlier }
            logger.log(LogLevel.INFO, "${earlier.size} chapter${if (earlier.size == 1) " was" else "s were"} prepared for the " +
                "Folder/ZIP output while the chapters were read")
        }
        // The image step finishes after the chapters and can be far longer than them (an illustrated book
        // has several images a chapter). Say so in the log: without these lines the progress bar keeps
        // counting "Images n/total" after the last chapter line, with nothing to show what it counts.
        val imageRefs = chapters.flatMap { it.everyImage() }
        val imageFiles = imageRefs.distinctBy { it.filename }.size
        if (imageFiles > 0 && !settings.images.saveImageUrlsOnly) {
            val addresses = imageRefs.distinctBy { it.url }.size
            val early = prefetch?.started ?: 0
            logger.log(
                LogLevel.INFO,
                "Downloading $imageFiles image${if (imageFiles == 1) "" else "s"} from " +
                    "${chapters.count { it.everyImage().isNotEmpty() }} of ${chapters.size} chapters" +
                    (if (addresses < imageFiles) " ($addresses different addresses)" else "") +
                    (if (early > 0) "; $early started while the chapters were read" else ""),
            )
        }
        // Each image then gets its own line (ImageStage), as on the desktop.
        val progress: (Int, Int) -> Unit = { done, total -> onPhase(JobPhase.DownloadingImages(done, total)) }
        val imageOutput = if (prepared == null) stage.run(chapters, onProgress = progress) else coroutineScope {
            val ready = Channel<Pair<ChapterContent, Map<String, ByteArray>>>(capacity = 1)
            val writer = launch {
                for ((chapter, bytes) in ready) {
                    if (settings.images.webtoonExport && settings.images.stitchImages &&
                        chapter.images.size > 1 && chapter.images.all { bytes.containsKey(it.filename) }) {
                        logger.log(LogLevel.INFO, "Stitching chapter ${chapter.ref.index}: ${chapter.ref.title}")
                    }
                    prepared.append(chapter, bytes)
                }
            }
            val output = stage.run(chapters, preserveChapterSources = compressAfter && otherImageOutputs,
                onChapterReady = { chapter, bytes -> ready.send(chapter to bytes) },
                onProgress = progress)
            ready.close()
            writer.join()
            output
        }.let { output ->
            if (earlier.isEmpty()) return@let output
            // The chapters prepared early and the rest, as one result in the book's order.
            val later = output.chapters.associateBy { it.ref.id }
            ImageStage.Output(all.mapNotNull { earlier[it.ref.id]?.chapter ?: later[it.ref.id] },
                JoinedImages(earlier.values.map { it.images } + output.images), output.failed + earlier.values.sumOf { it.failed })
        }
        if (imageOutput.images.isNotEmpty()) {
            logger.log(
                if (imageOutput.failed > 0) LogLevel.WARNING else LogLevel.INFO,
                "Images: ${imageOutput.images.size} kept" + (if (imageOutput.failed > 0) ", ${imageOutput.failed} could not be downloaded" else ""),
            )
        } else if (imageOutput.failed > 0) {
            logger.log(LogLevel.WARNING, "${imageOutput.failed} images could not be downloaded")
        }
        chapters.clear()
        chapters += imageOutput.chapters
        val cover = book.coverUrl?.let { coverUrl ->
            runCatching {
                dataUrlBytes(coverUrl) ?: http.get(coverUrl).let { answer ->
                    // A server that refuses requests without a Referer (fanfox): asked again from the book's page.
                    if (answer.status == 401 || answer.status == 403) http.get(coverUrl, mapOf("Referer" to book.url)) else answer
                }.takeIf { it.status in 200..299 }?.body
            }
                .onFailure { logger.log(LogLevel.WARNING, "Cover could not be downloaded: ${it.message ?: it}") }
                .getOrNull()?.takeIf { it.isNotEmpty() }?.let { data ->
                val processed = runCatching { images.process(data, isCover = true) }.getOrElse { ProcessedImage(data, sniffImageExtension(data)) }
                BookBundle.Cover(processed.data, processed.fileExtension)
            }
        }

        val bundle = BookBundle(book, chapters, imageOutput.images, cover, settings)
        // The page images of a chapter read by OCR go to the Folder, ZIP and CBZ outputs only: the EPUB,
        // PDF and HTML (which add every image they are given) get the book without them.
        val textBundle = withoutPageImages(bundle)
        val baseName = Writers.baseName(book, shared) + if (stopped) "_partial" else ""
        val files = shared.formats.mapNotNull { format ->
            onPhase(JobPhase.Writing(format))
            logger.log(LogLevel.INFO, "Writing ${format.raw.uppercase()}")
            val writer = Writers.writer(format)
            val formatBundle = if (format == OutputFormat.FOLDER || format == OutputFormat.ZIP || format == OutputFormat.CBZ) bundle else textBundle
            var file = try {
                if (prepared != null && (format == OutputFormat.FOLDER || format == OutputFormat.ZIP)) {
                    if (format == OutputFormat.FOLDER &&
                        shared.formats.indexOf(OutputFormat.FOLDER) < shared.formats.indexOf(OutputFormat.ZIP)) {
                        prepared.pack()
                    }
                    prepared.publish(format, baseName)
                } else writer.write(formatBundle, baseName, outputDirectory)
            } catch (e: OutputSkipped) {
                logger.log(LogLevel.WARNING, e.message.orEmpty())
                return@mapNotNull null
            }
            val targetMb = settings.images.recompressTargetMb
            if (targetMb != null && targetMb > 0 && (format == OutputFormat.EPUB || format == OutputFormat.PDF)) {
                file = shrink(file, formatBundle, writer, baseName, (targetMb * 1_048_576).toLong(), store)
            }
            logger.log(LogLevel.INFO, "Wrote ${file.name} (${sizeText(file)})")
            file
        }

        val uploads = mutableListOf<UploadResult>()
        var wasStopped = stopped
        val upload = if (stopped) settings.upload else currentUploadSettings?.invoke() ?: settings.upload
        if (upload.autoUpload && files.isNotEmpty()) {
            // Folder outputs (separate TXT) are zipped by the catalog; several files may share a ZIP.
            // The stem names files whose titles hosts would reduce to nothing (npia_123456.epub).
            val stem = UploadStem.of(source.raw, UploadStem.bookId(url, book.id))
            val uploadContext = uploadContextFactory(upload)
            val plan = UploaderCatalog.plan(files.map { UploadItem(it, stem) }, upload, uploadContext)
            try {
                UploaderCatalog.uploadAll(plan, upload, uploadContext, listener = object : UploadListener {
                    override fun onStart(position: Int, total: Int, upload: PlannedUpload, name: String) {
                        onPhase(JobPhase.Uploading(name))
                        logger.log(LogLevel.INFO, "Uploading $name ($position of $total)")
                    }

                    override fun onPreparing(index: Int, total: Int) {
                        logger.log(LogLevel.INFO, "Preparing ZIP $index of $total")
                    }

                    override fun onHost(name: String) {
                        logger.log(LogLevel.INFO, "Trying $name")
                    }

                    override fun onHostFailed(name: String, reason: String) {
                        logger.log(LogLevel.WARNING, "$name: $reason")
                    }

                    override fun onFinished(position: Int, outcome: UploadOutcome) {
                        val result = outcome.result
                        if (result != null) {
                            uploads += result
                            logger.log(LogLevel.INFO, "Uploaded ${result.label}: ${result.link}")
                        } else {
                            logger.log(LogLevel.WARNING, "Upload failed for ${outcome.name}: ${outcome.error}")
                        }
                    }
                })
            } catch (cancelled: CancellationException) {
                wasStopped = true
                logger.log(LogLevel.INFO, "Upload stopped; generated files kept")
            }
        }

        onPhase(JobPhase.Finished)
        logger.log(LogLevel.INFO, "Finished in ${durationText((System.nanoTime() - started) / 1_000_000)}")
        return JobOutcome(book, files, uploads, skipped, wasStopped)
    }

    /**
     * Gives the chapters that failed (not the refused ones) more passes, each after a longer pause:
     * BKR uses the configured Retries value; other sources keep [MAX_RETRY_PASSES].
     */
    private suspend fun retryFailed(
        adapter: SourceAdapter,
        book: BookInfo,
        context: SourceContext,
        results: MutableList<ChapterResult>,
        maxRetries: Int,
    ) {
        val passes = if (isBkr(book.url)) maxRetries.coerceAtLeast(0)
            else maxRetries.coerceIn(0, MAX_RETRY_PASSES)
        for (pass in 1..passes) {
            val failed = results.withIndex().filter { it.value is ChapterResult.Failed }
            if (failed.isEmpty()) return
            logger.log(LogLevel.INFO, "Retrying ${failed.size} failed chapter${if (failed.size == 1) "" else "s"} (pass $pass of $passes)")
            delay(retryPauseMillis * pass)
            val again = adapter.parseChapters(failed.map { it.value.ref }, book, context)
            again.forEachIndexed { i, result -> if (i < failed.size) results[failed[i].index] = result }
        }
    }

    /** The bytes of a `data:...;base64,` URL (a cover a source fetched itself), else null. */
    private fun dataUrlBytes(url: String): ByteArray? {
        if (!url.startsWith("data:", ignoreCase = true) || !url.contains(";base64,")) return null
        return java.util.Base64.getMimeDecoder().decode(url.substringAfter(";base64,"))
    }

    private fun sizeText(file: File): String {
        val bytes = if (file.isDirectory) file.walkTopDown().filter { it.isFile }.sumOf { it.length() } else file.length()
        return when {
            bytes >= 1_048_576 -> String.format(java.util.Locale.US, "%.1f MB", bytes / 1_048_576.0)
            bytes >= 1024 -> "${bytes / 1024} KB"
            else -> "$bytes B"
        }
    }

    private fun durationText(millis: Long): String {
        val seconds = millis / 1000
        return if (seconds >= 60) "${seconds / 60} m ${seconds % 60} s" else String.format(java.util.Locale.US, "%.1f s", millis / 1000.0)
    }

    /**
     * `recompressTargetMb`: re-encode images at falling quality and rewrite until the file fits,
     * at most four passes (desktop `_recompress_to_target_size`).
     */
    private suspend fun shrink(file: File, bundle: BookBundle, writer: BookWriter, baseName: String, targetBytes: Long, store: ImageStore): File {
        var current = file.length()
        if (current <= targetBytes) return file
        logger.log(LogLevel.INFO, "${file.name} is $current bytes; recompressing images toward $targetBytes")
        var quality = maxOf(10, bundle.settings.images.quality)
        var working = bundle
        var output = file
        for (pass in 1..4) {
            coroutineContext.ensureActive()
            quality = ImageStage.nextRecompressQuality(quality, current, targetBytes) ?: break
            val q = quality
            val reencoded = withContext(Dispatchers.Default) {
                store.transform(working.images, "pass$pass") { name, data -> images.reencode(data, ImageReferences.extension(name), q) }
            }
            val cover = working.cover?.let { BookBundle.Cover(images.reencode(it.data, it.fileExtension, q), it.fileExtension) }
            working = BookBundle(working.book, working.chapters, reencoded, cover, working.settings)
            output = writer.write(working, baseName, outputDirectory)
            current = output.length()
            logger.log(LogLevel.INFO, "Pass $pass at quality $quality: $current bytes")
            if (current <= targetBytes) break
        }
        return output
    }

    /** Logs each chapter result and advances progress immediately, including results from retries. */
    private fun chapterContext(
        base: SourceContext,
        total: Int,
        onPhase: (JobPhase) -> Unit,
        store: ImageStore,
        prefetch: ImagePrefetch?,
        onResult: (ChapterResult) -> Unit,
    ): SourceContext {
        val done = AtomicInteger()
        val starts = ConcurrentHashMap<String, Long>()
        return SourceContext(base.http, base.web, base.secrets, base.settings, base.logger, ocr = base.ocr,
            onChapterStarted = { ref -> if (base.settings.shared.chapterTiming) starts[ref.id] = System.nanoTime() },
            // An image a source downloads itself while reading a chapter gets its log line as it arrives.
            onImage = { ref, position, total, filename, bytes, seconds -> prefetch?.arrived(ref, position, total, filename, bytes, seconds) },
            keep = store::keep, onChapter = { result ->
            onResult(result)
            onChapter?.let { publish ->
                val live = if (result is ChapterResult.Content) ChapterResult.Content(result.content.copy(
                    images = result.content.images.map { it.copy(data = it.data ?: store.held(it.filename)) }
                )) else result
                publish(live)
            }
            val elapsed = starts.remove(result.ref.id)?.let { " (${durationText((System.nanoTime() - it) / 1_000_000)})" }.orEmpty()
            // A notice has its own numbering: "Notice 1" beside "Chapter 1", not two "Chapter 1" lines.
            val label = "${if (result.ref.isNotice) "Notice" else "Chapter"} ${result.ref.index}: ${result.ref.title}$elapsed"
            when (result) {
                is ChapterResult.Content -> logger.log(LogLevel.INFO, label)
                is ChapterResult.Refused -> logger.log(LogLevel.WARNING, "$label skipped: ${result.reason}")
                is ChapterResult.Failed -> logger.log(LogLevel.WARNING, "$label failed: ${result.message}")
            }
            val count = done.incrementAndGet().coerceAtMost(total)
            onPhase(JobPhase.FetchingChapters(count, total))
        })
    }

    /**
     * Opens the sign-in browser on the book's site and waits for the user to finish. Without a
     * visible screen (app in the background) the job fails with instructions instead.
     */
    private suspend fun signIn(url: String, source: SourceId, onPhase: (JobPhase) -> Unit) {
        val host = bareHost(url).ifEmpty { source.raw }
        logger.log(LogLevel.INFO, "Sign-in needed for $host; opening the browser")
        onPhase(JobPhase.SigningIn(host))
        try {
            web.presentLogin(url, source.raw)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            throw SourceException.Blocked("sign in to $host in the Browser tab, then retry (${e.message})")
        }
    }

    companion object {
        const val MAX_RETRY_PASSES = 3

        /**
         * The book for the outputs that write text (EPUB, TXT, PDF, HTML): without the page images of
         * the chapters read by OCR, which only the Folder, ZIP and CBZ outputs write. The bundle itself
         * when no chapter has pages.
         */
        internal fun withoutPageImages(bundle: BookBundle): BookBundle {
            val pageOnly = bundle.chapters.flatMap { it.pages }.map { it.filename }.toSet() -
                bundle.chapters.flatMap { it.images }.map { it.filename }.toSet()
            if (pageOnly.isEmpty()) return bundle
            return BookBundle(bundle.book, bundle.chapters, ExcludingImages(bundle.images, pageOnly), bundle.cover, bundle.settings)
        }

        /** Applies the chapter range and paid filter. */
        fun select(chapters: List<ChapterRef>, shared: SharedSettings): List<ChapterRef> {
            return chapters.filter { c -> shared.keepsChapter(c.index) && !(shared.skipPaid && c.isPaid) }
        }
    }
}
