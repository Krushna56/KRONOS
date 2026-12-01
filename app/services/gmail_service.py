"""
Live Gmail Inbox Reader Service
Allows KRONOS chat endpoints (/ask and /ask-stream) to query the user's
authenticated Gmail inbox in real time when asked about emails.
"""

import asyncio
import os
from typing import Optional

from app.core.config import settings
from app.core.logger import logger

EMAIL_KEYWORDS = (
    "email", "e-mail", "mail", "mails", "gmail", "inbox", "unread",
    "interview", "recruiter", "offer letter", "job mail", "message aaya",
)

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.modify",
]


def is_email_intent(message: str) -> bool:
    """Return True when the user's message is asking about emails or inbox."""
    q = (message or "").lower()
    return any(kw in q for kw in EMAIL_KEYWORDS)


def _get_gmail_service():
    """Return an authenticated Gmail API resource if gmail_token.json is valid."""
    token_path = getattr(settings, "GMAIL_TOKEN_JSON", "gmail_token.json") or "gmail_token.json"
    if not os.path.exists(token_path):
        return None

    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(token_path, SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(token_path, "w") as f:
            f.write(creds.to_json())

    if not creds or not creds.valid:
        return None

    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _fetch_emails_sync(user_message: str, max_results: int = 8) -> str:
    """Synchronously fetch matching or recent inbox emails from Gmail."""
    service = _get_gmail_service()
    if service is None:
        return (
            "Gmail is not authenticated yet (gmail_token.json missing or expired). "
            "Ask the user to complete Gmail OAuth setup."
        )

    q_lower = (user_message or "").lower()
    search_terms = [
        term for term in ("interview", "recruiter", "offer", "hiring", "job", "meeting")
        if term in q_lower
    ]
    query: Optional[str] = " OR ".join(search_terms) if search_terms else None
    if "unread" in q_lower:
        query = f"is:unread ({query})" if query else "is:unread"

    list_kwargs = {"userId": "me", "maxResults": max_results}
    if query:
        list_kwargs["q"] = query
    else:
        list_kwargs["labelIds"] = ["INBOX"]

    resp = service.users().messages().list(**list_kwargs).execute()
    messages = resp.get("messages", [])

    # If a specific search returned nothing, also check the latest 5 inbox mails
    fallback_note = ""
    if not messages and query:
        fallback_note = f"No emails matched query '{query}'. Latest inbox emails:\n"
        resp = service.users().messages().list(
            userId="me", labelIds=["INBOX"], maxResults=5
        ).execute()
        messages = resp.get("messages", [])

    if not messages:
        return "Inbox is empty — no emails found."

    lines = []
    for item in messages[:max_results]:
        msg = service.users().messages().get(
            userId="me",
            id=item["id"],
            format="metadata",
            metadataHeaders=["From", "Subject", "Date"],
        ).execute()
        headers = {
            h["name"].lower(): h["value"]
            for h in msg.get("payload", {}).get("headers", [])
        }
        sender = headers.get("from", "Unknown")
        subject = headers.get("subject", "(No Subject)")
        date = headers.get("date", "")
        snippet = (msg.get("snippet") or "").strip().replace("\n", " ")[:180]
        is_unread = "UNREAD" in msg.get("labelIds", [])
        tag = "[UNREAD] " if is_unread else ""
        lines.append(f"- {tag}From: {sender} | Subject: {subject} | Date: {date} | Snippet: {snippet}")

    return fallback_note + "\n".join(lines)


async def fetch_inbox_summary(user_message: str, max_results: int = 8) -> str:
    """Async wrapper to fetch live Gmail inbox context without blocking the event loop."""
    try:
        return await asyncio.to_thread(_fetch_emails_sync, user_message, max_results)
    except Exception as e:
        logger.warning(f"[GmailService] Failed to fetch inbox summary: {e}")
        return f"Unable to read Gmail inbox right now: {e}"
