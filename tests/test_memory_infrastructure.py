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


def test_real_postgres_pgvector_and_redis_integration():
    """End-to-end live integration test against PostgreSQL + pgvector + Redis."""

    async def _run():
        db_url = _safe_db_url()
        engine = create_async_engine(db_url)
        session_maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        rc = aioredis.from_url(settings.REDIS_URL, decode_responses=True)

        tag = uuid.uuid4().hex[:8]
        user_a_id = None
        user_b_id = None

        try:
            # 1. Verify live Redis PING
            assert await rc.ping() is True

            # 2. Verify live PostgreSQL + pgvector extension
            async with engine.connect() as conn:
                ext = (
                    await conn.execute(
                        text("SELECT extname FROM pg_extension WHERE extname='vector'")
                    )
                ).scalar()
                assert ext == "vector", "pgvector extension must be installed"

            # 3. Create 2 isolated temporary test users
            async with session_maker() as db:
                ua = User(
                    username=f"qa_mem_a_{tag}",
                    email=f"qa_mem_a_{tag}@example.com",
                    hashed_password="not-a-real-hash",
                )
                ub = User(
                    username=f"qa_mem_b_{tag}",
                    email=f"qa_mem_b_{tag}@example.com",
                    hashed_password="not-a-real-hash",
                )
                db.add_all([ua, ub])
                await db.commit()
                await db.refresh(ua)
                await db.refresh(ub)
                user_a_id, user_b_id = ua.id, ub.id

            # 4. Save, deduplicate/upsert, and verify Redis cache version bumps
            with (
                patch("app.memory.service.generate_embedding", side_effect=_fake_embed_for),
                patch("app.memory.retrieval.generate_embedding", side_effect=_fake_embed_for),
                patch("app.services.memory.redis_client.redis_client", rc),
            ):
                async with session_maker() as db:
                    v_before = int(await rc.get(f"mem_ver:{user_a_id}") or 0)
                    m_a1 = await save_memory(
                        db, user_a_id, "pref_backend", "FastAPI Python backend", "preference"
                    )
                    # Upsert same (user_id, key) must update in place (no duplicate row)
                    m_a1_dup = await save_memory(
                        db, user_a_id, "pref_backend", "FastAPI Python backend v2", "preference"
                    )
                    assert m_a1_dup.id == m_a1.id
                    m_a2 = await save_memory(
                        db, user_a_id, "hobby_food", "Cooking Italian pasta", "general"
                    )
                    m_b1 = await save_memory(
                        db, user_b_id, "secret_b", "User B Python backend secret", "note"
                    )
                    v_after = int(await rc.get(f"mem_ver:{user_a_id}") or 0)
                    assert v_after > v_before, "save_memory must bump Redis mem_ver"

                # 5. Fresh session ("restart"): verify persistence & cross-user isolation
                async with session_maker() as db2:
                    a_count = (
                        await db2.execute(
                            select(func.count(MemoryEntry.id)).where(
                                MemoryEntry.user_id == user_a_id
                            )
                        )
                    ).scalar()
                    assert a_count == 2, f"Expected 2 deduplicated rows for User A, got {a_count}"

                    # Cross-user access must return None / False
                    assert await get_memory_by_id(db2, user_a_id, m_b1.id) is None
                    assert await update_memory(db2, user_a_id, m_b1.id, value="hacked") is None
                    assert await delete_memory(db2, user_a_id, m_b1.id) is False

                    # List isolation
                    a_list = await list_memories(db2, user_a_id)
                    assert {m.id for m in a_list} == {m_a1.id, m_a2.id}

                    # 6. Real pgvector cosine similarity scoring & ordering
                    scored = await retrieve_similar_memories_with_scores(
                        db2, user_a_id, "python backend fastapi", limit=5
                    )
                    assert len(scored) == 2
                    assert scored[0][0].id == m_a1.id
                    assert scored[0][1] > 0.99, f"Expected near-1.0 match, got {scored[0][1]}"
                    assert scored[0][1] > scored[1][1]
                    assert all(e.user_id == user_a_id for e, _ in scored)

                    # 7. Update & Delete + Redis invalidation
                    updated = await update_memory(
                        db2, user_a_id, m_a2.id, value="Updated pasta recipe"
                    )
                    assert updated is not None and updated.value == "Updated pasta recipe"
                    v_after_upd = int(await rc.get(f"mem_ver:{user_a_id}") or 0)
                    assert v_after_upd > v_after

                    deleted = await delete_memory(db2, user_a_id, m_a2.id)
                    assert deleted is True
                    assert await get_memory_by_id(db2, user_a_id, m_a2.id) is None
                    v_after_del = int(await rc.get(f"mem_ver:{user_a_id}") or 0)
                    assert v_after_del > v_after_upd
        finally:
            # Clean up temporary test users (cascades to memory_entries) and Redis keys
            async with session_maker() as db:
                for uid in (user_a_id, user_b_id):
                    if uid is not None:
                        await db.execute(delete(MemoryEntry).where(MemoryEntry.user_id == uid))
                        await db.execute(delete(User).where(User.id == uid))
                await db.commit()
            for uid in (user_a_id, user_b_id):
                if uid is not None:
                    await rc.delete(f"mem_ver:{uid}")
            await rc.aclose()
            await engine.dispose()

    asyncio.run(_run())
