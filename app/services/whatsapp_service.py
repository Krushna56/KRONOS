"""
Personal WhatsApp Web Service
Sends WhatsApp messages via the user's logged-in Chrome WhatsApp Web session
(using pywhatkit, no Meta Business API required) and manages a local contact book.
"""

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Dict, Optional

import httpx

from app.core.config import settings
from app.core.logger import logger

CONTACTS_PATH = Path(__file__).resolve().parents[2] / "data" / "whatsapp_contacts.json"

WHATSAPP_KEYWORDS = ("whatsapp", "whats app", "watsapp", "wp ")
SEND_KEYWORDS = ("send", "bhejo", "bhej", "bhejdo", "bhej do", "message", "msg", "text")


def _load_contacts() -> Dict[str, str]:
    if not CONTACTS_PATH.exists():
        return {}
    try:
        return json.loads(CONTACTS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_contacts(contacts: Dict[str, str]) -> None:
    CONTACTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONTACTS_PATH.write_text(json.dumps(contacts, ensure_ascii=False, indent=2), encoding="utf-8")


def normalize_phone(raw: str) -> Optional[str]:
    """Normalize phone number to E.164 (auto-prefixes +91 for 10-digit Indian numbers)."""
    cleaned = re.sub(r"[\s\-()]+", "", (raw or "").strip())
    if re.fullmatch(r"\d{10}", cleaned):
        return f"+91{cleaned}"
    if re.fullmatch(r"\+\d{10,15}", cleaned):
        return cleaned
    if re.fullmatch(r"91\d{10}", cleaned):
        return f"+{cleaned}"
    return None


def list_contacts() -> Dict[str, str]:
    return _load_contacts()


def save_contact(name: str, phone: str) -> Dict[str, str]:
    norm = normalize_phone(phone)
    if not norm:
        raise ValueError(f"Invalid phone number '{phone}'. Use E.164 format like +919876543210.")
    contacts = _load_contacts()
    contacts[name.strip().lower()] = norm
    _save_contacts(contacts)
    return {"name": name.strip(), "phone": norm}


def is_whatsapp_intent(message: str) -> bool:
    """Return True when the user is asking to send a WhatsApp message or save a contact."""
    q = (message or "").lower()
    has_wa = any(k in q for k in WHATSAPP_KEYWORDS)
    has_action = any(k in q for k in SEND_KEYWORDS) or ("save" in q and "contact" in q)
    return has_wa and has_action


def _send_via_whatsapp_web_sync(phone: str, text: str) -> Dict[str, str]:
    """Send message using Chrome WhatsApp Web via pywhatkit."""
    import pywhatkit
    pywhatkit.sendwhatmsg_instantly(
        phone_no=phone,
        message=text,
        wait_time=12,
        tab_close=True,
        close_time=3,
    )
    return {"status": "sent", "transport": "WhatsApp Web (Chrome)", "to": phone, "message": text}


async def send_whatsapp_message(to_phone: str, message: str) -> Dict[str, str]:
    """Validate/normalize phone number (or contact name) and send via WhatsApp Web."""
    contacts = _load_contacts()
    resolved = contacts.get(to_phone.strip().lower()) or normalize_phone(to_phone)
    if not resolved:
        raise ValueError(
            f"Invalid recipient '{to_phone}'. Provide a phone number (+919876543210) "
            "or a saved WhatsApp contact name."
        )

    res = await asyncio.to_thread(_send_via_whatsapp_web_sync, resolved, message.strip())
    logger.info(f"[WhatsAppService] Sent to {resolved}: {message[:60]}")
    return res


async def _compose_whatsapp_text(user_message: str, recipient: str) -> str:
    """Use Gemini REST to extract/polish the clean WhatsApp message body."""
    gemini_key = (getattr(settings, "GEMINI_API_KEY", "") or os.getenv("GEMINI_API_KEY", "")).strip()
    if not gemini_key:
        return user_message

    prompt = (
        f"Extract ONLY the exact WhatsApp message text to send to {recipient} from this instruction. "
        f"Keep it natural, concise, and polite. Return ONLY the message text with no quotes or explanation.\n\n"
        f"Instruction: {user_message}"
    )
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-flash-lite-latest:generateContent?key={gemini_key}"
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 256},
    }
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code == 200:
                parts = (
                    resp.json().get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])
                )
                text = (parts[0].get("text", "") if parts else "").strip()
                if text:
                    return text
    except Exception as e:
        logger.warning(f"[WhatsAppService] Gemini compose fallback: {e}")

    return user_message


async def try_handle_whatsapp(user_message: str) -> Optional[str]:
    """Handle WhatsApp send or save-contact commands from chat/voice."""
    if not is_whatsapp_intent(user_message):
        return None

    msg = (user_message or "").strip()
    q_lower = msg.lower()

    # 1. Handle "save whatsapp contact <name> <phone>"
    save_match = re.search(
        r"save\s+(?:whatsapp\s+)?contact\s+([A-Za-z0-9_]+)\s+(\+?\d[\d\s\-]{8,16})",
        msg,
        re.IGNORECASE,
    )
    if save_match:
        name, raw_phone = save_match.group(1), save_match.group(2)
        try:
            saved = save_contact(name, raw_phone)
            return f"Saved WhatsApp contact, sir: **{saved['name']}** → `{saved['phone']}`."
        except ValueError as ve:
            return f"❌ Could not save contact, sir: {ve}"

    # 2. Extract phone number or saved contact name
    phone_match = re.search(r"(\+?\d[\d\s\-]{8,16}\d)", msg)
    recipient = None
    if phone_match:
        recipient = normalize_phone(phone_match.group(1))
    else:
        contacts = _load_contacts()
        for cname, cphone in contacts.items():
            if re.search(rf"\b{re.escape(cname)}\b", q_lower):
                recipient = cphone
                break

    if not recipient:
        return (
            "Certainly, sir. Please include the recipient's phone number (e.g. `+919876543210`) "
            "or save them as a contact first (`save whatsapp contact Rahul +919876543210`)."
        )

    body = await _compose_whatsapp_text(msg, recipient)
    try:
        res = await send_whatsapp_message(recipient, body)
        return (
            f"Done, sir. Dispatched via {res['transport']}.\n"
            f"- **To:** {res['to']}\n"
            f"- **Message:** {res['message']}"
        )
    except Exception as e:
        logger.error(f"[WhatsAppService] Failed to send WhatsApp message: {e}")
        return (
            f"❌ Failed to send WhatsApp message to `{recipient}`, sir: {e}. "
            "Make sure Chrome is logged in to https://web.whatsapp.com."
        )
