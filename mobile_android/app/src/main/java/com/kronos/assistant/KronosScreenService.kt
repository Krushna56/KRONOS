package com.kronos.assistant

import android.accessibilityservice.AccessibilityService
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo

class KronosScreenService : AccessibilityService() {

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        val pkg = event?.packageName?.toString() ?: return
        // Ignore KRONOS itself & SystemUI so switching to KRONOS preserves the last chat/app screen
        if (pkg == packageName || pkg == "com.android.systemui") return

        val root = rootInActiveWindow ?: return
        val lines = LinkedHashSet<String>()
        collectVisibleText(root, lines, maxLines = 80)

        val joined = lines.joinToString("\n").take(2500).trim()
        if (joined.length >= 10) {
            lastScreenPackage = pkg
            lastScreenText = joined
            lastCapturedAtMs = System.currentTimeMillis()
        }
    }

    override fun onInterrupt() {
        // No-op
    }

    private fun collectVisibleText(
        node: AccessibilityNodeInfo?,
        out: LinkedHashSet<String>,
        maxLines: Int
    ) {
        if (node == null || out.size >= maxLines) return
        val text = node.text?.toString()?.trim()
        if (!text.isNullOrEmpty() && text.length > 1) {
            out.add(text)
        }
        for (i in 0 until node.childCount) {
            if (out.size >= maxLines) break
            collectVisibleText(node.getChild(i), out, maxLines)
        }
    }

    companion object {
        @Volatile
        var lastScreenPackage: String = ""
        @Volatile
        var lastScreenText: String = ""
        @Volatile
        var lastCapturedAtMs: Long = 0L

        private val screenRegex = Regex(
            "(screen|display|what(?:'s| is) on my|what am i looking at|read (?:this|the|my) (?:screen|chat|page|message)|" +
                "check (?:this|the|my) (?:screen|chat|page)|look at (?:this|the|my) screen|explain (?:this|the) screen|" +
                "(?:suggest|draft|give|write) (?:a |me )?(?:good )?(?:reply|replies|response|message)|" +
                "what (?:should|can|do) i reply|what to reply|kya reply|reply (?:karu|bata|batao|likh|likho|de|do|suggest|draft)|" +
                "kya (?:bolu|likhu|bheju)|mid[- ]?convo|स्क्रीन|रिप्लाई|सजेस्ट|जवाब)",
            RegexOption.IGNORE_CASE
        )

        private val replyDraftRegex = Regex(
            "(reply|replies|response|draft|suggest|convo|conversation|chat|bolu|likhu|bheju|karu|रिप्लाई|सजेस्ट|जवाब)",
            RegexOption.IGNORE_CASE
        )

        fun isScreenIntent(message: String): Boolean {
            val text = message.trim()
            if (text.isEmpty()) return false
            if (Regex("(full\\s*screen|split\\s*screen|screen\\s*saver)", RegexOption.IGNORE_CASE).containsMatchIn(text)) {
                return false
            }
            return screenRegex.containsMatchIn(text)
        }

        fun hasCapturedScreen(): Boolean = lastScreenText.isNotBlank()

        fun buildScreenPrompt(userMessage: String): String {
            val ageSec = if (lastCapturedAtMs > 0L) (System.currentTimeMillis() - lastCapturedAtMs) / 1000L else 0L
            val isReplyDraft = replyDraftRegex.containsMatchIn(userMessage)
            val instruction = if (isReplyDraft) {
                "Read the visible chat/screen context below. Briefly summarize who/what the conversation is about in 1 line, " +
                    "then draft 3 natural, ready-to-send 1st-person reply options matching Krushna's tone & chat language " +
                    "(1. Casual/Friendly, 2. Direct/Clear, 3. Polite/Thoughtful), and ask which one he wants to use."
            } else {
                "Read the visible screen context below and answer Krushna's question concisely as KRONOS (Jarvis-like)."
            }

            return """
                |$instruction
                |
                |[VISIBLE SCREEN CONTEXT — App: $lastScreenPackage, Captured ${ageSec}s ago]
                |$lastScreenText
                |
                |[USER REQUEST]
                |$userMessage
            """.trimMargin()
        }
    }
}
