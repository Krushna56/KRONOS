package com.kronos.assistant

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import android.speech.RecognizerIntent
import android.speech.tts.TextToSpeech
import android.widget.Button
import android.widget.EditText
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch
import java.net.URLEncoder
import java.util.Locale

class MainActivity : AppCompatActivity(), TextToSpeech.OnInitListener {

    private lateinit var client: KronosClient
    private lateinit var tvChatLog: TextView
    private lateinit var scrollChat: ScrollView
    private lateinit var etPrompt: EditText
    private var tts: TextToSpeech? = null

    private val speechLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val spoken = result.data
            ?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)
            ?.firstOrNull()
        if (!spoken.isNullOrBlank()) {
            etPrompt.setText(spoken)
            handleUserMessage(spoken)
        }
    }

    private val audioPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) launchVoiceRecognizer()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        client = KronosClient(applicationContext)
        tts = TextToSpeech(this, this)

        tvChatLog = findViewById(R.id.tvChatLog)
        scrollChat = findViewById(R.id.scrollChat)
        etPrompt = findViewById(R.id.etPrompt)

        val switchAuto = findViewById<Switch>(R.id.switchAutoReply)
        val btnGrantNotif = findViewById<Button>(R.id.btnGrantNotif)
        val etServerUrl = findViewById<EditText>(R.id.etServerUrl)
        val etGeminiKey = findViewById<EditText>(R.id.etGeminiKey)
        val btnSaveConfig = findViewById<Button>(R.id.btnSaveConfig)
        val btnVoice = findViewById<Button>(R.id.btnVoice)
        val btnSend = findViewById<Button>(R.id.btnSend)

        switchAuto.isChecked = client.autoReplyEnabled
        etServerUrl.setText(client.serverUrl)
        etGeminiKey.setText(client.geminiApiKey)

        switchAuto.setOnCheckedChangeListener { _, isChecked ->
            client.autoReplyEnabled = isChecked
            Toast.makeText(
                this,
                if (isChecked) "WhatsApp Auto-Reply ON" else "WhatsApp Auto-Reply OFF",
                Toast.LENGTH_SHORT
            ).show()
        }

        btnGrantNotif.setOnClickListener {
            startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
        }

        btnSaveConfig.setOnClickListener {
            client.serverUrl = etServerUrl.text.toString()
            client.geminiApiKey = etGeminiKey.text.toString()
            Toast.makeText(this, "KRONOS Mobile config saved!", Toast.LENGTH_SHORT).show()
        }

        btnSend.setOnClickListener {
            val msg = etPrompt.text.toString().trim()
            if (msg.isNotBlank()) {
                etPrompt.setText("")
                handleUserMessage(msg)
            }
        }

        btnVoice.setOnClickListener {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED
            ) {
                launchVoiceRecognizer()
            } else {
                audioPermLauncher.launch(Manifest.permission.RECORD_AUDIO)
            }
        }
    }

    private fun launchVoiceRecognizer() {
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, "en-IN")
            putExtra(RecognizerIntent.EXTRA_PROMPT, "Speak to KRONOS, sir...")
        }
        speechLauncher.launch(intent)
    }

    private fun handleUserMessage(msg: String) {
        appendLog("You", msg)

        // Local Android phone WhatsApp send / app / browser launcher
        val localActionReply = tryLocalPhoneIntent(msg)
        if (localActionReply != null) {
            appendLog("KRONOS", localActionReply)
            speak(localActionReply)
            return
        }

        lifecycleScope.launch {
            val reply = client.askKronos(message = msg, channel = "chat")
            appendLog("KRONOS", reply)
            speak(reply)
        }
    }

    private fun tryLocalPhoneIntent(msg: String): String? {
        val q = msg.lowercase().trim()

        // 1. Send WhatsApp message on Android phone
        val isWaSend = (q.contains("whatsapp") || q.contains("wp")) &&
            (q.contains("send") || q.contains("bhej") || q.contains("msg") || q.contains("message") || q.contains("karo") || q.contains("text"))
        if (isWaSend) {
            val phoneMatch = Regex("(\\+?\\d[\\d\\s\\-]{8,16}\\d)").find(msg)
            if (phoneMatch == null) {
                return "Please include your friend's phone number (e.g. +919876543210) so I can open their WhatsApp chat, sir."
            }
            var digits = phoneMatch.value.replace(Regex("\\D"), "")
            if (digits.length == 10) digits = "91$digits"

            var body = msg.replace(phoneMatch.value, "")
                .replace(Regex("(?i)\\b(send|whatsapp|wp|msg|message|to|ko|pe|par|karo|bhejo|bhej|saying|bol|likho|that|friend|frnd)\\b"), " ")
                .replace(Regex("\\s+"), " ")
                .trim()
            if (body.isBlank()) body = "Hello!"

            val waUri = Uri.parse("https://api.whatsapp.com/send?phone=$digits&text=${URLEncoder.encode(body, "UTF-8")}")
            val intent = Intent(Intent.ACTION_VIEW, waUri).apply {
                setPackage("com.whatsapp")
            }
            return try {
                startActivity(intent)
                "Opened WhatsApp chat for +$digits with \"$body\", sir. Tap Send in WhatsApp to deliver."
            } catch (_: Exception) {
                startActivity(Intent(Intent.ACTION_VIEW, waUri))
                "Opened WhatsApp link for +$digits, sir."
            }
        }

        val isOpen = q.contains("open ") || q.contains("kholo") || q.contains("play ") || q.contains("launch ")
        if (!isOpen) return null

        if (q.contains("youtube")) {
            val query = q.replace(Regex(".*youtube\\s*(par|pe|search|play|kholo|open)?\\s*"), "").trim()
            val url = if (query.isNotBlank()) {
                "https://www.youtube.com/results?search_query=${URLEncoder.encode(query, "UTF-8")}"
            } else {
                "https://www.youtube.com"
            }
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            return "Opened YouTube on your phone, sir."
        }
        if (q.contains("chrome") || q.contains("browser")) {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://www.google.com")))
            return "Opened browser on your phone, sir."
        }
        if (q.contains("settings")) {
            startActivity(Intent(Settings.ACTION_SETTINGS))
            return "Opened Phone Settings, sir."
        }

        // Dynamic lookup: launch ANY installed Android app matching the spoken/typed name
        val targetName = q
            .replace(Regex("\\b(please|open|launch|start|kholo|karo|app|application|in|on|my|phone|mobile)\\b"), " ")
            .replace(Regex("\\s+"), " ")
            .trim()

        if (targetName.isNotBlank()) {
            val installed = packageManager.getInstalledApplications(PackageManager.GET_META_DATA)
            for (appInfo in installed) {
                val label = packageManager.getApplicationLabel(appInfo).toString().lowercase()
                if (label == targetName || label.contains(targetName)) {
                    val launchIntent = packageManager.getLaunchIntentForPackage(appInfo.packageName)
                    if (launchIntent != null) {
                        startActivity(launchIntent)
                        val niceName = packageManager.getApplicationLabel(appInfo).toString()
                        return "Opened $niceName on your phone, sir."
                    }
                }
            }
        }
        return null
    }

    private fun appendLog(who: String, text: String) {
        tvChatLog.append("\n\n$who: $text")
        scrollChat.post { scrollChat.fullScroll(ScrollView.FOCUS_DOWN) }
    }

    private fun speak(text: String) {
        tts?.speak(text, TextToSpeech.QUEUE_FLUSH, null, "kronos_tts")
    }

    override fun onInit(status: Int) {
        if (status == TextToSpeech.SUCCESS) {
            tts?.language = Locale("en", "IN")
        }
    }

    override fun onDestroy() {
        tts?.stop()
        tts?.shutdown()
        super.onDestroy()
    }
}
