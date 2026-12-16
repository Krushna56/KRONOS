"""
PC & Browser Automation Service
Allows KRONOS to open websites / YouTube / Spotify searches in a chosen browser
(Edge/Chrome/default), launch allowlisted Windows applications (including native
WhatsApp Desktop), and safely create/read/edit files in workspace or Desktop.
Handles both English/Hinglish and Devanagari voice transcriptions (hi-IN STT).
"""

import re
import subprocess
import webbrowser
from pathlib import Path
from typing import Optional
from urllib.parse import quote_plus

from app.core.logger import logger

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DESKTOP_DIR = Path.home() / "Desktop"

# Map common Devanagari STT transcriptions (hi-IN) to normalized ASCII keywords
DEVANAGARI_TO_ASCII = {
    "ओपन": "open",
    "खोलो": "open",
    "खोलिए": "open",
    "खोल": "open",
    "चलाओ": "play",
    "चला": "play",
    "बजाओ": "play",
    "प्ले": "play",
    "सर्च": "search",
    "लॉन्च": "launch",
    "स्टार्ट": "start",
    "करो": "karo",
    "प्लीज": "please",
    "युटुब": "youtube",
    "यूट्यूब": "youtube",
    "यूटुब": "youtube",
    "व्हाट्सएप": "whatsapp",
    "व्हाट्सएप्प": "whatsapp",
    "वाट्सएप": "whatsapp",
    "स्पॉटिफाई": "spotify",
    "स्पोटिफाई": "spotify",
    "माइक्रोसॉफ्ट एज": "microsoft edge",
    "माइक्रोसॉफ्ट": "microsoft",
    "एज": "edge",
    "क्रोम": "chrome",
    "गूगल": "google",
    "ब्राउज़र": "browser",
    "ब्राउजर": "browser",
    "नोटपैड": "notepad",
    "कैलकुलेटर": "calculator",
    "वीएस कोड": "vscode",
    "टर्मिनल": "terminal",
    "फाइल": "file",
    "एप्लीकेशन": "app",
    "ऐप": "app",
    "कंप्यूटर": "computer",
    "ऑन": "on",
    "ओं": "on",
    "इन": "in",
    "पर": "par",
    "में": "mein",
    "एंड": "and",
    "और": "and",
    "बाय": "by",
    "सॉन्ग": "song",
    "गाना": "song",
    "जीमेल": "gmail",
    "लिंक्डइन": "linkedin",
    "गिटहब": "github",
}

