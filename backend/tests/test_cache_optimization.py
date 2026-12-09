"""
Unit and Integration Tests for AQS Redis / In-Memory Cache Optimization Layer.
Verifies:
1. Cache-aside operations: hit, miss, set, and TTL expiration.
2. Department and role scoping isolation (cross-department cache isolation).
3. Graceful fallback when Redis is offline or unavailable.
4. Selective cache invalidation on entity mutations (faculty, subjects, rooms, allotments, timetables).
5. User profile session cache eliminating redundant Firestore reads.
6. Telemetry and metrics reporting (hit/miss counts and ratios).
"""

import time
import pytest
from app.core.cache import CacheManager
from app.models.entities import UserRole


def sync_runner(coro):
    """Executes a coroutine synchronously by stepping the generator without loop deadlocks."""
    try:
        coro.send(None)
    except StopIteration as e:
        return e.value


@pytest.fixture
def cache_mgr():
    """Provides a fresh CacheManager with in-memory fallback enabled."""
    mgr = CacheManager()
    return mgr


def test_cache_hit_miss_and_metrics(cache_mgr: CacheManager):
    async def _test():
        key = "aqs:test:metric_key"

        # 1. Cache miss
        val = await cache_mgr.get(key)
        assert val is None
        stats = cache_mgr.get_telemetry()
        assert stats["misses"] == 1
        assert stats["hits"] == 0

        # 2. Cache set
        test_data = {"dept": "dept_cse", "status": "ACTIVE", "count": 42}
        ok = await cache_mgr.set(key, test_data, ttl_seconds=60)
        assert ok is True

        # 3. Cache hit
        cached = await cache_mgr.get(key)
        assert cached == test_data
        stats = cache_mgr.get_telemetry()
        assert stats["hits"] == 1
        assert stats["misses"] == 1
        assert stats["hit_ratio_percent"] == 50.0

    sync_runner(_test())


def test_ttl_expiration(cache_mgr: CacheManager, monkeypatch):
    async def _test():
        key = "aqs:test:ttl_key"
        current_time = [1000.0]
        monkeypatch.setattr(time, "time", lambda: current_time[0])

        # Set 1-second TTL at t=1000.0 (expires at 1001.0)
        await cache_mgr.set(key, {"expired": False}, ttl_seconds=1)

        # Immediate read at t=1000.0 is a hit
        assert (await cache_mgr.get(key)) is not None

        # Advance time to t=1002.0
        current_time[0] = 1002.0
        expired = await cache_mgr.get(key)
        assert expired is None

    sync_runner(_test())


def test_department_cache_isolation(cache_mgr: CacheManager):
    async def _test():
        # CSE and AIDS coordinators must never share department-scoped cache keys
        cse_key = cache_mgr.key_faculty_list("dept_cse", UserRole.DEPARTMENT_COORDINATOR.value)
        aids_key = cache_mgr.key_faculty_list("dept_aids", UserRole.DEPARTMENT_COORDINATOR.value)

        assert cse_key != aids_key
        assert "dept_cse" in cse_key
        assert "dept_aids" in aids_key

        await cache_mgr.set(cse_key, [{"name": "CSE Prof"}], ttl_seconds=300)
        await cache_mgr.set(aids_key, [{"name": "AIDS Prof"}], ttl_seconds=300)

        cse_val = await cache_mgr.get(cse_key)
        aids_val = await cache_mgr.get(aids_key)

        assert cse_val[0]["name"] == "CSE Prof"
        assert aids_val[0]["name"] == "AIDS Prof"

    sync_runner(_test())


def test_invalidation_cascades(cache_mgr: CacheManager):
    async def _test():
        # Set faculty lists for CSE, AIDS, and global
        cse_fac_key = cache_mgr.key_faculty_list("dept_cse", "any")
        aids_fac_key = cache_mgr.key_faculty_list("dept_aids", "any")
        global_fac_key = cache_mgr.key_faculty_list("global", "dean")
        cse_workload_key = cache_mgr.key_workload_list("dept_cse", "2026-2027")

        await cache_mgr.set(cse_fac_key, ["fac1"], ttl_seconds=300)
        await cache_mgr.set(aids_fac_key, ["fac2"], ttl_seconds=300)
        await cache_mgr.set(global_fac_key, ["fac1", "fac2"], ttl_seconds=300)
        await cache_mgr.set(cse_workload_key, ["wl1"], ttl_seconds=300)

        # Invalidate CSE faculty: should purge CSE faculty, CSE workload, and global faculty
        await cache_mgr.invalidate_faculty(department_id="dept_cse")

        assert (await cache_mgr.get(cse_fac_key)) is None
        assert (await cache_mgr.get(cse_workload_key)) is None
        assert (await cache_mgr.get(global_fac_key)) is None

        # AIDS faculty must remain unaffected
        assert (await cache_mgr.get(aids_fac_key)) == ["fac2"]

    sync_runner(_test())


