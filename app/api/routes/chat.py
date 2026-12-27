from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.db.session import get_db
from app.db.models.user import User
from app.db.models.conversation import ChatConversation, ChatMessage

from app.schemas.chat_schema import (
    ConversationCreate,
    ConversationResponse,
    MessageCreate,
    MessageResponse
)

from app.auth.jwt_bearer import get_current_user

router = APIRouter(
    prefix="/api/chat",
    tags=["Chat"]
)


# =========================================================
# CREATE CONVERSATION
# =========================================================

@router.post(
    "/conversations",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED
)
async def create_conversation(
    conv_in: ConversationCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Create a new conversation for the authenticated user.
    """

    title = conv_in.title or "New Conversation"

    new_conv = ChatConversation(
        title=title,
        user_id=current_user.id
    )

    db.add(new_conv)

    await db.commit()
    await db.refresh(new_conv)

    return new_conv


# =========================================================
# LIST CONVERSATIONS
# =========================================================

@router.get(
    "/conversations",
    response_model=List[ConversationResponse]
)
async def list_conversations(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get all conversations for the authenticated user.
    """

    query = (
        select(ChatConversation)
        .where(ChatConversation.user_id == current_user.id)
        .order_by(ChatConversation.created_at.desc())
    )

    result = await db.execute(query)

    conversations = result.scalars().all()

    return conversations


# =========================================================
# GET CONVERSATION MESSAGES
# =========================================================

@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=List[MessageResponse]
)
async def get_messages(
    conversation_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get all messages from a conversation.
    """

    # Verify ownership
    query = select(ChatConversation).where(
        ChatConversation.id == conversation_id,
        ChatConversation.user_id == current_user.id
    )

    result = await db.execute(query)

    conversation = result.scalars().first()

    if not conversation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found"
        )

    # Fetch messages
    msg_query = (
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.created_at.asc())
    )

    msg_result = await db.execute(msg_query)

    messages = msg_result.scalars().all()

    return messages


# =========================================================
# POST MESSAGE
# =========================================================

@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=MessageResponse
)
async def post_message(
    conversation_id: int,
    msg_in: MessageCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Post a user message and generate assistant response.
    """

    # Verify ownership
    query = select(ChatConversation).where(
        ChatConversation.id == conversation_id,
        ChatConversation.user_id == current_user.id
    )

    result = await db.execute(query)

    conversation = result.scalars().first()

    if not conversation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found"
        )

    # ============================================
    # SAVE USER MESSAGE
    # ============================================

    user_message = ChatMessage(
        conversation_id=conversation_id,
        sender="user",
        content=msg_in.content
    )

    db.add(user_message)

    await db.commit()
    await db.refresh(user_message)

    # ============================================
    # GENERATE AI RESPONSE VIA UNIFIED PIPELINE
    # ============================================
    hist_result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.created_at.desc())
        .limit(10)
    )
    recent_msgs = list(reversed(hist_result.scalars().all()))
    conv_context = "\n".join(
        f"{m.sender}: {m.content}" for m in recent_msgs[:-1]
    )

    ai_response_content = await clone_engine.generate_reply(
        incoming_message=msg_in.content,
        channel="chat",
        caller_name=current_user.username,
        context=conv_context or None,
        user_id=current_user.id,
    )

    # ============================================
    # SAVE ASSISTANT MESSAGE
    # ============================================

    assistant_message = ChatMessage(
        conversation_id=conversation_id,
        sender="assistant",
        content=ai_response_content
    )

    db.add(assistant_message)

    await db.commit()
    await db.refresh(assistant_message)

    # Return user message
    return user_message


# =========================================================
# FAST CLONE ASK (FOR UI / ROBOT / VOICE / CALLS)
# =========================================================

from pydantic import BaseModel
from typing import Optional
import sys, io
from app.core.logger import logger
from app.persona.clone_engine import clone_engine

# Force UTF-8 stdout so emoji prints never crash on Windows cp1252
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
elif hasattr(sys.stdout, 'buffer'):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

from app.auth.jwt_bearer import get_optional_current_user
from app.db.models.user import User

class AskRequest(BaseModel):
    message: str
    channel: Optional[str] = "voice"
    language: Optional[str] = None
    caller_name: Optional[str] = None
    context: Optional[str] = None

