"""
Personal WhatsApp Web Service (Playwright Persistent Session)
- Runs sync_playwright on a dedicated single-worker thread so it works cleanly
  under uvicorn --reload on Windows (immune to SelectorEventLoop NotImplementedError)
- Reliable verified sending via real DOM interaction (never blind Enter-key)
- 24/7 background auto-reply watcher for unread DMs when Krushna is away
- Local contact book in data/whatsapp_contacts.json
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Set
from urllib.parse import quote
import uuid

import httpx

from app.core.config import settings
from app.core.logger import logger

CONTACTS_PATH = Path(__file__).resolve().parents[2] / "data" / "whatsapp_contacts.json"
HISTORY_PATH = Path(__file__).resolve().parents[2] / "data" / "whatsapp_history.json"
LOGS_PATH = Path(__file__).resolve().parents[2] / "data" / "whatsapp_logs.json"
SESSION_DIR = Path(__file__).resolve().parents[2] / "data" / "whatsapp_session"

WHATSAPP_KEYWORDS = ("whatsapp", "whats app", "watsapp", "wp")
SEND_KEYWORDS = (
    "send", "bhejo", "bhej", "bhejdo", "bhej do", "message", "msg", "text",
    "karo", "kardo", "kar do", "likho", "bol", "ping",
)


def _load_chat_history() -> Dict[str, list]:
    if not HISTORY_PATH.exists():
        return {}
    try:
        return json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_chat_history(history: Dict[str, list]) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_PATH.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")


def append_contact_history(contact: str, turns: list) -> list:
    """Merge live chat turns with per-contact persistent WhatsApp history (last 80 turns)."""
    key = (contact or "unknown").strip().lower()
    all_hist = _load_chat_history()
    existing = all_hist.get(key, [])
    seen = {(t.get("speaker"), t.get("text")) for t in existing}
    for t in turns:
        sig = (t.get("speaker"), t.get("text"))
        if sig not in seen and (t.get("text") or "").strip():
            existing.append(t)
            seen.add(sig)
    all_hist[key] = existing[-80:]
    _save_chat_history(all_hist)
    return all_hist[key]


def format_whatsapp_history(contact: str, turns: list) -> str:
    """Format chronological chat history + Krushna's personal style samples with this contact."""
    if not turns:
        return ""

    my_msgs = [t["text"] for t in turns if t.get("speaker") == "Krushna" and (t.get("text") or "").strip()]
    lines = []

    if my_msgs:
        sample_msgs = my_msgs[-12:]
        avg_words = round(sum(len(m.split()) for m in sample_msgs) / max(1, len(sample_msgs)), 1)
        lowercase_ratio = sum(1 for m in sample_msgs if m and m[0].islower()) / len(sample_msgs)
        casing_note = "mostly lowercase, no formal punctuation" if lowercase_ratio >= 0.5 else "normal sentence casing"
        lines.append(f"[HOW KRUSHNA TEXTS WITH {contact}]:")
        lines.append(f"- Typical length: ~{avg_words} words per message, {casing_note}.")
        lines.append("- Krushna's actual past messages to this person (mimic this exact tone, slang, & rhythm):")
        for m in sample_msgs:
            lines.append(f"  * \"{m}\"")

    lines.append(f"\n[RECENT WHATSAPP CHAT WITH {contact} (oldest -> newest)]:")
    for t in turns[-24:]:
        lines.append(f"- {t['speaker']}: {t['text']}")
    return "\n".join(lines)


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


def _is_followup_send(message: str) -> bool:
    """Return True if message is a short 'send msg' follow-up to a recent WhatsApp context."""
    q = (message or "").lower().strip()
    followup_phrases = ("send msg", "send message", "send it", "bhejo", "bhej do", "yes send", "kar do", "send")
    if q not in followup_phrases and len(q.split()) > 4:
        return False
    if not any(w in q for w in ("send", "bhej", "kar")):
        return False
    try:
        from app.services.conversation_memory import conversation_memory
        recent_text = " ".join(t.get("content", "") for t in conversation_memory.recent[-6:]).lower()
        has_wa = "whatsapp" in recent_text or "mithesh" in recent_text or "pywhatkit" in recent_text
        has_phone = bool(re.search(r"(\+?\d[\d\s\-]{8,16}\d)", recent_text))
        return has_wa and has_phone
    except Exception:
        return False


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
        or "login" in q
        or "qr" in q
    )
    if has_wa and has_action:
        return True
    return _is_followup_send(message)


