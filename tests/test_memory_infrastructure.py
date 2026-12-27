"""Real PostgreSQL + pgvector + Redis integration tests for Phase 3.5 Memory Intelligence.

Non-destructive: creates two uniquely named temporary users per test run and removes
them (plus cascading memory_entries and Redis keys) on teardown.
"""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import patch

import redis.asyncio as aioredis
from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.db.models.memory import MemoryEntry
from app.db.models.user import User
from app.ingestion.embedder import EMBEDDING_DIMENSION
from app.memory.retrieval import retrieve_similar_memories_with_scores
from app.memory.service import (
    delete_memory,
    get_memory_by_id,
    list_memories,
    save_memory,
    update_memory,
)


def _safe_db_url() -> URL:
    """Parse DATABASE_URL safely even if the password contains an unescaped '@'."""
    raw = settings.DATABASE_URL
    scheme, rest = raw.split("://", 1)
    auth_host, path = rest.split("/", 1)
    creds, hostport = auth_host.rsplit("@", 1)
    user, password = creds.split(":", 1)
    host, port = hostport.rsplit(":", 1)
    return URL.create(
        scheme,
        username=user,
        password=password,
        host=host,
        port=int(port),
        database=path,
    )


def _fake_embed_for(text_val: str) -> list[float]:
    """Deterministic unit-ish 384-d vector keyed by semantic group for fast repeatable pgvector tests."""
    vec = [0.0] * EMBEDDING_DIMENSION
    t = text_val.lower()
    if "fastapi" in t or "python" in t or "backend" in t:
        vec[0] = 1.0
    elif "cooking" in t or "pasta" in t or "recipe" in t:
        vec[1] = 1.0
    else:
        vec[2] = 1.0
    return vec


def test_real_postgres_pgvector_and_redis_integration(tmp_path):
    """End-to-end single-owner lifecycle against live PostgreSQL + pgvector + Redis:
    create -> upsert dedup -> retrieve (real cosine score) -> update (rename) -> delete (no resurrection) -> Redis invalidation.
    """
    from app.services.intelligence_pipeline import IntelligencePipeline, _load_local_memories

    async def _run():
        db_url = _safe_db_url()
        engine = create_async_engine(db_url)
        session_maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        rc = aioredis.from_url(settings.REDIS_URL, decode_responses=True)

        tag = uuid.uuid4().hex[:8]
        owner_id = None

        try:
            assert await rc.ping() is True

            async with engine.connect() as conn:
                ext = (
                    await conn.execute(
                        text("SELECT extname FROM pg_extension WHERE extname='vector'")
                    )
                ).scalar()
                assert ext == "vector"
                uq = (
                    await conn.execute(
                        text("SELECT 1 FROM pg_constraint WHERE conname='uq_memory_entries_user_key'")
                    )
                ).scalar()
                assert uq == 1, "uq_memory_entries_user_key unique constraint must exist"

            async with session_maker() as db:
                owner = User(
                    username=f"qa_owner_{tag}",
                    email=f"qa_owner_{tag}@example.com",
                    hashed_password="not-a-real-hash",
                )
                db.add(owner)
                await db.commit()
                await db.refresh(owner)
                owner_id = owner.id

            with (
                patch("app.services.intelligence_pipeline.MEMORIES_BACKUP_DIR", tmp_path),
                patch("app.memory.service.generate_embedding", side_effect=_fake_embed_for),
                patch("app.memory.retrieval.generate_embedding", side_effect=_fake_embed_for),
                patch("app.services.memory.redis_client.redis_client", rc),
            ):
                # 1. Create & repeated write on same key (must upsert, no duplicate row)
                async with session_maker() as db:
                    v0 = int(await rc.get(f"mem_ver:{owner_id}") or 0)
                    m1 = await save_memory(db, owner_id, "pref_backend", "FastAPI Python backend", "preference")
                    m1_dup = await save_memory(db, owner_id, "pref_backend", "FastAPI Python backend v2", "preference")
                    assert m1_dup.id == m1.id
                    m2 = await save_memory(db, owner_id, "hobby_food", "Cooking Italian pasta", "general")
                    v1 = int(await rc.get(f"mem_ver:{owner_id}") or 0)
                    assert v1 > v0

                # 2. Fresh session ("restart"): verify count == 2 & real pgvector cosine similarity
                async with session_maker() as db2:
                    cnt = (
                        await db2.execute(
                            select(func.count(MemoryEntry.id)).where(MemoryEntry.user_id == owner_id)
                        )
                    ).scalar()
                    assert cnt == 2
                    scored = await retrieve_similar_memories_with_scores(
                        db2, owner_id, "python backend fastapi", limit=5
                    )
                    assert len(scored) == 2
                    assert scored[0][0].id == m1.id
                    assert scored[0][1] > 0.99
                    assert scored[0][1] > scored[1][1]

                    # 3. Update (including key rename) syncs local backup and bumps Redis version
                    updated = await update_memory(
                        db2, owner_id, m2.id, key="hobby_cooking", value="Updated pasta recipe"
                    )
                    assert updated is not None and updated.key == "hobby_cooking"
                    v2 = int(await rc.get(f"mem_ver:{owner_id}") or 0)
                    assert v2 > v1
                    backup_keys = {x["key"] for x in _load_local_memories(owner_id)}
                    assert "hobby_food" not in backup_keys
                    assert "hobby_cooking" in backup_keys

                    # 4. Delete removes from BOTH PostgreSQL and local backup (NO resurrection!)
                    assert await delete_memory(db2, owner_id, m2.id) is True
                    assert await get_memory_by_id(db2, owner_id, m2.id) is None
                    v3 = int(await rc.get(f"mem_ver:{owner_id}") or 0)
                    assert v3 > v2
                    assert "hobby_cooking" not in {x["key"] for x in _load_local_memories(owner_id)}

                    # Even if PG is unreachable afterwards, deleted memory must NOT resurrect from JSON backup
                    pipe = IntelligencePipeline()
                    with patch("app.memory.retrieval.retrieve_similar_memories_with_scores", side_effect=RuntimeError("pg down")):
                        fallback_items = await pipe.retriever.retrieve("pasta recipe", user_id=owner_id)
                    assert not any(x.key == "hobby_cooking" for x in fallback_items)
                    assert any(x.key == "pref_backend" for x in fallback_items)
        finally:
            async with session_maker() as db:
                if owner_id is not None:
                    await db.execute(delete(MemoryEntry).where(MemoryEntry.user_id == owner_id))
                    await db.execute(delete(User).where(User.id == owner_id))
                await db.commit()
            if owner_id is not None:
                await rc.delete(f"mem_ver:{owner_id}")
            await rc.aclose()
            await engine.dispose()

    asyncio.run(_run())
