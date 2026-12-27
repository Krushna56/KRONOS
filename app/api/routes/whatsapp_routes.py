"""
WhatsApp Web API Routes
Endpoints for verified WhatsApp sending, one-time QR login, auto-reply watcher,
and saved WhatsApp contacts.
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services.whatsapp_service import (
    list_contacts,
    save_contact,
    send_whatsapp_message,
    whatsapp_manager,
)

router = APIRouter(prefix="/api/whatsapp", tags=["WhatsApp"])


class WhatsAppSendRequest(BaseModel):
    to: str
    message: str


class WhatsAppContactRequest(BaseModel):
    name: str
    phone: str


class WhatsAppApproveRequest(BaseModel):
    id: str
    reply: str


class WhatsAppDismissRequest(BaseModel):
    id: str


@router.get("/login")
async def api_whatsapp_login():
    """Open WhatsApp Web in a visible browser window for one-time QR scan."""
    return await whatsapp_manager.open_for_login()


@router.get("/status")
async def api_whatsapp_status():
    """Check WhatsApp Web login state and auto-reply watcher status."""
    logged_in = await whatsapp_manager.is_logged_in()
    return {
        "logged_in": logged_in,
        "auto_reply_enabled": whatsapp_manager.auto_reply_enabled,
    }


@router.post("/auto-reply/start")
async def api_start_auto_reply():
    """Enable 24/7 background auto-reply for unread WhatsApp messages."""
    return whatsapp_manager.start_auto_reply()


@router.post("/auto-reply/stop")
async def api_stop_auto_reply():
    """Disable background WhatsApp auto-reply."""
    return whatsapp_manager.stop_auto_reply()


@router.post("/send")
async def api_send_whatsapp(req: WhatsAppSendRequest):
    """Send a verified WhatsApp message via Playwright WhatsApp Web."""
    try:
        return await send_whatsapp_message(req.to, req.message)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/contacts")
async def api_list_contacts():
    """List saved WhatsApp contacts."""
    return {"contacts": list_contacts()}


@router.post("/contacts")
async def api_save_contact(req: WhatsAppContactRequest):
    """Save a WhatsApp contact name -> phone number."""
    try:
        return save_contact(req.name, req.phone)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@router.get("/pending-approvals")
async def api_pending_approvals():
    """List pending WhatsApp reply approvals (when user is in front of laptop)."""
    return {"approvals": whatsapp_manager.pending_approvals}


@router.get("/logs")
async def api_whatsapp_logs():
    """Return section-wise WhatsApp logs: auto_replied vs unread."""
    return whatsapp_manager.get_sectioned_logs()


@router.post("/pending-approvals/approve")
async def api_approve_pending(req: WhatsAppApproveRequest):
    """Send user-approved reply for a pending WhatsApp message."""
    try:
        return await whatsapp_manager.approve_pending_reply(req.id, req.reply)
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/pending-approvals/dismiss")
async def api_dismiss_pending(req: WhatsAppDismissRequest):
    """Dismiss a pending WhatsApp reply approval without sending."""
    return whatsapp_manager.dismiss_pending_reply(req.id)
