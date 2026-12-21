package com.kronos.assistant

import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.RemoteInput
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import java.util.concurrent.ConcurrentHashMap

class KronosNotificationService : NotificationListenerService() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private lateinit var client: KronosClient

    companion object {
        private const val APPROVAL_CHANNEL_ID = "kronos_wa_approval"
        val pendingReplyIntents = ConcurrentHashMap<String, Pair<PendingIntent, RemoteInput>>()
    }

    override fun onCreate() {
        super.onCreate()
        client = KronosClient(applicationContext)
        ensureNotificationChannel()
    }

    override fun onDestroy() {
        super.onDestroy()
        scope.cancel()
    }

    private fun ensureNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            val ch = NotificationChannel(
                APPROVAL_CHANNEL_ID,
                "KRONOS Reply Permission",
                NotificationManager.IMPORTANCE_HIGH
            ).apply {
                description = "Asks permission with reply suggestions when your phone is unlocked"
            }
            nm.createNotificationChannel(ch)
        }
    }

    private fun isPhoneLocked(): Boolean {
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        val km = getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager
        val screenOff = !pm.isInteractive
        val locked = km.isKeyguardLocked
        return screenOff || locked
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        if (sbn == null) return
        val pkg = sbn.packageName ?: return
        if (pkg != "com.whatsapp" && pkg != "com.whatsapp.w4b") return
        if (!client.autoReplyEnabled) return

        val notification = sbn.notification ?: return
        if ((notification.flags and Notification.FLAG_GROUP_SUMMARY) != 0) return

        val extras = notification.extras ?: return
        if (extras.getBoolean(Notification.EXTRA_IS_GROUP_CONVERSATION, false)) return

        val sender = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString()?.trim() ?: return
        val text = extras.getCharSequence(Notification.EXTRA_TEXT)?.toString()?.trim() ?: return
        if (text.isBlank()) return

        // Ignore WhatsApp system/summary notifications & own messages
        val senderLower = sender.lowercase()
        val textLower = text.lowercase()
        if (senderLower == "whatsapp" || senderLower == "you" ||
            textLower.contains("checking for new messages") ||
            textLower.contains("new messages")
        ) return

        val replyAction = notification.actions?.firstOrNull { action ->
            action.remoteInputs != null && action.remoteInputs.isNotEmpty()
        } ?: return
        val remoteInput = replyAction.remoteInputs.firstOrNull() ?: return

        // Strict per-contact cooldown + duplicate-message guard (prevents 6x reply bug!)
        synchronized(this) {
            if (!client.canAutoReplyTo(sender, text)) return
            client.markHandledContact(sender, text)
        }

        val locked = isPhoneLocked()
        scope.launch {
            val historyCtx = client.getContactHistoryText(sender)
            client.appendContactTurn(sender, sender, text)

            if (locked) {
                // Phone is locked -> auto-reply ONCE silently
                val reply = client.askKronos(
                    message = text,
                    channel = "whatsapp",
                    callerName = sender,
                    extraContext = historyCtx
                )
                client.appendContactTurn(sender, "Krushna", reply)
                sendRemoteInputReply(replyAction.actionIntent, remoteInput, reply)
            } else {
                // Phone is UNLOCKED -> generate 3 suggestions and ask permission via popup/notification
                val suggestions = client.generateReplySuggestions(sender, text, historyCtx)
                pendingReplyIntents[sender] = Pair(replyAction.actionIntent, remoteInput)
                showApprovalPopup(sender, text, suggestions)
            }
        }
    }

    private fun sendRemoteInputReply(pendingIntent: PendingIntent, remoteInput: RemoteInput, reply: String) {
        try {
            val intent = Intent()
            val bundle = Bundle()
            bundle.putCharSequence(remoteInput.resultKey, reply)
            RemoteInput.addResultsToIntent(arrayOf(remoteInput), intent, bundle)
            pendingIntent.send(applicationContext, 0, intent)
        } catch (_: Exception) {}
    }

    private fun showApprovalPopup(sender: String, incomingText: String, suggestions: List<String>) {
        val openIntent = Intent(applicationContext, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
            putExtra("wa_approval_sender", sender)
            putExtra("wa_approval_text", incomingText)
            putStringArrayListExtra("wa_approval_suggestions", ArrayList(suggestions))
        }
        val pi = PendingIntent.getActivity(
            applicationContext,
            sender.hashCode(),
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val notif = NotificationCompat.Builder(applicationContext, APPROVAL_CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_dialog_email)
            .setContentTitle("KRONOS: Reply to $sender?")
            .setContentText("\"$incomingText\" — Tap to choose a suggested reply")
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setContentIntent(pi)
            .setFullScreenIntent(pi, true)
            .build()
        nm.notify(sender.hashCode(), notif)

        // Also open approval dialog directly if app can foreground
        try { startActivity(openIntent) } catch (_: Exception) {}
    }
}
