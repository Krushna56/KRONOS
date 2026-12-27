"""
Connections & Settings API Routes
Provides unified status, configuration, and live connect actions for
WhatsApp, Email (Gmail + SMTP), Discord, LinkedIn, Google Calendar,
Job Platforms, and KRONOS Settings.
"""

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.agents.enums import AgentState
from app.core.config import settings
from app.core.dependencies import manager as agent_manager
from app.core.logger import logger

router = APIRouter(prefix="/api", tags=["Connections & Settings"])

PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENV_PATH = PROJECT_ROOT / ".env"
DATA_DIR = PROJECT_ROOT / "data"
JOB_PLATFORMS_PATH = DATA_DIR / "job_platforms.json"
SOCIAL_PLATFORMS_PATH = DATA_DIR / "social_platforms.json"
SETTINGS_PATH = DATA_DIR / "kronos_settings.json"

DEFAULT_JOB_PLATFORMS = {
    "linkedin_jobs": {"name": "LinkedIn Jobs", "connected": False, "profile_url": "", "target_role": ""},
    "naukri": {"name": "Naukri.com", "connected": False, "profile_url": "", "target_role": ""},
    "indeed": {"name": "Indeed", "connected": False, "profile_url": "", "target_role": ""},
    "unstop": {"name": "Unstop", "connected": False, "profile_url": "", "target_role": ""},
    "wellfound": {"name": "Wellfound (AngelList)", "connected": False, "profile_url": "", "target_role": ""},
    "glassdoor": {"name": "Glassdoor", "connected": False, "profile_url": "", "target_role": ""},
    "internshala": {"name": "Internshala", "connected": False, "profile_url": "", "target_role": ""},
}

DEFAULT_SOCIAL_PLATFORMS = {
    "instagram": {"name": "Instagram", "connected": False, "handle": "", "profile_url": ""},
    "twitter_x": {"name": "X (Twitter)", "connected": False, "handle": "", "profile_url": ""},
    "facebook": {"name": "Facebook", "connected": False, "handle": "", "profile_url": ""},
    "reddit": {"name": "Reddit", "connected": False, "handle": "", "profile_url": ""},
}

DEFAULT_APP_SETTINGS = {
    "assistant_name": "KRONOS",
    "user_name": "Krushna",
    "default_voice_mode": "push_to_talk",
    "response_language": "auto",
    "tts_enabled": True,
    "whatsapp_auto_reply_on_boot": True,
    "context_window_turns": 20,
}

SUPPORTED_LANGUAGES = ("auto", "english", "hinglish", "hindi")


def get_response_language(override: str | None = None) -> str:
    """Return active response language ('auto', 'english', 'hinglish', or 'hindi')."""
    if override and override.strip().lower() in SUPPORTED_LANGUAGES:
        return override.strip().lower()
    cfg = _load_json(SETTINGS_PATH, DEFAULT_APP_SETTINGS)
    lang = str(cfg.get("response_language", "auto")).strip().lower()
    return lang if lang in SUPPORTED_LANGUAGES else "auto"


def build_language_directive(override: str | None = None) -> str:
    """Return strict system-prompt instruction for the selected response language."""
    lang = get_response_language(override)
    if lang == "english":
        return (
            "[STRICT LANGUAGE DIRECTIVE]: The user has selected ENGLISH mode. "
            "You MUST respond ONLY in clear, polished English, even if the user's message "
            "is written in Hindi, Hinglish, or Devanagari script. Do NOT use Hindi or Hinglish words."
        )
    if lang == "hinglish":
        return (
            "[STRICT LANGUAGE DIRECTIVE]: The user has selected HINGLISH mode. "
            "Respond in polished Roman-script Hinglish (never Devanagari script)."
        )
    if lang == "hindi":
        return (
            "[STRICT LANGUAGE DIRECTIVE]: The user has selected HINDI mode. "
            "Respond in natural, polite Hindi."
        )
    return ""


