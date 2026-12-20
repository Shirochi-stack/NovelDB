package com.shirochi.npia.sources.ocr

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import com.shirochi.npia.core.LineRecognizer
import com.shirochi.npia.core.OcrModels
import com.shirochi.npia.core.OcrUnavailable
import com.shirochi.npia.core.PageOcrProviding
import com.shirochi.npia.core.RecognizedLine
import com.shirochi.npia.core.RgbImage
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.nio.FloatBuffer
import java.security.MessageDigest
import kotlin.math.ceil
import kotlin.math.max
import kotlin.math.min

/**
 * kpage OCR on a phone: the desktop app's line recognizers (Qota-OCR, PP-OCRv5 Korean, or a
 * custom Hugging Face CTC recognizer) run with ONNX Runtime. The model files download on first use
 * into [root], checked against Hugging Face's sizes and SHA-256 digests. The platform decodes pictures.
 */
abstract class OnnxPageOcr(private val root: File) : PageOcrProviding {
    private val lock = Mutex()
    private val engines = HashMap<String, CtcRecognizer>()

    override suspend fun recognizer(model: String, customId: String, log: (String) -> Unit): LineRecognizer =
        withContext(Dispatchers.IO) {
            val spec = OcrModels.resolve(model, customId)
                ?: throw OcrUnavailable("A custom OCR model id looks like owner/name (optionally owner/name/folder).")
            lock.withLock {
                engines[spec.key] ?: load(spec, log).also { engines[spec.key] = it }
            }
        }

    private fun load(spec: OcrModels.Spec, log: (String) -> Unit): CtcRecognizer {
        val folder = File(root, spec.key).apply { mkdirs() }
        val ready = File(folder, "ready.json")
        val listing: Map<String, Pair<Long?, String?>> = if (ready.isFile) {
            parseListing(Json.parseToJsonElement(ready.readText()).jsonObject["listing"] as? JsonObject)
        } else {
            hfFiles(spec.repo)
        }
        val files = if (spec.key.startsWith("custom-")) customFiles(spec, listing) else spec
        val modelFile = download(files.repo, files.model, folder, listing, log)
        val characters = characters(files, folder, listing, log)
        val recognizer = try {
            CtcRecognizer(modelFile, characters)
        } catch (e: Throwable) {
            throw OcrUnavailable("The OCR model could not be loaded: ${e.message}", e)
        }
        ready.writeText(buildJsonObject {
            put("repo", files.repo)
            put("listing", buildJsonObject {
                for ((path, info) in listing) put(path, buildJsonObject {
                    info.first?.let { put("size", it) }
                    info.second?.let { put("sha256", it) }
                })
            })
        }.toString())
        return recognizer
    }

    private fun parseListing(json: JsonObject?): Map<String, Pair<Long?, String?>> =
        json.orEmpty().mapValues { (_, value) ->
            val entry = value as? JsonObject
            entry?.get("size")?.jsonPrimitive?.longOrNull to entry?.get("sha256")?.jsonPrimitive?.contentOrNull
        }

    /** path -> (size, sha256) for a Hugging Face model repository. */
    private fun hfFiles(repo: String): Map<String, Pair<Long?, String?>> {
        val connection = open("https://huggingface.co/api/models/$repo/revision/main?blobs=true")
        val status = connection.responseCode
        if (status in listOf(401, 403, 404)) throw OcrUnavailable("Hugging Face model '$repo' was not found (or is private).")
        if (status !in 200..299) throw OcrUnavailable("Hugging Face answered HTTP $status for '$repo'.")
        val body = connection.inputStream.use { it.readBytes().decodeToString() }
        val siblings = Json.parseToJsonElement(body).jsonObject["siblings"]?.jsonArray ?: JsonArray(emptyList())
        return siblings.mapNotNull { item ->
            val entry = item as? JsonObject ?: return@mapNotNull null
            val name = entry["rfilename"]?.jsonPrimitive?.contentOrNull ?: return@mapNotNull null
            val lfs = entry["lfs"] as? JsonObject
            name to ((lfs?.get("size") ?: entry["size"])?.jsonPrimitive?.longOrNull to lfs?.get("sha256")?.jsonPrimitive?.contentOrNull)
        }.toMap()
    }

