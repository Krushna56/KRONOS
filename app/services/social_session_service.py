"""Persistent Browser Session Service for Social, Dev, and Job Platforms."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Dict

from app.core.logger import logger

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
SOCIAL_SESSIONS_DIR = DATA_DIR / "social_sessions"

PLATFORM_LOGIN_URLS: Dict[str, str] = {
    "instagram": "https://www.instagram.com/",
    "twitter_x": "https://x.com/i/flow/login",
    "reddit": "https://www.reddit.com/login/",
    "facebook": "https://www.facebook.com/",
    "discord": "https://discord.com/login",
    "linkedin": "https://www.linkedin.com/login",
    "github": "https://github.com/login",
    "linkedin_jobs": "https://www.linkedin.com/jobs/",
    "naukri": "https://www.naukri.com/nlogin/login",
    "indeed": "https://secure.indeed.com/auth",
    "unstop": "https://unstop.com/auth/login",
    "wellfound": "https://wellfound.com/login",
    "glassdoor": "https://www.glassdoor.com/profile/login_input.htm",
    "internshala": "https://internshala.com/login/user",
}

PLATFORM_LABELS: Dict[str, str] = {
    "instagram": "Instagram",
    "twitter_x": "X (Twitter)",
    "reddit": "Reddit",
    "facebook": "Facebook",
    "discord": "Discord",
    "linkedin": "LinkedIn",
    "github": "GitHub",
    "linkedin_jobs": "LinkedIn Jobs",
    "naukri": "Naukri.com",
    "indeed": "Indeed",
    "unstop": "Unstop",
    "wellfound": "Wellfound",
    "glassdoor": "Glassdoor",
    "internshala": "Internshala",
}

# Backwards-compatible aliases
SOCIAL_URLS = PLATFORM_LOGIN_URLS
SOCIAL_LABELS = PLATFORM_LABELS

_active_threads: Dict[str, threading.Thread] = {}


def get_session_dir(platform: str) -> Path:
    return SOCIAL_SESSIONS_DIR / platform.strip().lower()


def has_saved_session(platform: str) -> bool:
    sdir = get_session_dir(platform)
    return sdir.exists() and any(sdir.iterdir())


def clear_social_session(platform: str) -> None:
    sdir = get_session_dir(platform)
    if sdir.exists():
        shutil.rmtree(sdir, ignore_errors=True)


def _launch_login_window(platform: str, url: str) -> None:
    """Open a visible persistent Playwright Chromium window so the user can sign in once."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning(f"Playwright not installed; falling back to default browser for {platform}.")
        import webbrowser
        webbrowser.open(url)
        return

    sdir = get_session_dir(platform)
    sdir.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=str(sdir),
                headless=False,
                viewport={"width": 1280, "height": 800},
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_event("close", timeout=300000)
            except Exception:
                pass
            ctx.close()
    except Exception as exc:
        logger.warning(f"Browser login window error for {platform}: {exc}")


def open_social_login(platform: str) -> Dict[str, str]:
    """Start a non-blocking browser login window for any supported platform."""
    key = platform.strip().lower()
    if key not in PLATFORM_LOGIN_URLS:
        raise ValueError(f"Unsupported platform: {platform}")

    url = PLATFORM_LOGIN_URLS[key]
    label = PLATFORM_LABELS.get(key, key.title())

    existing = _active_threads.get(key)
    if existing and existing.is_alive():
        return {
            "status": "already_open",
            "platform": key,
            "message": f"{label} login window is already open on your screen, sir.",
        }

    t = threading.Thread(target=_launch_login_window, args=(key, url), daemon=True, name=f"login-{key}")
    _active_threads[key] = t
    t.start()
    return {
        "status": "opened",
        "platform": key,
        "message": f"Opened {label} browser window. Sign in with your email once and close the window — KRONOS will save your session!",
    }
