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

    fun appendContactTurn(contact: String, speaker: String, text: String) {
        val key = "wa_hist_${contact.lowercase().trim()}"
        val arr = try {
            JSONArray(prefs.getString(key, "[]") ?: "[]")
        } catch (_: Exception) {
            JSONArray()
        }
        val item = JSONObject().put("speaker", speaker).put("text", text)
        arr.put(item)

        // Keep last 20 turns per contact
        val trimmed = JSONArray()
        val start = maxOf(0, arr.length() - 20)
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
        val sb = StringBuilder("[WHATSAPP CHAT HISTORY WITH $contact]:\n")
        for (i in 0 until arr.length()) {
            val obj = arr.getJSONObject(i)
            sb.append("- ").append(obj.optString("speaker")).append(": ").append(obj.optString("text")).append("\n")
        }
        return sb.toString()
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

        val systemPrompt = if (channel == "whatsapp") {
            "You are KRONOS replying on WhatsApp on behalf of Krushna while he is away. " +
                "Use the previous WhatsApp chat history if provided. Do NOT call the contact 'sir'. " +
                "Reply naturally in 1-2 concise sentences matching English or Hinglish.\n$extraContext"
        } else {
            "You are KRONOS, Krushna's J.A.R.V.I.S.-style AI assistant running inside the KRONOS Android Mobile App on his phone. " +
                "You can open YouTube/Chrome/WhatsApp/Gmail on his phone, open pre-filled WhatsApp chats when given a phone number, " +
                "and auto-reply to incoming WhatsApp DMs via NotificationListenerService. Never claim you are in a restricted cloud chat. " +
                "Address him as 'sir'. Be concise, supportive, and sharp."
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
