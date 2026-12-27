import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.memory import MemoryEntry
from app.ingestion.embedder import generate_embedding


async def retrieve_similar_memories_with_scores(
    db: AsyncSession,
    user_id: int,
    query: str,
    limit: int = 5,
) -> list[tuple[MemoryEntry, float]]:
    """Retrieve the requesting user's memories with actual pgvector cosine similarity scores."""
    if not query or not query.strip():
        return []

    vector = await asyncio.to_thread(generate_embedding, query)
    distance_col = MemoryEntry.embedding.cosine_distance(vector).label("distance")
    statement = (
        select(MemoryEntry, distance_col)
        .where(
            MemoryEntry.user_id == user_id,
            MemoryEntry.embedding.is_not(None),
        )
        .order_by(distance_col)
        .limit(max(1, min(limit, 20)))
    )
    result = await db.execute(statement)
    scored: list[tuple[MemoryEntry, float]] = []
    for entry, dist in result.all():
        similarity = max(0.0, min(1.0, 1.0 - float(dist or 0.0)))
        scored.append((entry, round(similarity, 4)))
    return scored


async def retrieve_similar_memories(
    db: AsyncSession,
    user_id: int,
    query: str,
    limit: int = 5,
) -> list[MemoryEntry]:
    """Retrieve only the requesting user's memories by cosine similarity."""
    scored = await retrieve_similar_memories_with_scores(db, user_id, query, limit)
    return [entry for entry, _ in scored]