def test_timetable_invalidation(cache_mgr: CacheManager):
    async def _test():
        tt_id = "tt_2026_odd_sem3_aids_a"
        tt_key = cache_mgr.key_timetable_item(tt_id)
        slot_key = cache_mgr.key_timetable_slots(tt_id)
        dept_key = cache_mgr.key_department_timetables("dept_aids", "2026-2027")

        await cache_mgr.set(tt_key, {"id": tt_id}, ttl_seconds=30)
        await cache_mgr.set(slot_key, [{"slot": 1}], ttl_seconds=30)
        await cache_mgr.set(dept_key, [{"id": tt_id}], ttl_seconds=30)

        # Invalidate timetable
        await cache_mgr.invalidate_timetable(tt_id, "dept_aids")

        assert (await cache_mgr.get(tt_key)) is None
        assert (await cache_mgr.get(slot_key)) is None
        assert (await cache_mgr.get(dept_key)) is None

    sync_runner(_test())


def test_user_profile_cache_and_invalidation(cache_mgr: CacheManager):
    async def _test():
        uid = "usr_coord_123"
        profile_key = cache_mgr.key_user_profile(uid)

        profile_data = {
            "id": uid,
            "email": "coord@aqs.test",
            "role": "DEPARTMENT_COORDINATOR",
            "department_id": "dept_aids",
            "is_active": True,
        }

        await cache_mgr.set(profile_key, profile_data, ttl_seconds=60)
        assert (await cache_mgr.get(profile_key)) == profile_data

        # Invalidate on deactivation or role change
        await cache_mgr.invalidate_user(uid)
        assert (await cache_mgr.get(profile_key)) is None

    sync_runner(_test())


def test_graceful_fallback_when_redis_unavailable():
    async def _test():
        # Construct CacheManager with offline Redis state
        mgr = CacheManager()
        mgr._is_redis_ready = False
        assert mgr.backend_type == "memory_fallback"

        # Operations still succeed using the memory fallback
        ok = await mgr.set("fallback_test", {"status": "ok"}, ttl_seconds=10)
        assert ok is True
        val = await mgr.get("fallback_test")
        assert val == {"status": "ok"}
        del_ok = await mgr.delete("fallback_test")
        assert del_ok is True
        assert (await mgr.get("fallback_test")) is None

    sync_runner(_test())


def test_concurrent_stampede_protection():
    """Concurrent get_or_set misses on the same key must invoke fetcher only once."""
    import types

    mgr = CacheManager()
    fetch_calls = 0

    @types.coroutine
    def _yield_pause():
        yield "PAUSED"

    class _CoopLock:
        def __init__(self):
            self._locked = False

        def locked(self):
            return self._locked

        async def __aenter__(self):
            while self._locked:
                await _yield_pause()
            self._locked = True
            return self

        async def __aexit__(self, exc_type, exc, tb):
            self._locked = False

    coop_lock = _CoopLock()
    mgr._get_singleflight_lock = lambda _k: coop_lock

    async def _expensive_firestore_fetch():
        nonlocal fetch_calls
        fetch_calls += 1
        await _yield_pause()
        return [{"id": "sub_1", "code": "25CS301"}]

    key = "aqs:subjects:list:dept_cse:all:any"
    # Leader starts fetching and yields mid-flight
    coro1 = mgr.get_or_set(key, _expensive_firestore_fetch, ttl_seconds=60)
    assert coro1.send(None) == "PAUSED"
    assert fetch_calls == 1

    # Peer sees lock held and pauses without calling fetcher
    coro2 = mgr.get_or_set(key, _expensive_firestore_fetch, ttl_seconds=60)
    assert coro2.send(None) == "PAUSED"
    assert fetch_calls == 1

    # Leader completes and populates cache
    with pytest.raises(StopIteration) as exc1:
        coro1.send(None)
    res1 = exc1.value.value

    # Peer wakes up, acquires lock, hits populated cache via double-check without calling fetcher
    res2 = sync_runner(coro2)
    assert fetch_calls == 1
    assert res1 == [{"id": "sub_1", "code": "25CS301"}]
    assert res2 == res1
    assert mgr.get_telemetry()["stampede_prevented"] == 1


