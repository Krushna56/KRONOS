"""
Personal WhatsApp Web Service (Playwright Persistent Session)
- Reliable verified sending via real DOM interaction (never blind Enter-key)
- 24/7 background auto-reply watcher for unread DMs when Krushna is away
- Local contact book in data/whatsapp_contacts.json
"""

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Dict, Optional, Set
from urllib.parse import quote

import httpx

from app.core.config import settings
from app.core.logger import logger

CONTACTS_PATH = Path(__file__).resolve().parents[2] / "data" / "whatsapp_contacts.json"
SESSION_DIR = Path(__file__).resolve().parents[2] / "data" / "whatsapp_session"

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
    """Return True when the user is asking to send a WhatsApp message, save contact, or toggle auto-reply."""
    q = (message or "").lower()
    has_wa = any(k in q for k in WHATSAPP_KEYWORDS)
    has_action = (
        any(k in q for k in SEND_KEYWORDS)
        or ("save" in q and "contact" in q)
        or "auto reply" in q
        or "auto-reply" in q
        or "autoreply" in q
    )
    return has_wa and has_action


class WhatsAppWebManager:
    """Manages a persistent Playwright WhatsApp Web session for verified send & auto-reply."""

    def __init__(self):
        self._playwright = None
        self._context = None
        self._page = None
        self._lock = asyncio.Lock()
        self._auto_reply_task: Optional[asyncio.Task] = None
        self.auto_reply_enabled: bool = False
        self._replied_keys: Set[str] = set()

    async def _ensure_page(self, headless: bool = True):
        """Launch or reuse persistent Chromium context on WhatsApp Web."""
        if self._page and not self._page.is_closed():
            return self._page

        from playwright.async_api import async_playwright

        SESSION_DIR.mkdir(parents=True, exist_ok=True)
        if self._playwright is None:
            self._playwright = await async_playwright().start()

        self._context = await self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(SESSION_DIR),
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
        )
        self._page = self._context.pages[0] if self._context.pages else await self._context.new_page()
        await self._page.goto("https://web.whatsapp.com", wait_until="domcontentloaded", timeout=30000)
        return self._page

    async def is_logged_in(self) -> bool:
        """Check whether WhatsApp Web chat list (#pane-side) is active."""
        if not self._page or self._page.is_closed():
            return False
        try:
            pane = await self._page.query_selector("#pane-side")
            return pane is not None
        except Exception:
            return False

    async def open_for_login(self) -> Dict[str, str]:
        """Open visible Chrome/Chromium window so user can scan WhatsApp Web QR code once."""
        async with self._lock:
            # Close headless instance if open so we can reopen visible
            await self.close_browser()
            page = await self._ensure_page(headless=False)
            try:
                await page.wait_for_selector("#pane-side", timeout=120000)
                logger.info("[WhatsAppWeb] Logged in successfully via QR scan.")
                return {"status": "logged_in", "message": "WhatsApp Web logged in and session saved."}
            except Exception:
                return {
                    "status": "waiting_qr",
                    "message": "WhatsApp Web window opened. Please scan the QR code with your phone.",
                }

    async def close_browser(self) -> None:
        if self._context:
            try:
                await self._context.close()
            except Exception:
                pass
            self._context = None
            self._page = None
        if self._playwright:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    async def send_verified(self, phone: str, text: str) -> Dict[str, str]:
        """Navigate to chat, click real Send button, and verify outgoing bubble appeared."""
        digits = re.sub(r"\D", "", phone)
        async with self._lock:
            page = await self._ensure_page(headless=True)

            # Verify logged in first (wait up to 15s for #pane-side)
            try:
                await page.wait_for_selector("#pane-side", timeout=15000)
            except Exception:
                raise RuntimeError(
                    "WhatsApp Web is not logged in yet. Visit /api/whatsapp/login (or say 'open whatsapp login') "
                    "and scan the QR code once."
                )

            target_url = f"https://web.whatsapp.com/send?phone={digits}&text={quote(text)}"
            await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)

            # Check for invalid phone popup OR message send button
            invalid_sel = "div[data-animate-modal-popup='true']"
            send_sel = "button[aria-label='Send'], span[data-icon='send']"

            for _ in range(25):
                if await page.query_selector(send_sel):
                    break
                popup = await page.query_selector(invalid_sel)
                if popup:
                    popup_text = (await popup.inner_text() or "").lower()
                    if "invalid" in popup_text or "not on whatsapp" in popup_text:
                        raise ValueError(f"Phone number {phone} is not registered on WhatsApp.")
                await asyncio.sleep(0.8)
            else:
                raise RuntimeError("WhatsApp chat input did not load in time. Check your internet or QR login.")

            # Count outgoing messages before clicking send
            before_count = len(await page.query_selector_all("div.message-out"))

            send_btn = await page.query_selector("button[aria-label='Send']")
            if send_btn:
                await send_btn.click()
            else:
                icon = await page.query_selector("span[data-icon='send']")
                if icon:
                    await icon.click()
                else:
                    await page.keyboard.press("Enter")

            # Verify outgoing message actually appeared in DOM
            for _ in range(10):
                await asyncio.sleep(0.5)
                after_count = len(await page.query_selector_all("div.message-out"))
                if after_count > before_count:
                    logger.info(f"[WhatsAppWeb] Verified sent to {phone}: {text[:60]}")
                    return {
                        "status": "sent",
                        "transport": "WhatsApp Web (Playwright Verified)",
                        "to": phone,
                        "message": text,
                    }

            raise RuntimeError("Clicked Send, but could not verify the message appeared in WhatsApp chat.")

    def start_auto_reply(self) -> Dict[str, str]:
        """Start background watcher that auto-replies to unread WhatsApp DMs."""
        self.auto_reply_enabled = True
        if self._auto_reply_task is None or self._auto_reply_task.done():
            self._auto_reply_task = asyncio.create_task(self._auto_reply_loop(), name="whatsapp_auto_reply")
        logger.info("[WhatsAppWeb] Auto-reply watcher enabled.")
        return {"status": "enabled", "message": "WhatsApp auto-reply watcher is now ACTIVE."}

    def stop_auto_reply(self) -> Dict[str, str]:
        self.auto_reply_enabled = False
        if self._auto_reply_task and not self._auto_reply_task.done():
            self._auto_reply_task.cancel()
        logger.info("[WhatsAppWeb] Auto-reply watcher disabled.")
        return {"status": "disabled", "message": "WhatsApp auto-reply watcher paused."}

    async def _auto_reply_loop(self) -> None:
        from app.persona.clone_engine import clone_engine

        while self.auto_reply_enabled:
            try:
                await self._process_unread_once(clone_engine)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"[WhatsAppWeb] Auto-reply poll error: {e}")
            await asyncio.sleep(10)

    async def _process_unread_once(self, clone_engine) -> None:
        async with self._lock:
            if not self._page or self._page.is_closed():
                if not SESSION_DIR.exists():
                    return
                await self._ensure_page(headless=True)

            if not await self.is_logged_in():
                return

            # Find unread badge rows inside #pane-side
            unread_badges = await self._page.query_selector_all(
                "#pane-side span[aria-label*='unread'], #pane-side span[data-testid='icon-unread-count']"
            )
            if not unread_badges:
                return

            for badge in unread_badges[:3]:
                try:
                    row = await badge.evaluate_handle(
                        "el => el.closest('div[role=\"listitem\"]') || el.closest('div._ak8l') || el.parentElement.parentElement.parentElement"
                    )
                    if not row:
                        continue
                    await row.click()
                    await asyncio.sleep(1.2)

                    # Get sender title from chat header
                    header_el = await self._page.query_selector("header span[title]")
                    sender_name = (await header_el.get_attribute("title")) if header_el else "WhatsApp Contact"

                    # Get latest incoming message bubble
                    in_msgs = await self._page.query_selector_all("div.message-in span.selectable-text")
                    if not in_msgs:
                        continue
                    last_text = (await in_msgs[-1].inner_text() or "").strip()
                    if not last_text:
                        continue

                    dedup_key = f"{sender_name}:{last_text}"
                    if dedup_key in self._replied_keys:
                        continue
                    self._replied_keys.add(dedup_key)
                    if len(self._replied_keys) > 300:
                        self._replied_keys.clear()

                    reply = await clone_engine.generate_reply(
                        incoming_message=last_text,
                        channel="whatsapp",
                        caller_name=sender_name,
                    )

                    # Type into active chat compose box and send
                    box = await self._page.query_selector("footer div[contenteditable='true']")
                    if box:
                        await box.click()
                        await self._page.keyboard.type(reply, delay=15)
                        await self._page.keyboard.press("Enter")
                        logger.info(f"[WhatsAppWeb] Auto-replied to {sender_name}: {reply[:60]}")
                        await asyncio.sleep(1.0)
                except Exception as ex:
                    logger.warning(f"[WhatsAppWeb] Failed handling unread chat: {ex}")


