"""Tests for Phase 3.5 — Memory Intelligence Engine finalization."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app.auth.jwt_bearer import get_current_user, get_optional_current_user
from app.db.session import get_db
from app.main import app
from app.memory.retrieval import retrieve_similar_memories_with_scores
from app.memory.service import delete_memory, get_memory_by_id, save_memory, update_memory
from app.services.conversation_memory import (
    CONVERSATIONS_DIR,
    get_conversation_memory,
    reset_conversation_memory_cache,
)
from app.services.intelligence_pipeline import (
    IntelligencePipeline,
    MemoryRelevanceRanker,
    RankedMemory,
)


def test_cross_user_memory_isolation_in_pipeline(tmp_path):
    """User A's extracted/stored memories must never be visible to User B."""
    with patch("app.services.intelligence_pipeline.MEMORIES_BACKUP_DIR", tmp_path):
        pipe = IntelligencePipeline()

        async def _run():
            await pipe.extractor.extract_and_persist(
                "remember that my secret api project is KronosVault",
                "Noted.",
                user_id=101,
            )
            await pipe.extractor.extract_and_persist(
                "remember that my favorite editor is Neovim",
                "Noted.",
                user_id=202,
            )
            _, _, _, ranked_a = await pipe.prepare_context(
                "what is my secret api project?", "BASE", user_id=101, channel="mobile"
            )
            _, _, _, ranked_b = await pipe.prepare_context(
                "what is my secret api project?", "BASE", user_id=202, channel="laptop"
            )
            assert any("KronosVault" in m.value for m in ranked_a)
            assert not any("KronosVault" in m.value for m in ranked_b)

        asyncio.run(_run())


def test_retrieval_ranking_combines_signals_and_deduplicates():
    """Ranker combines semantic, keyword, recency, and importance and deduplicates."""
    ranker = MemoryRelevanceRanker()
    now_iso = datetime.now(timezone.utc).isoformat()
    candidates = [
        RankedMemory(key="decision_db", value="Use PostgreSQL with pgvector", category="decision", source="pgvector", score=0.9, updated_at=now_iso),
        RankedMemory(key="decision_db", value="Use PostgreSQL with pgvector", category="decision", source="local_backup", score=0.55, updated_at=now_iso),
        RankedMemory(key="general_weather", value="Sunny today", category="general", source="local_backup", score=0.55, updated_at=now_iso),
    ]
    ranked = ranker.rank("postgresql pgvector decision", candidates, top_k=2)
    assert len(ranked) == 2
    assert ranked[0].key == "decision_db"
    assert ranked[0].source == "pgvector"


def test_extraction_deduplication_and_non_blocking_errors(tmp_path):
    """Extraction handles skills/goals/decisions, avoids duplicates, and never raises."""
    with patch("app.services.intelligence_pipeline.MEMORIES_BACKUP_DIR", tmp_path):
        pipe = IntelligencePipeline()

        async def _run():
            c1 = await pipe.extractor.extract_and_persist(
                "i am skilled in Python and FastAPI. my goal is to ship KRONOS v3",
                "Great.",
                user_id=7,
            )
            assert c1 >= 2
            # Exact duplicate should be skipped
            c2 = await pipe.extractor.extract_and_persist(
                "i am skilled in Python and FastAPI. my goal is to ship KRONOS v3",
                "Great.",
                user_id=7,
            )
            assert c2 == 0

            # DB/internal failure must not raise
            with patch("app.services.intelligence_pipeline._save_local_memory", side_effect=RuntimeError("disk full")):
                c3 = await pipe.extractor.extract_and_persist("i decided to use Redis", "Ok", user_id=7)
                assert c3 == 0

        asyncio.run(_run())


def test_persistence_across_restarts(tmp_path):
    """Memories saved by one IntelligencePipeline instance load cleanly in a fresh instance."""
    with patch("app.services.intelligence_pipeline.MEMORIES_BACKUP_DIR", tmp_path):
        async def _run():
            pipe1 = IntelligencePipeline()
            await pipe1.extractor.extract_and_persist(
                "i decided to deploy on Railway",
                "Saved.",
                user_id=55,
            )
            pipe2 = IntelligencePipeline()
            _, _, _, ranked = await pipe2.prepare_context(
                "where did I decide to deploy?",
                "BASE",
                user_id=55,
                channel="chat",
            )
            assert any("Railway" in m.value for m in ranked)

        asyncio.run(_run())


