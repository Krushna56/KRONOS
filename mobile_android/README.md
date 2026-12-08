# KRONOS Android Companion App (`mobile_android`)

A standalone Android Kotlin app so KRONOS keeps running on your phone **24/7 even when your laptop is shut down**:

## Features
1. **24/7 WhatsApp Auto-Reply (`KronosNotificationService`)**
   - Uses Android's native `NotificationListenerService` + `RemoteInput` to reply directly to incoming WhatsApp DMs (skips group chats).
   - Stores per-contact chat history on your phone so replies understand previous context.
2. **Works With or Without Laptop**
   - If your KRONOS Server URL (ngrok) is online, it routes through your laptop server.
   - If your laptop is **OFF**, it automatically calls **Gemini REST API** directly from your phone using your `Gemini API Key`!
3. **Voice + Phone App Launcher (`MainActivity`)**
   - Say or type `"open youtube lofi"`, `"open chrome"`, `"open whatsapp"`, `"open gmail"` to launch apps directly on your phone.

## How to Build & Install APK on Your Phone
1. Open **Android Studio** → **Open** → select this `mobile_android/` folder.
2. Wait for Gradle Sync to finish, then connect your Android phone via USB (with USB Debugging ON) and click **Run ▶** (or **Build → Build Bundle(s) / APK(s) → Build APK(s)**).
3. On your phone:
   - Open **KRONOS** app → tap **Grant Notification Access** → enable **KRONOS WhatsApp Auto-Reply**.
   - Enter your **Gemini API Key** (and optional ngrok Server URL) → tap **Save Config**.
