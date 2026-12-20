package com.shirochi.npia.app

import android.graphics.BitmapFactory
import com.shirochi.npia.core.RgbImage
import com.shirochi.npia.sources.ocr.OnnxPageOcr
import java.io.File

/** kpage OCR on Android: ONNX Runtime's Android build reads the lines, `BitmapFactory` decodes the pages. */
class AndroidPageOcr(root: File) : OnnxPageOcr(root) {
    override fun decode(bytes: ByteArray): RgbImage? {
        val bitmap = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: return null
        return try {
            val pixels = IntArray(bitmap.width * bitmap.height)
            bitmap.getPixels(pixels, 0, bitmap.width, 0, 0, bitmap.width, bitmap.height)
            // ARGB with alpha: a transparent pixel counts as white paper.
            for (i in pixels.indices) {
                val p = pixels[i]
                val alpha = (p ushr 24) and 0xFF
                pixels[i] = if (alpha == 255) p and 0xFFFFFF else {
                    fun mix(c: Int) = (c * alpha + 255 * (255 - alpha)) / 255
                    (mix((p shr 16) and 0xFF) shl 16) or (mix((p shr 8) and 0xFF) shl 8) or mix(p and 0xFF)
                }
            }
            RgbImage(bitmap.width, bitmap.height, pixels)
        } finally {
            bitmap.recycle()
        }
    }
}
