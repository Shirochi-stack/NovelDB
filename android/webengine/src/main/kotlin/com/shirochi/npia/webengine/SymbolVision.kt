package com.shirochi.npia.webengine

import android.content.Context
import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.Base64
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** The shared page script prepares crops; the native runtime only scores them. */
internal object SymbolVision {
    private const val DIM = 512
    private const val CLASSES = 12
    private const val SIDE = 224
    private val environment by lazy { OrtEnvironment.getEnvironment() }
    private var session: OrtSession? = null
    private var prototypes: FloatArray? = null

    @Synchronized
    fun score(context: Context, encoded: String, count: Int): String? {
        if (count !in 1..9 || encoded.length > 25_000_000) return null
        val bytes = runCatching { Base64.getDecoder().decode(encoded) }.getOrNull() ?: return null
        if (bytes.size != count * 3 * SIDE * SIDE * 4) return null
        val model = session ?: environment.createSession(
            context.assets.open("reader_symbols.onnx").use { it.readBytes() }, OrtSession.SessionOptions()
        ).also { session = it }
        val reference = prototypes ?: context.assets.open("reader_symbols.f32").use { stream ->
            val raw = stream.readBytes()
            require(raw.size == 2 * CLASSES * DIM * 4)
            ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN).asFloatBuffer().let { floats ->
                FloatArray(floats.remaining()).also { floats.get(it) }
            }
        }.also { prototypes = it }
        val floats = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN).asFloatBuffer()
        val output = OnnxTensor.createTensor(environment, floats, longArrayOf(count.toLong(), 3, SIDE.toLong(), SIDE.toLong())).use { input ->
            model.run(mapOf("pixel_values" to input)).use { result ->
                @Suppress("UNCHECKED_CAST")
                (result[0].value as Array<FloatArray>).map { it.copyOf() }
            }
        }
        if (output.size != count || output.any { it.size != DIM }) return null
        val norms = output.map { kotlin.math.sqrt(it.sumOf { value -> (value * value).toDouble() }).toFloat() }
        if (norms.any { it <= 0f }) return null
        val scores = buildJsonArray {
            for ((index, embedding) in output.withIndex()) {
                val norm = norms[index]
                add(buildJsonArray {
                    for (category in 0 until CLASSES) {
                        var text = 0f
                        var center = 0f
                        for (dimension in 0 until DIM) {
                            val value = embedding[dimension] / norm
                            text += value * reference[category * DIM + dimension]
                            center += value * reference[(CLASSES + category) * DIM + dimension]
                        }
                        add(JsonPrimitive(text * .6f + center * .4f))
                    }
                })
            }
        }
        return buildJsonObject { put("scores", scores) }.toString()
    }
}
