"""Global pytest isolation hooks ensuring in-memory caches never leak between unit tests."""

import pytest
from app.core.cache import cache_manager


@pytest.fixture(autouse=True)
def isolate_cache_between_tests(monkeypatch):
    cache_manager._memory_cache._store.clear()
    monkeypatch.setattr(cache_manager, "_is_redis_ready", False)
    monkeypatch.setattr(cache_manager, "_redis_client", None)
    yield
    cache_manager._memory_cache._store.clear()
