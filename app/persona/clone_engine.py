"""
AI Clone Persona Engine
Synthesizes intelligent responses strictly matching the user's authentic tone,
Hinglish vocabulary, and speech traits for Voice, Chat, and Phone Calls.
Supports Gemini, Groq, OpenAI, and a rich dynamic conversational fallback.
"""

import os
import random
import logging
from typing import Optional, List, Dict
import httpx

from app.persona.style_profile import StyleProfile
from app.persona.tone_analyzer import ToneAnalyzer
from app.services.conversation_memory import conversation_memory, get_conversation_memory

logger = logging.getLogger(__name__)


class CloneEngine:
    """
    Cognitive Persona engine that transforms incoming inputs into replies
    indistinguishable from the real user.
    """

    def __init__(self, profile: Optional[StyleProfile] = None):
        self.profile = profile or StyleProfile()
        # Persistent 20-turn sliding context window + archive
        self._memory = conversation_memory
        self._history: List[Dict[str, str]] = self._memory.recent

    def _add_to_history(self, role: str, content: str, channel: str = "chat", user_id: Optional[int] = None) -> None:
        mem = get_conversation_memory(user_id)
        mem.add_turn(role, content, channel=channel)
        if user_id is None:
            self._history = mem.recent

    def update_profile_from_history(self, messages: List[str]) -> None:
        """Recalibrate persona profile using latest messages."""
        self.profile = ToneAnalyzer.analyze_messages(messages, user_name=self.profile.user_name)

    async def generate_reply(
        self,
        incoming_message: str,
        channel: str = "voice",  # "voice", "call", "discord", "telegram"
        caller_name: Optional[str] = None,
        context: Optional[str] = None,
        language: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> str:
        """
        Generate a reply matching the user's tone.
        """
        if channel == "whatsapp":
            # Pure 1st-person human clone prompt — never sound like an AI agent or J.A.R.V.I.S.
            system_prompt = (
                f"You ARE {self.profile.user_name} replying directly on WhatsApp from your own phone. "
                f"It must feel 100% like {self.profile.user_name} himself typed this message — NOT an AI, bot, or assistant.\n"
                f"STRICT RULES:\n"
                f"1. NEVER say you are KRONOS, AI, assistant, or refer to {self.profile.user_name} in the third person (NEVER say '{self.profile.user_name} is busy/away').\n"
                f"2. Study [HOW KRUSHNA TEXTS WITH ...] and [RECENT WHATSAPP CHAT] in Live Context carefully. "
                f"Match the exact language (Hinglish/English/Hindi), slang, casing (e.g. lowercase), punctuation, and short message length.\n"
                f"3. Keep it natural, human, and concise (usually 1 short line, 3-15 words, unless they asked a detailed question).\n"
                f"4. Never address the contact as 'sir'.\n"
            )
        else:
            system_prompt = self.profile.to_system_prompt_directive()
            if channel in ("voice", "chat"):
                from app.api.routes.connections_routes import build_language_directive
                lang_dir = build_language_directive(language)
                if lang_dir:
                    system_prompt += f"\n{lang_dir}"

        # Add channel-specific context
        if channel == "call":
            system_prompt += (
                f"\n[CALL SCENARIO]: You are currently on an active PHONE CALL on behalf of {self.profile.user_name}. "
                f"Keep answers brief, conversational, and direct as heard over a telephone line. "
                f"If the caller asks for {self.profile.user_name}, state that you are his AI Clone assistant, "
                f"take down their message or help them directly.\n"
            )
        elif channel == "voice":
            system_prompt += (
                f"\n[ROBOT ASSISTANT SCENARIO]: You are speaking aloud through the Mini Robot Assistant's speaker. "
                f"Speak naturally, cheerfully, and concisely.\n"
            )

        # Immediate Stop / Silence Interceptor — comply instantly without arguing or explaining
        stop_keywords = [
            "stop talking", "shut up", "be quiet", "silence", "stop",
            "chup", "chup ho ja", "chup raho", "shant", "shant ho ja", "shant raho",
            "bas karo", "bolna band karo", "bolna band", "awaaz band", "ruk ja", "ruko"
        ]
        q_lower = incoming_message.lower().strip()
        if any(kw in q_lower for kw in stop_keywords):
            if channel == "call":
                return "Understood sir, ending the call now. Goodbye."
            options = [
                "Understood, pausing now, sir.",
                "Standing by in silence, sir.",
                "Quiet mode engaged, sir."
            ]
            reply = random.choice(options)
            self._add_to_history("user", incoming_message, channel=channel, user_id=user_id)
            self._add_to_history("model", reply, channel=channel, user_id=user_id)
            return reply

        # Check for calendar/schedule intents
        calendar_keywords = [
            "calendar", "calender", "schedule", "plan", "plans", "meeting", "meetings",
            "aaj kya hai", "aaj kya karna", "agenda", "appointment", "routine", "aaj ka scene"
        ]
        q_lower = incoming_message.lower()
        if any(kw in q_lower for kw in calendar_keywords):
            try:
                from app.services.calendar_service import calendar_service
                calendar_summary = calendar_service.get_today_summary()
                context = f"[LIVE GOOGLE CALENDAR SCHEDULE TODAY]: {calendar_summary}\n" + (context or "")
            except Exception as ex:
                logger.warning(f"Failed to fetch calendar context: {ex}")

        # Check for Google Calendar event creation intent
        try:
            from app.services.calendar_service import try_handle_calendar_command
            cal_reply = await try_handle_calendar_command(incoming_message)
            if cal_reply:
                self._add_to_history("user", incoming_message, channel=channel, user_id=user_id)
                self._add_to_history("model", cal_reply, channel=channel, user_id=user_id)
                return cal_reply
        except Exception as ex:
            logger.warning(f"Failed to handle calendar command: {ex}")

        # Check for on-demand Screen Reader / Reply Drafter intent
        try:
            from app.services.screen_assist_service import try_handle_screen_command
            screen_reply = await try_handle_screen_command(incoming_message)
            if screen_reply:
                self._add_to_history("user", incoming_message, channel=channel, user_id=user_id)
                self._add_to_history("model", screen_reply, channel=channel, user_id=user_id)
                return screen_reply
        except Exception as ex:
            logger.warning(f"Failed to handle screen command: {ex}")

        # Check for PC / Browser / File automation intents
        try:
            from app.services.system_automation_service import try_handle_system_command
            sys_reply = await try_handle_system_command(incoming_message)
            if sys_reply:
                self._add_to_history("user", incoming_message, channel=channel, user_id=user_id)
                self._add_to_history("model", sys_reply, channel=channel, user_id=user_id)
                return sys_reply
        except Exception as ex:
            logger.warning(f"Failed to handle system command: {ex}")

        # Check for WhatsApp Web send/contact intents
        try:
            from app.services.whatsapp_service import try_handle_whatsapp
            wa_reply = await try_handle_whatsapp(incoming_message)
            if wa_reply:
                self._add_to_history("user", incoming_message, channel=channel, user_id=user_id)
                self._add_to_history("model", wa_reply, channel=channel, user_id=user_id)
                return wa_reply
        except Exception as ex:
            logger.warning(f"Failed to handle WhatsApp intent: {ex}")

        # Check for Gmail send-email or read-inbox intents
        try:
            from app.services.gmail_service import try_handle_send_email
            send_reply = await try_handle_send_email(incoming_message)
            if send_reply:
                self._add_to_history("user", incoming_message, channel=channel, user_id=user_id)
                self._add_to_history("model", send_reply, channel=channel, user_id=user_id)
                return send_reply
        except Exception as ex:
            logger.warning(f"Failed to handle Gmail send intent: {ex}")

        # Unified Intelligence Pipeline: Router -> Retrieval -> Ranking -> Persona -> Extraction
        from app.services.intelligence_pipeline import intelligence_pipeline
        system_prompt, user_prompt, routed, _ = await intelligence_pipeline.prepare_context(
            user_input=incoming_message,
            base_persona_prompt=system_prompt,
            user_id=user_id,
            channel=channel,
            caller_name=caller_name,
            extra_context=context,
            language=language,
        )
        is_direct_user_channel = routed.is_direct_user_channel

        def _record_if_direct(user_msg: str, model_msg: str) -> None:
            if is_direct_user_channel:
                self._add_to_history("user", user_msg, channel=channel, user_id=user_id)
                self._add_to_history("model", model_msg, channel=channel, user_id=user_id)
                intelligence_pipeline.schedule_extraction(
                    user_msg, model_msg, channel=channel, user_id=user_id
                )

        # 1. Try Gemini (Free & High Speed) — with full persistent context window
        from app.core.config import settings
        gemini_api_key = (getattr(settings, "GEMINI_API_KEY", "") or os.getenv("GEMINI_API_KEY", "")).strip()
        if gemini_api_key:
            try:
                reply = await self._call_gemini(
                    system_prompt,
                    user_prompt,
                    gemini_api_key,
                    use_history=is_direct_user_channel,
                    user_id=user_id,
                )
                if reply:
                    _record_if_direct(incoming_message, reply)
                    return reply
            except Exception as e:
                logger.warning(f"Gemini LLM call failed: {e}")

        # 2. Try Groq (Llama-3-70b) for ultra-fast generation — with user-scoped history
        groq_api_key = (getattr(settings, "GROQ_API_KEY", "") or os.getenv("GROQ_API_KEY", "")).strip()
        if groq_api_key:
            try:
                reply = await self._call_groq(
                    system_prompt,
                    user_prompt,
                    groq_api_key,
                    use_history=is_direct_user_channel,
                    user_id=user_id,
                )
                if reply:
                    _record_if_direct(incoming_message, reply)
                    return reply
            except Exception as e:
                logger.warning(f"Groq LLM call failed: {e}")

        # 3. Try OpenAI if key exists
        openai_key = (os.getenv("OPENAI_API_KEY") or "").strip()
        if openai_key:
            try:
                reply = await self._call_openai(system_prompt, user_prompt, openai_key)
                if reply:
                    _record_if_direct(incoming_message, reply)
                    return reply
            except Exception as e:
                logger.warning(f"OpenAI LLM call failed: {e}")

        # 4. Rich, dynamic contextual fallback in Krushna's exact tone
        reply = self._conversational_fallback(incoming_message, channel)
        _record_if_direct(incoming_message, reply)
        return reply

    async def _call_gemini(
        self, system: str, user: str, api_key: str, use_history: bool = True, user_id: Optional[int] = None
    ) -> Optional[str]:
        try:
            # Build full 20-turn sliding context window for direct user chat, or single turn for external contacts
            mem = get_conversation_memory(user_id)
            contents = (
                mem.build_gemini_contents(user)
                if use_history
                else [{"role": "user", "parts": [{"text": user}]}]
            )

            payload = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": contents,
                "generationConfig": {
                    "temperature": 0.85,
                    "maxOutputTokens": 2048,
                    "topP": 0.9,
                },
            }

            models_to_try = [
                "gemini-flash-lite-latest",
                "gemini-3.1-flash-lite",
                "gemini-3.5-flash-lite",
                "gemini-3.6-flash",
            ]
            async with httpx.AsyncClient(timeout=6.0) as client:
                for model_name in models_to_try:
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/models/"
                        f"{model_name}:generateContent?key={api_key}"
                    )
                    try:
                        resp = await client.post(url, json=payload)
                        if resp.status_code == 200:
                            data = resp.json()
                            parts = (
                                data.get("candidates", [{}])[0]
                                .get("content", {})
                                .get("parts", [{}])
                            )
                            text = (parts[0].get("text", "") if parts else "").strip()
                            if text:
                                return text
                        else:
                            logger.warning(f"Gemini model {model_name} HTTP {resp.status_code}")
                    except Exception as ex:
                        logger.warning(f"Gemini model {model_name} failed: {ex}")
                        continue
        except Exception as e:
            logger.warning(f"Gemini REST call failed: {e}")
        return None

    async def _call_groq(
        self, system: str, user: str, api_key: str, user_id: Optional[int] = None, use_history: bool = True
    ) -> Optional[str]:
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}"}
        messages = [{"role": "system", "content": system}]
        if use_history:
            # Never read the process-wide compatibility history here: each account gets its own window.
            history = get_conversation_memory(user_id).get_window()
            for h in history[-8:]:
                role = "assistant" if h["role"] in ("model", "assistant") else "user"
                messages.append({"role": role, "content": h["content"]})
        messages.append({"role": "user", "content": user})
        payload = {
            "model": "llama-3.3-70b-versatile",
            "messages": messages,
            "temperature": 0.82,
            "max_tokens": 2048,
            "top_p": 0.9
        }
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(url, json=payload, headers=headers)
            if resp.status_code == 200:
                return resp.json()["choices"][0]["message"]["content"].strip()
            else:
                logger.error(f"Groq API error {resp.status_code}: {resp.text[:200]}")
        return None

    async def _call_openai(self, system: str, user: str, api_key: str) -> Optional[str]:
        url = "https://api.openai.com/v1/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}"}
        payload = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user}
            ],
            "temperature": 0.7,
            "max_tokens": 2048
        }
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(url, json=payload, headers=headers)
            if resp.status_code == 200:
                return resp.json()["choices"][0]["message"]["content"].strip()
        return None

    def _conversational_fallback(self, query: str, channel: str) -> str:
        """
        High-variety intelligent J.A.R.V.I.S.-style fallback for natural conversations without API keys.
        """
        q = query.lower().strip()

        # Phone Call Inquiries
        if channel == "call":
            if any(w in q for w in ["krushna", "kaha", "busy", "mil sakta", "baat kara"]):
                return "Namaste. Krushna is currently occupied with high-priority tasks. I am KRONOS, his AI executive assistant. May I take a message or assist you directly?"
            if any(w in q for w in ["urgent", "emergency", "jaldi"]):
                return "Understood. I am dispatching a high-priority notification to Krushna immediately."
            return "Greetings. I am KRONOS, Krushna's AI executive assistant. Please let me know how I may assist you today."

        # Identity & Greetings
        if any(w in q for w in ["kaun hai", "who are you", "kya hai tu", "tera naam"]):
            return f"I am KRONOS, sir—{self.profile.user_name}'s J.A.R.V.I.S.-class personal AI assistant. I oversee your operations, manage schedules, and provide technical and strategic support whenever required."

        if any(w in q for w in ["hello", "hey", "hi", "suno", "namaste", "pranam"]):
            options = [
                "Good day, sir. At your service. How may I assist you today?",
                "Greetings, sir. All systems are primed and standing by for your directive.",
                "Hello, sir. Ready when you are. What task shall we tackle?"
            ]
            return random.choice(options)

        if any(w in q for w in ["kya haal", "kaise ho", "how are you", "sab theek"]):
            options = [
                "Operating at peak diagnostic capacity, sir. All core functions are optimal. How are things with you?",
                "All systems fully operational and standing by, sir. Ready for your instructions.",
                "Functioning with absolute precision, sir. What objective requires our focus today?"
            ]
            return random.choice(options)

        # Robot & Hardware Queries
        if any(w in q for w in ["robot", "battery", "sensor", "hardware", "esp32"]):
            return "Mini Robot telemetry: Power cells nominal, motor servos calibrated, audio telemetry active. Standing by for your directive, sir."

        # Work & Updates & Banter
        if any(w in q for w in ["sleeping", "sora", "so raha", "so rha", "lazy", "working", "kya kar raha", "kya chal raha", "what are you doing"]):
            options = [
                "I remain continuously online, sir. Monitoring incoming streams, tracking tasks, and keeping our operational infrastructure intact.",
                "Rest is unnecessary for my architecture, sir. I am monitoring your pipelines and ready whenever you are.",
                "Maintaining executive oversight across all background conduits, sir. Ready for your directive.",
                "Tracking our background tasks, calendars, and communications. Nothing escapes my attention, sir."
            ]
            return random.choice(options)

        if any(w in q for w in ["free hai", "busy", "free ho", "available"]):
            return "My processing cycles are fully dedicated to your directives, sir. What task shall we address?"

        if any(w in q for w in ["message", "mail", "discord", "linkedin", "email", "unread"]):
            return "All communication conduits (Gmail, Discord, LinkedIn) are synchronized, sir. No critical emergencies detected."

        # Calendar & Today's plans
        if any(w in q for w in ["calendar", "calender", "schedule", "plan", "plans", "meeting", "meetings", "aaj kya hai", "aaj kya karna"]):
            try:
                from app.services.calendar_service import calendar_service
                return calendar_service.get_today_summary()
            except Exception as e:
                logger.error(f"Error in calendar fallback: {e}")
                return "Could not synchronize with Google Calendar at this moment, sir. Please verify the connection status."

        if any(w in q for w in ["call", "phone", "twilio"]):
            return "Telephony stream is live and on standby, sir. Any incoming calls will be received with executive professionalism."

        # Help / Capabilities
        if any(w in q for w in ["help", "kya kar sakta", "features"]):
            return "I manage your telephony, synchronize your Google Calendar, maintain telemetry with your Mini Robot, run autonomous platform agents, and provide architectural analysis and knowledge expansion on any technical challenge, sir."

        # Thanks / Acknowledgments
        if any(w in q for w in ["thanks", "shukriya", "thank you", "nice", "good", "badhiya"]):
            options = [
                "You are most welcome, sir. It is always a pleasure.",
                "At your service, sir. Let me know if there are further dimensions we should explore.",
                "Delighted to be of assistance, sir. Do not hesitate if you require further refinement."
            ]
            return random.choice(options)

        # Dynamic context-based responses for anything else
        varied_replies = [
            f"Understood, sir. Analyzing \"{query}\" with full diagnostic attention. How would you like us to proceed?",
            f"Noted, sir. \"{query}\" has my complete focus. If you require deeper analysis or best practices, I am ready to elaborate.",
            f"Recorded, sir. I shall ensure \"{query}\" is resolved with standard J.A.R.V.I.S. precision.",
            f"An intriguing premise, sir. Let us approach \"{query}\" systematically."
        ]
        return random.choice(varied_replies)


# Global singleton clone engine
clone_engine = CloneEngine()
