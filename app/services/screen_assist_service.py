"""On-demand Screen Reader & Reply Drafter service for KRONOS (Laptop / Windows)."""

from __future__ import annotations

import asyncio
import base64
import io
import os
import re
from typing import Optional

import httpx
from loguru import logger

from app.core.config import settings

_SCREEN_PATTERNS = (
    r"\bscreen\b",
    r"\bdisplay\b",
    r"\bwhat(?:'s| is) on my\b",
    r"\bwhat am i looking at\b",
    r"\bread (?:this|the|my) (?:screen|chat|page|message)\b",
    r"\bcheck (?:this|the|my) (?:screen|chat|page)\b",
    r"\blook at (?:this|the|my) screen\b",
    r"\bexplain (?:this|the) screen\b",
    r"\b(?:suggest|draft|give|write) (?:a |me )?(?:good )?(?:reply|replies|response|message)\b",
    r"\bwhat (?:should|can|do) i reply\b",
    r"\bwhat to reply\b",
    r"\bkya reply\b",
    r"\breply (?:karu|bata|batao|likh|likho|de|do|suggest|draft)\b",
    r"\bkya (?:bolu|likhu|bheju)\b",
    r"\bmid[- ]?convo\b",
    r"स्क्रीन",
    r"रिप्लाई",
    r"सजेस्ट",
    r"जवाब",
)

_REPLY_DRAFT_PATTERNS = (
    r"\breply\b",
    r"\breplies\b",
    r"\bresponse\b",
    r"\bdraft\b",
    r"\bsuggest\b",
    r"\bconvo\b",
    r"\bconversation\b",
    r"\bchat\b",
    r"\bbolu\b",
    r"\blikhu\b",
    r"\bbheju\b",
    r"\bkaru\b",
    r"रिप्लाई",
    r"सजेस्ट",
    r"जवाब",
)

_GEMINI_VISION_MODELS = (
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
)


def is_screen_intent(message: str) -> bool:
    """Return True when the user is asking KRONOS to read the screen or draft a reply."""
    text = (message or "").strip().lower()
    if not text:
        return False
    # Avoid hijacking explicit app/window launch commands like "open full screen"
    if re.search(r"\b(?:full\s*screen|split\s*screen|screen\s*saver|screen\s*shot)\b", text):
        return False
    return any(re.search(pat, text) for pat in _SCREEN_PATTERNS)


def _is_reply_draft_intent(message: str) -> bool:
    """Return True when the user specifically wants reply suggestions for a visible chat."""
    text = (message or "").strip().lower()
    return any(re.search(pat, text) for pat in _REPLY_DRAFT_PATTERNS)


def _capture_screen_b64_sync() -> Optional[str]:
    """Capture the primary monitor as a resized JPEG base64 string."""
    try:
        from PIL import ImageGrab
    except ImportError:
        logger.warning("Pillow ImageGrab not available for screen capture.")
        return None

    try:
        img = ImageGrab.grab()
        if img.mode != "RGB":
            img = img.convert("RGB")
        max_dim = 1280
        if max(img.size) > max_dim:
            img.thumbnail((max_dim, max_dim))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=75, optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as exc:
        logger.warning(f"Screen capture failed: {exc}")
        return None


async def _analyze_screen_with_gemini(
    image_b64: str,
    user_message: str,
    is_reply_draft: bool,
) -> Optional[str]:
    """Send the captured screenshot and prompt to Gemini Vision REST API."""
    api_key = (getattr(settings, "GEMINI_API_KEY", None) or os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        return "Screen captured, sir, but `GEMINI_API_KEY` is not configured so I cannot analyze the image."

    if is_reply_draft:
        prompt = (
            "You are KRONOS, Krushna's personal AI assistant (Jarvis-like, concise, helpful).\n"
            "Look at the conversation/chat visible on the user's screen.\n"
            "1. Briefly summarize in 1 short line who/what the conversation is about.\n"
            "2. Draft exactly 3 natural, ready-to-send 1st-person reply options that sound like Krushna himself "
            "(matching the language/tone of the chat—e.g. English, Hinglish, or Hindi):\n"
            "   1) Casual / Friendly\n"
            "   2) Direct / Clear\n"
            "   3) Polite / Thoughtful\n"
            "3. Ask which option Krushna wants to use or tweak.\n"
            f"User request: {user_message}"
        )
    else:
        prompt = (
            "You are KRONOS, Krushna's personal AI assistant (Jarvis-like, concise, helpful).\n"
            "Read what is currently visible on the user's screen and answer their request accurately and concisely.\n"
            f"User request: {user_message}"
        )

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {"inline_data": {"mime_type": "image/jpeg", "data": image_b64}},
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": 500,
        },
    }

    async with httpx.AsyncClient(timeout=25.0) as client:
        for model in _GEMINI_VISION_MODELS:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                resp = await client.post(url, params={"key": api_key}, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    candidates = data.get("candidates") or []
                    if candidates:
                        parts = (candidates[0].get("content") or {}).get("parts") or []
                        text = "".join(p.get("text", "") for p in parts).strip()
                        if text:
                            return text
                logger.warning(f"Gemini Vision ({model}) returned HTTP {resp.status_code}: {resp.text[:200]}")
            except Exception as exc:
                logger.warning(f"Gemini Vision ({model}) request error: {exc}")

    return None


async def try_handle_screen_command(user_message: str) -> Optional[str]:
    """Capture the screen and respond if the user asked for screen reading or reply drafting."""
    if not is_screen_intent(user_message):
        return None

    image_b64 = await asyncio.to_thread(_capture_screen_b64_sync)
    if not image_b64:
        return (
            "I tried to read your screen, sir, but screen capture is unavailable in this environment. "
            "If you're on a headless session, please share or paste the chat text instead."
        )

    is_reply_draft = _is_reply_draft_intent(user_message)
    result = await _analyze_screen_with_gemini(image_b64, user_message, is_reply_draft)
    if result:
        return result

    return "I captured your screen, sir, but could not analyze it right now due to a temporary AI service error."
