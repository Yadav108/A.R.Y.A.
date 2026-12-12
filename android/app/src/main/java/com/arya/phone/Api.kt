package com.arya.phone

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/** ARYA's phone server (arya/server/phone.py). Every request carries the pairing key as a Bearer token. */
object Api {
    // /api/wait holds the request up to 50 s until something happens: read timeout a bit longer.
    private val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(70, TimeUnit.SECONDS)
        .writeTimeout(15, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    private fun request(base: String, path: String, key: String) =
        Request.Builder().url(base.trimEnd('/') + path)
            .header("Authorization", "Bearer $key")
            .header("X-ARYA", "1")

    class Unpaired : Exception("the laptop no longer knows this phone (new phone link?)")

    private fun call(req: Request): JSONObject {
        client.newCall(req).execute().use { r ->
            if (r.code == 401) throw Unpaired()
            val body = r.body?.string() ?: "{}"
            if (!r.isSuccessful) throw java.io.IOException("HTTP ${r.code}: ${body.take(120)}")
            return JSONObject(body)
        }
    }

    fun hello(base: String, key: String): JSONObject = call(request(base, "/api/hello", key).get().build())

    // Before talking: is the laptop there at all? Short timeouts, so an asleep laptop costs about a second, not 16.
    private val quick = client.newBuilder()
        .connectTimeout(1200, TimeUnit.MILLISECONDS)
        .readTimeout(2, TimeUnit.SECONDS)
        .retryOnConnectionFailure(false)
        .build()

    fun reachable(base: String, key: String): Boolean = try {
        quick.newCall(request(base, "/api/hello", key).get().build()).execute().use { it.code < 500 }
    } catch (e: Exception) { false }

    fun waitFor(base: String, key: String, after: Long): JSONObject =
        call(request(base, "/api/wait?after=$after&timeout=50", key).get().build())

    /** One spoken request: the WAV up, then ARYA's answer as it happens — one JSON object per line
     *  ({"type": "heard" | "say" | "done", …}), handed to [onEvent] on this (background) thread. */
    fun voice(base: String, key: String, wav: ByteArray, screenApp: String? = null, onEvent: (JSONObject) -> Unit) {
        val builder = request(base, "/api/voice", key)
        // Opened over another app: only its name; the laptop asks for the screen if the question is about it.
        if (!screenApp.isNullOrBlank()) builder.header("X-ARYA-Screen", screenApp.filter { it.code in 32..126 }.take(60))
        val req = builder.post(wav.toRequestBody("audio/wav".toMediaType())).build()
        client.newCall(req).execute().use { r ->
            if (r.code == 401) throw Unpaired()
            if (!r.isSuccessful) {
                val msg = try { JSONObject(r.body?.string() ?: "{}").optString("error") } catch (e: Exception) { "" }
                throw java.io.IOException(msg.ifEmpty { "HTTP ${r.code}" })
            }
            val source = r.body!!.source()
            while (true) {
                val line = source.readUtf8Line() ?: break
                if (line.isNotBlank()) onEvent(JSONObject(line))
            }
        }
    }

    /** The screen's text, sent only when the laptop asked for it ({"type": "screen"} during a voice turn). */
    fun screen(base: String, key: String, text: String, app: String): JSONObject {
        val body = JSONObject().put("text", text).put("app", app).toString()
        return call(request(base, "/api/screen", key).post(body.toRequestBody("application/json".toMediaType())).build())
    }

    fun action(base: String, key: String, id: Long, action: String, minutes: Int = 10): JSONObject {
        val body = JSONObject().put("id", id).put("action", action).put("minutes", minutes).toString()
        return call(request(base, "/api/action", key)
            .post(body.toRequestBody("application/json".toMediaType())).build())
    }
}
