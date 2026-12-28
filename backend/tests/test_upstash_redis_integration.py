"""
Safe Upstash Redis & Distributed Generation Lock Smoke Tests.
Verifies rediss:// TLS URL support, credential redaction in logs/telemetry,
atomic SET NX EX + token-verified Lua renew/release, and serverless HTTP 503 fail-closed behavior.
Never writes to Firestore.
"""

import time
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
import redis.asyncio as aioredis
from fastapi.testclient import TestClient

from app.core.cache import CacheManager, DistributedLockUnavailableError, sanitize_redis_target
from app.core.config import settings
from app.core.dependencies import AuthContext
from app.main import app


def test_rediss_tls_pool_and_credential_redaction():
    tls_url = "rediss://default:super_secret_token@us1-example.upstash.io:6379"
    sanitized = sanitize_redis_target(tls_url)
    assert "super_secret_token" not in sanitized
    assert "default" not in sanitized
    assert sanitized == "rediss://us1-example.upstash.io:6379/0"

    pool = aioredis.ConnectionPool.from_url(
        tls_url,
        max_connections=10,
        decode_responses=True,
        socket_timeout=1.5,
        socket_connect_timeout=1.5,
        retry_on_timeout=True,
        health_check_interval=30,
        protocol=2,
    )
    assert pool.connection_kwargs["host"] == "us1-example.upstash.io"
    assert pool.connection_kwargs["port"] == 6379
    assert pool.connection_kwargs["password"] == "super_secret_token"


@pytest.mark.anyio
async def test_configured_redis_connectivity_and_lock_smoke():
    """
    Tests live Redis connectivity and atomic lock lifecycle when Redis is reachable,
    or falls back cleanly to mocked rediss:// verification when offline.
    """
    cm = CacheManager()
    await cm.initialize()
    test_tt_id = "__smoke_test_upstash_lock__"

    if cm.is_redis_active:
        tok = await cm.acquire_generation_lock(test_tt_id, ttl_seconds=30)
        assert tok is not None
        assert await cm.acquire_generation_lock(test_tt_id, ttl_seconds=30) is None
        assert await cm.renew_generation_lock(test_tt_id, tok, ttl_seconds=45) is True
        await cm.release_generation_lock(test_tt_id, "wrong_token")
        assert await cm.acquire_generation_lock(test_tt_id, ttl_seconds=30) is None
        await cm.release_generation_lock(test_tt_id, tok)
        tok2 = await cm.acquire_generation_lock(test_tt_id, ttl_seconds=30)
        assert tok2 is not None
        await cm.release_generation_lock(test_tt_id, tok2)
        await cm.close()
    else:
        mock_redis = MagicMock()
        mock_redis.set = AsyncMock(side_effect=[True, False])
        mock_redis.eval = AsyncMock(side_effect=[1, 1])
        cm._redis_client = mock_redis
        with patch.object(CacheManager, "is_redis_active", new_callable=PropertyMock, return_value=True), \
             patch.object(cm, "_maybe_recover_connection", new=AsyncMock()):
            tok = await cm.acquire_generation_lock(test_tt_id, ttl_seconds=180)
            assert tok is not None
            assert await cm.acquire_generation_lock(test_tt_id, ttl_seconds=180) is None
            assert await cm.renew_generation_lock(test_tt_id, tok, ttl_seconds=180) is True
            await cm.release_generation_lock(test_tt_id, tok)
            mock_redis.set.assert_any_call(f"aqs:genlock:{test_tt_id}", tok, nx=True, ex=180)
            assert mock_redis.eval.call_count == 2


@pytest.mark.anyio
async def test_serverless_redis_unavailable_fails_closed():
    cm = CacheManager()
    with patch.object(settings, "SERVERLESS_MODE", True), \
         patch.object(settings, "REDIS_ENABLED", False):
        with pytest.raises(DistributedLockUnavailableError):
            await cm.acquire_generation_lock("tt_2026_2027_firstyear_sem1_seca", ttl_seconds=180)


def test_system_info_never_exposes_redis_url():
    client = TestClient(app)
    resp = client.get("/api/v1/system/info")
    assert resp.status_code == 200
    body_text = resp.text.lower()
    assert "redis_url" not in body_text
    assert "rediss://" not in body_text
    assert "upstash" not in body_text
