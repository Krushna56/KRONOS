"""
WhatsApp Web API Routes
Direct endpoints for sending WhatsApp messages via Chrome WhatsApp Web
and managing saved WhatsApp contacts.
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services.whatsapp_service import (
    list_contacts,
    save_contact,
    send_whatsapp_message,
)

router = APIRouter(prefix="/api/whatsapp", tags=["WhatsApp"])


class WhatsAppSendRequest(BaseModel):
    to: str
    message: str


class WhatsAppContactRequest(BaseModel):
    name: str
    phone: str


@router.post("/send")
async def api_send_whatsapp(req: WhatsAppSendRequest):
    """Send a WhatsApp message via logged-in Chrome WhatsApp Web."""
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
