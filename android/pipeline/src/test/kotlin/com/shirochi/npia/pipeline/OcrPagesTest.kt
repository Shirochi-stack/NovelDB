package com.shirochi.npia.pipeline

import com.shirochi.npia.core.AppSettings
import com.shirochi.npia.core.BookInfo
import com.shirochi.npia.core.ChapterContent
import com.shirochi.npia.core.ChapterRef
import com.shirochi.npia.core.ChapterResult
import com.shirochi.npia.core.HttpFetching
import com.shirochi.npia.core.HttpRequest
import com.shirochi.npia.core.HttpResponse
import com.shirochi.npia.core.ImageRef
import com.shirochi.npia.core.PassthroughImages
import com.shirochi.npia.core.SourceId
import com.shirochi.npia.output.BookBundle
import com.shirochi.npia.output.CbzWriter
import com.shirochi.npia.output.EpubWriter
import com.shirochi.npia.output.FolderWriter
import com.shirochi.npia.core.OutputFormat
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.util.zip.ZipFile

/** A kpage chapter read by OCR keeps its page images for the Folder, ZIP and CBZ outputs; the text outputs get the OCR text. */
class OcrPagesTest {
    @get:Rule
    val temp = TemporaryFolder()

    private val png = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A) + ByteArray(32) { 7 }

    private val offline = object : HttpFetching {
        override suspend fun send(request: HttpRequest) = HttpResponse(request.url, 404, emptyMap(), byteArrayOf())
    }

    private fun page(number: Int) = ImageRef("https://img.example/p$number", "images/0001_%02d.png".format(number), png + byteArrayOf(number.toByte()))

    /** Pages 1 and 4 are pictures; 2 and 3 were text. The OCR title is the chapter's subtitle, the list name is "Episode 1". */
    private fun ocrChapter(): ChapterContent {
        val pages = (1..4).map(::page)
        val pictures = listOf(pages[0], pages[3])
        val html = "<div><img src=\"images/0001_01.png\"/></div><p>OCR text.</p><div><img src=\"images/0001_04.png\"/></div>"
        return ChapterContent(ChapterRef("1", 1, "Subtitle"), html, pictures, pages = pages, pagesTitle = "Episode 1")
    }

    /** No stitching: the test pages are not decodable pictures. */
    private fun settings() = AppSettings().let { it.copy(images = it.images.copy(webtoonExport = false)) }

    private val book = BookInfo(SourceId.KPAGE, "1", "https://example.com/1", "Novel")

    @Test
    fun pageViewIsThePagesUnderTheListNameWithNoText() {
        val view = ocrChapter().pageView()
        assertEquals("Episode 1", view.ref.title)
        assertEquals("", view.html)
        assertEquals((1..4).map { "images/0001_%02d.png".format(it) }, view.images.map { it.filename })
        assertTrue(view.pages.isEmpty())
        val plain = ChapterContent(ChapterRef("2", 2, "Two"), "<p>text</p>")
        assertTrue(plain.pageView() === plain)
    }

    @Test
    fun keepPutsEveryPageOnDiskOnce() {
        val store = ImageStore.create(temp.root)
        val kept = (store.keep(ChapterResult.Content(ocrChapter())) as ChapterResult.Content).content
        assertTrue(kept.pages.all { it.data == null })
        assertTrue(kept.images.all { it.data == null })
        assertEquals(4, kept.pages.size)
        for (number in 1..4) assertArrayEquals(png + byteArrayOf(number.toByte()), store.held("images/0001_%02d.png".format(number)))
        store.close()
    }

    @Test
    fun theImageStageEncodesThePagesAndHandsTheFolderTheirView() = runTest {
        val ready = mutableListOf<ChapterContent>()
        val stage = ImageStage(offline, settings(), SourceId.KPAGE, PassthroughImages)
        val output = stage.run(listOf(ocrChapter()), onChapterReady = { chapter, bytes ->
            assertEquals(4, bytes.size)
            ready += chapter
        })
        assertEquals(1, ready.size)
        assertEquals("Episode 1", ready.single().ref.title)
        assertEquals(4, ready.single().images.size)
        assertEquals("", ready.single().html)
        // The chapter itself keeps its text, its pictures and its pages.
        val chapter = output.chapters.single()
        assertEquals(2, chapter.images.size)
        assertEquals(4, chapter.pages.size)
        assertEquals("Subtitle", chapter.ref.title)
        assertEquals(4, output.images.size)
    }

    @Test
    fun theTextOutputsGetTheBookWithoutThePageImages() = runTest {
        val output = ImageStage(offline, settings(), SourceId.KPAGE, PassthroughImages).run(listOf(ocrChapter()))
        val bundle = BookBundle(book, output.chapters, output.images, null, settings())
        val text = DownloadPipeline.withoutPageImages(bundle)
        assertEquals(setOf("images/0001_01.png", "images/0001_04.png"), text.images.keys)
        assertEquals(2, text.images.size)
        assertFalse(text.images.containsKey("images/0001_02.png"))
        assertNull(text.images["images/0001_02.png"])
        assertEquals(2, text.images.entries.size)
        // Without pages the bundle is the same object.
        val plain = BookBundle(book, listOf(ChapterContent(ChapterRef("2", 2, "Two"), "<p>x</p>")), emptyMap(), null, settings())
        assertTrue(DownloadPipeline.withoutPageImages(plain) === plain)

        val epub = EpubWriter().write(text, "book", temp.newFolder())
        ZipFile(epub).use { zip ->
            val names = zip.entries().toList().map { it.name }
            assertEquals(names.toString(), 2, names.count { it.startsWith("OEBPS/images/") })
            val body = names.filter { it.endsWith(".xhtml") }.joinToString { name ->
                zip.getInputStream(zip.getEntry(name)).use { it.readBytes().decodeToString() }
            }
            assertTrue(body.contains("OCR text."))
        }
    }

    @Test
    fun folderZipAndCbzWriteTheOriginalPagesUnderTheListName() = runTest {
        val output = ImageStage(offline, settings(), SourceId.KPAGE, PassthroughImages).run(listOf(ocrChapter()))
        val bundle = BookBundle(book, output.chapters, output.images, null, settings())
        val expected = listOf("001.png", "002.png", "003.png", "004.png")

        val folder = FolderWriter(OutputFormat.FOLDER).write(bundle, "book", temp.newFolder())
        val chapterFolder = folder.listFiles().orEmpty()
        assertEquals(chapterFolder.map { it.name }.toString(), 4, chapterFolder.size)
        assertTrue(chapterFolder.all { it.name.startsWith("0001 Episode 1 - ") })
        assertEquals(expected, chapterFolder.map { it.name.substringAfterLast(" - ") }.sorted())
        assertTrue(chapterFolder.none { it.name.endsWith(".txt") })

        val zip = FolderWriter(OutputFormat.ZIP).write(bundle, "book", temp.newFolder())
        ZipFile(zip).use { archive ->
            val names = archive.entries().toList().map { it.name }
            assertEquals(4, names.size)
            assertTrue(names.toString(), names.none { it.endsWith(".txt") })
            assertTrue(names.all { it.startsWith("0001 Episode 1 - ") })
        }

        val cbz = CbzWriter().write(bundle, "book", temp.newFolder())
        ZipFile(cbz).use { archive ->
            val names = archive.entries().toList().map { it.name }.filter { it.contains('/') }
            assertEquals(listOf("0001_Episode 1/0001.png", "0001_Episode 1/0002.png", "0001_Episode 1/0003.png", "0001_Episode 1/0004.png"), names)
            assertArrayEquals(png + byteArrayOf(3), archive.getInputStream(archive.getEntry("0001_Episode 1/0003.png")).use { it.readBytes() })
        }
    }

    @Test
    fun anOcrChapterReadEarlyIsWrittenAsItsPagesAndKeepsItsTextForTheBook() = runTest {
        val config = settings()
        val prepared = FolderWriter.Prepared(temp.newFolder(), config.images)
        val early = EarlyChapters(offline, { client -> ImageStage(client, config, SourceId.KPAGE, PassthroughImages) }, prepared,
            preserveSources = false, stitching = false)
        early.offer(ChapterResult.Content(ocrChapter()))
        // The worker takes the chapter on its own thread; `finish` leaves the ones it has not started.
        for (attempt in 1..200) {
            if (early.done.containsKey("1")) break
            Thread.sleep(50)
        }
        early.finish()

        val done = early.done.getValue("1")
        assertEquals("Subtitle", done.chapter.ref.title)
        assertEquals(4, done.chapter.pages.size)
        assertEquals(4, done.images.size)
        assertTrue(done.chapter.html.contains("OCR text."))

        val folder = prepared.publish(OutputFormat.FOLDER, "book")
        val names = folder.listFiles().orEmpty().map { it.name }
        assertEquals(names.toString(), 4, names.size)
        assertTrue(names.all { it.startsWith("0001 Episode 1 - ") && it.endsWith(".png") })
        prepared.close()
    }
}
