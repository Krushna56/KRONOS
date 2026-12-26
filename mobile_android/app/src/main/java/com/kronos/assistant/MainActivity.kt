package com.kronos.assistant

import android.Manifest
import android.app.AlertDialog
import android.app.RemoteInput
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.provider.AlarmClock
import android.provider.CalendarContract
import android.provider.ContactsContract
import android.provider.Settings
import android.speech.RecognizerIntent
import android.speech.tts.TextToSpeech
import android.view.View
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.EditText
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.GravityCompat
import androidx.drawerlayout.widget.DrawerLayout
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.util.Calendar
import java.util.Locale

class MainActivity : AppCompatActivity(), TextToSpeech.OnInitListener {

    private lateinit var client: KronosClient
    private lateinit var drawerLayout: DrawerLayout
    private lateinit var tvChatLog: TextView
    private lateinit var tvOrbState: TextView
    private lateinit var scrollChat: ScrollView
    private lateinit var etPrompt: EditText
    private lateinit var orbCore: View
    private var tts: TextToSpeech? = null
    private var isMuted: Boolean = false

    private val speechLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        orbCore.animate().scaleX(1f).scaleY(1f).setDuration(200).start()
        tvOrbState.text = "TAP ORB OR MIC TO SPEAK"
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

        drawerLayout = findViewById(R.id.drawerLayout)
        tvChatLog = findViewById(R.id.tvChatLog)
        tvOrbState = findViewById(R.id.tvOrbState)
        scrollChat = findViewById(R.id.scrollChat)
        etPrompt = findViewById(R.id.etPrompt)
        orbCore = findViewById(R.id.orbCore)

        val viewMission = findViewById<View>(R.id.viewMissionControl)
        val viewConnections = findViewById<View>(R.id.viewConnections)
        val viewSettings = findViewById<View>(R.id.viewSettings)

        val navMission = findViewById<Button>(R.id.navMission)
        val navConnections = findViewById<Button>(R.id.navConnections)
        val navSettings = findViewById<Button>(R.id.navSettings)

        fun switchView(target: String) {
            viewMission.visibility = if (target == "mission") View.VISIBLE else View.GONE
            viewConnections.visibility = if (target == "connections") View.VISIBLE else View.GONE
            viewSettings.visibility = if (target == "settings") View.VISIBLE else View.GONE

            navMission.setTextColor(Color.parseColor(if (target == "mission") "#00F0FF" else "#E2E8F0"))
            navConnections.setTextColor(Color.parseColor(if (target == "connections") "#00F0FF" else "#E2E8F0"))
            navSettings.setTextColor(Color.parseColor(if (target == "settings") "#00F0FF" else "#E2E8F0"))
            drawerLayout.closeDrawer(GravityCompat.START)
        }

        findViewById<Button>(R.id.btnMenu).setOnClickListener {
            drawerLayout.openDrawer(GravityCompat.START)
        }
        navMission.setOnClickListener { switchView("mission") }
        navConnections.setOnClickListener { switchView("connections") }
        navSettings.setOnClickListener { switchView("settings") }

