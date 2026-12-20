package com.shirochi.npia.core

/** A decoded picture: `pixels` are 0xRRGGBB, row by row. */
class RgbImage(val width: Int, val height: Int, val pixels: IntArray) {
    fun red(x: Int, y: Int): Int = (pixels[y * width + x] shr 16) and 0xFF
    fun green(x: Int, y: Int): Int = (pixels[y * width + x] shr 8) and 0xFF
    fun blue(x: Int, y: Int): Int = pixels[y * width + x] and 0xFF

    /** The rectangle from (`left`, `top`) up to, not including, (`right`, `bottom`). */
    fun crop(left: Int, top: Int, right: Int, bottom: Int): RgbImage {
        val w = right - left
        val h = bottom - top
        val out = IntArray(w * h)
        for (y in 0 until h) System.arraycopy(pixels, (top + y) * width + left, out, y * w, w)
        return RgbImage(w, h, out)
    }
}

/** One line of text read by OCR, with how sure the model was (0 to 1). */
data class RecognizedLine(val text: String, val score: Float)

/** A line recognizer: reads cropped lines of text, in order. */
interface LineRecognizer {
    fun read(lines: List<RgbImage>): List<RecognizedLine>
}

/** The chosen OCR model cannot run here (bad custom id, download failed, no runtime). */
class OcrUnavailable(message: String, cause: Throwable? = null) : Exception(message, cause)

/**
 * OCR for kpage novels served as page images, given by the platform: picture decoding and an
 * ONNX line recognizer (the models download on first use, the same files the desktop app uses).
 */
interface PageOcrProviding {
    /** The picture in `bytes` (JPEG, PNG, WebP), or null when it cannot be decoded. */
    fun decode(bytes: ByteArray): RgbImage?

    /**
     * The recognizer for these settings (`model` is one of [OcrModels.KEYS]; `customId`, a
     * Hugging Face id, replaces it when set), downloading its files on first use.
     * @throws OcrUnavailable
     */
    suspend fun recognizer(model: String, customId: String, log: (String) -> Unit): LineRecognizer
}

/** The OCR models on offer: the desktop app's line recognizers (its 1.8 GB PaddleOCR-VL is desktop only). */
object OcrModels {
    const val DEFAULT = "qota"
    val KEYS = listOf("qota", "ppocrv5")

    fun label(key: String): String = when (key) {
        "ppocrv5" -> "PP-OCRv5 Korean (about 13 MB)"
        else -> "Qota-OCR (Korean + CJK, about 27 MB)"
    }

    /** Hugging Face repository and files: the ONNX recognizer and its character list. */
    data class Spec(val key: String, val repo: String, val model: String, val dict: String?, val characters: String?)

    /** The model to use: the custom id when one is given, else the chosen one. Null for a malformed id. */
    fun resolve(model: String, customId: String): Spec? {
        val custom = customId.trim().trim('/').removePrefix("https://huggingface.co/").trim('/')
        if (custom.isNotEmpty()) {
            val parts = custom.split('/')
            if (parts.size < 2) return null
            val key = "custom-" + custom.replace(Regex("[^A-Za-z0-9._-]+"), "_").trim('.', '_')
            return Spec(key, parts.take(2).joinToString("/"), parts.drop(2).joinToString("/"), null, null)
        }
        return when (model) {
            "ppocrv5" -> Spec("ppocrv5", "monkt/paddleocr-onnx", "languages/korean/rec.onnx", "languages/korean/dict.txt", null)
            else -> Spec("qota", "atonlee/Qota-OCR", "onnx/model.onnx", null, "preprocessor_config.json")
        }
    }
}
