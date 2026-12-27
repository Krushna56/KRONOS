import asyncio
import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger import logger
from app.db.models.memory import MemoryEntry
from app.ingestion.embedder import generate_embedding
from app.memory.retrieval import retrieve_similar_memories


async def _invalidate_user_cache(user_id: int) -> None:
    """Bump user's Redis memory cache version so stale search/list entries expire immediately."""
    try:
        from app.services.memory.redis_client import redis_client
        await asyncio.wait_for(redis_client.incr(f"mem_ver:{user_id}"), timeout=0.5)
    except Exception:
        pass


async def _get_cache_version(user_id: int) -> str:
    try:
        from app.services.memory.redis_client import redis_client
        ver = await asyncio.wait_for(redis_client.get(f"mem_ver:{user_id}"), timeout=0.5)
        return str(ver or "0")
    except Exception:
        return "0"


async def save_memory(
    db: AsyncSession,
    user_id: int,
    key: str,
    value: str,
    category: str = "general",
) -> MemoryEntry:
    """Create or update a memory by (user_id, key), preventing duplicate writes."""
    if user_id is None:
        raise ValueError("Authenticated user_id is required to persist memory.")

    normalized_key = key.strip()
    normalized_value = value.strip()
    normalized_category = (category or "general").strip() or "general"

    if not normalized_key or not normalized_value:
        raise ValueError("Memory key and value must not be empty.")

    embedding_text = f"{normalized_key}: {normalized_value}"
    embedding = await asyncio.to_thread(generate_embedding, embedding_text)

    statement = select(MemoryEntry).where(
        MemoryEntry.user_id == user_id,
        MemoryEntry.key == normalized_key,
    )
    result = await db.execute(statement)
    entry = result.scalars().first()

    if entry is None:
        entry = MemoryEntry(
            user_id=user_id,
            key=normalized_key,
            value=normalized_value,
            category=normalized_category,
            embedding=embedding,
        )
        db.add(entry)
    else:
        entry.value = normalized_value
        entry.category = normalized_category
        entry.embedding = embedding

    await db.commit()
    await db.refresh(entry)
    await _invalidate_user_cache(user_id)
    try:
        from app.services.intelligence_pipeline import _save_local_memory
        _save_local_memory(user_id, entry.key, entry.value, entry.category or "general")
    except Exception:
        pass
    return entry


async def get_memory_by_id(
    db: AsyncSession,
    user_id: int,
    memory_id: int,
) -> MemoryEntry | None:
    """Fetch a single memory only if owned by user_id."""
    statement = select(MemoryEntry).where(
        MemoryEntry.id == memory_id,
        MemoryEntry.user_id == user_id,
    )
    result = await db.execute(statement)
    return result.scalars().first()


async def update_memory(
    db: AsyncSession,
    user_id: int,
    memory_id: int,
    key: str | None = None,
    value: str | None = None,
    category: str | None = None,
) -> MemoryEntry | None:
    """Update a user-owned memory and re-embed if key/value changed."""
    entry = await get_memory_by_id(db, user_id, memory_id)
    if entry is None:
        return None

    old_key = entry.key
    changed_text = False
    if key is not None:
        k = key.strip()
        if not k:
            raise ValueError("Memory key must not be empty.")
        if k != entry.key:
            entry.key = k
            changed_text = True
    if value is not None:
        v = value.strip()
        if not v:
            raise ValueError("Memory value must not be empty.")
        if v != entry.value:
            entry.value = v
            changed_text = True
    if category is not None:
        c = category.strip()
        if c:
            entry.category = c

    if changed_text:
        entry.embedding = await asyncio.to_thread(generate_embedding, f"{entry.key}: {entry.value}")

    await db.commit()
    await db.refresh(entry)
    await _invalidate_user_cache(user_id)
    try:
        from app.services.intelligence_pipeline import _delete_local_memory, _save_local_memory
        if old_key != entry.key:
            _delete_local_memory(user_id, old_key)
        _save_local_memory(user_id, entry.key, entry.value, entry.category or "general")
    except Exception:
        pass
    return entry


async def list_memories(
    db: AsyncSession,
    user_id: int,
    skip: int = 0,
    limit: int = 50,
) -> list[MemoryEntry]:
    statement = (
        select(MemoryEntry)
        .where(MemoryEntry.user_id == user_id)
        .order_by(MemoryEntry.updated_at.desc())
        .offset(max(skip, 0))
        .limit(max(1, min(limit, 100)))
    )
    result = await db.execute(statement)
    return list(result.scalars().all())


async def search_memories(
    db: AsyncSession,
    user_id: int,
    query: str,
    limit: int = 5,
) -> list[MemoryEntry]:
    return await retrieve_similar_memories(db, user_id, query, limit)


async def delete_memory(
    db: AsyncSession,
    user_id: int,
    memory_id: int,
) -> bool:
    entry = await get_memory_by_id(db, user_id, memory_id)
    if entry is None:
        return False

    deleted_key = entry.key
    await db.delete(entry)
    await db.commit()
    await _invalidate_user_cache(user_id)
    try:
        from app.services.intelligence_pipeline import _delete_local_memory
        _delete_local_memory(user_id, deleted_key)
    except Exception:
        pass
    return True


async def build_memory_context(
    db: AsyncSession,
    user_id: int,
    query: str,
    limit: int = 5,
) -> str:
    """Format relevant memories as bounded, plain-text model context."""
    entries = await search_memories(db, user_id, query, limit)
    if not entries:
        return ""

    return "\n".join(
        f"- {entry.key} ({entry.category}): {entry.value}"
        for entry in entries
    )
