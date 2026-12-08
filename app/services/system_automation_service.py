"""
PC & Browser Automation Service
Allows KRONOS to open websites / YouTube searches, launch allowlisted Windows
applications, and safely create/read/edit files in the user's Desktop or workspace.
"""

import os
import re
import subprocess
import webbrowser
from pathlib import Path
from typing import Optional
from urllib.parse import quote_plus

from app.core.logger import logger

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DESKTOP_DIR = Path.home() / "Desktop"

APP_COMMANDS = {
    "chrome": ["cmd", "/c", "start", "chrome"],
    "browser": ["cmd", "/c", "start", "chrome"],
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "vscode": ["cmd", "/c", "code"],
    "vs code": ["cmd", "/c", "code"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
    "cmd": ["cmd", "/c", "start", "cmd"],
    "terminal": ["cmd", "/c", "start", "wt"],
    "settings": ["cmd", "/c", "start", "ms-settings:"],
}

SITE_SHORTCUTS = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "chatgpt": "https://chatgpt.com",
    "linkedin": "https://www.linkedin.com",
    "whatsapp": "https://web.whatsapp.com",
}


def _safe_target_path(raw_path: str) -> Path:
    """Resolve a relative or Desktop path and block access outside workspace/Desktop."""
    cleaned = raw_path.strip().strip("\"'")
    p = Path(cleaned)
    if not p.is_absolute():
        if "desktop" in cleaned.lower():
            name = cleaned.split("/")[-1].split("\\")[-1]
            p = DESKTOP_DIR / name
        else:
            p = PROJECT_ROOT / cleaned
    resolved = p.resolve()

    allowed_roots = (PROJECT_ROOT.resolve(), DESKTOP_DIR.resolve())
    if not any(str(resolved).lower().startswith(str(r).lower()) for r in allowed_roots):
        raise PermissionError(
            f"Access denied outside workspace/Desktop: {resolved}"
        )
    return resolved


def is_system_command_intent(message: str) -> bool:
    """Return True if user asks to open browser/YouTube/app or create/edit a local file."""
    q = (message or "").lower().strip()
    open_words = ("open ", "kholo", "start ", "launch ", "play ", "chalu karo")
    targets = tuple(SITE_SHORTCUTS.keys()) + tuple(APP_COMMANDS.keys()) + ("http://", "https://", ".com", ".in", ".org")
    if any(w in q for w in open_words) and any(t in q for t in targets):
        return True

    if re.search(r"\b(create|make|write|edit|update)\s+(?:a\s+)?file\b", q):
        return True
    return False


def _open_url(url: str) -> str:
    webbrowser.open(url, new=2)
    logger.info(f"[SystemAuto] Opened URL: {url}")
    return url


def _launch_app(app_key: str) -> str:
    cmd = APP_COMMANDS[app_key]
    subprocess.Popen(cmd, shell=False)
    logger.info(f"[SystemAuto] Launched app '{app_key}': {cmd}")
    return app_key


async def try_handle_system_command(user_message: str) -> Optional[str]:
    """Execute safe browser, YouTube, app-launch, or file create/edit commands."""
    if not is_system_command_intent(user_message):
        return None

    msg = (user_message or "").strip()
    q = msg.lower()

    # 1. Explicit URL
    url_match = re.search(r"(https?://[^\s]+)", msg)
    if url_match:
        opened = _open_url(url_match.group(1))
        return f"Done, sir. Opened `{opened}` in your browser."

    # 2. YouTube search / play
    if "youtube" in q:
        yt_query = re.sub(
            r".*?\byoutube\b(?:\s+(?:par|pe|on|in|and|search|play|kholo|open))*\s*",
            "",
            msg,
            flags=re.IGNORECASE,
        ).strip()
        # Strip trailing filler verbs
        yt_query = re.sub(r"\b(search karo|play karo|kholo|open karo|chala do)\b", "", yt_query, flags=re.IGNORECASE).strip()
        if yt_query:
            target = f"https://www.youtube.com/results?search_query={quote_plus(yt_query)}"
            _open_url(target)
            return f"Done, sir. Opened YouTube search for **{yt_query}** in your browser."
        _open_url(SITE_SHORTCUTS["youtube"])
        return "Done, sir. Opened YouTube in your browser."

    # 3. Other known sites
    for site_key, site_url in SITE_SHORTCUTS.items():
        if site_key in q:
            _open_url(site_url)
            return f"Done, sir. Opened **{site_key.title()}** (`{site_url}`) in your browser."

    # 4. Launch allowlisted Windows app
    for app_key in APP_COMMANDS:
        if re.search(rf"\b{re.escape(app_key)}\b", q):
            _launch_app(app_key)
            return f"Done, sir. Launched **{app_key.title()}** on your machine."

    # 5. Create / edit file safely inside workspace or Desktop
    file_match = re.search(
        r"\b(?:create|make|write|edit|update)\s+(?:a\s+)?file\s+([^\s]+)(?:\s+(?:with|content|text|likho)\s+(.+))?",
        msg,
        re.IGNORECASE | re.DOTALL,
    )
    if file_match:
        raw_path = file_match.group(1)
        content = (file_match.group(2) or "").strip()
        try:
            target = _safe_target_path(raw_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            is_append = q.startswith(("edit", "update")) and target.exists()
            if is_append and content:
                prev = target.read_text(encoding="utf-8")
                target.write_text(prev + ("\n" if prev and not prev.endswith("\n") else "") + content, encoding="utf-8")
                return f"Done, sir. Appended content to `{target}`."
            target.write_text(content, encoding="utf-8")
            return f"Done, sir. Created/updated file `{target}`."
        except Exception as e:
            return f"❌ Could not modify file `{raw_path}`, sir: {e}"

    return None
