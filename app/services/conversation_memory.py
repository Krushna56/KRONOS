"""
Persistent Conversation Memory & Context Window Manager
Stores all KRONOS <-> Krushna conversations on disk (data/kronos_memory.json)
so the agent maintains a consistent sliding context window across /ask and
/ask-stream, remembers past discussions across restarts, and can reference
relevant earlier chats.
"""

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from app.core.logger import logger

CONTEXT_WINDOW_TURNS = 20
MAX_ARCHIVE_TURNS = 500
DEFAULT_MEMORY_PATH = Path(__file__).resolve().parents[2] / "data" / "kronos_memory.json"


class ConversationMemory:
    """Manages persistent sliding context window + searchable long-term archive."""

    def __init__(self, storage_path: Optional[Path] = None):
        self.storage_path = Path(storage_path) if storage_path else DEFAULT_MEMORY_PATH
        self.recent: List[Dict[str, str]] = []
        self.archive: List[Dict[str, str]] = []
        self._load()

    def _load(self) -> None:
        if not self.storage_path.exists():
            return
        try:
            data = json.loads(self.storage_path.read_text(encoding="utf-8"))
            self.recent = data.get("recent", [])[-CONTEXT_WINDOW_TURNS:]
            self.archive = data.get("archive", [])[-MAX_ARCHIVE_TURNS:]
            logger.info(
                f"[ConversationMemory] Loaded {len(self.recent)} recent + "
                f"{len(self.archive)} archived turns."
            )
        except Exception as e:
            logger.warning(f"[ConversationMemory] Failed to load memory: {e}")

    def _save(self) -> None:
        try:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "recent": self.recent[-CONTEXT_WINDOW_TURNS:],
                "archive": self.archive[-MAX_ARCHIVE_TURNS:],
            }
            self.storage_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as e:
            logger.warning(f"[ConversationMemory] Failed to save memory: {e}")

    def add_turn(self, role: str, content: str, channel: str = "chat") -> None:
        """Append a turn to the persistent sliding window, archiving overflow."""
        text = (content or "").strip()
        if not text:
            return
        norm_role = "model" if role in ("model", "assistant") else "user"
        entry = {
            "role": norm_role,
            "content": text,
            "channel": channel,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        self.recent.append(entry)
        if len(self.recent) > CONTEXT_WINDOW_TURNS:
            overflow = self.recent[:-CONTEXT_WINDOW_TURNS]
            self.recent = self.recent[-CONTEXT_WINDOW_TURNS:]
            self.archive.extend(overflow)
            if len(self.archive) > MAX_ARCHIVE_TURNS:
                self.archive = self.archive[-MAX_ARCHIVE_TURNS:]
        self._save()

    def get_window(self, limit: int = CONTEXT_WINDOW_TURNS) -> List[Dict[str, str]]:
        """Return the active sliding context window."""
        return list(self.recent[-limit:])

    def search_archive(self, query: str, top_k: int = 4) -> List[Dict[str, str]]:
        """Find relevant older turns from archive based on keyword overlap."""
        if not self.archive or not query:
            return []
        stop = {"hai", "kya", "mein", "main", "ko", "ka", "ki", "ke", "se", "the", "is", "are", "and", "or", "to", "a", "in", "of", "for", "me", "my", "you", "sir"}
        tokens = {
            t for t in re.findall(r"[a-z0-9]{3,}", query.lower())
            if t not in stop
        }
        if not tokens:
            return []

        scored = []
        for idx, item in enumerate(self.archive):
            text_lower = item.get("content", "").lower()
            hits = sum(1 for t in tokens if t in text_lower)
            if hits > 0:
                scored.append((hits, idx, item))

        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [item for _, _, item in scored[:top_k]]

    def build_memory_directive(self, current_message: str) -> str:
        """Build system-prompt instructions + relevant archived references."""
        parts = [
            f"[CONVERSATION MEMORY & CONTEXT WINDOW]: You have a persistent {CONTEXT_WINDOW_TURNS}-turn "
            "conversation window and long-term memory of past chats with Krushna (sir). "
            "You run LOCALLY on Krushna's Windows machine with live access to Gmail, Google Calendar, "
            "and Chrome/Playwright WhatsApp Web. NEVER claim you are a cloud-only interface or ask "
            "Krushna to run manual Python/pywhatkit terminal commands. "
            "Maintain consistent persona and facts across turns. Remember what Krushna said previously "
            "and why, and naturally reference earlier conversations whenever helpful or asked."
        ]
        matches = self.search_archive(current_message)
        if matches:
            parts.append("[RELEVANT EARLIER CONVERSATIONS]:")
            for m in matches:
                who = "Krushna" if m["role"] == "user" else "KRONOS"
                ts = m.get("timestamp", "")[:10]
                parts.append(f"- ({ts}) {who}: {m['content'][:240]}")
        return "\n".join(parts)

    def build_gemini_contents(self, current_message: str) -> List[Dict]:
        """Format the sliding context window + current message for Gemini REST API."""
        contents: List[Dict] = []
        for h in self.recent[-CONTEXT_WINDOW_TURNS:]:
            role = "model" if h.get("role") == "model" else "user"
            text = (h.get("content") or "").strip()
            if not text:
                continue
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"][0]["text"] += f"\n{text}"
            else:
                contents.append({"role": role, "parts": [{"text": text}]})

        # Gemini requires conversation to start with 'user'
        while contents and contents[0]["role"] != "user":
            contents.pop(0)

        # Avoid consecutive 'user' turns before appending current_message
        if contents and contents[-1]["role"] == "user":
            contents[-1]["parts"][0]["text"] += f"\n{current_message}"
        else:
            contents.append({"role": "user", "parts": [{"text": current_message}]})
        return contents


conversation_memory = ConversationMemory()