    /** A custom repository's ONNX line recognizer and its character list (GGUF models are desktop only). */
    private fun customFiles(spec: OcrModels.Spec, listing: Map<String, Pair<Long?, String?>>): OcrModels.Spec {
        val folder = spec.model.trimEnd('/')
        val inside = listing.keys.filter { folder.isEmpty() || it.startsWith("$folder/") }
        val onnx = inside.filter { it.lowercase().endsWith(".onnx") }
        val preferred = onnx.filter { Regex("(^|/)(model|rec|inference)\\.onnx$").containsMatchIn(it) }.ifEmpty { onnx }
        val dicts = inside.filter { Regex("(dict|keys)[^/]*\\.txt$", RegexOption.IGNORE_CASE).containsMatchIn(it) }
        val characters = inside.filter { it.endsWith("preprocessor_config.json") }
        if (preferred.isEmpty() || (dicts.isEmpty() && characters.isEmpty())) {
            val gguf = inside.any { it.lowercase().endsWith(".gguf") }
            throw OcrUnavailable(
                if (gguf) "${spec.repo} is a GGUF model, which runs in the desktop app only. Choose an ONNX line recognizer."
                else "${spec.repo} has no ONNX line recognizer with its character list, so it cannot be used for OCR.")
        }
        return spec.copy(model = preferred.first(), dict = dicts.firstOrNull(), characters = if (dicts.isEmpty()) characters.first() else null)
    }

    /** The recognizer's characters: index 0 is the CTC blank; a space comes last. */
    private fun characters(spec: OcrModels.Spec, folder: File, listing: Map<String, Pair<Long?, String?>>, log: (String) -> Unit): List<String> {
        val dict = spec.dict
        if (dict != null) {
            val lines = download(spec.repo, dict, folder, listing, log).readLines().map { it.trimEnd('\r', '\n') }
            return listOf("blank") + lines + " "
        }
        val config = download(spec.repo, spec.characters!!, folder, listing, log)
        val list = Json.parseToJsonElement(config.readText()).jsonObject["character_list"]?.jsonArray
            ?.map { it.jsonPrimitive.content } ?: emptyList()
        if (list.size < 3) throw OcrUnavailable("${spec.repo} has no character list.")
        return if (list.last() == " ") list else list + " "
    }

    private fun open(url: String): HttpURLConnection =
        (URL(url).openConnection() as HttpURLConnection).apply {
            connectTimeout = 30_000
            readTimeout = 60_000
            instanceFollowRedirects = true
            setRequestProperty("User-Agent", "NovelDB")
        }

    private fun download(repo: String, path: String, folder: File, listing: Map<String, Pair<Long?, String?>>, log: (String) -> Unit): File {
        val (size, sha) = listing[path] ?: (null to null)
        val target = File(folder, path.replace(Regex("[^A-Za-z0-9._-]+"), "_").trim('.', '_'))
        if (target.isFile && (size == null || target.length() == size)) return target
        val label = "$repo/$path"
        log("[kpage] Downloading OCR model file $label${size?.let { " (${it / 1_048_576} MB)" } ?: ""} (first use only)...")
        val temp = File(folder, target.name + ".part")
        val digest = MessageDigest.getInstance("SHA-256")
        try {
            val connection = open("https://huggingface.co/$repo/resolve/main/$path")
            if (connection.responseCode !in 200..299) throw OcrUnavailable("$label could not be downloaded (HTTP ${connection.responseCode}).")
            var done = 0L
            var last = System.nanoTime()
            connection.inputStream.use { input ->
                temp.outputStream().use { output ->
                    val buffer = ByteArray(1 shl 16)
                    while (true) {
                        val count = input.read(buffer)
                        if (count < 0) break
                        output.write(buffer, 0, count)
                        digest.update(buffer, 0, count)
                        done += count
                        if (size != null && size > 0 && System.nanoTime() - last > 10_000_000_000L) {
                            last = System.nanoTime()
                            log("[kpage]   $label: ${done * 100 / size}%")
                        }
                    }
                }
            }
            if (size != null && temp.length() != size) throw OcrUnavailable("$label did not download completely.")
            if (sha != null && digest.digest().joinToString("") { "%02x".format(it) } != sha) {
                throw OcrUnavailable("$label did not match the expected file.")
            }
            if (!temp.renameTo(target)) {
                temp.copyTo(target, overwrite = true)
            }
        } catch (e: OcrUnavailable) {
            throw e
        } catch (e: Exception) {
            throw OcrUnavailable("$label could not be downloaded: ${e.message}", e)
        } finally {
            temp.delete()
        }
        return target
    }
}

