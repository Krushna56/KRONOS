"""Infrastructure regression tests for Phase 3.5 memory validation."""

def test_redis_client_module_initializes_without_self_import():
    """Importing the Redis client must not recursively import itself."""
    from app.services.memory.redis_client import redis_client

    assert redis_client is not None
    assert callable(redis_client.get)
    assert callable(redis_client.set)
