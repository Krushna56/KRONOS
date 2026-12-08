"""
Mobile Push Notification Service (via ntfy.sh)
Sends instant push notifications to Krushna's phone whenever KRONOS:
- Boots up with a remote control URL + unread briefing
- Auto-replies on WhatsApp while Krushna is away
- Detects important incoming emails
"""

import os
from typing import Optional

import httpx

from app.core.config import settings
from app.core.logger import logger


def get_ntfy_topic() -> str:
    return (getattr(settings, "NTFY_TOPIC", "") or os.getenv("NTFY_TOPIC", "")).strip()


async def send_mobile_notification(
    title: str,
    message: str,
    priority: str = "default",
    tags: str = "robot",
    click_url: Optional[str] = None,
) -> bool:
    """Send a push notification to Krushna's phone via ntfy.sh."""
    topic = get_ntfy_topic()
    if not topic or topic.startswith("your_"):
        logger.debug("[Notify] NTFY_TOPIC not configured; skipping mobile push.")
        return False

    headers = {
        "Title": title[:120],
        "Priority": priority,
        "Tags": tags,
    }
    if click_url:
        headers["Click"] = click_url

    url = f"https://ntfy.sh/{topic}"
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(url, content=message.encode("utf-8"), headers=headers)
            if resp.status_code in (200, 201):
                logger.info(f"[Notify] Mobile push sent to topic '{topic}': {title}")
                return True
            logger.warning(f"[Notify] ntfy HTTP {resp.status_code}: {resp.text[:120]}")
    except Exception as e:
        logger.warning(f"[Notify] Failed sending mobile notification: {e}")
    return False