/**
 * A CTC line recognizer of the PaddleOCR family, as RapidOCR runs it: each line resized to 48
 * pixels high (BGR, scaled to -1..1), padded to the batch's widest, best character per step.
 */
class CtcRecognizer(model: File, private val characters: List<String>) : LineRecognizer {
    private val environment = OrtEnvironment.getEnvironment()
    private val session: OrtSession = environment.createSession(model.absolutePath, OrtSession.SessionOptions())
    private val input = session.inputNames.first()

    override fun read(lines: List<RgbImage>): List<RecognizedLine> = synchronized(this) {
        val out = arrayOfNulls<RecognizedLine>(lines.size)
        // Similar widths together, as RapidOCR batches them: less padding.
        val order = lines.indices.sortedBy { lines[it].width.toDouble() / max(1, lines[it].height) }
        for (batch in order.chunked(BATCH)) {
            val ratio = max(WIDTH.toDouble() / HEIGHT, batch.maxOf { lines[it].width.toDouble() / max(1, lines[it].height) })
            val width = (HEIGHT * ratio).toInt()
            val data = FloatArray(batch.size * 3 * HEIGHT * width)
            batch.forEachIndexed { slot, index -> fill(lines[index], width, data, slot * 3 * HEIGHT * width) }
            OnnxTensor.createTensor(environment, FloatBuffer.wrap(data), longArrayOf(batch.size.toLong(), 3, HEIGHT.toLong(), width.toLong())).use { tensor ->
                session.run(mapOf(input to tensor)).use { result ->
                    @Suppress("UNCHECKED_CAST")
                    val probabilities = result[0].value as Array<Array<FloatArray>>
                    batch.forEachIndexed { slot, index -> out[index] = decode(probabilities[slot]) }
                }
            }
        }
        out.map { it ?: RecognizedLine("", 0f) }
    }

    private fun decode(steps: Array<FloatArray>): RecognizedLine {
        val text = StringBuilder()
        var total = 0f
        var kept = 0
        var previous = -1
        for (step in steps) {
            var best = 0
            for (k in step.indices) if (step[k] > step[best]) best = k
            if (best != 0 && best != previous && best < characters.size) {
                text.append(characters[best])
                total += step[best]
                kept++
            }
            previous = best
        }
        return RecognizedLine(text.toString(), if (kept == 0) 0f else total / kept)
    }

    /** `line` resized to [HEIGHT] high (bilinear), as planes B, G, R scaled to -1..1, zero-padded to `width`. */
    private fun fill(line: RgbImage, width: Int, data: FloatArray, offset: Int) {
        val resized = min(width, ceil(HEIGHT * line.width.toDouble() / max(1, line.height)).toInt()).coerceAtLeast(1)
        val plane = HEIGHT * width
        val scaleX = line.width.toDouble() / resized
        val scaleY = line.height.toDouble() / HEIGHT
        for (y in 0 until HEIGHT) {
            val sy = ((y + 0.5) * scaleY - 0.5).coerceIn(0.0, (line.height - 1).toDouble())
            val y0 = sy.toInt()
            val y1 = min(y0 + 1, line.height - 1)
            val fy = sy - y0
            for (x in 0 until resized) {
                val sx = ((x + 0.5) * scaleX - 0.5).coerceIn(0.0, (line.width - 1).toDouble())
                val x0 = sx.toInt()
                val x1 = min(x0 + 1, line.width - 1)
                val fx = sx - x0
                val p00 = line.pixels[y0 * line.width + x0]
                val p01 = line.pixels[y0 * line.width + x1]
                val p10 = line.pixels[y1 * line.width + x0]
                val p11 = line.pixels[y1 * line.width + x1]
                for ((channel, shift) in intArrayOf(0, 8, 16).withIndex()) {  // B, G, R
                    fun c(p: Int) = ((p shr shift) and 0xFF).toDouble()
                    val value = (c(p00) * (1 - fx) + c(p01) * fx) * (1 - fy) + (c(p10) * (1 - fx) + c(p11) * fx) * fy
                    data[offset + channel * plane + y * width + x] = ((value / 255.0 - 0.5) / 0.5).toFloat()
                }
            }
        }
    }

    companion object {
        const val HEIGHT = 48
        const val WIDTH = 320
        const val BATCH = 6
    }
}