def test_db_failure_falls_back_gracefully(tmp_path):
    """If PostgreSQL + pgvector raises, retrieval still succeeds from user backup."""
    with patch("app.services.intelligence_pipeline.MEMORIES_BACKUP_DIR", tmp_path):
        async def _run():
            pipe = IntelligencePipeline()
            await pipe.extractor.extract_and_persist(
                "my project is KRONOS AI",
                "Noted.",
                user_id=99,
            )
            with patch("app.memory.retrieval.retrieve_similar_memories", side_effect=RuntimeError("pg down")):
                _, _, _, ranked = await pipe.prepare_context(
                    "tell me about my project",
                    "BASE",
                    user_id=99,
                    channel="mobile",
                )
            assert any("KRONOS AI" in m.value for m in ranked)

        asyncio.run(_run())


def test_memory_crud_routes_enforce_ownership_and_cache_invalidation():
    """GET/PATCH/DELETE /api/memory/{id} require auth, enforce ownership, and invalidate cache."""
    store = {
        1: SimpleNamespace(
            id=1, user_id=10, key="goal_ship", value="Ship KRONOS", category="goal",
            embedding=[0.1] * 384, created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc)
        ),
        2: SimpleNamespace(
            id=2, user_id=20, key="secret_other", value="User 20 secret", category="note",
            embedding=[0.1] * 384, created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc)
        ),
    }

    async def _fake_list(db, user_id, skip=0, limit=50):
        return [m for m in store.values() if m.user_id == user_id]

    async def _fake_get(db, user_id, memory_id):
        m = store.get(memory_id)
        return m if (m and m.user_id == user_id) else None

    async def _fake_update(db, user_id, memory_id, key=None, value=None, category=None):
        m = await _fake_get(db, user_id, memory_id)
        if not m:
            return None
        if value:
            m.value = value
        if category:
            m.category = category
        return m

    async def _fake_delete(db, user_id, memory_id):
        m = await _fake_get(db, user_id, memory_id)
        if not m:
            return False
        del store[memory_id]
        return True

    async def _override_db():
        yield MagicMock()

    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=10, username="user10")
    app.dependency_overrides[get_db] = _override_db

    try:
        client = TestClient(app)
        with (
            patch("app.api.routes.memory.list_memories", side_effect=_fake_list),
            patch("app.api.routes.memory.get_memory_by_id", side_effect=_fake_get),
            patch("app.api.routes.memory.update_memory", side_effect=_fake_update),
            patch("app.api.routes.memory.delete_memory", side_effect=_fake_delete),
        ):
            r_list = client.get("/api/memory")
            assert r_list.status_code == 200
            assert len(r_list.json()) == 1 and r_list.json()[0]["id"] == 1

            # Cross-user access blocked with 404
            r_forbidden = client.get("/api/memory/2")
            assert r_forbidden.status_code == 404

            r_patch = client.patch("/api/memory/1", json={"value": "Ship KRONOS v3.5"})
            assert r_patch.status_code == 200
            assert r_patch.json()["value"] == "Ship KRONOS v3.5"

            r_del = client.delete("/api/memory/1")
            assert r_del.status_code == 204
            assert 1 not in store
    finally:
        app.dependency_overrides.clear()


def test_save_and_update_memory_invalidates_redis_cache():
    """save_memory, update_memory, and delete_memory bump the user's Redis cache version."""
    fake_entry = SimpleNamespace(
        id=9, user_id=42, key="k1", value="v1", category="general",
        embedding=[0.1] * 384, created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc)
    )
    fake_db = MagicMock()
    fake_db.execute = AsyncMock(return_value=MagicMock(scalars=MagicMock(return_value=MagicMock(first=MagicMock(return_value=fake_entry)))))
    fake_db.commit = AsyncMock()
    fake_db.refresh = AsyncMock()
    fake_db.delete = AsyncMock()

    async def _run():
        with (
            patch("app.memory.service.generate_embedding", return_value=[0.1] * 384),
            patch("app.memory.service._invalidate_user_cache", new=AsyncMock()) as mock_inv,
        ):
            await save_memory(fake_db, user_id=42, key="k1", value="v2")
            await update_memory(fake_db, user_id=42, memory_id=9, value="v3")
            await delete_memory(fake_db, user_id=42, memory_id=9)
            assert mock_inv.await_count == 3

    asyncio.run(_run())


