package com.kronos.assistant

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

class KronosClient(private val context: Context) {

    private val prefs = context.getSharedPreferences("kronos_mobile_prefs", Context.MODE_PRIVATE)
    private val http = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .build()

    var serverUrl: String
        get() = prefs.getString("server_url", "") ?: ""
        set(v) = prefs.edit().putString("server_url", v.trim().trimEnd('/')).apply()

    var geminiApiKey: String
        get() = prefs.getString("gemini_key", "") ?: ""
        set(v) = prefs.edit().putString("gemini_key", v.trim()).apply()

    var autoReplyEnabled: Boolean
        get() = prefs.getBoolean("wa_auto_reply", true)
        set(v) = prefs.edit().putBoolean("wa_auto_reply", v).apply()

    var responseLanguage: String
        get() = prefs.getString("response_language", "auto") ?: "auto"
        set(v) = prefs.edit().putString("response_language", v.lowercase().trim()).apply()

    fun appendContactTurn(contact: String, speaker: String, text: String) {
        val key = "wa_hist_${contact.lowercase().trim()}"
        val arr = try {
            JSONArray(prefs.getString(key, "[]") ?: "[]")
        } catch (_: Exception) {
            JSONArray()
        }
        val item = JSONObject().put("speaker", speaker).put("text", text)
        arr.put(item)

        // Keep last 40 turns per contact for deep style & context study
        val trimmed = JSONArray()
        val start = maxOf(0, arr.length() - 40)
        for (i in start until arr.length()) {
            trimmed.put(arr.getJSONObject(i))
        }
        prefs.edit().putString(key, trimmed.toString()).apply()
    }

    fun getContactHistoryText(contact: String): String {
        val key = "wa_hist_${contact.lowercase().trim()}"
        val arr = try {
            JSONArray(prefs.getString(key, "[]") ?: "[]")
        } catch (_: Exception) {
            return ""
        }
        if (arr.length() == 0) return ""
        val mySamples = mutableListOf<String>()
        val chatLines = StringBuilder("[RECENT WHATSAPP CHAT WITH $contact]:\n")
        for (i in 0 until arr.length()) {
            val obj = arr.getJSONObject(i)
            val sp = obj.optString("speaker")
            val txt = obj.optString("text")
            if (sp == "Krushna" && txt.isNotBlank()) mySamples.add(txt)
            chatLines.append("- ").append(sp).append(": ").append(txt).append("\n")
        }
        val sb = StringBuilder()
        if (mySamples.isNotEmpty()) {
            sb.append("[KRUSHNA'S OWN PAST MESSAGES TO $contact (mimic this exact tone, slang & length)]:\n")
            mySamples.takeLast(10).forEach { sb.append("  * \"$it\"\n") }
            sb.append("\n")
        }
        sb.append(chatLines)
        return sb.toString()
    }

    fun canAutoReplyTo(sender: String, text: String): Boolean {
        val key = sender.lowercase().trim()
        val now = System.currentTimeMillis()
        val lastTs = prefs.getLong("wa_cd_$key", 0L)
        val lastText = prefs.getString("wa_last_txt_$key", "") ?: ""
        if (lastText == text.trim() && (now - lastTs) < 120_000L) return false
        if ((now - lastTs) < 45_000L) return false
        return true
    }

    fun markHandledContact(sender: String, text: String) {
        val key = sender.lowercase().trim()
        prefs.edit()
            .putLong("wa_cd_$key", System.currentTimeMillis())
            .putString("wa_last_txt_$key", text.trim())
            .apply()
    }

