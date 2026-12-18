package com.alphacut.studio.alphacut_ai_studio

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.Rect
import androidx.exifinterface.media.ExifInterface
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.nio.FloatBuffer
import java.util.concurrent.Executors
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

class MainActivity : FlutterActivity() {
    companion object {
        private const val CHANNEL = "com.alphacut.studio/cutout"
        private const val U2NETP_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx"
        private const val MODEL_SIZE = 320
        private const val MAX_OUTPUT_DIM = 2048
    }

    private val executor = Executors.newSingleThreadExecutor()
    private val sessionLock = Any()
    @Volatile
    private var ortSession: OrtSession? = null

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, CHANNEL)
            .setMethodCallHandler { call, result ->
                if (call.method == "removeBackground") {
                    val bytes = call.argument<ByteArray>("bytes")
                    val backdrop = call.argument<String>("backdrop") ?: "Alpha"
                    val aspectRatio = call.argument<String>("aspectRatio") ?: "Original"
                    if (bytes == null || bytes.isEmpty()) {
                        result.error("INVALID_INPUT", "Image bytes are empty.", null)
                        return@setMethodCallHandler
                    }
                    executor.execute {
                        try {
                            val outBytes = runOnDeviceCutout(bytes, backdrop, aspectRatio)
                            runOnUiThread { result.success(outBytes) }
                        } catch (t: Throwable) {
                            val msg = t.message ?: t.javaClass.simpleName
                            runOnUiThread { result.error("ONNX_CUTOUT_FAILED", msg, null) }
                        }
                    }
                } else {
                    result.notImplemented()
                }
            }
    }

    private fun ensureModelFile(): File {
        val modelsDir = File(filesDir, "models")
        if (!modelsDir.exists()) modelsDir.mkdirs()
        val modelFile = File(modelsDir, "u2netp.onnx")
        if (modelFile.exists() && modelFile.length() > 1_000_000L) {
            return modelFile
        }
        val tmpFile = File(modelsDir, "u2netp.onnx.part")
        var conn: HttpURLConnection? = null
        try {
            conn = (URL(U2NETP_URL).openConnection() as HttpURLConnection).apply {
                connectTimeout = 10_000
                readTimeout = 30_000
                instanceFollowRedirects = true
            }
            if (conn.responseCode !in 200..299) {
                throw IllegalStateException("HTTP ${conn.responseCode} while downloading on-device cutout model.")
            }
            conn.inputStream.use { input ->
                FileOutputStream(tmpFile).use { out ->
                    input.copyTo(out)
                }
            }
            if (tmpFile.length() < 1_000_000L) {
                tmpFile.delete()
                throw IllegalStateException("Downloaded on-device ONNX model is incomplete.")
            }
            if (modelFile.exists()) modelFile.delete()
            if (!tmpFile.renameTo(modelFile)) {
                tmpFile.copyTo(modelFile, overwrite = true)
                tmpFile.delete()
            }
            return modelFile
        } catch (e: Exception) {
            tmpFile.delete()
            throw IllegalStateException(
                "Offline ONNX weights not cached on phone yet and could not be downloaded (${e.message}). Connect to internet once or set Backend URL in Studio Menu."
            )
        } finally {
            conn?.disconnect()
        }
    }

    private fun getOrCreateSession(): OrtSession {
        ortSession?.let { return it }
        synchronized(sessionLock) {
            ortSession?.let { return it }
            val modelFile = ensureModelFile()
            val env = OrtEnvironment.getEnvironment()
            val opts = OrtSession.SessionOptions()
            val created = env.createSession(modelFile.absolutePath, opts)
            ortSession = created
            return created
        }
    }

    private fun decodeOrientedBitmap(rawBytes: ByteArray): Bitmap {
        val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(rawBytes, 0, rawBytes.size, opts)
        var sampleSize = 1
        val maxSide = max(opts.outWidth, opts.outHeight)
        while (maxSide / sampleSize > MAX_OUTPUT_DIM) {
            sampleSize *= 2
        }
        val decodeOpts = BitmapFactory.Options().apply {
            inSampleSize = sampleSize
            inPreferredConfig = Bitmap.Config.ARGB_8888
        }
        val decoded = BitmapFactory.decodeByteArray(rawBytes, 0, rawBytes.size, decodeOpts)
            ?: throw IllegalArgumentException("Could not decode image bytes.")
        val exif = try {
            ExifInterface(ByteArrayInputStream(rawBytes))
        } catch (_: Exception) {
            null
        }
        val orientation = exif?.getAttributeInt(
            ExifInterface.TAG_ORIENTATION,
            ExifInterface.ORIENTATION_NORMAL
        ) ?: ExifInterface.ORIENTATION_NORMAL
        val matrix = Matrix()
        when (orientation) {
            ExifInterface.ORIENTATION_ROTATE_90 -> matrix.postRotate(90f)
            ExifInterface.ORIENTATION_ROTATE_180 -> matrix.postRotate(180f)
            ExifInterface.ORIENTATION_ROTATE_270 -> matrix.postRotate(270f)
            ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> matrix.postScale(-1f, 1f)
            ExifInterface.ORIENTATION_FLIP_VERTICAL -> matrix.postScale(1f, -1f)
            else -> return decoded
        }
        val rotated = Bitmap.createBitmap(decoded, 0, 0, decoded.width, decoded.height, matrix, true)
        if (rotated != decoded) decoded.recycle()
        return rotated
    }

    private fun runOnDeviceCutout(rawBytes: ByteArray, backdrop: String, aspectRatio: String): ByteArray {
        val src = decodeOrientedBitmap(rawBytes)
        val resized = Bitmap.createScaledBitmap(src, MODEL_SIZE, MODEL_SIZE, true)
        val pixels = IntArray(MODEL_SIZE * MODEL_SIZE)
        resized.getPixels(pixels, 0, MODEL_SIZE, 0, 0, MODEL_SIZE, MODEL_SIZE)
        resized.recycle()

        var maxChannel = 1
        for (px in pixels) {
            val r = (px shr 16) and 0xFF
            val g = (px shr 8) and 0xFF
            val b = px and 0xFF
            if (r > maxChannel) maxChannel = r
            if (g > maxChannel) maxChannel = g
            if (b > maxChannel) maxChannel = b
        }
        val scale = maxChannel.toFloat()
        val planeSize = MODEL_SIZE * MODEL_SIZE
        val nchw = FloatArray(3 * planeSize)
        val meanR = 0.485f; val meanG = 0.456f; val meanB = 0.406f
        val stdR = 0.229f; val stdG = 0.224f; val stdB = 0.225f
        for (i in 0 until planeSize) {
            val px = pixels[i]
            nchw[i] = (((px shr 16) and 0xFF) / scale - meanR) / stdR
            nchw[planeSize + i] = (((px shr 8) and 0xFF) / scale - meanG) / stdG
            nchw[2 * planeSize + i] = ((px and 0xFF) / scale - meanB) / stdB
        }

        val session = getOrCreateSession()
        val env = OrtEnvironment.getEnvironment()
        val inputName = session.inputNames.iterator().next()
        val shape = longArrayOf(1L, 3L, MODEL_SIZE.toLong(), MODEL_SIZE.toLong())
        val maskSmall = OnnxTensor.createTensor(env, FloatBuffer.wrap(nchw), shape).use { tensor ->
            session.run(mapOf(inputName to tensor)).use { outputs ->
                val outTensor = outputs[0] as OnnxTensor
                val buf = outTensor.floatBuffer
                val rawOut = FloatArray(planeSize)
                buf.get(rawOut, 0, min(planeSize, buf.remaining()))
                rawOut
            }
        }

        var minVal = Float.POSITIVE_INFINITY
        var maxVal = Float.NEGATIVE_INFINITY
        for (v in maskSmall) {
            if (v < minVal) minVal = v
            if (v > maxVal) maxVal = v
        }
        val span = if (maxVal > minVal) (maxVal - minVal) else 1f
        val maskBmp = Bitmap.createBitmap(MODEL_SIZE, MODEL_SIZE, Bitmap.Config.ARGB_8888)
        val maskPixels = IntArray(planeSize)
        for (i in 0 until planeSize) {
            val a = (((maskSmall[i] - minVal) / span) * 255f).roundToInt().coerceIn(0, 255)
            maskPixels[i] = (a shl 24)
        }
        maskBmp.setPixels(maskPixels, 0, MODEL_SIZE, 0, 0, MODEL_SIZE, MODEL_SIZE)

        val w = src.width
        val h = src.height
        val fullMask = Bitmap.createScaledBitmap(maskBmp, w, h, true)
        maskBmp.recycle()

        val srcPx = IntArray(w * h)
        val mPx = IntArray(w * h)
        src.getPixels(srcPx, 0, w, 0, 0, w, h)
        fullMask.getPixels(mPx, 0, w, 0, 0, w, h)
        fullMask.recycle()
        src.recycle()

        for (i in srcPx.indices) {
            val alpha = (mPx[i] ushr 24) and 0xFF
            srcPx[i] = (alpha shl 24) or (srcPx[i] and 0x00FFFFFF)
        }
        val rgbaBmp = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
        rgbaBmp.setPixels(srcPx, 0, w, 0, 0, w, h)

        val framed = frameToAspectRatio(rgbaBmp, aspectRatio)
        if (framed != rgbaBmp) rgbaBmp.recycle()

        val composited = compositeBackdrop(framed, backdrop)
        if (composited != framed) framed.recycle()

        val outStream = ByteArrayOutputStream()
        composited.compress(Bitmap.CompressFormat.PNG, 100, outStream)
        composited.recycle()
        return outStream.toByteArray()
    }

    private fun frameToAspectRatio(bmp: Bitmap, aspectRatio: String): Bitmap {
        val parts = aspectRatio.trim().split(":")
        if (parts.size != 2) return bmp
        val rw = parts[0].toFloatOrNull() ?: return bmp
        val rh = parts[1].toFloatOrNull() ?: return bmp
        if (rw <= 0f || rh <= 0f) return bmp
        val targetRatio = rw / rh
        val w = bmp.width
        val h = bmp.height
        val curRatio = w.toFloat() / h.toFloat()
        if (kotlin.math.abs(curRatio - targetRatio) < 0.01f) return bmp

        val outW: Int
        val outH: Int
        if (targetRatio >= 1f) {
            outW = w
            outH = max(1, (w / targetRatio).roundToInt())
        } else {
            outH = h
            outW = max(1, (h * targetRatio).roundToInt())
        }
        val scale = max(outW.toFloat() / w.toFloat(), outH.toFloat() / h.toFloat())
        val drawW = outW / scale
        val drawH = outH / scale
        val left = ((w - drawW) / 2f).roundToInt().coerceIn(0, max(0, w - 1))
        val top = ((h - drawH) / 2f).roundToInt().coerceIn(0, max(0, h - 1))
        val right = min(w, left + drawW.roundToInt())
        val bottom = min(h, top + drawH.roundToInt())

        val out = Bitmap.createBitmap(outW, outH, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(out)
        canvas.drawBitmap(bmp, Rect(left, top, right, bottom), Rect(0, 0, outW, outH), Paint(Paint.FILTER_BITMAP_FLAG))
        return out
    }

    private fun compositeBackdrop(bmp: Bitmap, backdrop: String): Bitmap {
        val bgColor = when (backdrop.trim().lowercase()) {
            "green" -> Color.rgb(0, 169, 79)
            "white" -> Color.WHITE
            "black" -> Color.BLACK
            else -> return bmp
        }
        val out = Bitmap.createBitmap(bmp.width, bmp.height, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(out)
        canvas.drawColor(bgColor)
        canvas.drawBitmap(bmp, 0f, 0f, null)
        return out
    }

    override fun onDestroy() {
        try {
            ortSession?.close()
        } catch (_: Exception) {}
        ortSession = null
        executor.shutdownNow()
        super.onDestroy()
    }
}
