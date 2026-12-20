package com.shirochi.npia.pipeline

import com.shirochi.npia.core.AppSettings
import com.shirochi.npia.core.ChapterContent
import com.shirochi.npia.core.HttpFetching
import com.shirochi.npia.core.ImageProcessing
import com.shirochi.npia.core.ImageRef
import com.shirochi.npia.core.JobLogging
import com.shirochi.npia.core.LogLevel
import com.shirochi.npia.core.NullLogger
import com.shirochi.npia.core.ProcessedImage
import com.shirochi.npia.core.SourceId
import com.shirochi.npia.core.sniffImageExtension
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import kotlin.coroutines.coroutineContext
import kotlin.math.sqrt

/**
 * Downloads and recompresses chapter images with bounded concurrency (`imageWorkers` downloads,
 * `compressionWorkers` encodes), then points the chapter HTML at the final file names.
 * Mirrors the iOS `ImageStage`.
 */
class ImageStage(
    private val http: HttpFetching,
    private val settings: AppSettings,
    private val source: SourceId,
    private val processor: ImageProcessing,
    private val logger: JobLogging = NullLogger,
    /** Where encoded bytes wait until the book is written; without one they stay in memory. */
    private val store: ImageStore? = null,
    /** Images that started downloading while the chapters were read: waited for, then taken from the store. */
    private val prefetch: ImagePrefetch? = null,
) {
    class Output(
        val chapters: List<ChapterContent>,
        /** Processed bytes keyed by the (possibly renamed) `ImageRef.filename`. */
        val images: Map<String, ByteArray>,
        val failed: Int,
    )

    suspend fun run(
        chapters: List<ChapterContent>,
        preserveChapterSources: Boolean = false,
        onChapterReady: (suspend (ChapterContent, Map<String, ByteArray>) -> Unit)? = null,
        onProgress: (done: Int, total: Int) -> Unit = { _, _ -> },
    ): Output {
        if (settings.images.saveImageUrlsOnly) {
            return Output(chapters.map(::remoteOnly), emptyMap(), 0)
        }

        // One download per file name, in reading order.
        // A chapter read by OCR has its pages too (the Folder, ZIP and CBZ outputs): they come before its pictures.
        val unique = chapters.flatMap { it.everyImage() }.distinctBy { it.filename }
        val pageOf = chapters.flatMap { chapter -> chapter.everyImage().map { it.filename to chapter.ref.url } }.toMap()
        // The desktop's label for each image's log lines: "[12] Image #3 [Chapter title]".
        val labelOf = HashMap<String, String>()
        for (chapter in chapters) {
            val number = (if (chapter.ref.isNotice) "N" else "") + chapter.ref.index
            chapter.everyImage().forEachIndexed { position, image ->
                labelOf.getOrPut(image.filename) { "[$number] Image #${position + 1} [${chapter.ref.title}]" }
            }
        }
        val downloads = Semaphore(settings.effective(source).imageWorkers.coerceAtLeast(1))
        val encodes = Semaphore(settings.images.compressionWorkers.coerceAtLeast(1))
        val progress = Mutex()
        val processed = mutableMapOf<String, ProcessedImage>()
        val panels = if (preserveChapterSources) mutableMapOf<String, ProcessedImage>() else processed
        val unfinished = if (onChapterReady == null) mutableSetOf() else unique.mapTo(mutableSetOf()) { it.filename }
        val ordered = if (onChapterReady == null) emptyList()
            else chapters.filter { it.ref.isNotice } + chapters.filter { !it.ref.isNotice }
        var nextChapter = 0
        var done = 0
        onProgress(0, unique.size)

        suspend fun publishReady() {
            if (onChapterReady == null) return
            while (nextChapter < ordered.size) {
                // The Folder/ZIP view of the chapter: its page images under the list's name (a chapter read by OCR).
                val chapter = ordered[nextChapter].pageView()
                if (chapter.images.any { it.filename in unfinished }) break
                val names = chapter.images.map { it.filename }.distinct()
                val ready = names.mapNotNull { name -> panels[name]?.let { name to it } }.toMap()
                val renamed = renames(names, ready)
                // Keep missing refs in this view so a failed panel cannot join two strips across a gap.
                val refs = chapter.images.map { ImageRef(it.url, renamed[it.filename] ?: it.filename) }
                onChapterReady(chapter.copy(images = refs), imageView(ready, renamed,
                    if (preserveChapterSources) RAW else ENCODED))
                nextChapter += 1
            }
        }
        publishReady()
        coroutineScope {
            unique.map { ref ->
                async {
                    var original: ProcessedImage? = null
                    // The download slot is held through encoding so raw bytes never pile up.
                    val label = labelOf[ref.filename] ?: ref.filename
                    val image = downloads.withPermit {
                        download(ref, pageOf[ref.filename], label)?.let { data ->
                            if (preserveChapterSources) {
                                store?.put(RAW + ref.filename, data)
                                original = ProcessedImage(if (store == null) data else ByteArray(0), sniffImageExtension(data))
                            }
                            encodes.withPermit { encode(data) }.also { encoded ->
                                if (encoded.data.size < data.size) {
                                    val saved = (1 - encoded.data.size.toDouble() / data.size) * 100
                                    logger.log(LogLevel.DEBUG, "  ⚙ $label: ${formatSize(data.size.toLong())} → " +
                                        "${formatSize(encoded.data.size.toLong())} (${"%.0f".format(java.util.Locale.ROOT, saved)}% saved)")
                                }
                            }
                        }
                    }?.let { stored(ref.filename, it) }
                    progress.withLock {
                        if (image != null) processed[ref.filename] = image
                        original?.let { panels[ref.filename] = it }
                        unfinished.remove(ref.filename)
                        done += 1
                        onProgress(done, unique.size)
                        publishReady()
                    }
                }
            }.awaitAll()
        }

        val renames = renames(unique.map { it.filename }, processed)
        return Output(chapters.map { apply(renames, it, processed.keys) }, imageView(processed, renames), unique.size - processed.size)
    }

    private fun imageView(processed: Map<String, ProcessedImage>, renames: Map<String, String>,
                          prefix: String = ENCODED): Map<String, ByteArray> =
        store?.view(processed.keys.associate { name -> (renames[name] ?: name) to prefix + name })
            ?: processed.entries.associate { (name, image) -> (renames[name] ?: name) to image.data }

    /** `page`: the chapter's address, sent as the Referer when the image server refuses a request without one (fanfox). */
    /**
     * One log line per image, as the desktop writes them: "✓ label: size [speed]" when it arrived,
     * "✗ label: reason" (with its address) when it did not. The ✓ and ⚙ lines are details (debug
     * level): the log view's Details switch shows or hides them; a failure always shows.
     */
    private suspend fun download(ref: ImageRef, page: String? = null, label: String = ref.filename): ByteArray? {
        coroutineContext.ensureActive()
        if (ref.data == null) prefetch?.await(ref.filename)
        // Bytes that came with the chapter, or that were downloaded while the chapters were read: no request, no speed.
        (ref.data ?: store?.held(ref.filename))?.let { held ->
            // An image downloaded early has its line (with its speed) from when it arrived.
            if (prefetch?.brought(ref.filename) != true) logger.log(LogLevel.DEBUG, "  ✓ $label: ${formatSize(held.size.toLong())}")
            return held
        }
        val started = System.nanoTime()
        return try {
            var response = http.get(ref.url)
            if ((response.status == 401 || response.status == 403) && !page.isNullOrEmpty()) {
                response = http.get(ref.url, mapOf("Referer" to page))
            }
            if (response.status !in 200..299 || response.body.isEmpty()) {
                logger.log(LogLevel.WARNING, "  ✗ $label: HTTP ${response.status}: ${ref.url}")
                null
            } else {
                val seconds = ((System.nanoTime() - started) / 1e9).coerceAtLeast(0.001)
                logger.log(LogLevel.DEBUG, "  ✓ $label: ${formatSize(response.body.size.toLong())} " +
                    "[${formatSize((response.body.size / seconds).toLong())}/s]")
                response.body
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            logger.log(LogLevel.WARNING, "  ✗ $label: ${e.message}: ${ref.url}")
            null
        }
    }

    /** With a store, the encoded bytes go to disk at once and only the file type stays in memory. */
    private fun stored(filename: String, image: ProcessedImage): ProcessedImage {
        val store = store ?: return image
        store.put(ENCODED + filename, image.data)
        store.dropHeld(filename)
        return ProcessedImage(ByteArray(0), image.fileExtension)
    }

    private suspend fun encode(data: ByteArray): ProcessedImage = withContext(Dispatchers.Default) {
        try {
            processor.process(data)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            ProcessedImage(data, sniffImageExtension(data))
        }
    }

    companion object {
        private const val ENCODED = "encoded:"
        private const val RAW = "raw:"

        /** A byte count as the desktop log writes it: "512 B", "19.5 KB", "1.20 MB". */
        fun formatSize(bytes: Long): String = when {
            bytes < 1024 -> "$bytes B"
            bytes < 1024 * 1024 -> "%.1f KB".format(java.util.Locale.ROOT, bytes / 1024.0)
            else -> "%.2f MB".format(java.util.Locale.ROOT, bytes / (1024.0 * 1024.0))
        }

        /**
         * Old name -> new name for every image whose extension changed. Collisions get a numeric
         * suffix so two sources never overwrite each other.
         */
        fun renames(names: List<String>, processed: Map<String, ProcessedImage>): Map<String, String> {
            val taken = names.toMutableSet()
            val renames = mutableMapOf<String, String>()
            for (name in names) {
                val image = processed[name] ?: continue
                if (image.fileExtension == "bin") continue
                val current = ImageReferences.extension(name)
                if (current == image.fileExtension || (current == "jpeg" && image.fileExtension == "jpg")) continue
                var candidate = ImageReferences.renamed(name, image.fileExtension)
                var counter = 2
                while (candidate in taken) {
                    val stem = ImageReferences.renamed(name, "x").removeSuffix(".x")
                    candidate = "${stem}_$counter.${image.fileExtension}"
                    counter += 1
                }
                taken += candidate
                renames[name] = candidate
            }
            return renames
        }

        /** Renames refs and HTML references; drops refs whose download failed. */
        fun apply(renames: Map<String, String>, chapter: ChapterContent, kept: Set<String>): ChapterContent {
            val local = chapter.images.mapNotNull { ref -> renames[ref.filename]?.let { ref.filename to it } }.toMap()
            val html = if (local.isEmpty()) chapter.html else ImageReferences.rewrite(chapter.html, local)
            val images = chapter.images.filter { it.filename in kept }.map { ref ->
                ImageRef(ref.url, renames[ref.filename] ?: ref.filename)
            }
            val pages = chapter.pages.filter { it.filename in kept }.map { ref ->
                ImageRef(ref.url, renames[ref.filename] ?: ref.filename)
            }
            return chapter.copy(html = html, images = images, pages = pages)
        }

        /** `saveImageUrlsOnly`: point every reference at the remote URL and download nothing. */
        fun remoteOnly(chapter: ChapterContent): ChapterContent {
            val remote = chapter.images
                .filter { it.url.startsWith("http://", ignoreCase = true) || it.url.startsWith("https://", ignoreCase = true) }
                .associate { it.filename to it.url }
            // The whole value becomes the remote URL, including any `../` prefix.
            val html = if (remote.isEmpty()) chapter.html else ImageReferences.rewriteValues(chapter.html) { value ->
                remote[value] ?: remote.entries.firstOrNull { value.endsWith("/" + it.key) }?.value
            }
            return chapter.copy(html = html, images = emptyList())
        }

        /**
         * Next quality for one `recompressTargetMb` pass, or null when it cannot go lower. Mirrors
         * the desktop heuristic: quality * sqrt(target / size), at least 10 lower per pass, floor 10.
         */
        fun nextRecompressQuality(current: Int, size: Long, target: Long): Int? {
            val minimum = 10
            val ratio = target.toDouble() / size.coerceAtLeast(1)
            var next = maxOf(minimum, (current * sqrt(ratio)).toInt())
            if (next >= current) next = maxOf(minimum, current - 10)
            return if (next == current) null else next
        }
    }
}
