"""
Unified KRONOS Intelligence Pipeline
Single cross-device pipeline (Laptop / Android / Voice / Chat):
  Input Context Router -> Conversation + Screen/Voice/Mobile Context
  -> Memory Retrieval Engine (Redis Cache -> PostgreSQL + pgvector -> User-Isolated Local Backup)
  -> Memory Relevance & Ranking (Semantic + Keyword + Recency + Importance)
  -> Persona Engine -> LLM Reasoning Engine -> Response Generator
  -> Memory Extraction -> Persistent PostgreSQL + pgvector + Cache Invalidation
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Dict, List, Optional, Tuple

from app.core.logger import logger
from app.services.conversation_memory import get_conversation_memory

MEMORIES_BACKUP_DIR = Path(__file__).resolve().parents[2] / "data" / "memories"

_CALENDAR_KEYWORDS = (
    "calendar", "calender", "schedule", "plan", "plans", "meeting", "meetings",
    "aaj kya hai", "aaj kya karna", "agenda", "appointment", "routine", "aaj ka scene",
)

_FACT_TRIGGERS = (
    (re.compile(r"\b(?:remember(?: that)?|yaad rakh(?:na)?|note that)\s+(.{6,160})", re.I), "note"),
    (re.compile(r"\b(?:i prefer|i like|mujhe pasand|my favorite)\s+(.{4,120})", re.I), "preference"),
    (re.compile(r"\b(?:i am working on|working on|mera project|my project is|building)\s+(.{4,120})", re.I), "project"),
    (re.compile(r"\b(?:i know|i am skilled in|my skill(?:s)? (?:include|are)|i specialize in)\s+(.{3,120})", re.I), "skill"),
    (re.compile(r"\b(?:my goal is|i want to|i aim to|mera target)\s+(.{4,120})", re.I), "goal"),
    (re.compile(r"\b(?:i decided to|we decided to|decision is|finalized)\s+(.{4,120})", re.I), "decision"),
    (re.compile(r"\b(?:my interview|interview (?:is|on|at)|deadline (?:is|on))\s+(.{4,120})", re.I), "schedule"),
    (re.compile(r"\b(?:my (?:email|phone|number|college|company|role) is)\s+(.{3,100})", re.I), "profile"),
)

_IMPORTANCE_WEIGHTS: Dict[str, float] = {
    "decision": 0.25,
    "goal": 0.22,
    "schedule": 0.20,
    "project": 0.18,
    "skill": 0.15,
    "preference": 0.15,
    "profile": 0.15,
    "note": 0.12,
    "general": 0.08,
    "archive": 0.02,
}


@dataclass
class RoutedContext:
    user_input: str
    user_id: Optional[int]
    channel: str
    device_kind: str
    caller_name: Optional[str]
    language: Optional[str]
    conversation_turns: List[Dict[str, str]] = field(default_factory=list)
    device_context: str = ""
    is_direct_user_channel: bool = True


@dataclass
class RankedMemory:
    key: str
    value: str
    category: str
    source: str
    score: float
    updated_at: Optional[str] = None


def _user_backup_path(user_id: int) -> Path:
    return MEMORIES_BACKUP_DIR / f"user_{user_id}.json"


def _load_local_memories(user_id: Optional[int]) -> List[Dict[str, str]]:
    if user_id is None:
        return []
    path = _user_backup_path(user_id)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _delete_local_memory(user_id: Optional[int], key: str) -> bool:
    """Remove a deleted memory key from the user's local JSON backup so it can never resurrect."""
    if user_id is None or not key:
        return False
    try:
        path = _user_backup_path(user_id)
        if not path.exists():
            return False
        items = _load_local_memories(user_id)
        norm_key = key.strip().lower()
        filtered = [item for item in items if (item.get("key") or "").strip().lower() != norm_key]
        if len(filtered) == len(items):
            return False
        path.write_text(json.dumps(filtered, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception as exc:
        logger.warning(f"[IntelligencePipeline] Local memory delete failed: {exc}")
        return False


def _save_local_memory(user_id: Optional[int], key: str, value: str, category: str) -> bool:
    """Best-effort backup to user-isolated local JSON (disabled for unauthenticated users)."""
    if user_id is None:
        return False
    try:
        path = _user_backup_path(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        items = _load_local_memories(user_id)
        now = datetime.now(timezone.utc).isoformat()
        for item in items:
            if item.get("key") == key:
                if item.get("value", "").strip().lower() == value.strip().lower():
                    return False
                item["value"] = value
                item["category"] = category
                item["updated_at"] = now
                path.write_text(json.dumps(items[-200:], ensure_ascii=False, indent=2), encoding="utf-8")
                return True
        items.append({"key": key, "value": value, "category": category, "updated_at": now})
        path.write_text(json.dumps(items[-200:], ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception as exc:
        logger.warning(f"[IntelligencePipeline] Local memory backup failed: {exc}")
        return False


def _recency_boost(updated_at_iso: Optional[str]) -> float:
    if not updated_at_iso:
        return 0.0
    try:
        dt = datetime.fromisoformat(updated_at_iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age_days = max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0)
        return round(0.20 / (1.0 + age_days / 14.0), 3)
    except Exception:
        return 0.0


class InputContextRouter:
    """Stage B -> C + D: Routes user input into Conversation Context and Screen/Voice/Mobile Context."""

    async def route(
        self,
        user_input: str,
        user_id: Optional[int] = None,
        channel: str = "chat",
        caller_name: Optional[str] = None,
        extra_context: Optional[str] = None,
        language: Optional[str] = None,
    ) -> RoutedContext:
        ch = (channel or "chat").strip().lower()
        is_direct = ch in ("voice", "chat", "web", "mobile", "android")
        device_kind = (
            "mobile" if ch in ("mobile", "android")
            else "voice" if ch == "voice"
            else "whatsapp" if ch == "whatsapp"
            else "laptop"
        )

        conv_mem = get_conversation_memory(user_id)
        turns = conv_mem.get_window() if is_direct else []
        ctx_parts: List[str] = []
        if extra_context and extra_context.strip():
            ctx_parts.append(extra_context.strip())

        q_lower = (user_input or "").lower()
        if any(kw in q_lower for kw in _CALENDAR_KEYWORDS):
            try:
                from app.services.calendar_service import calendar_service
                cal_summary = calendar_service.get_today_summary()
                if cal_summary:
                    ctx_parts.append(f"[LIVE GOOGLE CALENDAR]:\n{cal_summary}")
            except Exception as exc:
                logger.warning(f"[InputContextRouter] Calendar fetch skipped: {exc}")

        try:
            from app.services.gmail_service import is_email_intent, fetch_inbox_summary
            if is_email_intent(user_input):
                gmail_summary = await fetch_inbox_summary(user_input)
                if gmail_summary:
                    ctx_parts.append(f"[LIVE GMAIL INBOX]:\n{gmail_summary}")
        except Exception as exc:
            logger.warning(f"[InputContextRouter] Gmail fetch skipped: {exc}")

        return RoutedContext(
            user_input=user_input,
            user_id=user_id,
            channel=ch,
            device_kind=device_kind,
            caller_name=caller_name,
            language=language,
            conversation_turns=turns,
            device_context="\n\n".join(ctx_parts),
            is_direct_user_channel=is_direct,
        )


class MemoryRetrievalEngine:
    """Stage E: Retrieves user-scoped memories from Redis cache, PostgreSQL + pgvector, and local backup."""

    async def retrieve(
        self,
        query: str,
        user_id: Optional[int],
        limit: int = 6,
    ) -> List[RankedMemory]:
        # Persistent memory is strictly disabled for unauthenticated users.
        if user_id is None:
            return []

        candidates: List[RankedMemory] = []
        pg_ok = False

        # 1. Optional Redis cache check for authenticated users (versioned to prevent stale hits)
        cache_key = None
        try:
            from app.memory.service import _get_cache_version
            from app.services.memory.redis_client import redis_client
            ver = await _get_cache_version(user_id)
            q_hash = hashlib.sha1((query or "").strip().lower().encode("utf-8")).hexdigest()[:16]
            cache_key = f"mem_search:{user_id}:v{ver}:{limit}:{q_hash}"
            cached_raw = await asyncio.wait_for(redis_client.get(cache_key), timeout=0.4)
            if cached_raw:
                cached_items = json.loads(cached_raw)
                return [RankedMemory(**item) for item in cached_items]
        except Exception:
            cache_key = None

        # 2. Primary persistent store: PostgreSQL + pgvector with actual cosine similarity scores
        try:
            from app.db.session import AsyncSessionLocal
            from app.memory.retrieval import retrieve_similar_memories_with_scores

            async def _query_pg():
                async with AsyncSessionLocal() as db:
                    return await retrieve_similar_memories_with_scores(
                        db, user_id=user_id, query=query, limit=limit
                    )

            scored_entries = await asyncio.wait_for(_query_pg(), timeout=2.0)
            pg_ok = True
            for entry, similarity in scored_entries:
                upd = entry.updated_at.isoformat() if getattr(entry, "updated_at", None) else None
                candidates.append(
                    RankedMemory(
                        key=entry.key,
                        value=entry.value,
                        category=entry.category or "general",
                        source="pgvector",
                        score=similarity,
                        updated_at=upd,
                    )
                )
        except Exception as exc:
            logger.debug(f"[MemoryRetrievalEngine] pgvector unavailable/skipped: {exc}")

        # 3. User-isolated local backup (ONLY used when pgvector is unreachable/failed — never resurrect deleted PG rows)
        if not pg_ok:
            for item in _load_local_memories(user_id):
                k = item.get("key", "")
                v = item.get("value", "")
                if k and v:
                    candidates.append(
                        RankedMemory(
                            key=k,
                            value=v,
                            category=item.get("category", "general"),
                            source="local_backup",
                            score=0.55,
                            updated_at=item.get("updated_at"),
                        )
                    )

        # 4. Populate Redis cache when pgvector succeeded
        if pg_ok and cache_key and candidates:
            try:
                from app.services.memory.redis_client import redis_client
                payload = json.dumps([c.__dict__ for c in candidates])
                await asyncio.wait_for(redis_client.set(cache_key, payload, ex=300), timeout=0.4)
            except Exception:
                pass

        # 5. User-scoped conversation archive keyword hits (separate from long-term memory)
        conv_mem = get_conversation_memory(user_id)
        for turn in conv_mem.search_archive(query, top_k=3):
            candidates.append(
                RankedMemory(
                    key=f"past_{turn.get('role', 'user')}",
                    value=turn.get("content", "")[:240],
                    category="archive",
                    source="archive",
                    score=0.35,
                    updated_at=turn.get("timestamp"),
                )
            )

        return candidates


class MemoryRelevanceRanker:
    """Stage F: Deduplicates and ranks by semantic similarity + keyword relevance + recency + importance."""

    def rank(self, query: str, candidates: List[RankedMemory], top_k: int = 6) -> List[RankedMemory]:
        tokens = {t for t in re.findall(r"[a-z0-9]{3,}", (query or "").lower())}
        dedup: Dict[str, RankedMemory] = {}

        for cand in candidates:
            sig = f"{cand.key.lower()}::{cand.value.strip().lower()[:80]}"
            haystack = f"{cand.key} {cand.value}".lower()
            overlap = sum(1 for t in tokens if t in haystack)
            keyword_boost = min(0.45, overlap * 0.14)
            recency = _recency_boost(cand.updated_at)
            importance = _IMPORTANCE_WEIGHTS.get((cand.category or "general").lower(), 0.08)
            total = round(cand.score + keyword_boost + recency + importance, 3)

            existing = dedup.get(sig)
            if existing is None or total > existing.score:
                dedup[sig] = RankedMemory(
                    key=cand.key,
                    value=cand.value,
                    category=cand.category,
                    source=cand.source,
                    score=total,
                    updated_at=cand.updated_at,
                )

        ranked = sorted(dedup.values(), key=lambda m: m.score, reverse=True)
        return ranked[:max(1, top_k)]


class MemoryExtractor:
    """Stage K -> L: Extracts durable facts and persists to PostgreSQL + pgvector (never interrupting chat)."""

    def extract_candidates(self, user_input: str) -> List[Tuple[str, str, str]]:
        text = (user_input or "").strip()
        if len(text) < 8:
            return []
        found: List[Tuple[str, str, str]] = []
        seen_keys = set()
        for pattern, category in _FACT_TRIGGERS:
            match = pattern.search(text)
            if match:
                val = match.group(1).strip().rstrip(".")
                if len(val) >= 4:
                    slug = re.sub(r"[^a-z0-9]+", "_", val.lower())[:40].strip("_") or "fact"
                    key = f"{category}_{slug}"
                    if key not in seen_keys:
                        seen_keys.add(key)
                        found.append((key, val, category))
        return found[:3]

    async def extract_and_persist(
        self,
        user_input: str,
        assistant_reply: str,
        channel: str = "chat",
        user_id: Optional[int] = None,
    ) -> int:
        # Persistent memory extraction is disabled for unauthenticated users.
        if user_id is None:
            return 0

        try:
            facts = self.extract_candidates(user_input)
            if not facts:
                return 0

            saved_count = 0
            for key, value, category in facts:
                pg_saved = False
                # 1. Persist to PostgreSQL + pgvector independently of local backup
                try:
                    from app.db.session import AsyncSessionLocal
                    from app.memory.service import save_memory

                    async def _persist_pg():
                        async with AsyncSessionLocal() as db:
                            await save_memory(db, user_id=user_id, key=key, value=value, category=category)

                    await asyncio.wait_for(_persist_pg(), timeout=2.5)
                    pg_saved = True
                except Exception as exc:
                    logger.debug(f"[MemoryExtractor] pgvector persist skipped ({key}): {exc}")

                # 2. Best-effort local backup mirror (independent of PG result)
                backup_saved = _save_local_memory(user_id, key, value, category)
                if pg_saved or backup_saved:
                    saved_count += 1

            return saved_count
        except Exception as exc:
            logger.warning(f"[MemoryExtractor] Non-fatal extraction error: {exc}")
            return 0


class IntelligencePipeline:
    """Unified orchestrator connecting Router -> Retrieval -> Ranking -> Persona -> Extraction."""

    def __init__(self) -> None:
        self.router = InputContextRouter()
        self.retriever = MemoryRetrievalEngine()
        self.ranker = MemoryRelevanceRanker()
        self.extractor = MemoryExtractor()

    async def prepare_context(
        self,
        user_input: str,
        base_persona_prompt: str,
        user_id: Optional[int] = None,
        channel: str = "chat",
        caller_name: Optional[str] = None,
        extra_context: Optional[str] = None,
        language: Optional[str] = None,
        memory_limit: int = 6,
    ) -> Tuple[str, str, RoutedContext, List[RankedMemory]]:
        routed = await self.router.route(
            user_input=user_input,
            user_id=user_id,
            channel=channel,
            caller_name=caller_name,
            extra_context=extra_context,
            language=language,
        )

        ranked_memories: List[RankedMemory] = []
        if routed.is_direct_user_channel:
            raw_memories = await self.retriever.retrieve(
                user_input, user_id=user_id, limit=memory_limit
            )
            ranked_memories = self.ranker.rank(user_input, raw_memories, top_k=memory_limit)

        system_prompt = base_persona_prompt
        if routed.is_direct_user_channel:
            conv_mem = get_conversation_memory(user_id)
            system_prompt += "\n" + conv_mem.build_memory_directive(user_input)
            if ranked_memories:
                mem_lines = "\n".join(
                    f"- [{m.category}/{m.source}] {m.key}: {m.value}"
                    for m in ranked_memories
                )
                system_prompt += (
                    "\n[RETRIEVED & RANKED LONG-TERM MEMORIES]:\n"
                    f"{mem_lines}\n"
                    "Use these memories naturally when relevant across laptop & mobile."
                )

        speaker_label = caller_name or (
            "Krushna (Sir)" if routed.is_direct_user_channel else "Contact"
        )
        user_prompt = f"[{routed.device_kind.upper()}] Message from {speaker_label}: \"{user_input}\""
        if routed.device_context:
            user_prompt += f"\nLive Context:\n{routed.device_context}"

        return system_prompt, user_prompt, routed, ranked_memories

    def schedule_extraction(
        self,
        user_input: str,
        assistant_reply: str,
        channel: str = "chat",
        user_id: Optional[int] = None,
    ) -> None:
        if channel not in ("voice", "chat", "web", "mobile", "android"):
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(
                self.extractor.extract_and_persist(
                    user_input, assistant_reply, channel=channel, user_id=user_id
                )
            )
        except RuntimeError:
            pass


intelligence_pipeline = IntelligencePipeline()
