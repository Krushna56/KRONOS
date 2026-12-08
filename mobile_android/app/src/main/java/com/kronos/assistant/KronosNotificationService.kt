package com.kronos.assistant

import android.app.Notification
import android.app.RemoteInput
import android.content.Intent
import android.os.Bundle
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

class KronosNotificationService : NotificationListenerService() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private lateinit var client: KronosClient
    private val recentHandled = HashSet<String>()

    override fun onCreate() {
        super.onCreate()
        client = KronosClient(applicationContext)
    }

    override fun onDestroy() {
        super.onDestroy()
        scope.cancel()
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
        if (text.isBlank() || sender.equals("WhatsApp", ignoreCase = true)) return

        // Find inline Reply action with RemoteInput
        val replyAction = notification.actions?.firstOrNull { action ->
            action.remoteInputs != null && action.remoteInputs.isNotEmpty()
        } ?: return

        val remoteInput = replyAction.remoteInputs.firstOrNull() ?: return
        val dedupKey = "${sbn.key}:$sender:$text"
        if (!recentHandled.add(dedupKey)) return
        if (recentHandled.size > 200) recentHandled.clear()

        scope.launch {
            val historyCtx = client.getContactHistoryText(sender)
            client.appendContactTurn(sender, sender, text)

            val reply = client.askKronos(
                message = text,
                channel = "whatsapp",
                callerName = sender,
                extraContext = historyCtx
            )
            client.appendContactTurn(sender, "Krushna", reply)

            try {
                val intent = Intent()
                val bundle = Bundle()
                bundle.putCharSequence(remoteInput.resultKey, reply)
                RemoteInput.addResultsToIntent(arrayOf(remoteInput), intent, bundle)
                replyAction.actionIntent.send(applicationContext, 0, intent)
            } catch (_: Exception) {
                // PendingIntent cancelled/expired
            }
        }
    }
}