whatsapp_manager = WhatsAppWebManager()


async def send_whatsapp_message(to_phone: str, message: str) -> Dict[str, str]:
    """Validate/normalize phone number (or contact name) and send via verified Playwright WhatsApp Web."""
    contacts = _load_contacts()
    resolved = contacts.get(to_phone.strip().lower()) or normalize_phone(to_phone)
    if not resolved:
        raise ValueError(
            f"Invalid recipient '{to_phone}'. Provide a phone number (+919876543210) "
            "or a saved WhatsApp contact name."
        )
    return await whatsapp_manager.send_verified(resolved, message.strip())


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
    """Handle WhatsApp send, save-contact, or auto-reply commands from chat/voice."""
    if not is_whatsapp_intent(user_message):
        return None

    msg = (user_message or "").strip()
    q_lower = msg.lower()

    # 1. Handle auto-reply toggle
    if "auto reply" in q_lower or "auto-reply" in q_lower or "autoreply" in q_lower:
        if any(w in q_lower for w in ("stop", "off", "disable", "band")):
            res = whatsapp_manager.stop_auto_reply()
            return f"Understood, sir. {res['message']}"
        res = whatsapp_manager.start_auto_reply()
        return f"Right away, sir. {res['message']} Make sure QR login is active at `/api/whatsapp/login`."

    # 2. Handle "save whatsapp contact <name> <phone>"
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

    # 3. Extract phone number or saved contact name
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
            f"Done, sir. Verified sent via {res['transport']}.\n"
            f"- **To:** {res['to']}\n"
            f"- **Message:** {res['message']}"
        )
    except Exception as e:
        logger.error(f"[WhatsAppService] Failed to send WhatsApp message: {e}")
        return f"❌ WhatsApp message was NOT sent to `{recipient}`, sir.\n- **Reason:** {e}"