    suspend fun generateReplySuggestions(
        sender: String,
        message: String,
        historyContext: String
    ): List<String> = withContext(Dispatchers.IO) {
        val apiKey = geminiApiKey
        if (apiKey.isNotBlank()) {
            val prompt = "You ARE Krushna texting directly on WhatsApp (NOT an AI assistant). " +
                "Study Krushna's past messages to $sender below and mimic his exact tone, slang, length, and casing. " +
                "NEVER mention AI, KRONOS, or 'Krushna is away'.\n" +
                "Generate 3 short, natural first-person WhatsApp reply options Krushna himself would type to $sender. " +
                "Return ONLY a JSON array of 3 strings.\n$historyContext\nLatest message: $message"
            val payload = JSONObject()
                .put("contents", JSONArray().put(JSONObject().put("role", "user").put("parts", JSONArray().put(JSONObject().put("text", prompt)))))
                .put("generationConfig", JSONObject().put("temperature", 0.5).put("responseMimeType", "application/json"))
            val url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-lite-latest:generateContent?key=$apiKey"
            val req = Request.Builder().url(url).post(payload.toString().toRequestBody("application/json".toMediaType())).build()
            try {
                http.newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) {
                        val raw = JSONObject(resp.body?.string() ?: "{}")
                            .optJSONArray("candidates")?.optJSONObject(0)
                            ?.optJSONObject("content")?.optJSONArray("parts")
                            ?.optJSONObject(0)?.optString("text", "") ?: ""
                        val arr = JSONArray(raw)
                        val out = mutableListOf<String>()
                        for (i in 0 until minOf(3, arr.length())) {
                            val s = arr.optString(i).trim()
                            if (s.isNotBlank()) out.add(s)
                        }
                        if (out.size >= 2) return@withContext out
                    }
                }
            } catch (_: Exception) {}
        }
        val primary = askKronos(message = message, channel = "whatsapp", callerName = sender, extraContext = historyContext)
        listOf(
            primary,
            "Haan bhai, thoda busy hu — thodi der me reply karta hu.",
            "Hey! Got your message, will reply shortly."
        )
    }

    suspend fun askKronos(
        message: String,
        channel: String = "chat",
        callerName: String = "Krushna",
        extraContext: String = ""
    ): String = withContext(Dispatchers.IO) {
        // 1. Try remote/laptop KRONOS server if configured
        val base = serverUrl
        if (base.isNotBlank()) {
            try {
                val bodyJson = JSONObject()
                    .put("message", message)
                    .put("channel", channel)
                    .put("caller_name", callerName)
                    .put("context", extraContext)
                    .put("language", responseLanguage)
                val req = Request.Builder()
                    .url("$base/api/chat/ask")
                    .post(bodyJson.toString().toRequestBody("application/json".toMediaType()))
                    .build()
                http.newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) {
                        val reply = JSONObject(resp.body?.string() ?: "{}").optString("reply", "")
                        if (reply.isNotBlank()) return@withContext reply
                    }
                }
            } catch (_: Exception) {
                // Laptop/server offline — seamlessly fall back to direct Gemini on phone
            }
        }

        // 2. Direct Gemini REST fallback (works 24/7 even when laptop is OFF!)
        val apiKey = geminiApiKey
        if (apiKey.isBlank()) {
            return@withContext if (channel == "whatsapp") {
                "Hey, Krushna is away right now. He'll reply shortly."
            } else {
                "Server offline and Gemini API Key not set in Settings, sir."
            }
        }

        val langDirective = when (responseLanguage) {
            "english" -> "\n[STRICT LANGUAGE]: Respond ONLY in clear, polished English even if the user speaks Hindi/Hinglish."
            "hinglish" -> "\n[STRICT LANGUAGE]: Respond in polished Roman-script Hinglish (never Devanagari)."
            "hindi" -> "\n[STRICT LANGUAGE]: Respond in natural, polite Hindi."
            else -> ""
        }

        val systemPrompt = if (channel == "whatsapp") {
            "You ARE Krushna texting directly on WhatsApp from your own phone. " +
                "It must feel 100% like Krushna himself typed this — NEVER say you are an AI, bot, KRONOS, or refer to Krushna in third person. " +
                "Study Krushna's past messages to this person below and match his exact slang, language (Hinglish/English), casing, and short length (1 line, 3-15 words). " +
                "Never call the contact 'sir'.\n$extraContext"
        } else {
            "You are KRONOS, Krushna's J.A.R.V.I.S.-style AI assistant running inside the KRONOS Android Mobile App on his phone. " +
                "You can open YouTube/Chrome/WhatsApp/Gmail or any installed app on his phone, open pre-filled WhatsApp chats, " +
                "and auto-reply to incoming WhatsApp DMs via NotificationListenerService. Never claim you are in a restricted cloud chat. " +
                "Address him as 'sir'. Be concise, supportive, and sharp.$langDirective"
        }

        val payload = JSONObject()
            .put("systemInstruction", JSONObject().put("parts", JSONArray().put(JSONObject().put("text", systemPrompt))))
            .put("contents", JSONArray().put(JSONObject().put("role", "user").put("parts", JSONArray().put(JSONObject().put("text", message)))))
            .put("generationConfig", JSONObject().put("temperature", 0.7).put("maxOutputTokens", 512))

        val url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-lite-latest:generateContent?key=$apiKey"
        val req = Request.Builder()
            .url(url)
            .post(payload.toString().toRequestBody("application/json".toMediaType()))
            .build()

        return@withContext try {
            http.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return@use "Unable to reach Gemini (HTTP ${resp.code})."
                val json = JSONObject(resp.body?.string() ?: "{}")
                json.optJSONArray("candidates")
                    ?.optJSONObject(0)
                    ?.optJSONObject("content")
                    ?.optJSONArray("parts")
                    ?.optJSONObject(0)
                    ?.optString("text", "")
                    ?.trim()
                    ?.ifBlank { "Standing by, sir." }
                    ?: "Standing by, sir."
            }
        } catch (e: Exception) {
            "Network error: ${e.message}"
        }
    }
}