        // Language Spinner (Auto / English / Hinglish / Hindi)
        val spinnerLang = findViewById<Spinner>(R.id.spinnerLanguage)
        val langLabels = arrayOf("🌐 Auto", "🇬🇧 English", "🇮🇳 Hinglish", "🇮🇳 Hindi")
        val langValues = arrayOf("auto", "english", "hinglish", "hindi")
        val adapter = ArrayAdapter(this, android.R.layout.simple_spinner_item, langLabels).apply {
            setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item)
        }
        spinnerLang.adapter = adapter
        spinnerLang.setSelection(maxOf(0, langValues.indexOf(client.responseLanguage)))
        spinnerLang.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(p: AdapterView<*>?, v: View?, pos: Int, id: Long) {
                client.responseLanguage = langValues[pos]
            }
            override fun onNothingSelected(p: AdapterView<*>?) {}
        }

        // Connections & Settings controls
        val switchAuto = findViewById<Switch>(R.id.switchAutoReply)
        val btnGrantNotif = findViewById<Button>(R.id.btnGrantNotif)
        val btnGrantScreen = findViewById<Button>(R.id.btnGrantScreen)
        val etServerUrl = findViewById<EditText>(R.id.etServerUrl)
        val etGeminiKey = findViewById<EditText>(R.id.etGeminiKey)
        val btnSaveConnections = findViewById<Button>(R.id.btnSaveConnections)
        val btnSaveConfig = findViewById<Button>(R.id.btnSaveConfig)
        val btnCheckUpdate = findViewById<Button>(R.id.btnCheckUpdate)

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

        btnGrantScreen.setOnClickListener {
            startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
        }

        btnSaveConnections.setOnClickListener {
            client.serverUrl = etServerUrl.text.toString()
            Toast.makeText(this, "Connection URL saved!", Toast.LENGTH_SHORT).show()
        }

        btnSaveConfig.setOnClickListener {
            client.serverUrl = etServerUrl.text.toString()
            client.geminiApiKey = etGeminiKey.text.toString()
            Toast.makeText(this, "KRONOS settings saved!", Toast.LENGTH_SHORT).show()
        }

        btnCheckUpdate.setOnClickListener {
            checkAndInstallUpdate(btnCheckUpdate)
        }

        // Chat, Voice, Mute, Stop
        val btnVoice = findViewById<Button>(R.id.btnVoice)
        val btnMute = findViewById<Button>(R.id.btnMute)
        val btnStop = findViewById<Button>(R.id.btnStop)
        val btnSend = findViewById<Button>(R.id.btnSend)

        btnSend.setOnClickListener {
            val msg = etPrompt.text.toString().trim()
            if (msg.isNotBlank()) {
                etPrompt.setText("")
                handleUserMessage(msg)
            }
        }

        val startMicAction = {
            if (isMuted) {
                isMuted = false
                btnMute.text = "🔇 Mute"
            }
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED
            ) {
                launchVoiceRecognizer()
            } else {
                audioPermLauncher.launch(Manifest.permission.RECORD_AUDIO)
            }
        }

        btnVoice.setOnClickListener { startMicAction() }
        orbCore.setOnClickListener { startMicAction() }

        btnMute.setOnClickListener {
            isMuted = !isMuted
            btnMute.text = if (isMuted) "🔊 Unmute" else "🔇 Mute"
            if (isMuted) {
                tts?.stop()
                tvOrbState.text = "MIC MUTED"
            } else {
                tvOrbState.text = "TAP ORB OR MIC TO SPEAK"
            }
        }

        btnStop.setOnClickListener {
            tts?.stop()
            orbCore.animate().scaleX(1f).scaleY(1f).setDuration(150).start()
            tvOrbState.text = "SPEECH STOPPED"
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
                        appendLog("KRONOS CLONE", "Approved & sent to $sender: $chosen")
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
        orbCore.animate().scaleX(1.15f).scaleY(1.15f).setDuration(200).start()
        tvOrbState.text = "LISTENING..."
        val sttLang = if (client.responseLanguage == "english") "en-IN" else "hi-IN"
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, sttLang)
            putExtra(RecognizerIntent.EXTRA_PROMPT, "Speak to KRONOS, sir...")
        }
        speechLauncher.launch(intent)
    }

    private fun handleUserMessage(msg: String) {
        appendLog("YOU", msg)

        val localActionReply = tryLocalPhoneIntent(msg)
        if (localActionReply != null) {
            appendLog("KRONOS CLONE", localActionReply)
            speak(localActionReply)
            return
        }

        if (KronosScreenService.isScreenIntent(msg)) {
            if (!KronosScreenService.hasCapturedScreen()) {
                val hint = "Screen Reader needs 1-time permission or a recent app screen, sir. Open Connections -> 'Grant Screen Access (1-Time)', enable KRONOS Screen Reader, then open your chat and ask me again."
                appendLog("KRONOS CLONE", hint)
                speak(hint)
                return
            }
            val screenPrompt = KronosScreenService.buildScreenPrompt(msg)
            tvOrbState.text = "READING SCREEN..."
            lifecycleScope.launch {
                val reply = client.askKronos(message = screenPrompt, channel = "chat")
                appendLog("KRONOS CLONE", reply)
                speak(reply)
            }
            return
        }

        tvOrbState.text = "THINKING..."
        lifecycleScope.launch {
            val reply = client.askKronos(message = msg, channel = "chat")
            appendLog("KRONOS CLONE", reply)
            speak(reply)
        }
    }

    private fun normalizePhoneCommand(input: String): String {
        val devMap = mapOf(
            "ओपन" to "open", "खोलो" to "open", "खोल" to "open",
            "चलाओ" to "play", "प्ले" to "play", "स्टार्ट" to "start",
            "लॉन्च" to "launch", "करो" to "karo", "भेजो" to "send",
            "मैसेज" to "msg", "व्हाट्सएप" to "whatsapp", "वाट्सएप" to "whatsapp",
            "यूट्यूब" to "youtube", "युटुब" to "youtube",
            "इंस्टाग्राम" to "instagram", "स्पॉटिफाई" to "spotify",
            "क्रोम" to "chrome", "जीमेल" to "gmail", "सेटिंग्स" to "settings",
            "कैमरा" to "camera", "फोन" to "phone", "कैलकुलेटर" to "calculator",
            "में" to "in", "पर" to "on", "को" to "to", "का" to " "
        )
        var out = input
        for ((k, v) in devMap) {
            out = out.replace(k, " $v ")
        }
        return out.replace(Regex("\\s+"), " ").trim()
    }

    private fun lookupContactPhoneByName(nameQuery: String): Pair<String, String>? {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.READ_CONTACTS)
            != PackageManager.PERMISSION_GRANTED
        ) {
            return null
        }
        val cleanQuery = nameQuery.lowercase().trim()
        if (cleanQuery.length < 2) return null

        val cursor = contentResolver.query(
            ContactsContract.CommonDataKinds.Phone.CONTENT_URI,
            arrayOf(
                ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
                ContactsContract.CommonDataKinds.Phone.NUMBER
            ),
            null,
            null,
            null
        )
        cursor?.use { c ->
            val nameIdx = c.getColumnIndex(ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME)
            val numIdx = c.getColumnIndex(ContactsContract.CommonDataKinds.Phone.NUMBER)
            var partialMatch: Pair<String, String>? = null
            while (c.moveToNext()) {
                val dName = c.getString(nameIdx)?.trim() ?: continue
                val num = c.getString(numIdx)?.trim() ?: continue
                val dLower = dName.lowercase()
                if (dLower == cleanQuery) return Pair(dName, num)
                if (partialMatch == null && (dLower.contains(cleanQuery) || cleanQuery.contains(dLower))) {
                    partialMatch = Pair(dName, num)
                }
            }
            return partialMatch
        }
        return null
    }

    private fun tryLocalPhoneIntent(rawMsg: String): String? {
        val msg = normalizePhoneCommand(rawMsg)
        val q = msg.lowercase().trim()

        // 0A. Set Alarm on Phone ("set alarm for 6:30 am", "alarm lagao 7 baje")
        if ((q.contains("alarm") || q.contains("अलार्म")) &&
            (q.contains("set") || q.contains("lagao") || q.contains("create") || q.contains("karo") || q.contains("for") || q.contains("at"))
        ) {
            val tm = Regex("(\\d{1,2})(?::(\\d{2}))?\\s*(am|pm)?", RegexOption.IGNORE_CASE).find(q)
            if (tm != null) {
                var hour = tm.groupValues[1].toIntOrNull() ?: 7
                val min = tm.groupValues[2].toIntOrNull() ?: 0
                val ampm = tm.groupValues[3].lowercase()
                if (ampm == "pm" && hour < 12) hour += 12
                if (ampm == "am" && hour == 12) hour = 0
                val alarmIntent = Intent(AlarmClock.ACTION_SET_ALARM).apply {
                    putExtra(AlarmClock.EXTRA_HOUR, hour.coerceIn(0, 23))
                    putExtra(AlarmClock.EXTRA_MINUTES, min.coerceIn(0, 59))
                    putExtra(AlarmClock.EXTRA_MESSAGE, "KRONOS Alarm")
                    putExtra(AlarmClock.EXTRA_SKIP_UI, true)
                }
                return try {
                    startActivity(alarmIntent)
                    val hh = String.format(Locale.US, "%02d:%02d", hour.coerceIn(0, 23), min.coerceIn(0, 59))
                    "Alarm set for $hh on your phone, sir."
                } catch (_: Exception) {
                    "Could not open Clock app to set alarm, sir."
                }
            }
        }

        // 0B. Set Timer on Phone ("set timer for 10 minutes")
        if (q.contains("timer") && (q.contains("set") || q.contains("start") || q.contains("for"))) {
            val secMatch = Regex("(\\d+)\\s*(min|minute|minutes|sec|second|seconds|hour|hours)").find(q)
            if (secMatch != null) {
                val n = secMatch.groupValues[1].toIntOrNull() ?: 1
                val unit = secMatch.groupValues[2]
                val seconds = when {
                    unit.startsWith("hour") -> n * 3600
                    unit.startsWith("min") -> n * 60
                    else -> n
                }
                val timerIntent = Intent(AlarmClock.ACTION_SET_TIMER).apply {
                    putExtra(AlarmClock.EXTRA_LENGTH, seconds)
                    putExtra(AlarmClock.EXTRA_MESSAGE, "KRONOS Timer")
                    putExtra(AlarmClock.EXTRA_SKIP_UI, false)
                }
                return try {
                    startActivity(timerIntent)
                    "Timer set for $n $unit, sir."
                } catch (_: Exception) {
                    "Could not set timer on your phone, sir."
                }
            }
        }

        // 0C. Add Calendar Event / Reminder on Phone ("add event ...", "set reminder ...")
        if ((q.contains("event") || q.contains("reminder") || q.contains("meeting") || q.contains("calendar")) &&
            (q.contains("add") || q.contains("create") || q.contains("set") || q.contains("schedule"))
        ) {
            // If KRONOS Server URL is connected, let backend add directly to Google Calendar
            if (client.serverUrl.isBlank()) {
                val cal = Calendar.getInstance()
                if (q.contains("tomorrow") || q.contains("kal")) cal.add(Calendar.DAY_OF_YEAR, 1)
                val tm = Regex("(\\d{1,2})(?::(\\d{2}))?\\s*(am|pm)?", RegexOption.IGNORE_CASE).find(q)
                if (tm != null) {
                    var hour = tm.groupValues[1].toIntOrNull() ?: 10
                    val min = tm.groupValues[2].toIntOrNull() ?: 0
                    val ampm = tm.groupValues[3].lowercase()
                    if (ampm == "pm" && hour < 12) hour += 12
                    if (ampm == "am" && hour == 12) hour = 0
                    cal.set(Calendar.HOUR_OF_DAY, hour.coerceIn(0, 23))
                    cal.set(Calendar.MINUTE, min.coerceIn(0, 59))
                }
                val title = msg
                    .replace(Regex("(?i)\\b(add|create|set|schedule|an|a|new|event|reminder|meeting|to|in|on|my|calendar|tomorrow|today|at)\\b"), " ")
                    .replace(Regex("\\d{1,2}(:\\d{2})?\\s*(am|pm)?", RegexOption.IGNORE_CASE), " ")
                    .replace(Regex("\\s+"), " ")
                    .trim()
                    .ifBlank { "KRONOS Reminder" }

                val startMs = cal.timeInMillis
                val endMs = startMs + 60 * 60 * 1000L
                val calIntent = Intent(Intent.ACTION_INSERT).apply {
                    data = CalendarContract.Events.CONTENT_URI
                    putExtra(CalendarContract.Events.TITLE, title)
                    putExtra(CalendarContract.EXTRA_EVENT_BEGIN_TIME, startMs)
                    putExtra(CalendarContract.EXTRA_EVENT_END_TIME, endMs)
                }
                return try {
                    startActivity(calIntent)
                    "Opened Calendar event \"$title\" on your phone, sir."
                } catch (_: Exception) {
                    "Could not open Phone Calendar, sir."
                }
            }
        }

        // 0D. Phone Local Files (Create / Read / Edit / Delete inside app's KRONOS_Files folder when serverUrl blank)
        val hasFileWord = q.contains("file") || Regex("\\b[\\w\\-]+\\.(txt|md|py|json|csv|html)\\b").containsMatchIn(q)
        val hasFileAction = Regex("\\b(create|make|write|read|show|edit|replace|delete|remove)\\b").containsMatchIn(q)
        if (hasFileWord && hasFileAction && client.serverUrl.isBlank()) {
            val fnMatch = Regex("\\b([\\w\\-]+\\.(txt|md|py|json|csv|html|js))\\b", RegexOption.IGNORE_CASE).find(msg)
                ?: return "Please include a filename like notes.txt, sir."
            val fileName = fnMatch.groupValues[1]
            val baseDir = File(getExternalFilesDir(Environment.DIRECTORY_DOCUMENTS) ?: filesDir, "KRONOS_Files")
            baseDir.mkdirs()
            val target = File(baseDir, fileName)

            if (Regex("\\b(delete|remove)\\b").containsMatchIn(q)) {
                return if (target.exists() && target.delete()) {
                    "Deleted phone file $fileName, sir."
                } else {
                    "File $fileName not found on phone, sir."
                }
            }
            if (Regex("\\b(read|show)\\b").containsMatchIn(q)) {
                return if (target.exists()) {
                    "Contents of $fileName:\n${target.readText()}"
                } else {
                    "File $fileName not found on phone, sir."
                }
            }
            if (Regex("\\b(edit|replace)\\b").containsMatchIn(q)) {
                if (!target.exists()) return "File $fileName not found on phone, sir."
                val rep = Regex("replace\\s+['\"]?(.+?)['\"]?\\s+with\\s+['\"]?(.+?)['\"]?$", RegexOption.IGNORE_CASE).find(msg)
                return if (rep != null) {
                    val updated = target.readText().replace(rep.groupValues[1], rep.groupValues[2])
                    target.writeText(updated)
                    "Updated $fileName on your phone, sir:\n$updated"
                } else {
                    val extra = msg.substringAfter(fileName, "").trim()
                    if (extra.isNotBlank()) target.appendText("\n$extra")
                    "Updated $fileName on your phone, sir."
                }
            }
            if (Regex("\\b(create|make|write)\\b").containsMatchIn(q)) {
                val withMatch = Regex("\\b(?:with|content|text)\\s+(.+)$", RegexOption.IGNORE_CASE).find(msg)
                val content = withMatch?.groupValues?.get(1)?.trim() ?: ""
                target.writeText(content)
                return "Created $fileName on your phone (${target.absolutePath}), sir."
            }
        }

        val hasWa = q.contains("whatsapp") || q.contains("wp")
        val hasContactAction = q.contains("send") || q.contains("bhej") || q.contains("msg") ||
            q.contains("message") || q.contains("chat") || q.contains("open") || q.contains("kholo")

        // 1. Open WhatsApp chat or send WhatsApp message by Phone Number OR Contact Name
        if (hasWa && hasContactAction) {
            val phoneMatch = Regex("(\\+?\\d[\\d\\s\\-]{8,16}\\d)").find(msg)
            val isGenericOpenOnly = Regex("^(please\\s+)?(open|launch|start)\\s+whatsapp(\\s+app)?$").matches(q)

            if (!isGenericOpenOnly) {
                var targetDigits: String? = null
                var displayTarget = ""
                var body = msg

                if (phoneMatch != null) {
                    var digits = phoneMatch.value.replace(Regex("\\D"), "")
                    if (digits.length == 10) digits = "91$digits"
                    targetDigits = digits
                    displayTarget = "+$digits"
                    body = body.replace(phoneMatch.value, "")
                } else {
                    // Try resolving contact name from phone's Contacts
                    if (ContextCompat.checkSelfPermission(this, Manifest.permission.READ_CONTACTS)
                        != PackageManager.PERMISSION_GRANTED
                    ) {
                        requestPermissions(arrayOf(Manifest.permission.READ_CONTACTS), 102)
                        return "Please allow Contacts permission so I can find your contact in WhatsApp, sir, then try again."
                    }
                    val candidateName = q
                        .replace(Regex("\\b(please|open|launch|start|send|whatsapp|wp|msg|message|chat|with|to|in|on|karo|bhej|saying|bol|likho|contact)\\b"), " ")
                        .replace(Regex("\\s+"), " ")
                        .trim()
                        .split(" ")
                        .take(2)
                        .joinToString(" ")
                    val found = lookupContactPhoneByName(candidateName)
                        ?: lookupContactPhoneByName(candidateName.split(" ").firstOrNull() ?: "")
                    if (found != null) {
                        var digits = found.second.replace(Regex("\\D"), "")
                        if (digits.length == 10) digits = "91$digits"
                        targetDigits = digits
                        displayTarget = "${found.first} (+$digits)"
                        body = body.replace(Regex("(?i)\\b${Regex.escape(found.first)}\\b"), "")
                            .replace(Regex("(?i)\\b${Regex.escape(candidateName)}\\b"), "")
                    }
                }

                if (targetDigits != null) {
                    val cleanBody = body
                        .replace(Regex("(?i)\\b(please|open|launch|start|send|whatsapp|wp|msg|message|chat|with|to|in|on|karo|bhej|saying|bol|likho|contact)\\b"), " ")
                        .replace(Regex("\\s+"), " ")
                        .trim()
                    val url = if (cleanBody.isNotBlank() && (q.contains("send") || q.contains("saying") || q.contains("msg") || q.contains("bhej"))) {
                        "https://api.whatsapp.com/send?phone=$targetDigits&text=${URLEncoder.encode(cleanBody, "UTF-8")}"
                    } else {
                        "https://api.whatsapp.com/send?phone=$targetDigits"
                    }
                    val intent = Intent(Intent.ACTION_VIEW, Uri.parse(url)).apply { setPackage("com.whatsapp") }
                    return try {
                        startActivity(intent)
                        "Opened WhatsApp chat for $displayTarget, sir."
                    } catch (_: Exception) {
                        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
                        "Opened WhatsApp link for $displayTarget, sir."
                    }
                }
            }
        }

        val isOpen = Regex("\\b(open|kholo|play|launch|start)\\b").containsMatchIn(q)
        if (!isOpen) return null

        if (q.contains("youtube")) {
            val query = q.replace(Regex(".*youtube\\s*(par|pe|on|in|search|play|kholo|open)?\\s*"), "").trim()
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

        val knownPackages = mapOf(
            "whatsapp" to "com.whatsapp",
            "instagram" to "com.instagram.android",
            "spotify" to "com.spotify.music",
            "gmail" to "com.google.android.gm",
            "chrome" to "com.android.chrome",
            "maps" to "com.google.android.apps.maps",
            "telegram" to "org.telegram.messenger",
            "calculator" to "com.google.android.calculator"
        )
        for ((key, pkg) in knownPackages) {
            if (q.contains(key)) {
                val launch = packageManager.getLaunchIntentForPackage(pkg)
                if (launch != null) {
                    startActivity(launch)
                    return "Opened ${key.replaceFirstChar { it.uppercase() }} on your phone, sir."
                }
            }
        }

        val targetName = q
            .replace(Regex("\\b(please|open|launch|start|kholo|karo|app|application|in|on|my|phone|mobile)\\b"), " ")
            .replace(Regex("\\s+"), " ")
            .trim()

        if (targetName.isNotBlank()) {
            // Query all launcher activities (more reliable than getInstalledApplications on Android 11+)
            val mainIntent = Intent(Intent.ACTION_MAIN, null).addCategory(Intent.CATEGORY_LAUNCHER)
            val activities = packageManager.queryIntentActivities(mainIntent, 0)
            for (ri in activities) {
                val label = ri.loadLabel(packageManager).toString()
                val labelLower = label.lowercase()
                if (labelLower == targetName || labelLower.contains(targetName) || targetName.contains(labelLower)) {
                    val launchIntent = packageManager.getLaunchIntentForPackage(ri.activityInfo.packageName)
                    if (launchIntent != null) {
                        startActivity(launchIntent)
                        return "Opened $label on your phone, sir."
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
            startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName")))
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

                val uri = FileProvider.getUriForFile(this@MainActivity, "$packageName.fileprovider", apkFile)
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
        val icon = if (who == "YOU") "👤 YOU" else "🤖 KRONOS CLONE"
        tvChatLog.append("\n\n$icon:\n$text")
        scrollChat.post { scrollChat.fullScroll(ScrollView.FOCUS_DOWN) }
    }

    private fun speak(text: String) {
        if (isMuted) {
            tvOrbState.text = "MIC MUTED"
            return
        }
        tvOrbState.text = "SPEAKING..."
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
