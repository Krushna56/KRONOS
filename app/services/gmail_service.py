"""
Live Gmail Inbox Reader Service
Allows KRONOS chat endpoints (/ask and /ask-stream) to query the user's
authenticated Gmail inbox in real time when asked about emails.
"""

import asyncio
import base64
import json
import os
import re
import smtplib
import time
from email.mime.text import MIMEText
from typing import Dict, Optional

import dns.resolver
import httpx

from app.core.config import settings
from app.core.logger import logger

EMAIL_KEYWORDS = (
    "email", "e-mail", "mail", "mails", "gmail", "inbox", "unread",
    "interview", "recruiter", "offer letter", "job mail", "message aaya",
)

SEND_ACTION_KEYWORDS = (
    "send", "bhejo", "bhej", "bhejdo", "bhej do", "forward", "reply to", "write an email", "compose"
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


def is_send_email_intent(message: str) -> bool:
    """Return True when the user is explicitly asking KRONOS to send an email."""
    q = (message or "").lower()
    has_email_word = any(w in q for w in ("email", "e-mail", "mail", "gmail"))
    has_send_word = any(w in q for w in SEND_ACTION_KEYWORDS)
    has_address = bool(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", message or ""))
    return has_send_word and (has_email_word or has_address)


def _send_via_smtp_sync(to_email: str, subject: str, body: str) -> Dict[str, str]:
    """Send an email using configured SMTP server (e.g. smtp.gmail.com:587)."""
    host = (getattr(settings, "SMTP_HOST", "") or "smtp.gmail.com").strip()
    port = int(getattr(settings, "SMTP_PORT", 587) or 587)
    user = (getattr(settings, "SMTP_USER", "") or "").strip()
    password = (getattr(settings, "SMTP_PASSWORD", "") or "").strip()
    from_name = (getattr(settings, "SMTP_FROM_NAME", "") or "KRONOS").strip()

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = f"{from_name} <{user}>"
    msg["To"] = to_email

    with smtplib.SMTP(host, port, timeout=15) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(user, password)
        server.sendmail(user, [to_email], msg.as_string())

    return {"status": "sent", "transport": f"SMTP ({host}:{port})", "to": to_email, "subject": subject}


def _send_via_gmail_api_sync(to_email: str, subject: str, body: str) -> Dict[str, str]:
    """Fallback: send email using the already-authenticated Gmail OAuth2 API."""
    service = _get_gmail_service()
    if service is None:
        raise RuntimeError(
            "Neither SMTP credentials nor Gmail OAuth token are configured."
        )

    profile = service.users().getProfile(userId="me").execute()
    sender_email = profile.get("emailAddress", "me")

    msg = MIMEText(body, "plain", "utf-8")
    msg["To"] = to_email
    msg["From"] = sender_email
    msg["Subject"] = subject

    raw_bytes = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    service.users().messages().send(userId="me", body={"raw": raw_bytes}).execute()

    return {"status": "sent", "transport": f"Gmail API ({sender_email})", "to": to_email, "subject": subject}


COMMON_DOMAIN_TYPOS = {
    "gamil.com": "gmail.com",
    "gmial.com": "gmail.com",
    "gmal.com": "gmail.com",
    "gnail.com": "gmail.com",
    "gmail.con": "gmail.com",
    "yaho.com": "yahoo.com",
    "yhoo.com": "yahoo.com",
    "outlok.com": "outlook.com",
    "hotmal.com": "hotmail.com",
    "hotmial.com": "hotmail.com",
    "iclod.com": "icloud.com",
}


def validate_recipient_email_sync(to_email: str) -> Optional[str]:
    """
    Validate recipient syntax, catch common domain typos, and verify DNS MX records.
    Returns an error/warning string if invalid, or None if valid.
    """
    addr = (to_email or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", addr):
        return f"'{addr}' is not a valid email address format."

    local, domain = addr.rsplit("@", 1)
    domain_lower = domain.lower()
    if domain_lower in COMMON_DOMAIN_TYPOS:
        suggestion = f"{local}@{COMMON_DOMAIN_TYPOS[domain_lower]}"
        return f"Domain '{domain}' looks like a typo. Did you mean '{suggestion}'?"

    try:
        answers = dns.resolver.resolve(domain_lower, "MX", lifetime=4.0)
        if not answers:
            return f"Domain '{domain}' has no mail servers (MX records) configured."
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers):
        return f"Domain '{domain}' does not exist or cannot receive emails (no MX record)."
    except Exception as e:
        logger.warning(f"[EmailValidator] DNS lookup skipped for {domain}: {e}")

    return None


def _check_recent_bounce_sync(to_email: str) -> Optional[str]:
    """Check Gmail inbox for an immediate bounce/delivery failure referencing to_email."""
    service = _get_gmail_service()
    if service is None:
        return None

    try:
        query = f"(from:mailer-daemon OR from:postmaster) \"{to_email}\" newer_than:1d"
        resp = service.users().messages().list(userId="me", q=query, maxResults=3).execute()
        messages = resp.get("messages", [])
        now_ms = int(time.time() * 1000)

        for item in messages:
            msg = service.users().messages().get(
                userId="me",
                id=item["id"],
                format="metadata",
                metadataHeaders=["Subject"],
            ).execute()
            internal_ms = int(msg.get("internalDate", "0"))
            # Only flag bounces from the last 90 seconds
            if now_ms - internal_ms <= 90_000:
                snippet = (msg.get("snippet") or "").strip()
                return snippet or "Delivery failure / Address not found bounce received from mail server."
    except Exception as e:
        logger.warning(f"[EmailValidator] Bounce check failed: {e}")

    return None


async def send_email(to_email: str, subject: str, body: str, check_bounce: bool = True) -> Dict[str, str]:
    """
    Validate recipient (syntax + typo + MX), send via SMTP or Gmail API,
    and verify no immediate bounce occurred.
    """
    validation_error = await asyncio.to_thread(validate_recipient_email_sync, to_email)
    if validation_error:
        raise ValueError(validation_error)

    smtp_user = (getattr(settings, "SMTP_USER", "") or "").strip()
    smtp_pass = (getattr(settings, "SMTP_PASSWORD", "") or "").strip()
    smtp_ready = bool(smtp_user and smtp_pass and not smtp_pass.startswith("your_"))

    res: Optional[Dict[str, str]] = None
    if smtp_ready:
        try:
            res = await asyncio.to_thread(_send_via_smtp_sync, to_email, subject, body)
            logger.info(f"[EmailSender] Sent via {res['transport']} to {to_email}")
        except Exception as e:
            logger.warning(f"[EmailSender] SMTP failed ({e}), trying Gmail API fallback...")

    if res is None:
        res = await asyncio.to_thread(_send_via_gmail_api_sync, to_email, subject, body)
        logger.info(f"[EmailSender] Sent via {res['transport']} to {to_email}")

    if check_bounce:
        await asyncio.sleep(3.5)
        bounce_reason = await asyncio.to_thread(_check_recent_bounce_sync, to_email)
        if bounce_reason:
            logger.warning(f"[EmailSender] Bounce detected for {to_email}: {bounce_reason}")
            res["status"] = "bounced"
            res["bounce_reason"] = bounce_reason

    return res


async def _extract_email_fields(user_message: str, recipient_email: str) -> Dict[str, str]:
    """Use Gemini REST API to compose clean subject & body from the user's request."""
    gemini_key = (getattr(settings, "GEMINI_API_KEY", "") or os.getenv("GEMINI_API_KEY", "")).strip()
    default_fields = {
        "to": recipient_email,
        "subject": "Message from Krushna",
        "body": user_message,
    }
    if not gemini_key:
        return default_fields

    prompt = (
        f"Extract the email subject and polished email body from this instruction by Krushna. "
        f"Recipient is {recipient_email}. Sign off as Krushna. "
        f"Return ONLY valid JSON with keys 'subject' and 'body'.\n\nInstruction: {user_message}"
    )
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-flash-lite-latest:generateContent?key={gemini_key}"
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.3,
            "responseMimeType": "application/json",
        },
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code == 200:
                data = resp.json()
                raw_text = (
                    data.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                )
                parsed = json.loads(raw_text)
                return {
                    "to": recipient_email,
                    "subject": str(parsed.get("subject") or default_fields["subject"]).strip(),
                    "body": str(parsed.get("body") or default_fields["body"]).strip(),
                }
    except Exception as e:
        logger.warning(f"[EmailSender] Gemini extraction fallback: {e}")

    return default_fields


async def try_handle_send_email(user_message: str) -> Optional[str]:
    """
    If user_message asks to send an email:
    - If recipient email address is missing, prompt for it.
    - Otherwise compose, send (SMTP or Gmail API), and return confirmation.
    """
    if not is_send_email_intent(user_message):
        return None

    match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", user_message or "")
    if not match:
        return (
            "Certainly, sir. Please provide the recipient's email address along with "
            "what you would like me to write, and I shall dispatch it immediately."
        )

    recipient = match.group(0)
    fields = await _extract_email_fields(user_message, recipient)
    try:
        result = await send_email(fields["to"], fields["subject"], fields["body"])
        if result.get("status") == "bounced":
            return (
                f"⚠️ Delivery failed, sir! The email address `{fields['to']}` bounced.\n"
                f"- **Reason:** {result.get('bounce_reason')}\n"
                "Please double-check the recipient email address and try again."
            )
        return (
            f"Done, sir. Email verified (MX valid, no bounce) and dispatched via {result['transport']}.\n"
            f"- **To:** {fields['to']}\n"
            f"- **Subject:** {fields['subject']}\n"
            f"- **Body:** {fields['body']}"
        )
    except ValueError as ve:
        return (
            f"❌ Email not sent, sir — invalid recipient address `{recipient}`.\n"
            f"- **Reason:** {ve}"
        )
    except Exception as e:
        logger.error(f"[EmailSender] Failed to send email: {e}")
        return (
            f"I attempted to send the email to {recipient}, sir, but encountered an error: {e}. "
            "Please verify your SMTP_PASSWORD (Gmail App Password) in .env or Gmail OAuth permissions."
        )