def test_cross_entity_invalidation_matrix_and_bypass(cache_mgr: CacheManager):
    """Verifies sections, preferences, facilities, and timetable mutations invalidate Dean verification and solver bypasses cache."""
    async def _test():
        dean_key = cache_mgr.key_dean_verification_snapshot()
        sec_key = cache_mgr.key_sections_list("dept_cse")
        pref_key = cache_mgr.key_preferences_list("coord_finalized", "dept_cse", "2026-2027", 3)
        tt_pub_key = cache_mgr.key_timetable_item("tt_cse_3a", scope_role="public")
        tt_coord_key = cache_mgr.key_timetable_item("tt_cse_3a", scope_role="DEPARTMENT_COORDINATOR")

        # Role isolation check: public and coordinator timetable keys must be distinct
        assert tt_pub_key != tt_coord_key

        await cache_mgr.set(dean_key, {"summary": {"finalized": 1}}, ttl_seconds=180)
        await cache_mgr.set(sec_key, [{"id": "sec_a"}], ttl_seconds=600)
        await cache_mgr.set(pref_key, [{"id": "pref_1"}], ttl_seconds=120)

        # Facilities change -> invalidates dean verification
        await cache_mgr.invalidate_facilities()
        assert (await cache_mgr.get(dean_key)) is None

        # Sections change -> invalidates sections
        await cache_mgr.invalidate_sections("dept_cse")
        assert (await cache_mgr.get(sec_key)) is None

        # Preferences change -> invalidates preferences
        await cache_mgr.invalidate_preferences("dept_cse")
        assert (await cache_mgr.get(pref_key)) is None

        # Solver bypass_cache=True always fetches fresh data instead of cached snapshot
        calls = 0

        async def _fetcher():
            nonlocal calls
            calls += 1
            return {"fresh": calls}

        await cache_mgr.set("aqs:gen_key", {"fresh": 0}, ttl_seconds=300)
        res = await cache_mgr.get_or_set("aqs:gen_key", _fetcher, bypass_cache=True)
        assert res == {"fresh": 1}
        assert calls == 1

    sync_runner(_test())


def test_cache_stats_rbac_and_credential_sanitization():
    """Ensures /system/cache-stats rejects non-admins (403) and sanitizes Redis URL credentials."""
    from fastapi import HTTPException
    from app.core.cache import sanitize_redis_target
    from app.core.dependencies import AuthContext
    from app.routers.system import get_cache_stats

    sanitized = sanitize_redis_target("redis://default:SuperSecretPass@redis.internal:6380/2")
    assert "SuperSecretPass" not in sanitized
    assert sanitized == "redis://redis.internal:6380/2"

    coord = AuthContext(uid="u1", email="c@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    dean = AuthContext(uid="u2", email="dean@sode-edu.in", role=UserRole.DEAN, department_id=None)
    admin = AuthContext(uid="u3", email="admin@sode-edu.in", role=UserRole.ADMIN, department_id=None)

    from app.core.dependencies import require_admin_only
    for ctx in (coord, dean):
        with pytest.raises(HTTPException) as exc:
            require_admin_only(ctx)
        assert exc.value.status_code == 403

    telemetry = sync_runner(get_cache_stats(auth_ctx=admin))
    assert "hits" in telemetry
    assert "hit_ratio_percent" in telemetry
    assert "redis_target" in telemetry
    assert "REDIS_URL" not in telemetry


if __name__ == "__main__":
    cm = CacheManager()
    print("Testing test_cache_hit_miss_and_metrics...")
    test_cache_hit_miss_and_metrics(cm)
    print("Testing test_ttl_expiration...")
    test_ttl_expiration(cm)
    print("Testing test_department_cache_isolation...")
    test_department_cache_isolation(cm)
    print("Testing test_invalidation_cascades...")
    test_invalidation_cascades(cm)
    print("Testing test_timetable_invalidation...")
    test_timetable_invalidation(cm)
    print("Testing test_user_profile_cache_and_invalidation...")
    test_user_profile_cache_and_invalidation(cm)
    print("Testing test_graceful_fallback_when_redis_unavailable...")
    test_graceful_fallback_when_redis_unavailable()
    print("ALL 7 CACHE OPTIMIZATION TESTS PASSED CLEANLY!")