APP_COMMANDS = {
    "whatsapp_app": ["cmd", "/c", "start", "", "whatsapp:"],
    "chrome": ["cmd", "/c", "start", "", "chrome"],
    "edge": ["cmd", "/c", "start", "", "msedge"],
    "microsoft edge": ["cmd", "/c", "start", "", "msedge"],
    "browser": ["cmd", "/c", "start", "", "msedge"],
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "vscode": ["cmd", "/c", "code"],
    "vs code": ["cmd", "/c", "code"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
    "cmd": ["cmd", "/c", "start", "", "cmd"],
    "terminal": ["cmd", "/c", "start", "", "wt"],
    "settings": ["cmd", "/c", "start", "", "ms-settings:"],
}

SITE_SHORTCUTS = {
    "youtube": "https://www.youtube.com",
    "spotify": "https://open.spotify.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "chatgpt": "https://chatgpt.com",
    "linkedin": "https://www.linkedin.com",
    "whatsapp": "https://web.whatsapp.com",
}


def _normalize_command_text(text: str) -> str:
    """Replace Devanagari STT words with ASCII keywords while keeping original song/query names."""
    out = (text or "").strip()
    for dev, asc in sorted(DEVANAGARI_TO_ASCII.items(), key=lambda kv: len(kv[0]), reverse=True):
        out = out.replace(dev, f" {asc} ")
    return re.sub(r"\s+", " ", out).strip()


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
        raise PermissionError(f"Access denied outside workspace/Desktop: {resolved}")
    return resolved


def is_system_command_intent(message: str) -> bool:
    """Return True if user asks to open browser/YouTube/Spotify/app or create/edit a local file."""
    q = _normalize_command_text(message).lower()
    open_words = ("open", "kholo", "start", "launch", "play", "chalu karo")
    targets = (
        tuple(SITE_SHORTCUTS.keys())
        + tuple(APP_COMMANDS.keys())
        + ("http://", "https://", ".com", ".in", ".org")
    )
    if any(re.search(rf"\b{re.escape(w)}\b", q) for w in open_words) and any(t in q for t in targets):
        return True

    if re.search(r"\b(create|make|write|edit|update)\s+(?:a\s+)?file\b", q):
        return True
    return False


def _detect_browser(q: str) -> Optional[str]:
    if "edge" in q or "microsoft edge" in q:
        return "msedge"
    if "chrome" in q:
        return "chrome"
    return None


def _open_url(url: str, browser: Optional[str] = None) -> str:
    if browser:
        subprocess.Popen(["cmd", "/c", "start", "", browser, url], shell=False)
        logger.info(f"[SystemAuto] Opened URL in {browser}: {url}")
    else:
        webbrowser.open(url, new=2)
        logger.info(f"[SystemAuto] Opened URL in default browser: {url}")
    return url


def _launch_app(app_key: str) -> str:
    cmd = APP_COMMANDS[app_key]
    subprocess.Popen(cmd, shell=False)
    logger.info(f"[SystemAuto] Launched app '{app_key}': {cmd}")
    return app_key


def _extract_media_query(normalized_msg: str, platform: str) -> str:
    """Extract song/video search query after platform/browser/action words."""
    q = normalized_msg
    # Remove leading command words + platform + optional browser phrase
    q = re.sub(
        rf"^.*?\b{platform}\b",
        "",
        q,
        flags=re.IGNORECASE,
    )
    q = re.sub(
        r"\b(on|in|par|pe|mein|and|please|open|launch|start|play|search|karo|microsoft|edge|chrome|browser|song)\b",
        " ",
        q,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", q).strip()


async def try_handle_system_command(user_message: str) -> Optional[str]:
    """Execute safe browser, YouTube, Spotify, app-launch, or file create/edit commands."""
    if not is_system_command_intent(user_message):
        return None

    norm_msg = _normalize_command_text(user_message)
    q = norm_msg.lower()
    browser = _detect_browser(q)
    browser_label = "Microsoft Edge" if browser == "msedge" else ("Chrome" if browser == "chrome" else "your browser")

    # 1. Explicit URL
    url_match = re.search(r"(https?://[^\s]+)", user_message)
    if url_match:
        opened = _open_url(url_match.group(1), browser=browser)
        return f"Done, sir. Opened `{opened}` in {browser_label}."

    # 2. Spotify search / play
    if "spotify" in q:
        query = _extract_media_query(norm_msg, "spotify")
        if query:
            target = f"https://open.spotify.com/search/{quote_plus(query).replace('+', '%20')}"
            _open_url(target, browser=browser)
            return f"Done, sir. Opened Spotify search for **{query}** in {browser_label}."
        _open_url(SITE_SHORTCUTS["spotify"], browser=browser)
        return f"Done, sir. Opened **Spotify** in {browser_label}."

    # 3. YouTube search / play
    if "youtube" in q:
        yt_query = _extract_media_query(norm_msg, "youtube")
        if yt_query:
            target = f"https://www.youtube.com/results?search_query={quote_plus(yt_query)}"
            _open_url(target, browser=browser)
            return f"Done, sir. Opened YouTube search for **{yt_query}** in {browser_label}."
        _open_url(SITE_SHORTCUTS["youtube"], browser=browser)
        return f"Done, sir. Opened **YouTube** in {browser_label}."

    # 4. Native Windows WhatsApp desktop app vs WhatsApp Web
    if "whatsapp" in q:
        if any(w in q for w in ("web", "browser", "edge", "chrome")):
            _open_url(SITE_SHORTCUTS["whatsapp"], browser=browser)
            return f"Done, sir. Opened **WhatsApp Web** in {browser_label}."
        _launch_app("whatsapp_app")
        return "Done, sir. Launched the **WhatsApp** desktop application on your PC."

    # 5. Other known sites
    for site_key, site_url in SITE_SHORTCUTS.items():
        if site_key in q:
            _open_url(site_url, browser=browser)
            return f"Done, sir. Opened **{site_key.title()}** (`{site_url}`) in {browser_label}."

    # 6. Launch allowlisted Windows app
    for app_key in APP_COMMANDS:
        if app_key == "whatsapp_app":
            continue
        if re.search(rf"\b{re.escape(app_key)}\b", q):
            _launch_app(app_key)
            return f"Done, sir. Launched **{app_key.title()}** on your machine."

    # 7. Create / edit file safely inside workspace or Desktop
    file_match = re.search(
        r"\b(?:create|make|write|edit|update)\s+(?:a\s+)?file\s+([^\s]+)(?:\s+(?:with|content|text|likho)\s+(.+))?",
        norm_msg,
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
