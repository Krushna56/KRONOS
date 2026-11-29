"""
LLM Service — Gemini AI Integration
Provides a unified async interface for generating AI responses.
Uses Google Gemini REST API via httpx (no deprecated SDK) with graceful fallback logging.
"""

import os
import logging
from typing import Optional
import httpx

logger = logging.getLogger(__name__)


class LLMService:
    """
    Async LLM service backed by Google Gemini Flash REST API.

    Model: gemini-flash-lite-latest (fast, low-cost, high quality)
    Fallback: Returns a polite error string if the API is unavailable.
    """

    MODEL_NAME = "gemini-flash-lite-latest"

    def __init__(self, api_key: Optional[str] = None):
        # Prefer explicit key → settings → env var
        if api_key:
            self.api_key = api_key
        else:
            try:
                from app.core.config import settings
                self.api_key = settings.GEMINI_API_KEY or os.getenv("GEMINI_API_KEY", "")
            except Exception:
                self.api_key = os.getenv("GEMINI_API_KEY", "")
        self.api_key = (self.api_key or "").strip()

        if self.api_key:
            logger.info(f"[LLMService] Gemini '{self.MODEL_NAME}' initialized (REST).")
        else:
            logger.warning(
                "[LLMService] GEMINI_API_KEY not set — LLM will return fallback responses."
            )

    async def generate_response(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> str:
        """
        Generate a response from Gemini.

        Args:
            prompt:        The user / conversation turn content.
            system_prompt: Optional system/persona instructions.
            temperature:   Creativity dial (0.0 = deterministic, 1.0 = creative).
            max_tokens:    Maximum output tokens.

        Returns:
            AI-generated response string.
        """
        if not self.api_key:
            logger.warning("[LLMService] No API key available — returning fallback.")
            return (
                "I'm currently unable to process that request. "
                "Please ensure the GEMINI_API_KEY is configured."
            )

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.MODEL_NAME}:generateContent?key={self.api_key}"
        )
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        if system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json()

            parts = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])
            )
            text = (parts[0].get("text", "") if parts else "").strip()
            if not text:
                logger.warning("[LLMService] Gemini returned empty response.")
                return "I didn't have a response for that. Could you rephrase?"

            logger.info(f"[LLMService] Generated {len(text)} chars via Gemini.")
            return text

        except Exception as e:
            logger.error(f"[LLMService] Generation error: {e}")
            return (
                "I encountered an error while generating a response. "
                "Please try again shortly."
            )


# ── Global singleton ────────────────────────────────────────────────────────
llm_service = LLMService()
