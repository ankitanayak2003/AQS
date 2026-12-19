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


def test_first_redis_epoch_bump_advances_past_default_epoch(cache_mgr: CacheManager):
    class FakeRedis:
        def __init__(self):
            self.values = {}

        async def mget(self, keys):
            return [self.values.get(key) for key in keys]

        async def set(self, key, value, nx=False):
            if nx and key in self.values:
                return None
            self.values[key] = str(value)
            return True

        async def incr(self, key):
            self.values[key] = str(int(self.values.get(key, "0")) + 1)
            return int(self.values[key])

    async def _test():
        cache_mgr._redis_client = FakeRedis()
        cache_mgr._is_redis_ready = True
        domain = "first_mutation"
        before = (await cache_mgr.get_scheduling_epochs([domain]))[domain]

        await cache_mgr.bump_scheduling_epoch(domain)
        after = (await cache_mgr.get_scheduling_epochs([domain]))[domain]

        assert before == 1
        assert after == 2
        assert cache_mgr.key_sched("prod", domain, before, "inputs") != cache_mgr.key_sched(
            "prod", domain, after, "inputs"
        )

    sync_runner(_test())


def test_repository_mutations_advance_all_scheduling_input_domains():
    async def _test():
        from app.core.cache import cache_manager
        from app.core.firebase import firebase_manager
        from app.repositories.base import BaseFirestoreRepository
        from tests.mock_firestore import MockFirestoreClient

        db = MockFirestoreClient()
        firebase_manager._db = db
        firebase_manager._is_initialized = True
        db_scope = f"mock_{id(db)}"
        repositories = {
            "faculty": "faculty",
            "allotments": "allotments",
            "subjects": "subjects",
            "rooms": "facilities",
            "labs": "facilities",
            "fixedClassrooms": "facilities",
            "facultyPreferences": "preferences",
            "workloadRecords": "workload",
        }

        for collection, domain in repositories.items():
            repo = BaseFirestoreRepository(collection)
            current = (await cache_manager.get_scheduling_epochs([domain], db_scope=db_scope, use_redis=False))[domain]
            old_key = cache_manager.key_sched(db_scope, domain, current, f"fixture:{collection}")
            await cache_manager.set(old_key, {"stale": collection}, ttl_seconds=60)
            await repo.create("test_doc", {"value": 1})
            created = (await cache_manager.get_scheduling_epochs([domain], db_scope=db_scope, use_redis=False))[domain]
            assert created > current, f"{collection} create did not advance {domain}"
            new_key = cache_manager.key_sched(db_scope, domain, created, f"fixture:{collection}")
            assert new_key != old_key
            assert await cache_manager.get(new_key) is None, f"{collection} stale cache reached the new epoch"

            await repo.update("test_doc", {"value": 2})
            updated = (await cache_manager.get_scheduling_epochs([domain], db_scope=db_scope, use_redis=False))[domain]
            assert updated > created, f"{collection} update did not advance {domain}"

            await repo.delete("test_doc")
            deleted = (await cache_manager.get_scheduling_epochs([domain], db_scope=db_scope, use_redis=False))[domain]
            assert deleted > updated, f"{collection} delete did not advance {domain}"

    sync_runner(_test())


def test_paginated_allotment_reads_have_no_previous_limit_truncation():
    async def _test():
        from app.core.firebase import firebase_manager
        from app.repositories.base import BaseFirestoreRepository
        from tests.mock_firestore import MockFirestoreClient

        db = MockFirestoreClient()
        firebase_manager._db = db
        firebase_manager._is_initialized = True
        collection = db.collection("allotments")
        for index in range(237):
            collection.document(f"alt_{index:03d}").set({
                "academic_year": "2026-2027",
                "semester": 3,
                "section": "A",
            })

        allotments = await BaseFirestoreRepository("allotments").list_all_paginated(
            filters={"academic_year": "2026-2027", "semester": 3},
            page_size=23,
        )
        assert len(allotments) == 237
        assert len({item["id"] for item in allotments}) == 237

    sync_runner(_test())


def test_batched_faculty_query_matches_per_department_queries_over_in_limit():
    async def _test():
        from app.core.firebase import firebase_manager
        from app.repositories.collections import FacultyRepository
        from tests.mock_firestore import MockFirestoreClient

        db = MockFirestoreClient()
        firebase_manager._db = db
        firebase_manager._is_initialized = True
        departments = [f"dept_{index:02d}" for index in range(35)]
        faculty_collection = db.collection("faculty")
        for department_id in departments:
            for index in range(4):
                faculty_collection.document(f"fac_{department_id}_{index}").set({
                    "department_id": department_id,
                    "name": f"Faculty {department_id} {index}",
                })

        repository = FacultyRepository()
        expected = []
        for department_id in departments:
            expected.extend(await repository.list_all_paginated(
                filters={"department_id": department_id}
            ))
        actual = await repository.list_by_departments(departments)
        assert {faculty["id"] for faculty in actual} == {
            faculty["id"] for faculty in expected
        }
        assert len(actual) == len(expected) == 140

    sync_runner(_test())