class WhatsAppWebManager:
    """Manages a persistent Playwright WhatsApp Web session on a dedicated worker thread."""

    def __init__(self):
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="whatsapp-pw")
        self._playwright = None
        self._context = None
        self._page = None
        self._headless = True
        self._auto_reply_task: Optional[asyncio.Task] = None
        self.auto_reply_enabled: bool = False
        self._replied_keys: Set[str] = set()
        self._contact_cooldowns: Dict[str, float] = {}
        self.pending_approvals: List[Dict] = []
        self.auto_replied_logs: List[Dict] = []
        self.unread_logs: List[Dict] = []
        self._load_logs()

    def _load_logs(self) -> None:
        if not LOGS_PATH.exists():
            return
        try:
            data = json.loads(LOGS_PATH.read_text(encoding="utf-8"))
            self.auto_replied_logs = data.get("auto_replied", [])[-50:]
            self.unread_logs = data.get("unread", [])[-50:]
        except Exception:
            pass

    def _save_logs(self) -> None:
        try:
            LOGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            LOGS_PATH.write_text(
                json.dumps(
                    {
                        "auto_replied": self.auto_replied_logs[-50:],
                        "unread": self.unread_logs[-50:],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    def record_auto_replied(self, sender: str, incoming_text: str, reply: str, mode: str = "auto") -> None:
        self.auto_replied_logs.insert(0, {
            "sender": sender,
            "incoming_text": incoming_text,
            "reply": reply,
            "mode": mode,
            "timestamp": time.time(),
        })
        self.auto_replied_logs = self.auto_replied_logs[:50]
        # Remove matching unread log if now replied
        self.unread_logs = [
            u for u in self.unread_logs
            if not (u.get("sender") == sender and u.get("incoming_text") == incoming_text)
        ]
        self._save_logs()

    def record_unread(self, sender: str, incoming_text: str, reason: str = "Pending / Unread") -> None:
        exists = any(
            u.get("sender") == sender and u.get("incoming_text") == incoming_text
            for u in self.unread_logs
        )
        if not exists:
            self.unread_logs.insert(0, {
                "sender": sender,
                "incoming_text": incoming_text,
                "reason": reason,
                "timestamp": time.time(),
            })
            self.unread_logs = self.unread_logs[:50]
            self._save_logs()

    def get_sectioned_logs(self) -> Dict[str, List[Dict]]:
        unread_combined = list(self.unread_logs)
        seen = {(u.get("sender"), u.get("incoming_text")) for u in unread_combined}
        for p in self.pending_approvals:
            sig = (p.get("sender"), p.get("incoming_text"))
            if sig not in seen:
                unread_combined.insert(0, {
                    "sender": p.get("sender", "Unknown"),
                    "incoming_text": p.get("incoming_text", ""),
                    "reason": "Waiting for your approval",
                    "timestamp": p.get("created_at", time.time()),
                })
        return {
            "auto_replied": self.auto_replied_logs[:30],
            "unread": unread_combined[:30],
        }

    def _run_sync(self, fn, *args):
        loop = asyncio.get_running_loop()
        return loop.run_in_executor(self._executor, fn, *args)

    def _ensure_page_sync(self, headless: bool = True):
        """Launch or reuse persistent Chromium context on WhatsApp Web (runs on worker thread)."""
        if self._page is not None:
            try:
                if not self._page.is_closed() and self._headless == headless:
                    return self._page
            except Exception:
                pass
            self._close_browser_sync()

        from playwright.sync_api import sync_playwright

        SESSION_DIR.mkdir(parents=True, exist_ok=True)
        self._playwright = sync_playwright().start()
        self._headless = headless
        self._context = self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(SESSION_DIR),
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
        )
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        self._page.goto("https://web.whatsapp.com", wait_until="domcontentloaded", timeout=30000)
        return self._page

    def _is_logged_in_sync(self) -> bool:
        if self._page is None:
            return False
        try:
            if self._page.is_closed():
                return False
            return self._page.query_selector("#pane-side") is not None
        except Exception:
            return False

    def _close_browser_sync(self) -> None:
        if self._context is not None:
            try:
                self._context.close()
            except Exception:
                pass
            self._context = None
            self._page = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def _open_for_login_sync(self) -> Dict[str, str]:
        self._close_browser_sync()
        page = self._ensure_page_sync(headless=False)
        # Give page a moment to render QR or chat list without blocking HTTP forever
        for _ in range(6):
            if page.query_selector("#pane-side") is not None:
                logger.info("[WhatsAppWeb] Already logged in!")
                return {"status": "logged_in", "message": "WhatsApp Web is already logged in and ready."}
            time.sleep(0.5)
        logger.info("[WhatsAppWeb] Opened visible browser window for QR scan.")
        return {
            "status": "window_opened",
            "message": "WhatsApp Web window opened on your screen. Please scan the QR code with your phone.",
        }

    def _send_verified_sync(self, phone: str, text: str) -> Dict[str, str]:
        digits = re.sub(r"\D", "", phone)
        # Reuse visible window if already open, otherwise launch headless
        page = self._ensure_page_sync(headless=self._headless if self._page else True)

        logged_in = False
        for _ in range(20):
            if page.query_selector("#pane-side") is not None:
                logged_in = True
                break
            time.sleep(0.75)

        if not logged_in:
            raise RuntimeError(
                "WhatsApp Web is not logged in yet. Open http://127.0.0.1:8000/api/whatsapp/login "
                "and scan the QR code once."
            )

        target_url = f"https://web.whatsapp.com/send?phone={digits}"
        page.goto(target_url, wait_until="domcontentloaded", timeout=30000)

        invalid_sel = "div[data-animate-modal-popup='true']"
        compose_sel = "footer div[contenteditable='true']"

        compose_box = None
        for _ in range(35):
            compose_box = page.query_selector(compose_sel)
            if compose_box:
                break
            popup = page.query_selector(invalid_sel)
            if popup:
                popup_text = (popup.inner_text() or "").lower()
                if "invalid" in popup_text or "not on whatsapp" in popup_text:
                    raise ValueError(f"Phone number {phone} is not registered on WhatsApp.")
            time.sleep(0.8)

        if not compose_box:
            raise RuntimeError("WhatsApp chat input did not load in time. Check your internet or QR login.")

        time.sleep(0.5)
        if self._dispatch_in_open_chat_sync(compose_box, text):
            logger.info(f"[WhatsAppWeb] Verified sent to {phone}: {text[:60]}")
            return {
                "status": "sent",
                "transport": "WhatsApp Web (Playwright Verified)",
                "to": phone,
                "message": text,
            }

        raise RuntimeError("Clicked Send, but could not verify the message appeared in WhatsApp chat.")

    def _dispatch_in_open_chat_sync(self, compose_box, text: str) -> bool:
        """Type text into an open WhatsApp compose box, send it, and verify delivery in DOM."""
        page = self._page
        if page is None:
            return False

        clean_text = (text or "").strip()
        if not clean_text:
            return False

        compose_box.click()
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")

        lines = clean_text.splitlines()
        for idx, line in enumerate(lines):
            if line:
                page.keyboard.type(line, delay=10)
            if idx < len(lines) - 1:
                page.keyboard.press("Shift+Enter")
        time.sleep(0.4)

        before_snapshot = page.evaluate(
            """() => {
                const outs = Array.from(document.querySelectorAll('div.message-out'));
                const last = outs.length ? outs[outs.length - 1].innerText : '';
                return { count: outs.length, last };
            }"""
        )

        send_sel = (
            "button[aria-label='Send'], "
            "button[data-testid='compose-btn-send'], "
            "span[data-icon='send'], "
            "span[data-icon='wds-ic-send-filled']"
        )
        send_btn = None
        for _ in range(6):
            send_btn = page.query_selector(send_sel)
            if send_btn:
                break
            time.sleep(0.25)

        if send_btn:
            send_btn.click()
        else:
            compose_box.click()
            page.keyboard.press("Enter")

        snippet = lines[0][:35] if lines else clean_text[:35]
        last_state = {}
        for _ in range(16):
            time.sleep(0.5)
            last_state = page.evaluate(
                """() => {
                    const box = document.querySelector("footer div[contenteditable='true']");
                    const boxText = box ? (box.innerText || '').trim() : '';
                    const outs = Array.from(document.querySelectorAll('div.message-out'));
                    const lastOut = outs.length ? outs[outs.length - 1].innerText : '';
                    const mainEl = document.querySelector('#main');
                    const mainTail = mainEl ? (mainEl.innerText || '').slice(-400) : '';
                    return { boxText, count: outs.length, lastOut, mainTail };
                }"""
            )
            box_cleared = last_state.get("boxText", "") == ""
            count_grew = last_state.get("count", 0) > before_snapshot.get("count", 0)
            text_in_out = snippet in last_state.get("lastOut", "") or snippet in last_state.get("mainTail", "")
            if box_cleared and (count_grew or text_in_out):
                return True

        logger.warning(f"[WhatsAppWeb] Verification failed. before={before_snapshot}, after={last_state}")
        return False

    def _is_group_chat_sync(self) -> bool:
        """Detect whether the currently open WhatsApp chat is a group chat."""
        if self._page is None:
            return False
        try:
            # Group header icon or group info subtitle ("click here for group info" / multiple comma-separated members)
            if self._page.query_selector("header span[data-icon='default-group']"):
                return True
            header_subtitle = self._page.query_selector("header div[role='button'] span[title], header span.x1iyjqo2")
            if header_subtitle:
                sub = (header_subtitle.get_attribute("title") or header_subtitle.inner_text() or "").lower()
                if "group info" in sub or sub.count(",") >= 1:
                    return True
            # Incoming bubbles inside groups include sender-author label span above the text
            author_el = self._page.query_selector("div.message-in span[aria-label^='Maybe '], div.message-in div[data-testid='msg-meta'] ~ span")
            if author_el:
                return True
        except Exception:
            pass
        return False

    def _read_active_chat_history_sync(self, sender_name: str, limit: int = 15) -> list:
        """Extract the last `limit` incoming+outgoing messages in chronological order from open chat."""
        if self._page is None:
            return []
        try:
            items = self._page.evaluate(
                """(limit) => {
                    const nodes = Array.from(document.querySelectorAll('div.message-in, div.message-out'));
                    const recent = nodes.slice(-limit);
                    return recent.map(el => {
                        const isOut = el.classList.contains('message-out');
                        const textNodes = el.querySelectorAll('span.selectable-text');
                        const text = Array.from(textNodes).map(n => n.innerText).join(' ').trim();
                        return { isOut, text };
                    }).filter(x => x.text.length > 0);
                }""",
                limit,
            )
            turns = []
            for item in items or []:
                speaker = "Krushna" if item.get("isOut") else sender_name
                turns.append({"speaker": speaker, "text": item.get("text", "")})
            return turns
        except Exception as e:
            logger.warning(f"[WhatsAppWeb] Failed extracting chat history: {e}")
            return []

    def _read_next_unread_dm_sync(self) -> Optional[Dict]:
        """Open the first unread DM (skipping groups), extract full chat history + latest incoming text."""
        if self._page is None:
            if not SESSION_DIR.exists():
                return None
            self._ensure_page_sync(headless=True)

        if not self._is_logged_in_sync():
            return None

        unread_badges = self._page.query_selector_all(
            "#pane-side span[aria-label*='unread'], #pane-side span[data-testid='icon-unread-count']"
        )
        if not unread_badges:
            return None

        for badge in unread_badges[:5]:
            try:
                row = badge.evaluate_handle(
                    "el => el.closest('div[role=\"listitem\"]') || el.closest('div._ak8l') || el.parentElement.parentElement.parentElement"
                )
                if not row:
                    continue
                row.click()
                time.sleep(1.2)

                header_el = self._page.query_selector("header span[title]")
                sender_name = header_el.get_attribute("title") if header_el else "WhatsApp Contact"

                if self._is_group_chat_sync():
                    logger.info(f"[WhatsAppWeb] Skipping group chat '{sender_name}' (DM-only auto-reply).")
                    continue

                turns = self._read_active_chat_history_sync(sender_name, limit=40)
                # Critical dedup guard: if the latest message in the chat is already from Krushna, do NOT reply again
                if not turns or turns[-1]["speaker"] == "Krushna":
                    continue

                last_text = turns[-1]["text"]
                contact_key = sender_name.lower().strip()
                now = time.time()
                if now - self._contact_cooldowns.get(contact_key, 0.0) < 45.0:
                    continue

                dedup_key = f"{contact_key}:{last_text}"
                if dedup_key in self._replied_keys:
                    continue

                merged_turns = append_contact_history(sender_name, turns)
                history_context = format_whatsapp_history(sender_name, merged_turns)
                return {
                    "sender_name": sender_name,
                    "last_text": last_text,
                    "history_context": history_context,
                }
            except Exception as ex:
                logger.warning(f"[WhatsAppWeb] Failed reading unread chat: {ex}")
        return None

    def _send_in_active_chat_sync(self, expected_sender: str, reply: str) -> bool:
        """Verify active chat header still matches `expected_sender`, then type, send, and record."""
        if self._page is None:
            return False
        header_el = self._page.query_selector("header span[title]")
        current_title = header_el.get_attribute("title") if header_el else ""
        if expected_sender and current_title and current_title != expected_sender:
            logger.warning(
                f"[WhatsAppWeb] Active chat changed ({current_title} != {expected_sender}); aborting send."
            )
            return False

        box = self._page.query_selector("footer div[contenteditable='true']")
        if not box:
            return False

        if self._dispatch_in_open_chat_sync(box, reply):
            append_contact_history(expected_sender, [{"speaker": "Krushna", "text": reply}])
            return True
        return False

    async def is_logged_in(self) -> bool:
        return await self._run_sync(self._is_logged_in_sync)

    async def open_for_login(self) -> Dict[str, str]:
        return await self._run_sync(self._open_for_login_sync)

    async def close_browser(self) -> None:
        await self._run_sync(self._close_browser_sync)

    async def send_verified(self, phone: str, text: str) -> Dict[str, str]:
        return await self._run_sync(self._send_verified_sync, phone, text)

    def start_auto_reply(self) -> Dict[str, str]:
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

    def _send_to_contact_chat_sync(self, contact_name: str, reply: str) -> bool:
        """Open a contact's chat in #pane-side if needed, then type and send."""
        if self._page is None:
            return False
        if self._send_in_active_chat_sync(contact_name, reply):
            return True

        # Search for contact in #pane-side and click matching row
        safe_title = contact_name.replace('"', '\\"')
        row = self._page.query_selector(f"#pane-side span[title=\"{safe_title}\"]")
        if row:
            row.click()
            time.sleep(0.8)
            return self._send_in_active_chat_sync(contact_name, reply)
        return False

    async def _generate_suggestions(
        self, sender_name: str, last_text: str, history_context: str, clone_engine
    ) -> List[str]:
        """Generate 3 distinct reply suggestions for permission popup."""
        gemini_key = (getattr(settings, "GEMINI_API_KEY", "") or os.getenv("GEMINI_API_KEY", "")).strip()
        if gemini_key:
            prompt = (
                f"You ARE {sender_name}'s friend/contact Krushna replying directly on WhatsApp (NOT an AI assistant). "
                f"Study Krushna's exact past messages to {sender_name} below and mimic his exact tone, slang, length, and casing. "
                f"NEVER mention AI, KRONOS, or 'Krushna is away'.\n"
                f"Generate 3 short, natural first-person WhatsApp reply options Krushna himself would type to {sender_name}.\n"
                f"Return ONLY a JSON array of 3 strings.\n\n"
                f"{history_context}\nLatest message from {sender_name}: {last_text}"
            )
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"gemini-flash-lite-latest:generateContent?key={gemini_key}"
            )
            payload = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.5, "responseMimeType": "application/json"},
            }
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    resp = await client.post(url, json=payload)
                    if resp.status_code == 200:
                        raw = (
                            resp.json().get("candidates", [{}])[0]
                            .get("content", {})
                            .get("parts", [{}])[0]
                            .get("text", "")
                        )
                        arr = json.loads(raw)
                        if isinstance(arr, list) and len(arr) >= 2:
                            return [str(x).strip() for x in arr[:3] if str(x).strip()]
            except Exception as e:
                logger.warning(f"[WhatsAppWeb] Suggestion generation fallback: {e}")

        primary = await clone_engine.generate_reply(
            incoming_message=last_text,
            channel="whatsapp",
            caller_name=sender_name,
            context=history_context,
        )
        return [
            primary,
            "Haan bhai, thoda busy hu abhi — thodi der me reply karta hu.",
            "Hey! Got your message, will get back to you shortly.",
        ]

    async def approve_pending_reply(self, approval_id: str, reply_text: str) -> Dict[str, str]:
        item = next((p for p in self.pending_approvals if p["id"] == approval_id), None)
        if not item:
            raise ValueError("Pending approval not found or already handled.")
        sent = await self._run_sync(self._send_to_contact_chat_sync, item["sender"], reply_text.strip())
        if not sent:
            raise RuntimeError(f"Could not open chat with '{item['sender']}' to send reply.")
        self.pending_approvals = [p for p in self.pending_approvals if p["id"] != approval_id]
        self.record_auto_replied(item["sender"], item.get("incoming_text", ""), reply_text.strip(), mode="approved")
        return {"status": "sent", "to": item["sender"], "reply": reply_text.strip()}

    def dismiss_pending_reply(self, approval_id: str) -> Dict[str, str]:
        item = next((p for p in self.pending_approvals if p["id"] == approval_id), None)
        self.pending_approvals = [p for p in self.pending_approvals if p["id"] != approval_id]
        if item:
            self.record_unread(item["sender"], item.get("incoming_text", ""), reason="Dismissed (Unread)")
        return {"status": "dismissed", "id": approval_id}

    async def _auto_reply_loop(self) -> None:
        from app.persona.clone_engine import clone_engine
        from app.services.presence_service import check_user_in_front_of_laptop_sync

        while self.auto_reply_enabled:
            try:
                item = await self._run_sync(self._read_next_unread_dm_sync)
                if item:
                    sender_name = item["sender_name"]
                    last_text = item["last_text"]
                    history_context = item["history_context"]
                    contact_key = sender_name.lower().strip()
                    dedup_key = f"{contact_key}:{last_text}"

                    if dedup_key not in self._replied_keys:
                        # Lock this message & contact immediately BEFORE async LLM/camera calls
                        self._replied_keys.add(dedup_key)
                        self._contact_cooldowns[contact_key] = time.time()
                        if len(self._replied_keys) > 300:
                            self._replied_keys.clear()

                        # Quick webcam check: is Krushna sitting in front of laptop?
                        presence = await asyncio.to_thread(check_user_in_front_of_laptop_sync)
                        if presence.get("present"):
                            suggestions = await self._generate_suggestions(
                                sender_name, last_text, history_context, clone_engine
                            )
                            self.pending_approvals.append({
                                "id": uuid.uuid4().hex[:10],
                                "sender": sender_name,
                                "incoming_text": last_text,
                                "suggestions": suggestions,
                                "created_at": time.time(),
                            })
                            self.record_unread(sender_name, last_text, reason="User present — awaiting approval")
                            logger.info(
                                f"[WhatsAppWeb] User present at laptop — queued permission popup for {sender_name}."
                            )
                        else:
                            reply = await clone_engine.generate_reply(
                                incoming_message=last_text,
                                channel="whatsapp",
                                caller_name=sender_name,
                                context=history_context,
                            )
                            sent = await self._run_sync(self._send_in_active_chat_sync, sender_name, reply)
                            if sent:
                                self.record_auto_replied(sender_name, last_text, reply, mode="auto")
                                logger.info(
                                    f"[WhatsAppWeb] User away — auto-replied once to {sender_name}: {reply[:60]}"
                                )
                                from app.services.notification_service import send_mobile_notification
                                await send_mobile_notification(
                                    title=f"WhatsApp Reply -> {sender_name}",
                                    message=f"Msg: {last_text[:90]}\nReply: {reply[:140]}",
                                    tags="speech_balloon",
                                )
                            else:
                                self.record_unread(sender_name, last_text, reason="Auto-reply send failed")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"[WhatsAppWeb] Auto-reply poll error: {e}")
            await asyncio.sleep(10)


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
    """Handle WhatsApp login, send, save-contact, or auto-reply commands from chat/voice."""
    if not is_whatsapp_intent(user_message):
        return None

    msg = (user_message or "").strip()
    q_lower = msg.lower()

    # 0. Handle QR login window request
    if "login" in q_lower or "qr" in q_lower:
        res = await whatsapp_manager.open_for_login()
        return f"Right away, sir. {res['message']}"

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

    # 3. Extract phone number or saved contact name (fallback to recent conversation memory)
    phone_match = re.search(r"(\+?\d[\d\s\-]{8,16}\d)", msg)
    recipient = None
    compose_source = msg
    if phone_match:
        recipient = normalize_phone(phone_match.group(1))
    else:
        contacts = _load_contacts()
        for cname, cphone in contacts.items():
            if re.search(rf"\b{re.escape(cname)}\b", q_lower):
                recipient = cphone
                break

    if not recipient:
        try:
            from app.services.conversation_memory import conversation_memory
            recent_turns = conversation_memory.recent[-6:]
            for turn in reversed(recent_turns):
                m = re.search(r"(\+?\d[\d\s\-]{8,16}\d)", turn.get("content", ""))
                if m:
                    recipient = normalize_phone(m.group(1))
                    if recipient:
                        compose_source = "\n".join(
                            f"{t.get('role')}: {t.get('content')}" for t in recent_turns[-4:]
                        ) + f"\nuser: {msg}"
                        break
        except Exception:
            pass

    if not recipient:
        return (
            "Certainly, sir. Please include the recipient's phone number (e.g. `+919876543210`) "
            "or save them as a contact first (`save whatsapp contact Rahul +919876543210`)."
        )

    body = await _compose_whatsapp_text(compose_source, recipient)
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