def _upsert_env_vars(updates: Dict[str, str]) -> None:
    """Safely update or append key=value pairs in .env and live settings."""
    lines: List[str] = []
    if ENV_PATH.exists():
        lines = ENV_PATH.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: List[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in remaining:
            val = remaining.pop(key)
            new_lines.append(f"{key}={val}")
        else:
            new_lines.append(line)

    for key, val in remaining.items():
        new_lines.append(f"{key}={val}")

    ENV_PATH.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    # Apply to live settings + process env immediately
    for key, val in updates.items():
        os.environ[key] = str(val)
        if hasattr(settings, key):
            current = getattr(settings, key)
            try:
                setattr(settings, key, int(val) if isinstance(current, int) else val)
            except Exception:
                setattr(settings, key, val)


def _load_json(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return dict(default)
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        merged = dict(default)
        merged.update(loaded)
        return merged
    except Exception:
        return dict(default)


def _save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _is_real_secret(val: str) -> bool:
    v = (val or "").strip()
    return bool(v and not v.startswith("your_") and not v.startswith("AC_YOUR"))


def _mask_secret(val: str) -> str:
    v = (val or "").strip()
    if not _is_real_secret(v):
        return ""
    if len(v) <= 8:
        return "*" * len(v)
    return f"{v[:4]}...{v[-4:]}"


class PlatformConnectRequest(BaseModel):
    platform: str
    fields: Dict[str, Any] = {}


class AppSettingsRequest(BaseModel):
    assistant_name: str = "KRONOS"
    user_name: str = "Krushna"
    default_voice_mode: str = "push_to_talk"
    response_language: str = "auto"
    tts_enabled: bool = True
    whatsapp_auto_reply_on_boot: bool = True
    context_window_turns: int = 20
    gemini_api_key: str = ""
    groq_api_key: str = ""
    ntfy_topic: str = ""
    remote_access_on_boot: bool = False


@router.get("/connections/status")
async def get_connections_status():
    """Return live connection states for all supported platforms."""
    from app.services.whatsapp_service import SESSION_DIR, list_contacts, whatsapp_manager

    wa_logged_in = await whatsapp_manager.is_logged_in()

    gmail_token_path = Path(getattr(settings, "GMAIL_TOKEN_JSON", "gmail_token.json") or "gmail_token.json")
    if not gmail_token_path.is_absolute():
        gmail_token_path = PROJECT_ROOT / gmail_token_path
    gmail_oauth_ready = gmail_token_path.exists()

    smtp_user = (getattr(settings, "SMTP_USER", "") or "").strip()
    smtp_pass = (getattr(settings, "SMTP_PASSWORD", "") or "").strip()
    smtp_ready = _is_real_secret(smtp_user) and _is_real_secret(smtp_pass)

    from app.services.calendar_service import calendar_service
    cal_creds = calendar_service.get_credentials(interactive=False)
    cal_ready = bool(cal_creds and cal_creds.valid)

    discord_agent = agent_manager.get("discord")
    linkedin_agent = agent_manager.get("linkedin")
    gmail_agent = agent_manager.get("gmail")

    job_platforms = _load_json(JOB_PLATFORMS_PATH, DEFAULT_JOB_PLATFORMS)
    from app.services.social_session_service import has_saved_session
    for k, v in DEFAULT_JOB_PLATFORMS.items():
        if k not in job_platforms:
            job_platforms[k] = dict(v)
        if has_saved_session(k):
            job_platforms[k]["session_saved"] = True
            job_platforms[k]["connected"] = True

    social_platforms = _load_json(SOCIAL_PLATFORMS_PATH, DEFAULT_SOCIAL_PLATFORMS)
    for k, v in DEFAULT_SOCIAL_PLATFORMS.items():
        if k not in social_platforms:
            social_platforms[k] = dict(v)
        saved = has_saved_session(k)
        social_platforms[k]["session_saved"] = saved
        if saved:
            social_platforms[k]["connected"] = True

    github_token = (os.getenv("GITHUB_TOKEN") or getattr(settings, "GITHUB_TOKEN", "") or "").strip()
    github_user = (os.getenv("GITHUB_USERNAME") or "").strip()
    github_email = (os.getenv("GITHUB_EMAIL") or "").strip()
    discord_email = (os.getenv("DISCORD_EMAIL") or "").strip()
    linkedin_email = (os.getenv("LINKEDIN_EMAIL") or "").strip()

    return {
        "whatsapp": {
            "connected": wa_logged_in or SESSION_DIR.exists(),
            "live": wa_logged_in,
            "auto_reply_enabled": whatsapp_manager.auto_reply_enabled,
            "contacts_count": len(list_contacts()),
        },
        "email": {
            "connected": gmail_oauth_ready or smtp_ready,
            "gmail_oauth": gmail_oauth_ready,
            "gmail_account": getattr(gmail_agent, "_user_email", None) or smtp_user or None,
            "smtp_ready": smtp_ready,
            "smtp_host": getattr(settings, "SMTP_HOST", "smtp.gmail.com"),
            "smtp_port": getattr(settings, "SMTP_PORT", 587),
            "smtp_user": smtp_user,
        },
        "discord": {
            "connected": bool(
                (discord_agent and discord_agent.state == AgentState.CONNECTED)
                or bool(discord_email)
                or has_saved_session("discord")
            ),
            "email": discord_email,
            "session_saved": has_saved_session("discord"),
            "token_configured": _is_real_secret(getattr(settings, "DISCORD_BOT_TOKEN", "")),
            "state": discord_agent.state.value if discord_agent else "unavailable",
        },
        "linkedin": {
            "connected": bool(
                (linkedin_agent and linkedin_agent.state == AgentState.CONNECTED)
                or bool(linkedin_email)
                or has_saved_session("linkedin")
            ),
            "email": linkedin_email,
            "session_saved": has_saved_session("linkedin"),
            "token_configured": _is_real_secret(getattr(settings, "LINKEDIN_ACCESS_TOKEN", "")),
            "state": linkedin_agent.state.value if linkedin_agent else "unavailable",
        },
        "calendar": {
            "connected": cal_ready,
        },
        "github": {
            "connected": _is_real_secret(github_token) or bool(github_email) or bool(github_user) or has_saved_session("github"),
            "username": github_user,
            "email": github_email,
            "session_saved": has_saved_session("github"),
        },
        "social_platforms": social_platforms,
        "job_platforms": job_platforms,
    }


@router.post("/connections/connect")
async def connect_platform(req: PlatformConnectRequest):
    """Save email/browser/token credentials and connect/update a platform."""
    p = req.platform.strip().lower()
    fields = req.fields or {}

    if p == "discord":
        email = str(fields.get("email", "")).strip()
        token = str(fields.get("bot_token", "")).strip()
        if not email and (not token or len(token) < 20):
            raise HTTPException(status_code=400, detail="Provide your Discord Email (or Bot Token).")
        updates = {}
        if email:
            updates["DISCORD_EMAIL"] = email
        if token and len(token) >= 20:
            updates["DISCORD_BOT_TOKEN"] = token
        _upsert_env_vars(updates)
        if token and len(token) >= 20:
            agent = agent_manager.get("discord")
            if agent:
                await agent.disconnect()
                await agent.connect()
        return {"status": "ok", "platform": "discord", "message": f"Discord connected ({email or 'bot token'})."}

    if p == "linkedin":
        email = str(fields.get("email", "")).strip()
        token = str(fields.get("access_token", "")).strip()
        if not email and (not token or len(token) < 15):
            raise HTTPException(status_code=400, detail="Provide your LinkedIn Email (or OAuth2 Token).")
        updates = {}
        if email:
            updates["LINKEDIN_EMAIL"] = email
        if token and len(token) >= 15:
            updates["LINKEDIN_ACCESS_TOKEN"] = token
        _upsert_env_vars(updates)
        if token and len(token) >= 15:
            agent = agent_manager.get("linkedin")
            if agent:
                await agent.disconnect()
                await agent.connect()
        return {
            "status": "ok",
            "platform": "linkedin",
            "message": f"LinkedIn connected ({email or 'token'}).",
        }

    if p == "smtp":
        updates = {}
        if fields.get("smtp_host"):
            updates["SMTP_HOST"] = str(fields["smtp_host"]).strip()
        if fields.get("smtp_port"):
            updates["SMTP_PORT"] = str(fields["smtp_port"]).strip()
        if fields.get("smtp_user"):
            updates["SMTP_USER"] = str(fields["smtp_user"]).strip()
        if fields.get("smtp_password") and not str(fields["smtp_password"]).startswith("*"):
            updates["SMTP_PASSWORD"] = str(fields["smtp_password"]).strip()
        if not updates:
            raise HTTPException(status_code=400, detail="No SMTP fields provided.")
        _upsert_env_vars(updates)
        return {"status": "ok", "platform": "smtp", "message": "SMTP email settings saved."}

    if p == "github":
        email = str(fields.get("email", "")).strip()
        username = str(fields.get("username", "")).strip()
        token = str(fields.get("token", "")).strip()
        updates = {}
        if email:
            updates["GITHUB_EMAIL"] = email
        if username:
            updates["GITHUB_USERNAME"] = username
        if token and not token.startswith("*"):
            updates["GITHUB_TOKEN"] = token
        if not updates:
            raise HTTPException(status_code=400, detail="Provide GitHub Email, username, or PAT.")
        _upsert_env_vars(updates)
        return {"status": "ok", "platform": "github", "message": f"GitHub connected ({email or username or 'PAT'})."}

    if p in DEFAULT_SOCIAL_PLATFORMS:
        social_cfg = _load_json(SOCIAL_PLATFORMS_PATH, DEFAULT_SOCIAL_PLATFORMS)
        entry = dict(social_cfg.get(p, DEFAULT_SOCIAL_PLATFORMS[p]))
        entry["email"] = str(fields.get("email", entry.get("email", ""))).strip()
        entry["handle"] = str(fields.get("handle", entry.get("handle", ""))).strip()
        entry["profile_url"] = str(fields.get("profile_url", entry.get("profile_url", ""))).strip()
        entry["connected"] = bool(
            fields.get("connected", bool(entry["email"] or entry["handle"] or entry["profile_url"]))
        )
        social_cfg[p] = entry
        _save_json(SOCIAL_PLATFORMS_PATH, social_cfg)
        return {"status": "ok", "platform": p, "data": entry, "message": f"{entry['name']} connected!"}

    if p in DEFAULT_JOB_PLATFORMS:
        jobs_cfg = _load_json(JOB_PLATFORMS_PATH, DEFAULT_JOB_PLATFORMS)
        entry = dict(jobs_cfg.get(p, DEFAULT_JOB_PLATFORMS[p]))
        entry["email"] = str(fields.get("email", entry.get("email", ""))).strip()
        entry["profile_url"] = str(fields.get("profile_url", entry.get("profile_url", ""))).strip()
        entry["target_role"] = str(fields.get("target_role", entry.get("target_role", ""))).strip()
        entry["connected"] = bool(
            fields.get("connected", bool(entry["email"] or entry["profile_url"] or entry["target_role"]))
        )
        jobs_cfg[p] = entry
        _save_json(JOB_PLATFORMS_PATH, jobs_cfg)
        return {"status": "ok", "platform": p, "data": entry, "message": f"{entry['name']} connected!"}

    raise HTTPException(status_code=400, detail=f"Unsupported platform '{req.platform}'.")


@router.get("/connections/browser-login/{platform}")
@router.get("/connections/social/login/{platform}")
async def login_platform_browser(platform: str):
    """Open a persistent Playwright browser window so the user can log in via email for any platform."""
    p = platform.strip().lower()
    from app.services.social_session_service import PLATFORM_LOGIN_URLS, open_social_login
    if p not in PLATFORM_LOGIN_URLS:
        raise HTTPException(status_code=400, detail=f"Unsupported platform '{platform}'.")

    res = open_social_login(p)
    if p in DEFAULT_SOCIAL_PLATFORMS:
        social_cfg = _load_json(SOCIAL_PLATFORMS_PATH, DEFAULT_SOCIAL_PLATFORMS)
        entry = dict(social_cfg.get(p, DEFAULT_SOCIAL_PLATFORMS[p]))
        entry["connected"] = True
        social_cfg[p] = entry
        _save_json(SOCIAL_PLATFORMS_PATH, social_cfg)
    elif p in DEFAULT_JOB_PLATFORMS:
        jobs_cfg = _load_json(JOB_PLATFORMS_PATH, DEFAULT_JOB_PLATFORMS)
        entry = dict(jobs_cfg.get(p, DEFAULT_JOB_PLATFORMS[p]))
        entry["connected"] = True
        jobs_cfg[p] = entry
        _save_json(JOB_PLATFORMS_PATH, jobs_cfg)
    return res


@router.post("/connections/disconnect/{platform}")
async def disconnect_platform(platform: str):
    """Disconnect a social, dev, or job platform."""
    from app.services.social_session_service import clear_social_session
    p = platform.strip().lower()
    if p == "discord":
        clear_social_session("discord")
        _upsert_env_vars({"DISCORD_BOT_TOKEN": "your_discord_bot_token_here", "DISCORD_EMAIL": ""})
        agent = agent_manager.get("discord")
        if agent:
            await agent.disconnect()
        return {"status": "disconnected", "platform": "discord"}

    if p == "linkedin":
        clear_social_session("linkedin")
        _upsert_env_vars({"LINKEDIN_ACCESS_TOKEN": "your_linkedin_access_token_here", "LINKEDIN_EMAIL": ""})
        agent = agent_manager.get("linkedin")
        if agent:
            await agent.disconnect()
        return {"status": "disconnected", "platform": "linkedin"}

    if p == "github":
        clear_social_session("github")
        _upsert_env_vars({"GITHUB_TOKEN": "", "GITHUB_USERNAME": "", "GITHUB_EMAIL": ""})
        return {"status": "disconnected", "platform": "github"}

    if p in DEFAULT_SOCIAL_PLATFORMS:
        clear_social_session(p)
        social_cfg = _load_json(SOCIAL_PLATFORMS_PATH, DEFAULT_SOCIAL_PLATFORMS)
        if p in social_cfg:
            social_cfg[p]["connected"] = False
            social_cfg[p]["session_saved"] = False
            _save_json(SOCIAL_PLATFORMS_PATH, social_cfg)
        return {"status": "disconnected", "platform": p}

    if p in DEFAULT_JOB_PLATFORMS:
        clear_social_session(p)
        jobs_cfg = _load_json(JOB_PLATFORMS_PATH, DEFAULT_JOB_PLATFORMS)
        if p in jobs_cfg:
            jobs_cfg[p]["connected"] = False
            jobs_cfg[p]["session_saved"] = False
            _save_json(JOB_PLATFORMS_PATH, jobs_cfg)
        return {"status": "disconnected", "platform": p}

    raise HTTPException(status_code=400, detail=f"Cannot disconnect '{platform}'.")


@router.get("/settings")
async def get_app_settings():
    """Return KRONOS configuration & masked API keys."""
    from app.services.conversation_memory import conversation_memory

    cfg = _load_json(SETTINGS_PATH, DEFAULT_APP_SETTINGS)
    return {
        **cfg,
        "gemini_api_key_masked": _mask_secret(getattr(settings, "GEMINI_API_KEY", "")),
        "groq_api_key_masked": _mask_secret(getattr(settings, "GROQ_API_KEY", "")),
        "ntfy_topic": getattr(settings, "NTFY_TOPIC", "") or "",
        "remote_access_on_boot": bool(getattr(settings, "REMOTE_ACCESS_ON_BOOT", False)),
        "discord_token_masked": _mask_secret(getattr(settings, "DISCORD_BOT_TOKEN", "")),
        "linkedin_token_masked": _mask_secret(getattr(settings, "LINKEDIN_ACCESS_TOKEN", "")),
        "smtp_password_masked": _mask_secret(getattr(settings, "SMTP_PASSWORD", "")),
        "memory_recent_turns": len(conversation_memory.recent),
        "memory_archived_turns": len(conversation_memory.archive),
    }


@router.post("/settings")
async def save_app_settings(req: AppSettingsRequest):
    """Persist KRONOS settings and optional AI API keys."""
    cfg = {
        "assistant_name": req.assistant_name.strip() or "KRONOS",
        "user_name": req.user_name.strip() or "Krushna",
        "default_voice_mode": req.default_voice_mode if req.default_voice_mode in ("push_to_talk", "wake_word") else "push_to_talk",
        "response_language": req.response_language.strip().lower() if req.response_language.strip().lower() in SUPPORTED_LANGUAGES else "auto",
        "tts_enabled": bool(req.tts_enabled),
        "whatsapp_auto_reply_on_boot": bool(req.whatsapp_auto_reply_on_boot),
        "context_window_turns": max(4, min(40, int(req.context_window_turns))),
    }
    _save_json(SETTINGS_PATH, cfg)

    env_updates: Dict[str, str] = {}
    if req.gemini_api_key.strip() and "..." not in req.gemini_api_key:
        env_updates["GEMINI_API_KEY"] = req.gemini_api_key.strip()
    if req.groq_api_key.strip() and "..." not in req.groq_api_key:
        env_updates["GROQ_API_KEY"] = req.groq_api_key.strip()
    if req.ntfy_topic.strip():
        env_updates["NTFY_TOPIC"] = req.ntfy_topic.strip()
    env_updates["REMOTE_ACCESS_ON_BOOT"] = "true" if req.remote_access_on_boot else "false"
    if env_updates:
        _upsert_env_vars(env_updates)

    logger.info("[Settings] Saved KRONOS user settings.")
    return {"status": "saved", "settings": cfg}


@router.post("/settings/clear-memory")
async def clear_conversation_memory():
    """Clear recent and archived KRONOS conversation memory."""
    from app.services.conversation_memory import conversation_memory

    conversation_memory.recent = []
    conversation_memory.archive = []
    conversation_memory._save()
    return {"status": "cleared", "message": "Conversation memory cleared, sir."}


async def build_briefing_text() -> Dict[str, Any]:
    """Assemble live briefing covering unread Gmail, WhatsApp status, and Calendar."""
    from app.services.gmail_service import fetch_inbox_summary
    from app.services.whatsapp_service import whatsapp_manager, _load_chat_history
    from app.services.calendar_service import calendar_service

    # 1. Unread Gmail
    gmail_summary = await fetch_inbox_summary("unread emails", max_results=5)

    # 2. WhatsApp summary
    wa_logged_in = await whatsapp_manager.is_logged_in()
    wa_hist = _load_chat_history()
    wa_contacts_recent = list(wa_hist.keys())[-5:]

    # 3. Calendar
    cal_creds = calendar_service.get_credentials(interactive=False)
    cal_line = (
        calendar_service.get_today_summary()
        if (cal_creds and cal_creds.valid)
        else "Google Calendar not authorized yet (authorize in Connections)."
    )

    lines = ["Good day, sir. Here is your KRONOS live briefing:"]
    lines.append("\n📧 **Unread Emails:**\n" + gmail_summary)
    lines.append(
        f"\n💬 **WhatsApp:** {'Logged in' if wa_logged_in else 'Standby'} • "
        f"Auto-Reply: {'ON' if whatsapp_manager.auto_reply_enabled else 'OFF'}"
        + (f" • Recent chats: {', '.join(wa_contacts_recent)}" if wa_contacts_recent else "")
    )
    lines.append(f"\n📅 **Calendar:** {cal_line}")

    return {
        "briefing": "\n".join(lines),
        "whatsapp_auto_reply": whatsapp_manager.auto_reply_enabled,
        "calendar_authorized": bool(cal_creds and cal_creds.valid),
    }


@router.get("/briefing")
async def get_startup_briefing():
    """Return live startup briefing (unread emails, WhatsApp, Calendar)."""
    return await build_briefing_text()


@router.post("/remote/start")
async def start_remote_control_tunnel():
    """Expose KRONOS dashboard via ngrok HTTPS URL and notify Krushna's phone."""
    try:
        from pyngrok import ngrok
        from app.services.notification_service import send_mobile_notification

        for t in ngrok.get_tunnels():
            ngrok.disconnect(t.public_url)
        tunnel = ngrok.connect(8000, "http")
        public_url = tunnel.public_url

        await send_mobile_notification(
            title="KRONOS Remote Control Live",
            message=f"Control your PC from anywhere: {public_url}",
            priority="high",
            tags="iphone,rocket",
            click_url=public_url,
        )
        return {"status": "live", "remote_url": public_url}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to start remote tunnel: {e}")