def test_batched_slot_query_matches_complete_queries_for_more_than_25_timetables():
    async def _test():
        from app.core.firebase import firebase_manager
        from app.repositories.base import BaseFirestoreRepository
        from tests.mock_firestore import MockFirestoreClient

        db = MockFirestoreClient()
        firebase_manager._db = db
        firebase_manager._is_initialized = True
        timetable_ids = [f"tt_{index:02d}" for index in range(26)]
        slot_collection = db.collection("timetableSlots")
        for timetable_id in timetable_ids:
            for index in range(13):
                slot_collection.document(f"{timetable_id}_slot_{index:02d}").set({
                    "timetable_id": timetable_id,
                    "period": index + 1,
                })

        repository = BaseFirestoreRepository("timetableSlots")
        expected = []
        for timetable_id in timetable_ids:
            expected.extend(await repository.list_all_paginated(
                filters={"timetable_id": timetable_id}
            ))
        actual = await repository.list_all_paginated(
            in_filter=("timetable_id", timetable_ids)
        )
        assert {slot["id"] for slot in actual} == {slot["id"] for slot in expected}
        assert len(actual) == len(expected) == 338

    sync_runner(_test())


def test_batch_get_preserves_id_order_and_missing_results_across_batches():
    async def _test():
        from app.core.firebase import firebase_manager
        from app.repositories.base import BaseFirestoreRepository
        from tests.mock_firestore import MockFirestoreClient

        db = MockFirestoreClient()
        firebase_manager._db = db
        firebase_manager._is_initialized = True
        collection = db.collection("subjects")
        ids = [f"sub_{index:03d}" for index in range(205)]
        for subject_id in ids:
            collection.document(subject_id).set({"code": subject_id})

        requested = list(reversed(ids)) + ["missing_subject"]
        documents = await BaseFirestoreRepository("subjects").get_many_by_ids(requested)
        assert [doc["id"] for doc in documents[:-1]] == list(reversed(ids))
        assert documents[-1] is None

    sync_runner(_test())


def test_workload_repository_write_invalidates_department_and_global_lists(monkeypatch):
    async def _test():
        from app.core import cache as cache_module
        from app.core.firebase import firebase_manager
        from app.repositories.collections import WorkloadRecordRepository
        from app.repositories import faculty_repository, allotment_repository, subject_repository
        from tests.mock_firestore import MockFirestoreClient

        test_cache = CacheManager()
        monkeypatch.setattr(cache_module, "cache_manager", test_cache)
        db = MockFirestoreClient()
        firebase_manager._db = db
        firebase_manager._is_initialized = True
        db.collection("faculty").document("fac_cache_test").set({
            "id": "fac_cache_test",
            "max_weekly_hours": 16,
        })

        department_key = test_cache.key_workload_list("dept_cse", "2026-2027")
        global_key = test_cache.key_workload_list(None, "2026-2027")
        await test_cache.set(department_key, [{"stale": True}])
        await test_cache.set(global_key, [{"stale": True}])

        repository = WorkloadRecordRepository(
            faculty_repo=faculty_repository,
            allotment_repo=allotment_repository,
            subject_repo=subject_repository,
        )
        await repository.create("workload_cache_test", {
            "faculty_id": "fac_cache_test",
            "department_id": "dept_cse",
            "academic_year": "2026-2027",
        })

        assert await test_cache.get(department_key) is None
        assert await test_cache.get(global_key) is None

    sync_runner(_test())


def test_redis_pattern_invalidation_failure_is_logged_and_falls_back(caplog):
    class BrokenRedis:
        async def scan_iter(self, **kwargs):
            raise RuntimeError("offline")
            yield "unreachable"

    async def _test():
        cache_mgr = CacheManager()
        cache_mgr._redis_client = BrokenRedis()
        cache_mgr._is_redis_ready = True
        await cache_mgr._memory_cache.set("aqs:workload:list:global:all", {"stale": True}, 60)

        await cache_mgr.delete_pattern("aqs:workload:list:*")

        assert await cache_mgr._memory_cache.get("aqs:workload:list:global:all") is None
        assert cache_mgr.is_redis_active is False

    sync_runner(_test())
    assert "only process-local invalidation can be guaranteed" in caplog.text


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