@router.post("/ask")
async def ask_clone(
    request: AskRequest,
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    """
    Direct endpoint for Voice UI, Mini Robot, or Telephony to get a response
    in Krushna's exact authentic tone.
    """
    logger.info(f"📥 [USER QUESTION] [{(request.channel or 'voice').upper()}]: \"{request.message}\"")

    try:
        reply = await asyncio.wait_for(
            clone_engine.generate_reply(
                incoming_message=request.message,
                channel=request.channel or "voice",
                caller_name=request.caller_name,
                context=request.context,
                language=request.language,
                user_id=current_user.id if current_user else None,
            ),
            timeout=30
        )
    except asyncio.TimeoutError:
        logger.warning("generate_reply timed out, using fallback message")
        reply = "Iâ€™m currently experiencing a brief delay. Please try again shortly."


    logger.info(f"ðŸ¤– [CLONE REPLY] [{request.channel.upper()}]: \"{reply}\"")
    
    return {"reply": reply, "channel": request.channel}


# =========================================================
# REAL-TIME STREAMING ENDPOINT (SSE) â€” token by token
# =========================================================

from fastapi.responses import StreamingResponse
import asyncio
import json

@router.post("/ask-stream")
async def ask_clone_stream(
    request: AskRequest,
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    """
    Real-time SSE streaming endpoint. Streams reply word-by-word for instant UI updates.
    """
    active_user_id = current_user.id if current_user else None
    logger.info(f"📥 [STREAM QUESTION] [{(request.channel or 'voice').upper()}]: \"{request.message}\"")

    async def event_generator():
        import os, httpx
        streamed = False
        from app.core.config import settings
        from app.services.conversation_memory import conversation_memory
        gemini_key = (getattr(settings, "GEMINI_API_KEY", "") or os.getenv("GEMINI_API_KEY", "")).strip()

        # Check Google Calendar event creation intent
        try:
            from app.services.calendar_service import try_handle_calendar_command
            cal_reply = await try_handle_calendar_command(request.message)
            if cal_reply:
                conversation_memory.add_turn("user", request.message, channel=request.channel or "voice")
                conversation_memory.add_turn("model", cal_reply, channel=request.channel or "voice")
                words = cal_reply.split(" ")
                for i, word in enumerate(words):
                    token = word + (" " if i < len(words) - 1 else "")
                    yield f"data: {json.dumps({'token': token, 'done': False})}\n\n"
                yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"
                return
        except Exception as e:
            logger.warning(f"Failed to handle calendar command in stream: {e}")

        # Check on-demand Screen Reader / Reply Drafter intent
        try:
            from app.services.screen_assist_service import try_handle_screen_command
            screen_reply = await try_handle_screen_command(request.message)
            if screen_reply:
                conversation_memory.add_turn("user", request.message, channel=request.channel or "voice")
                conversation_memory.add_turn("model", screen_reply, channel=request.channel or "voice")
                words = screen_reply.split(" ")
                for i, word in enumerate(words):
                    token = word + (" " if i < len(words) - 1 else "")
                    yield f"data: {json.dumps({'token': token, 'done': False})}\n\n"
                yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"
                return
        except Exception as e:
            logger.warning(f"Failed to handle screen command in stream: {e}")

        # Check PC / Browser / File automation intent first
        try:
            from app.services.system_automation_service import try_handle_system_command
            sys_reply = await try_handle_system_command(request.message)
            if sys_reply:
                conversation_memory.add_turn("user", request.message, channel=request.channel or "voice")
                conversation_memory.add_turn("model", sys_reply, channel=request.channel or "voice")
                words = sys_reply.split(" ")
                for i, word in enumerate(words):
                    token = word + (" " if i < len(words) - 1 else "")
                    yield f"data: {json.dumps({'token': token, 'done': False})}\n\n"
                yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"
                return
        except Exception as e:
            logger.warning(f"Failed to handle system command in stream: {e}")

        # Check WhatsApp Web action intent
        try:
            from app.services.whatsapp_service import try_handle_whatsapp
            wa_reply = await try_handle_whatsapp(request.message)
            if wa_reply:
                conversation_memory.add_turn("user", request.message, channel=request.channel or "voice")
                conversation_memory.add_turn("model", wa_reply, channel=request.channel or "voice")
                words = wa_reply.split(" ")
                for i, word in enumerate(words):
                    token = word + (" " if i < len(words) - 1 else "")
                    yield f"data: {json.dumps({'token': token, 'done': False})}\n\n"
                yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"
                return
        except Exception as e:
            logger.warning(f"Failed to handle WhatsApp in stream: {e}")

        # Check send-email action intent first
        try:
            from app.services.gmail_service import try_handle_send_email
            send_reply = await try_handle_send_email(request.message)
            if send_reply:
                conversation_memory.add_turn("user", request.message, channel=request.channel or "voice")
                conversation_memory.add_turn("model", send_reply, channel=request.channel or "voice")
                words = send_reply.split(" ")
                for i, word in enumerate(words):
                    token = word + (" " if i < len(words) - 1 else "")
                    yield f"data: {json.dumps({'token': token, 'done': False})}\n\n"
                yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"
                return
        except Exception as e:
            logger.warning(f"Failed to handle send-email in stream: {e}")

        # Unified Intelligence Pipeline for streaming: Router -> Retrieval -> Ranking -> Persona
        from app.api.routes.connections_routes import build_language_directive
        from app.services.intelligence_pipeline import intelligence_pipeline

        base_system = clone_engine.profile.to_system_prompt_directive()
        lang_dir = build_language_directive(request.language)
        if lang_dir:
            base_system += f"\n{lang_dir}"
        if request.channel == "call":
            base_system += "\n[CALL SCENARIO]: Be very brief and conversational."

        system, user_prompt, _, _ = await intelligence_pipeline.prepare_context(
            user_input=request.message,
            base_persona_prompt=base_system,
            user_id=active_user_id,
            channel=request.channel or "voice",
            caller_name=request.caller_name,
            extra_context=request.context,
            language=request.language,
        )

        if gemini_key:
            from app.services.conversation_memory import get_conversation_memory
            conv_mem = get_conversation_memory(active_user_id)
            payload = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": conv_mem.build_gemini_contents(user_prompt),
                "generationConfig": {"temperature": 0.8, "maxOutputTokens": 2048}
            }
            models_to_try = [
                "gemini-flash-lite-latest",
                "gemini-3.1-flash-lite",
                "gemini-3.5-flash-lite",
                "gemini-3.6-flash"
            ]
            for model_name in models_to_try:
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:streamGenerateContent?alt=sse&key={gemini_key}"
                )
                try:
                    async with httpx.AsyncClient(timeout=6.0) as client:
                        async with client.stream("POST", url, json=payload) as resp:
                            if resp.status_code == 200:
                                buffer = ""
                                async for line in resp.aiter_lines():
                                    if line.startswith("data:"):
                                        raw = line[5:].strip()
                                        if not raw or raw == "[DONE]":
                                            continue
                                        try:
                                            chunk = json.loads(raw)
                                            parts = (
                                                chunk.get("candidates", [{}])[0]
                                                .get("content", {})
                                                .get("parts", [{}])
                                            )
                                            token = parts[0].get("text", "") if parts else ""
                                            if token:
                                                buffer += token
                                                yield f"data: {json.dumps({'token': token, 'done': False})}\n\n"
                                        except Exception:
                                            pass
                                final_text = buffer.strip()
                                if final_text:
                                    ch = request.channel or "voice"
                                    from app.services.conversation_memory import get_conversation_memory
                                    conv_mem = get_conversation_memory(active_user_id)
                                    conv_mem.add_turn("user", request.message, channel=ch)
                                    conv_mem.add_turn("model", final_text, channel=ch)
                                    intelligence_pipeline.schedule_extraction(
                                        request.message, final_text, channel=ch, user_id=active_user_id
                                    )
                                logger.info(f"🤖 [STREAM COMPLETED] [{model_name}]: \"{final_text}\"")
                                yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"
                                streamed = True
                                break
                            else:
                                logger.warning(f"[STREAM] {model_name} HTTP {resp.status_code}")
                except Exception as e:
                    logger.warning(f"[STREAM] {model_name} error: {e}")

        if not streamed:
            full_reply = await clone_engine.generate_reply(
                incoming_message=request.message,
                channel=request.channel or "voice",
                caller_name=request.caller_name,
                context=request.context,
                language=request.language,
                user_id=active_user_id,
            )
            logger.info(f"ðŸ¤– [FALLBACK STREAM]: \"{full_reply}\"")
            words = full_reply.split(" ")
            for i, word in enumerate(words):
                token = word + (" " if i < len(words) - 1 else "")
                yield f"data: {json.dumps({'token': token, 'done': False})}\n\n"
                await asyncio.sleep(0.04)
            yield f"data: {json.dumps({'token': '', 'done': True})}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


class SendEmailRequest(BaseModel):
    to: str
    subject: str
    body: str


@router.post("/send-email")
async def direct_send_email(req: SendEmailRequest):
    """Send an email directly via configured SMTP or Gmail API fallback."""
    from app.services.gmail_service import send_email
    try:
        return await send_email(req.to.strip(), req.subject.strip(), req.body.strip())
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))




