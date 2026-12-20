package com.shirochi.npia.sources.ocr

import com.shirochi.npia.core.RgbImage
import com.shirochi.npia.sources.kpage.KpageOcr
import kotlinx.coroutines.runBlocking
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.awt.Color
import java.awt.Font
import java.awt.RenderingHints
import java.awt.image.BufferedImage
import java.io.ByteArrayOutputStream
import java.io.File
import javax.imageio.ImageIO
import org.junit.Assert.assertTrue

/**
 * The phone OCR end to end with a real model: downloads Qota-OCR (and PP-OCRv5) from Hugging Face,
 * so it runs only with NOVELDB_OCR_LIVE set (the folder to keep the models in).
 */
class OnnxPageOcrLiveTest {
    private class JvmPageOcr(root: File) : OnnxPageOcr(root) {
        override fun decode(bytes: ByteArray): RgbImage? {
            val image = ImageIO.read(bytes.inputStream()) ?: return null
            val pixels = image.getRGB(0, 0, image.width, image.height, null, 0, image.width)
            return RgbImage(image.width, image.height, IntArray(pixels.size) { pixels[it] and 0xFFFFFF })
        }
    }

    private fun page(lines: List<String>): ByteArray {
        val image = BufferedImage(720, 1016, BufferedImage.TYPE_INT_RGB)
        val g = image.createGraphics()
        g.color = Color.WHITE
        g.fillRect(0, 0, image.width, image.height)
        g.setRenderingHint(RenderingHints.KEY_TEXT_ANTIALIASING, RenderingHints.VALUE_TEXT_ANTIALIAS_ON)
        g.color = Color.BLACK
        g.font = Font("Malgun Gothic", Font.PLAIN, 28)
        lines.forEachIndexed { index, line -> g.drawString(line, 60, 120 + index * 56) }
        g.dispose()
        return ByteArrayOutputStream().also { ImageIO.write(image, "png", it) }.toByteArray()
    }

    @Test
    fun aRenderedPageIsReadByBothModels() = runBlocking {
        val folder = System.getenv("NOVELDB_OCR_LIVE")
        assumeTrue("set NOVELDB_OCR_LIVE to run", !folder.isNullOrBlank())
        val ocr = JvmPageOcr(File(folder!!))
        val bytes = page(listOf("사상 최강의 드루이드 (3)", "", "  나는 돈을 많이 벌어야 한다.", "  돈이라도 많이 벌어야 내 단점이 가려질 테니까."))
        for (model in listOf("qota", "ppocrv5")) {
            val recognizer = ocr.recognizer(model, "") { println(it) }
            val text = KpageOcr.readPage(recognizer, ocr.decode(bytes)!!)?.paragraphs
            println("$model: $text")
            assertTrue("$model read: $text", text != null && text.any { "돈을많이벌어야" in it.replace(" ", "") })
        }
    }
}