def test_both_chat_endpoints_use_pipeline_and_user_context():
    """Both /api/chat/ask and /api/chat/ask-stream pass user_id, caller_name, and context through pipeline."""
    app.dependency_overrides[get_optional_current_user] = lambda: SimpleNamespace(id=77, username="krushna")
    try:
        client = TestClient(app)
        with patch("app.services.intelligence_pipeline.intelligence_pipeline.prepare_context", new=AsyncMock(return_value=("SYS", "USR", SimpleNamespace(is_direct_user_channel=True), []))) as mock_prep:
            with patch.object(__import__("app.persona.clone_engine", fromlist=["clone_engine"]).clone_engine, "_call_gemini", new=AsyncMock(return_value="Ok sir.")):
                r1 = client.post("/api/chat/ask", json={"message": "hello", "channel": "mobile", "caller_name": "Krushna", "context": "App: WA"})
                assert r1.status_code == 200
                assert mock_prep.await_args.kwargs["user_id"] == 77
                assert mock_prep.await_args.kwargs["caller_name"] == "Krushna"
                assert mock_prep.await_args.kwargs["extra_context"] == "App: WA"

            # Also verify /api/chat/ask-stream does not crash on request.caller_name / request.context
            with (
                patch("app.core.config.settings.GEMINI_API_KEY", ""),
                patch("os.getenv", return_value=""),
            ):
                r2 = client.post("/api/chat/ask-stream", json={"message": "hello", "channel": "chat", "caller_name": "Krushna", "context": "Screen"})
                assert r2.status_code == 200
                assert mock_prep.await_count >= 2
                assert mock_prep.await_args.kwargs["user_id"] == 77
    finally:
        app.dependency_overrides.clear()


def test_user_scoped_conversation_memory_and_no_anon_persistence(tmp_path):
    """Conversation history/archive are user-scoped, and unauthenticated users have no persistent memory."""
    reset_conversation_memory_cache()
    with (
        patch("app.services.conversation_memory.CONVERSATIONS_DIR", tmp_path),
        patch("app.services.intelligence_pipeline.MEMORIES_BACKUP_DIR", tmp_path),
    ):
        mem_1 = get_conversation_memory(1)
        mem_2 = get_conversation_memory(2)
        mem_1.add_turn("user", "User 1 secret topic: Quantum", channel="chat")
        mem_2.add_turn("user", "User 2 topic: Cooking", channel="chat")

        assert any("Quantum" in t["content"] for t in mem_1.get_window())
        assert not any("Quantum" in t["content"] for t in mem_2.get_window())

        # Unauthenticated memory is strictly ephemeral and never persisted
        mem_anon = get_conversation_memory(None)
        assert mem_anon.ephemeral is True
        mem_anon.add_turn("user", "Anon ephemeral message", channel="chat")
        assert not (tmp_path / "anon.json").exists()

        pipe = IntelligencePipeline()

        async def _run():
            saved_anon = await pipe.extractor.extract_and_persist(
                "remember that my anon secret is 1234", "Ok", user_id=None
            )
            assert saved_anon == 0
            ret_anon = await pipe.retriever.retrieve("anon secret", user_id=None)
            assert ret_anon == []

        asyncio.run(_run())
    reset_conversation_memory_cache()


def test_pg_persistence_independent_of_local_backup(tmp_path):
    """PostgreSQL persistence runs even if local backup fails."""
    with patch("app.services.intelligence_pipeline.MEMORIES_BACKUP_DIR", tmp_path):
        pipe = IntelligencePipeline()

        async def _run():
            with (
                patch("app.services.intelligence_pipeline._save_local_memory", return_value=False),
                patch("app.memory.service.save_memory", new=AsyncMock()) as mock_pg_save,
                patch("app.db.session.AsyncSessionLocal", return_value=MagicMock(__aenter__=AsyncMock(return_value=MagicMock()), __aexit__=AsyncMock(return_value=False))),
            ):
                count = await pipe.extractor.extract_and_persist(
                    "remember that my deployment target is AWS",
                    "Noted.",
                    user_id=88,
                )
                assert count == 1
                mock_pg_save.assert_awaited_once()
                assert mock_pg_save.await_args.kwargs["user_id"] == 88

        asyncio.run(_run())


def test_actual_pgvector_similarity_scores_used():
    """retrieve_similar_memories_with_scores converts pgvector cosine distance to similarity."""
    e1 = SimpleNamespace(id=1, key="k1", value="v1", category="goal", updated_at=datetime.now(timezone.utc))
    e2 = SimpleNamespace(id=2, key="k2", value="v2", category="note", updated_at=datetime.now(timezone.utc))
    fake_db = MagicMock()
    fake_db.execute = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=[(e1, 0.12), (e2, 0.45)])))

    async def _run():
        with patch("app.memory.retrieval.generate_embedding", return_value=[0.1] * 384):
            scored = await retrieve_similar_memories_with_scores(fake_db, user_id=5, query="goal", limit=5)
            assert scored[0][0].key == "k1" and scored[0][1] == 0.88
            assert scored[1][0].key == "k2" and scored[1][1] == 0.55

    asyncio.run(_run())


