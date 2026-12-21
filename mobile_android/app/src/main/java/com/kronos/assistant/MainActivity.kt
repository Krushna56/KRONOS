package com.kronos.assistant

import android.Manifest
import android.app.AlertDialog
import android.app.RemoteInput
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
import androidx.core.content.FileProvider
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.io.File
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
        val btnCheckUpdate = findViewById<Button>(R.id.btnCheckUpdate)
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

        btnCheckUpdate.setOnClickListener {
            checkAndInstallUpdate(btnCheckUpdate)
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

        handleApprovalIntent(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleApprovalIntent(intent)
    }

    private fun handleApprovalIntent(intent: Intent?) {
        val sender = intent?.getStringExtra("wa_approval_sender") ?: return
        val incoming = intent.getStringExtra("wa_approval_text") ?: return
        val suggestions = intent.getStringArrayListExtra("wa_approval_suggestions") ?: return

        val options = suggestions.toTypedArray()
        AlertDialog.Builder(this)
            .setTitle("Reply to $sender?")
            .setMessage("Message: \"$incoming\"\n\nChoose a reply to send:")
            .setItems(options) { _, which ->
                val chosen = options[which]
                val pair = KronosNotificationService.pendingReplyIntents.remove(sender)
                if (pair != null) {
                    try {
                        val replyIntent = Intent()
                        val bundle = Bundle()
                        bundle.putCharSequence(pair.second.resultKey, chosen)
                        RemoteInput.addResultsToIntent(arrayOf(pair.second), replyIntent, bundle)
                        pair.first.send(applicationContext, 0, replyIntent)
                        client.appendContactTurn(sender, "Krushna", chosen)
                        appendLog("KRONOS", "Approved & sent to $sender: $chosen")
                    } catch (_: Exception) {
                        Toast.makeText(this, "Reply intent expired.", Toast.LENGTH_SHORT).show()
                    }
                }
            }
            .setNegativeButton("Ignore") { _, _ ->
                KronosNotificationService.pendingReplyIntents.remove(sender)
            }
            .show()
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

    private fun checkAndInstallUpdate(btn: Button) {
        if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O &&
            !packageManager.canRequestPackageInstalls()
        ) {
            Toast.makeText(this, "Allow 'Install unknown apps' for KRONOS, then tap Update again.", Toast.LENGTH_LONG).show()
            startActivity(
                Intent(
                    Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:$packageName")
                )
            )
            return
        }

        btn.isEnabled = false
        btn.text = "⏳ Downloading latest KRONOS APK..."
        lifecycleScope.launch {
            try {
                val apkFile = withContext(Dispatchers.IO) {
                    val http = OkHttpClient()
                    val apiReq = Request.Builder()
                        .url("https://api.github.com/repos/Krushna56/KRONOS/releases/tags/kronos-latest")
                        .header("Accept", "application/vnd.github+json")
                        .build()
                    val downloadUrl = http.newCall(apiReq).execute().use { resp ->
                        if (!resp.isSuccessful) throw RuntimeException("GitHub Release HTTP ${resp.code}")
                        val json = JSONObject(resp.body?.string() ?: "{}")
                        val assets = json.optJSONArray("assets")
                        var found: String? = null
                        if (assets != null) {
                            for (i in 0 until assets.length()) {
                                val a = assets.getJSONObject(i)
                                if (a.optString("name").endsWith(".apk")) {
                                    found = a.optString("browser_download_url")
                                    break
                                }
                            }
                        }
                        found ?: throw RuntimeException("No APK asset found in latest release.")
                    }

                    val outFile = File(cacheDir, "kronos-update.apk")
                    val dlReq = Request.Builder().url(downloadUrl).build()
                    http.newCall(dlReq).execute().use { resp ->
                        if (!resp.isSuccessful) throw RuntimeException("Download HTTP ${resp.code}")
                        resp.body?.byteStream()?.use { input ->
                            outFile.outputStream().use { output -> input.copyTo(output) }
                        }
                    }
                    outFile
                }

                val uri = FileProvider.getUriForFile(
                    this@MainActivity,
                    "$packageName.fileprovider",
                    apkFile
                )
                val installIntent = Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(uri, "application/vnd.android.package-archive")
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                startActivity(installIntent)
            } catch (e: Exception) {
                Toast.makeText(this@MainActivity, "Update failed: ${e.message}", Toast.LENGTH_LONG).show()
            } finally {
                btn.isEnabled = true
                btn.text = "🔄 Check & Install App Update"
            }
        }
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