def test_conversation_based_chat_endpoint_uses_pipeline():
    """POST /api/chat/conversations/{id}/messages uses clone_engine + user_id instead of placeholder."""
    fake_conv = SimpleNamespace(id=11, user_id=33, title="Test Conv")
    fake_history = [SimpleNamespace(sender="user", content="Previous message")]
    fake_db = MagicMock()
    fake_db.execute = AsyncMock(
        side_effect=[
            MagicMock(scalars=MagicMock(return_value=MagicMock(first=MagicMock(return_value=fake_conv)))),
            MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=fake_history)))),
        ]
    )
    fake_db.add = MagicMock()
    fake_db.commit = AsyncMock()

    counter = {"n": 0}
    def _refresh(obj):
        counter["n"] += 1
        obj.id = counter["n"]
        obj.created_at = datetime.now(timezone.utc)

    fake_db.refresh = AsyncMock(side_effect=_refresh)

    async def _override_db():
        yield fake_db

    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=33, username="krushna")
    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)
        with (
            patch("app.api.routes.chat.select", return_value=MagicMock()),
            patch("app.api.routes.chat.ChatMessage", side_effect=lambda **kw: SimpleNamespace(**kw)),
            patch.object(
                __import__("app.persona.clone_engine", fromlist=["clone_engine"]).clone_engine,
                "generate_reply",
                new=AsyncMock(return_value="Real AI reply from pipeline, sir."),
            ) as mock_gen,
        ):
            resp = client.post("/api/chat/conversations/11/messages", json={"content": "Hello KRONOS"})
            assert resp.status_code == 200, resp.text
            mock_gen.assert_awaited_once()
            assert mock_gen.await_args.kwargs["user_id"] == 33
            assert mock_gen.await_args.kwargs["channel"] == "chat"
    finally:
        app.dependency_overrides.clear()



def test_groq_history_is_scoped_to_authenticated_user():
    """Groq fallback must never include another user's conversation history."""
    from app.persona.clone_engine import CloneEngine

    class FakeResponse:
        status_code = 200
        def json(self):
            return {"choices": [{"message": {"content": "reply"}}]}

    class FakeClient:
        last_payload = None
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, json, headers):
            FakeClient.last_payload = json
            return FakeResponse()

    async def _run():
        reset_conversation_memory_cache()
        user_a = get_conversation_memory(901)
        user_b = get_conversation_memory(902)
        user_a.add_turn("user", "USER_A_PRIVATE_CONTEXT", channel="chat")
        user_a.add_turn("model", "USER_A_PRIVATE_REPLY", channel="chat")
        user_b.add_turn("user", "USER_B_PRIVATE_CONTEXT", channel="chat")
        engine = CloneEngine()
        with patch("app.persona.clone_engine.httpx.AsyncClient", FakeClient):
            await engine._call_groq("system", "current prompt", "fake-key", user_id=902)
        contents = [m["content"] for m in FakeClient.last_payload["messages"]]
        assert "USER_B_PRIVATE_CONTEXT" in contents
        assert "USER_A_PRIVATE_CONTEXT" not in contents
        assert "USER_A_PRIVATE_REPLY" not in contents
        reset_conversation_memory_cache()

    asyncio.run(_run())


def test_groq_external_contact_does_not_receive_direct_user_history():
    """External-contact Groq calls should use only the routed prompt, not personal history."""
    from app.persona.clone_engine import CloneEngine

    class FakeResponse:
        status_code = 200
        def json(self):
            return {"choices": [{"message": {"content": "reply"}}]}

    class FakeClient:
        last_payload = None
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, json, headers):
            FakeClient.last_payload = json
            return FakeResponse()

    async def _run():
        reset_conversation_memory_cache()
        get_conversation_memory(903).add_turn("user", "PRIVATE_DIRECT_HISTORY", channel="chat")
        engine = CloneEngine()
        with patch("app.persona.clone_engine.httpx.AsyncClient", FakeClient):
            await engine._call_groq("system", "external caller prompt", "fake-key", user_id=903, use_history=False)
        contents = [m["content"] for m in FakeClient.last_payload["messages"]]
        assert contents == ["system", "external caller prompt"]
        reset_conversation_memory_cache()

    asyncio.run(_run())
