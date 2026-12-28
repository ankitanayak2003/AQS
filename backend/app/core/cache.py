"""
AQS Production-Ready Redis Cache Layer with Connection Pooling, Stampede Protection,
and Graceful In-Memory Degradation.

Architecture:
- Async-compatible Redis operations backed by ConnectionPool (`protocol=2` / RESP2
  for maximum compatibility across Redis 5.x/6.x/7.x).
- Cache-Aside (`get_or_set`) with per-key async singleflight locks and distributed
  Redis NX mutexes to prevent cache stampedes under concurrent load.
- Role-aware and department-scoped deterministic versioned keys (`aqs:{ver}:...`).
- Comprehensive telemetry (hits, misses, hit ratio, Redis latency, Firestore latency,
  invalidations, fallback events, connection errors, memory usage).
- Graceful fallback to in-memory TTL cache + cooldown reconnect recovery if Redis
  is offline or restarts — FastAPI remains 100% available.
"""

import asyncio
import fnmatch
import json
import logging
import time
import uuid
from datetime import date, datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional
from urllib.parse import urlparse

from app.core.config import settings

logger = logging.getLogger("aqs.cache")


class DistributedLockUnavailableError(RuntimeError):
    """Raised when serverless distributed locking is required but Redis is unavailable."""


def json_serializer(obj: Any) -> Any:
    """JSON serializer for Pydantic models, datetimes, and sets."""
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if hasattr(obj, "dict"):
        return obj.dict()
    if isinstance(obj, set):
        return list(obj)
    raise TypeError(f"Type {type(obj)} not serializable")


def sanitize_redis_target(url: str) -> str:
    """Returns Redis host:port/db without exposing password or credentials."""
    try:
        parsed = urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 6379
        db = parsed.path.lstrip("/") or "0"
        scheme = parsed.scheme or "redis"
        return f"{scheme}://{host}:{port}/{db}"
    except Exception:
        return "redis://unconfigured"


class InMemoryFallbackCache:
    """
    Thread-safe in-memory TTL cache used automatically when Redis is disabled or
    temporarily unreachable. Preserves cache-aside semantics across single instances.
    """

    def __init__(self, max_entries: int = 5000):
        self._store: Dict[str, tuple[float, Any]] = {}
        self._max_entries = max_entries

    async def get(self, key: str) -> Optional[Any]:
        entry = self._store.get(key)
        if not entry:
            return None
        expires_at, val = entry
        if time.time() > expires_at:
            self._store.pop(key, None)
            return None
        return val

    async def set(self, key: str, value: Any, ttl_seconds: int) -> bool:
        if len(self._store) >= self._max_entries:
            now = time.time()
            expired_keys = [k for k, (exp, _) in self._store.items() if now > exp]
            for k in expired_keys:
                self._store.pop(k, None)
            if len(self._store) >= self._max_entries:
                oldest_keys = sorted(self._store.keys(), key=lambda k: self._store[k][0])[:500]
                for k in oldest_keys:
                    self._store.pop(k, None)

        self._store[key] = (time.time() + ttl_seconds, value)
        return True

    async def delete(self, key: str) -> bool:
        return self._store.pop(key, None) is not None

    async def delete_pattern(self, pattern: str) -> int:
        matching = [
            k for k in list(self._store.keys()) if fnmatch.fnmatchcase(k, pattern)
        ]
        for k in matching:
            self._store.pop(k, None)
        return len(matching)

    async def clear(self):
        self._store.clear()

    def size(self) -> int:
        return len(self._store)


class CacheMetrics:
    """Tracks cache hits, misses, latency telemetry, fallbacks, and stampede prevention."""

    def __init__(self):
        self.hits = 0
        self.misses = 0
        self.sets = 0
        self.deletes = 0
        self.invalidations = 0
        self.errors = 0
        self.fallback_events = 0
        self.stampede_prevented = 0
        self._redis_latency_sum_ms = 0.0
        self._redis_latency_samples = 0
        self._firestore_latency_sum_ms = 0.0
        self._firestore_latency_samples = 0

    def record_hit(self):
        self.hits += 1

    def record_miss(self):
        self.misses += 1

    def record_set(self):
        self.sets += 1

    def record_delete(self):
        self.deletes += 1

    def record_invalidation(self):
        self.invalidations += 1

    def record_error(self):
        self.errors += 1

    def record_fallback(self):
        self.fallback_events += 1

    def record_stampede_prevented(self):
        self.stampede_prevented += 1

    def record_redis_latency(self, ms: float):
        self._redis_latency_sum_ms += ms
        self._redis_latency_samples += 1

    def record_firestore_latency(self, ms: float):
        self._firestore_latency_sum_ms += ms
        self._firestore_latency_samples += 1

    def to_dict(self) -> Dict[str, Any]:
        total_lookups = self.hits + self.misses
        hit_ratio = round((self.hits / total_lookups) * 100, 2) if total_lookups > 0 else 0.0
        avg_redis_ms = (
            round(self._redis_latency_sum_ms / self._redis_latency_samples, 3)
            if self._redis_latency_samples > 0
            else 0.0
        )
        avg_fs_ms = (
            round(self._firestore_latency_sum_ms / self._firestore_latency_samples, 2)
            if self._firestore_latency_samples > 0
            else 0.0
        )
        return {
            "hits": self.hits,
            "misses": self.misses,
            "hit_ratio_percent": hit_ratio,
            "sets": self.sets,
            "deletes": self.deletes,
            "invalidations": self.invalidations,
            "errors": self.errors,
            "fallback_events": self.fallback_events,
            "stampede_prevented": self.stampede_prevented,
            "total_lookups": total_lookups,
            "redis_latency_avg_ms": avg_redis_ms,
            "firestore_latency_avg_ms": avg_fs_ms,
        }


class CacheManager:
    """
    Central Redis + Fallback Cache Manager for AQS.
    Supports connection pooling, cache-aside with stampede protection,
    role/department-scoped versioned keys, and cross-entity invalidation.
    """

    def __init__(self):
        self._pool = None
        self._redis_client = None
        self._is_redis_ready = False
        self._last_reconnect_attempt = 0.0
        self._reconnect_cooldown_sec = 30.0
        self._memory_cache = InMemoryFallbackCache()
        self._metrics = CacheMetrics()
        self._singleflight_locks: Dict[str, asyncio.Lock] = {}
        self._mem_gen_locks: Dict[str, tuple[str, float]] = {}
        self._sched_epochs: Dict[str, int] = {}

    @property
    def is_redis_active(self) -> bool:
        return self._is_redis_ready and self._redis_client is not None

    @property
    def backend_type(self) -> str:
        return "redis" if self.is_redis_active else "memory_fallback"

    @property
    def version(self) -> str:
        return (settings.CACHE_KEY_VERSION or "v1").strip()

    def _get_singleflight_lock(self, key: str) -> asyncio.Lock:
        lock = self._singleflight_locks.get(key)
        if lock is None:
            if len(self._singleflight_locks) > 2000:
                # Prune unlocked entries to bound lock dict size
                for k in list(self._singleflight_locks.keys())[:500]:
                    if not self._singleflight_locks[k].locked():
                        self._singleflight_locks.pop(k, None)
            lock = asyncio.Lock()
            self._singleflight_locks[key] = lock
        return lock

    async def initialize(self):
        """Initializes pooled Redis connection cleanly on startup without crashing."""
        if not settings.REDIS_ENABLED:
            logger.info("Redis cache disabled via REDIS_ENABLED=False. Using memory fallback cache.")
            self._is_redis_ready = False
            self._metrics.record_fallback()
            return

        self._last_reconnect_attempt = time.time()
        try:
            import socket
            parsed = urlparse(settings.REDIS_URL)
            host = parsed.hostname or "127.0.0.1"
            port = parsed.port or 6379
            is_local = host in ("127.0.0.1", "localhost", "::1")

            if is_local:
                probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                probe.settimeout(min(0.4, settings.REDIS_SOCKET_TIMEOUT))
                err = probe.connect_ex((host, port))
                probe.close()
                if err != 0:
                    self._is_redis_ready = False
                    self._redis_client = None
                    self._metrics.record_fallback()
                    logger.info(
                        "Redis at %s:%d unreachable (code %d). Degraded to in-memory fallback cache.",
                        host,
                        port,
                        err,
                    )
                    return

            import redis.asyncio as aioredis
            self._pool = aioredis.ConnectionPool.from_url(
                settings.REDIS_URL,
                max_connections=settings.REDIS_MAX_CONNECTIONS,
                decode_responses=True,
                socket_timeout=settings.REDIS_SOCKET_TIMEOUT,
                socket_connect_timeout=settings.REDIS_SOCKET_TIMEOUT,
                retry_on_timeout=True,
                health_check_interval=30,
                protocol=2,
            )
            self._redis_client = aioredis.Redis(connection_pool=self._pool)
            await self._redis_client.ping()
            self._is_redis_ready = True
            logger.info(
                "Redis cache connected successfully (%s, max_connections=%d).",
                sanitize_redis_target(settings.REDIS_URL),
                settings.REDIS_MAX_CONNECTIONS,
            )
        except Exception as exc:
            self._is_redis_ready = False
            self._redis_client = None
            self._pool = None
            self._metrics.record_error()
            self._metrics.record_fallback()
            logger.warning(
                "Redis initialization failed (%s). Gracefully falling back to in-memory cache.",
                str(exc),
            )

    async def _maybe_recover_connection(self):
        """Attempts periodic background recovery if Redis was offline and restarts."""
        if self.is_redis_active or not settings.REDIS_ENABLED:
            return
        now = time.time()
        if (now - self._last_reconnect_attempt) < self._reconnect_cooldown_sec:
            return
        await self.initialize()

    async def close(self):
        """Closes Redis client & connection pool gracefully on shutdown."""
        if self._redis_client:
            try:
                await self._redis_client.aclose()
                logger.info("Redis client closed cleanly.")
            except Exception as exc:
                logger.debug("Error closing Redis client: %s", str(exc))
        if self._pool:
            try:
                await self._pool.disconnect()
            except Exception:
                pass
        self._redis_client = None
        self._pool = None
        self._is_redis_ready = False

    async def ensure_initialized(self, skip_redis: bool = False):
        """Lazily initializes Redis connection outside FastAPI lifespan when needed."""
        if skip_redis or self.is_redis_active or not settings.REDIS_ENABLED:
            return
        if (time.time() - self._last_reconnect_attempt) < self._reconnect_cooldown_sec:
            return
        await self.initialize()

    async def get_many(self, keys: List[str], use_redis: bool = True) -> Dict[str, Any]:
        """Batch-retrieves multiple keys in a single Redis MGET round-trip."""
        if not keys:
            return {}
        results: Dict[str, Any] = {}
        if use_redis and self.is_redis_active:
            t0 = time.perf_counter()
            try:
                raw_vals = await self._redis_client.mget(keys)
                self._metrics.record_redis_latency((time.perf_counter() - t0) * 1000)
                for k, raw in zip(keys, raw_vals):
                    if raw is not None:
                        try:
                            results[k] = json.loads(raw)
                            self._metrics.record_hit()
                        except Exception:
                            self._metrics.record_error()
                            self._metrics.record_miss()
                    else:
                        self._metrics.record_miss()
                return results
            except Exception as exc:
                self._metrics.record_error()
                self._metrics.record_fallback()
                self._is_redis_ready = False
                logger.warning("Redis MGET error: %s. Falling back to memory cache.", str(exc))

        for k in keys:
            val = await self._memory_cache.get(k)
            if val is not None:
                results[k] = val
                self._metrics.record_hit()
            else:
                self._metrics.record_miss()
        return results

    async def set_many(self, items: Dict[str, tuple[Any, int]], use_redis: bool = True) -> bool:
        """Batch-writes multiple (value, ttl_seconds) pairs in one Redis pipeline."""
        if not items:
            return True
        if use_redis and self.is_redis_active:
            t0 = time.perf_counter()
            try:
                pipe = self._redis_client.pipeline(transaction=False)
                for k, (val, ttl) in items.items():
                    eff_ttl = ttl if (ttl and ttl > 0) else settings.REDIS_DEFAULT_TTL
                    serialized = json.dumps(val, default=json_serializer)
                    pipe.set(k, serialized, ex=eff_ttl)
                    self._metrics.record_set()
                await pipe.execute()
                self._metrics.record_redis_latency((time.perf_counter() - t0) * 1000)
                return True
            except Exception as exc:
                self._metrics.record_error()
                self._metrics.record_fallback()
                self._is_redis_ready = False
                logger.warning("Redis pipeline MSET error: %s. Falling back to memory cache.", str(exc))

        for k, (val, ttl) in items.items():
            eff_ttl = ttl if (ttl and ttl > 0) else settings.REDIS_DEFAULT_TTL
            self._metrics.record_set()
            await self._memory_cache.set(k, val, eff_ttl)
        return True

    async def get_scheduling_epochs(
        self, domains: List[str], db_scope: str = "prod", use_redis: bool = True
    ) -> Dict[str, int]:
        """Fetches monotonic cache epoch versions per scheduling domain in 1 round-trip."""
        if not domains:
            return {}
        keys = [f"aqs:{self.version}:sched:epoch:{db_scope}:{d}" for d in domains]
        epochs: Dict[str, int] = {}
        if use_redis and self.is_redis_active:
            try:
                raw_vals = await self._redis_client.mget(keys)
                for dom, raw in zip(domains, raw_vals):
                    if raw is not None:
                        epochs[dom] = int(raw)
                    else:
                        epochs[dom] = self._sched_epochs.get(f"{db_scope}:{dom}", 1)
                return epochs
            except Exception as exc:
                self._metrics.record_error()
                logger.debug("Redis epoch MGET error: %s", str(exc))

        for dom in domains:
            epochs[dom] = self._sched_epochs.get(f"{db_scope}:{dom}", 1)
        return epochs

    async def bump_scheduling_epoch(self, domain: str, db_scope: Optional[str] = None):
        """Atomically advances scheduling domain epoch so stale entries are never read."""
        scopes = [db_scope] if db_scope else ["prod"]
        for sc in scopes:
            k_mem = f"{sc}:{domain}"
            current_epoch = self._sched_epochs.get(k_mem, 1)
            self._sched_epochs[k_mem] = current_epoch + 1
            if sc == "prod" and self.is_redis_active:
                try:
                    redis_key = f"aqs:{self.version}:sched:epoch:{sc}:{domain}"
                    await self._redis_client.set(redis_key, current_epoch, nx=True)
                    await self._redis_client.incr(redis_key)
                except Exception as exc:
                    self._metrics.record_error()
                    self._is_redis_ready = False
                    logger.warning(
                        "Redis epoch update failed for scheduling domain %s; "
                        "only the process-local fallback epoch advanced: %s",
                        domain,
                        str(exc),
                    )
            elif sc == "prod" and settings.REDIS_ENABLED:
                logger.warning(
                    "Redis is unavailable while invalidating scheduling domain %s; "
                    "only the process-local fallback epoch advanced.",
                    domain,
                )

    def key_sched(self, db_scope: str, domain: str, epoch: int, suffix: str) -> str:
        """Builds a versioned scheduling-input cache key isolated by DB scope and domain epoch."""
        return f"aqs:{self.version}:sched:{db_scope}:{domain}:e{epoch}:{suffix}"

    # -----------------------------------------------------------------
    # Core Cache Operations (Redis + Memory Fallback)
    # -----------------------------------------------------------------

    async def get(self, key: str) -> Optional[Any]:
        """Retrieves cached JSON value, recording hit/miss and latency metrics."""
        if self.is_redis_active:
            t0 = time.perf_counter()
            try:
                raw = await self._redis_client.get(key)
                self._metrics.record_redis_latency((time.perf_counter() - t0) * 1000)
                if raw is not None:
                    self._metrics.record_hit()
                    return json.loads(raw)
                self._metrics.record_miss()
                return None
            except json.JSONDecodeError as exc:
                self._metrics.record_error()
                logger.warning("Corrupt JSON in cache key %s: %s. Deleting entry.", key, str(exc))
                try:
                    await self._redis_client.delete(key)
                except Exception:
                    pass
                self._metrics.record_miss()
                return None
            except Exception as exc:
                self._metrics.record_error()
                self._metrics.record_fallback()
                self._is_redis_ready = False
                logger.warning("Redis GET error (%s): %s. Falling back to memory cache.", key, str(exc))

        val = await self._memory_cache.get(key)
        if val is not None:
            self._metrics.record_hit()
            return val
        self._metrics.record_miss()
        return None

    async def set(self, key: str, value: Any, ttl_seconds: Optional[int] = None) -> bool:
        """Serializes and stores value in Redis (with fallback to in-memory cache)."""
        effective_ttl = (
            ttl_seconds
            if (ttl_seconds and ttl_seconds > 0)
            else settings.REDIS_DEFAULT_TTL
        )
        self._metrics.record_set()

        if self.is_redis_active:
            t0 = time.perf_counter()
            try:
                serialized = json.dumps(value, default=json_serializer)
                await self._redis_client.set(key, serialized, ex=effective_ttl)
                self._metrics.record_redis_latency((time.perf_counter() - t0) * 1000)
                return True
            except TypeError as exc:
                self._metrics.record_error()
                logger.warning("Cache serialization error for key %s: %s", key, str(exc))
                return False
            except Exception as exc:
                self._metrics.record_error()
                self._metrics.record_fallback()
                self._is_redis_ready = False
                logger.warning("Redis SET error (%s): %s. Falling back to memory cache.", key, str(exc))

        return await self._memory_cache.set(key, value, effective_ttl)

    async def delete(self, key: str) -> bool:
        """Deletes exact key from both Redis and fallback cache."""
        self._metrics.record_delete()
        success = False
        if self.is_redis_active:
            try:
                res = await self._redis_client.delete(key)
                success = bool(res > 0)
            except Exception as exc:
                self._metrics.record_error()
                self._is_redis_ready = False
                self._metrics.record_fallback()
                logger.warning(
                    "Redis DELETE failed for cache key %s; only process-local invalidation "
                    "can be guaranteed: %s",
                    key,
                    str(exc),
                )

        mem_res = await self._memory_cache.delete(key)
        return success or mem_res

    async def delete_pattern(self, pattern: str, retries: int = 2) -> int:
        """Invalidates all cache entries matching pattern with retry safety."""
        self._metrics.record_delete()
        count = 0
        if self.is_redis_active:
            for attempt in range(retries):
                try:
                    keys = []
                    async for k in self._redis_client.scan_iter(match=pattern, count=200):
                        keys.append(k)
                    if keys:
                        # Delete in bounded chunks to avoid large blocking frames
                        for i in range(0, len(keys), 200):
                            count += await self._redis_client.delete(*keys[i : i + 200])
                    break
                except Exception as exc:
                    self._metrics.record_error()
                    if attempt == retries - 1:
                        self._is_redis_ready = False
                        self._metrics.record_fallback()
                        logger.warning(
                            "Redis delete_pattern failed for %s; only process-local invalidation "
                            "can be guaranteed: %s",
                            pattern,
                            str(exc),
                        )

        mem_count = await self._memory_cache.delete_pattern(pattern)
        return max(count, mem_count)

    async def get_or_set(
        self,
        key: str,
        fetcher: Callable[[], Awaitable[Any]],
        ttl_seconds: Optional[int] = None,
        bypass_cache: bool = False,
        cache_empty: bool = False,
    ) -> Any:
        """
        Production Cache-Aside helper with singleflight stampede protection.
        - On bypass_cache=True (e.g. solver generation inputs), queries Firestore directly.
        - On concurrent misses for the same key, only ONE coroutine queries Firestore while
          peers await the lock and read the populated cache entry.
        """
        if bypass_cache:
            t0 = time.perf_counter()
            data = await fetcher()
            self._metrics.record_firestore_latency((time.perf_counter() - t0) * 1000)
            return data

        cached = await self.get(key)
        if cached is not None:
            return cached

        lock = self._get_singleflight_lock(key)
        was_contended = lock.locked()
        async with lock:
            if was_contended:
                # Re-check cache after waiting for leader coroutine
                rechecked = await self.get(key)
                if rechecked is not None:
                    self._metrics.record_stampede_prevented()
                    return rechecked

            # Cross-worker soft distributed lock when Redis is available
            dist_lock_key = f"aqs:lock:{key}"
            acquired_dist = False
            if self.is_redis_active:
                try:
                    acquired_dist = bool(
                        await self._redis_client.set(dist_lock_key, "1", nx=True, px=3000)
                    )
                    if not acquired_dist:
                        await asyncio.sleep(0.05)
                        rechecked = await self.get(key)
                        if rechecked is not None:
                            self._metrics.record_stampede_prevented()
                            return rechecked
                except Exception:
                    pass

            try:
                t0 = time.perf_counter()
                data = await fetcher()
                self._metrics.record_firestore_latency((time.perf_counter() - t0) * 1000)

                if data is not None and (cache_empty or (not isinstance(data, (list, dict)) or len(data) > 0)):
                    await self.set(key, data, ttl_seconds=ttl_seconds)
                return data
            finally:
                if acquired_dist and self.is_redis_active:
                    try:
                        await self._redis_client.delete(dist_lock_key)
                    except Exception:
                        pass

    # -----------------------------------------------------------------
    # Deterministic Scoped Cache Key Builders (Role & Department Aware)
    # -----------------------------------------------------------------

    @staticmethod
    def key_departments(category: Optional[str] = None) -> str:
        cat_tag = category.strip().lower() if category else "all"
        return f"aqs:depts:{cat_tag}"

    @staticmethod
    def key_sections_list(
        department_id: Optional[str] = None,
        academic_year: Optional[str] = None,
        semester: Optional[int] = None,
        student_year: Optional[str] = None,
    ) -> str:
        dept_tag = department_id.strip().lower() if department_id else "global"
        ay_tag = (academic_year or "all").replace("–", "-").strip()
        sem_tag = f"sem{semester}" if semester is not None else "all"
        yr_tag = student_year.strip().lower().replace(" ", "_") if student_year else "all"
        return f"aqs:sections:list:{dept_tag}:{ay_tag}:{sem_tag}:{yr_tag}"

    @staticmethod
    def key_section_detail(section_id: str) -> str:
        return f"aqs:sections:item:{section_id.strip()}"

    @staticmethod
    def key_faculty_list(department_id: Optional[str] = None, scope_role: Optional[str] = None) -> str:
        dept_tag = department_id.strip().lower() if department_id else "global"
        role_tag = scope_role.strip().lower() if scope_role else "any"
        return f"aqs:faculty:list:{dept_tag}:{role_tag}"

    @staticmethod
    def key_faculty_detail(faculty_id: str) -> str:
        return f"aqs:faculty:item:{faculty_id.strip()}"

    @staticmethod
    def key_subjects_list(
        department_id: Optional[str] = None,
        semester: Optional[int] = None,
        scope_role: Optional[str] = None,
    ) -> str:
        dept_tag = department_id.strip().lower() if department_id else "global"
        sem_tag = f"sem{semester}" if semester is not None else "all"
        role_tag = scope_role.strip().lower() if scope_role else "any"
        return f"aqs:subjects:list:{dept_tag}:{sem_tag}:{role_tag}"

    @staticmethod
    def key_subject_detail(subject_id: str) -> str:
        return f"aqs:subjects:item:{subject_id.strip()}"

    @staticmethod
    def key_allotments_list(
        academic_year: Optional[str] = None,
        department_id: Optional[str] = None,
        semester: Optional[int] = None,
        section: Optional[str] = None,
        scope_role: Optional[str] = None,
    ) -> str:
        ay_tag = (academic_year or "all").replace("–", "-").strip()
        dept_tag = department_id.strip().lower() if department_id else "global"
        sem_tag = f"sem{semester}" if semester is not None else "all"
        sec_tag = section.strip().upper() if section else "all"
        role_tag = scope_role.strip().lower() if scope_role else "any"
        return f"aqs:allotments:list:{ay_tag}:{dept_tag}:{sem_tag}:{sec_tag}:{role_tag}"

    @staticmethod
    def key_rooms() -> str:
        return "aqs:facilities:rooms:all"

    @staticmethod
    def key_labs() -> str:
        return "aqs:facilities:labs:all"

    @staticmethod
    def key_fixed_classrooms() -> str:
        return "aqs:facilities:fixed_classrooms:all"

    @staticmethod
    def key_workload_list(
        department_id: Optional[str] = None,
        academic_year: Optional[str] = None,
        semester: Optional[int] = None,
        semester_type: Optional[str] = None,
    ) -> str:
        dept_tag = department_id.strip().lower() if department_id else "global"
        ay_tag = (academic_year or "all").replace("–", "-").strip()
        sem_tag = f"sem{semester}" if semester is not None else "sem_all"
        type_tag = str(semester_type).strip().lower() if semester_type else "type_all"
        return f"aqs:workload:list:{dept_tag}:{ay_tag}:{sem_tag}:{type_tag}"

    @staticmethod
    def key_preferences_list(
        scope: str,
        department_id: Optional[str] = None,
        academic_year: Optional[str] = None,
        semester: Optional[int] = None,
        status_filter: Optional[str] = None,
    ) -> str:
        dept_tag = department_id.strip().lower() if department_id else "global"
        ay_tag = (academic_year or "all").replace("–", "-").strip()
        sem_tag = f"sem{semester}" if semester is not None else "all"
        st_tag = (status_filter or "all").strip().lower()
        return f"aqs:preferences:{scope}:{dept_tag}:{ay_tag}:{sem_tag}:{st_tag}"

    @staticmethod
    def key_timetable_item(timetable_id: str, scope_role: Optional[str] = None) -> str:
        role_tag = scope_role.strip().lower() if scope_role else "any"
        return f"aqs:timetables:item:{timetable_id.strip()}:{role_tag}"

    @staticmethod
    def key_timetable_slots(
        timetable_id: Optional[str] = None,
        day: Optional[str] = None,
        faculty_id: Optional[str] = None,
        room_id: Optional[str] = None,
        scope_role: Optional[str] = None,
    ) -> str:
        tt_tag = timetable_id.strip() if timetable_id else "all"
        day_tag = day.strip().lower() if day else "all"
        fac_tag = faculty_id.strip() if faculty_id else "all"
        rm_tag = room_id.strip() if room_id else "all"
        role_tag = scope_role.strip().lower() if scope_role else "any"
        return f"aqs:timetables:slots:{tt_tag}:{day_tag}:{fac_tag}:{rm_tag}:{role_tag}"

    @staticmethod
    def key_timetables_list(
        scope_role: Optional[str],
        department_id: Optional[str],
        academic_year: Optional[str] = None,
        semester: Optional[int] = None,
        section: Optional[str] = None,
        status_filter: Optional[str] = None,
    ) -> str:
        role_tag = scope_role.strip().lower() if scope_role else "public"
        dept_tag = department_id.strip().lower() if department_id else "global"
        ay_tag = (academic_year or "all").replace("–", "-").strip()
        sem_tag = f"sem{semester}" if semester is not None else "all"
        sec_tag = section.strip().upper() if section else "all"
        st_tag = status_filter.strip().upper() if status_filter else "default"
        return f"aqs:timetables:list:{role_tag}:{dept_tag}:{ay_tag}:{sem_tag}:{sec_tag}:{st_tag}"

    @staticmethod
    def key_department_timetables(
        department_id: Optional[str],
        academic_year: Optional[str],
        scope_role: Optional[str] = None,
    ) -> str:
        dept_tag = department_id.strip().lower() if department_id else "firstyear"
        ay_tag = (academic_year or "all").replace("–", "-").strip()
        role_tag = scope_role.strip().lower() if scope_role else "public"
        return f"aqs:timetables:dept:{dept_tag}:{ay_tag}:{role_tag}"

    @staticmethod
    def key_faculty_timetables(faculty_id: str, scope_role: Optional[str] = None) -> str:
        role_tag = scope_role.strip().lower() if scope_role else "public"
        return f"aqs:timetables:faculty:{faculty_id.strip()}:{role_tag}"

    @staticmethod
    def key_dean_verification_snapshot() -> str:
        return "aqs:dean_verification:snapshot:all"

    @staticmethod
    def key_user_profile(uid: str) -> str:
        return f"aqs:auth:user:{uid.strip()}"

    # -----------------------------------------------------------------
    # Reliable Cross-Entity Invalidation Matrix (Section 7)
    # -----------------------------------------------------------------

    async def invalidate_departments(self):
        self._metrics.record_invalidation()
        await self.delete_pattern("aqs:depts:*")
        await self.invalidate_dean_verification()
        logger.info("Invalidated departments and verification caches.")

    async def invalidate_sections(self, department_id: Optional[str] = None):
        self._metrics.record_invalidation()
        if department_id:
            await self.delete_pattern(f"aqs:sections:list:{department_id.strip().lower()}:*")
        else:
            await self.delete_pattern("aqs:sections:*")
        await self.delete_pattern("aqs:sections:list:global:*")
        logger.info("Invalidated sections cache for dept=%s", department_id)

    async def invalidate_faculty(
        self,
        department_id: Optional[str] = None,
        faculty_id: Optional[str] = None,
        include_timetables: bool = True,
    ):
        """Invalidates faculty, workload, allocations, and dependent timetable/verification caches."""
        self._metrics.record_invalidation()
        await self.bump_scheduling_epoch("faculty")
        await self.bump_scheduling_epoch("allotments")
        if department_id:
            dept_l = department_id.strip().lower()
            await self.delete_pattern(f"aqs:faculty:list:{dept_l}:*")
            await self._delete_workload_cache(department_id)
            await self.delete_pattern(f"aqs:allotments:list:*:{dept_l}:*")
        else:
            await self.delete_pattern("aqs:faculty:*")
            await self._delete_workload_cache()
            await self.delete_pattern("aqs:allotments:*")

        await self.delete_pattern("aqs:faculty:list:global:*")
        await self.delete_pattern("aqs:allotments:list:*:global:*")
        if faculty_id:
            await self.delete(self.key_faculty_detail(faculty_id))
            await self.delete_pattern(f"aqs:timetables:faculty:{faculty_id.strip()}:*")
        if include_timetables:
            await self.delete_pattern("aqs:timetables:*")
        await self.invalidate_dean_verification()
        logger.info("Invalidated faculty & downstream caches for dept=%s, faculty_id=%s", department_id, faculty_id)

    async def invalidate_subjects(
        self,
        department_id: Optional[str] = None,
        subject_id: Optional[str] = None,
        include_timetables: bool = True,
    ):
        """Invalidates subject catalog, allocations, and affected timetable caches."""
        self._metrics.record_invalidation()
        await self.bump_scheduling_epoch("subjects")
        await self.bump_scheduling_epoch("allotments")
        if department_id:
            dept_l = department_id.strip().lower()
            await self.delete_pattern(f"aqs:subjects:list:{dept_l}:*")
            await self.delete_pattern(f"aqs:allotments:list:*:{dept_l}:*")
        else:
            await self.delete_pattern("aqs:subjects:*")
            await self.delete_pattern("aqs:allotments:*")

        await self.delete_pattern("aqs:subjects:list:global:*")
        await self.delete_pattern("aqs:allotments:list:*:global:*")
        if subject_id:
            await self.delete(self.key_subject_detail(subject_id))
        if include_timetables:
            await self.delete_pattern("aqs:timetables:*")
        await self.invalidate_dean_verification()
        logger.info("Invalidated subjects & downstream caches for dept=%s, subject_id=%s", department_id, subject_id)

    async def invalidate_facilities(self):
        """Invalidates rooms, labs, fixed classrooms, and utilization/verification caches."""
        self._metrics.record_invalidation()
        await self.bump_scheduling_epoch("facilities")
        await self.delete(self.key_rooms())
        await self.delete(self.key_labs())
        await self.delete(self.key_fixed_classrooms())
        await self.invalidate_dean_verification()
        logger.info("Invalidated rooms, labs, fixed classrooms, and utilization caches.")

    async def invalidate_allotments(self, department_id: Optional[str] = None):
        """Invalidates allotments, workloads, and affected timetable caches."""
        self._metrics.record_invalidation()
        await self.bump_scheduling_epoch("allotments")
        if department_id:
            dept_l = department_id.strip().lower()
            await self.delete_pattern(f"aqs:allotments:list:*:{dept_l}:*")
            await self._delete_workload_cache(department_id)
            await self.delete_pattern(f"aqs:timetables:dept:{dept_l}:*")
        else:
            await self.delete_pattern("aqs:allotments:*")
            await self._delete_workload_cache()
            await self.delete_pattern("aqs:timetables:*")

        await self.delete_pattern("aqs:allotments:list:*:global:*")
        await self.delete_pattern("aqs:timetables:list:*")
        await self.invalidate_dean_verification()
        logger.info("Invalidated allotments, workload, and timetable caches for dept=%s", department_id)

    async def invalidate_preferences(self, department_id: Optional[str] = None):
        """Invalidates preference caches and coordinator scheduling preference lookups."""
        self._metrics.record_invalidation()
        await self.bump_scheduling_epoch("preferences")
        if department_id:
            dept_l = department_id.strip().lower()
            await self.delete_pattern(f"aqs:preferences:*:{dept_l}:*")
        else:
            await self.delete_pattern("aqs:preferences:*")
        await self.delete_pattern("aqs:preferences:*:global:*")
        logger.info("Invalidated preferences cache for dept=%s", department_id)

    async def invalidate_timetable(self, timetable_id: Optional[str] = None, department_id: Optional[str] = None):
        """Invalidates timetable, slot, faculty-schedule, workload, and Dean verification caches."""
        self._metrics.record_invalidation()
        await self.bump_scheduling_epoch("timetables")
        if timetable_id:
            await self.delete_pattern(f"aqs:timetables:item:{timetable_id.strip()}:*")
            await self.delete_pattern(f"aqs:timetables:slots:{timetable_id.strip()}:*")
        else:
            await self.delete_pattern("aqs:timetables:item:*")
            await self.delete_pattern("aqs:timetables:slots:*")

        if department_id:
            dept_l = department_id.strip().lower()
            await self.delete_pattern(f"aqs:timetables:dept:{dept_l}:*")
            await self.delete_pattern(f"aqs:timetables:list:*:{dept_l}:*")
            await self._delete_workload_cache(department_id)
        else:
            await self.delete_pattern("aqs:timetables:*")
            await self._delete_workload_cache()

        await self.delete_pattern("aqs:timetables:list:*:global:*")
        await self.delete_pattern("aqs:timetables:slots:all:*")
        await self.delete_pattern("aqs:timetables:faculty:*")
        await self.invalidate_dean_verification()
        logger.info("Invalidated timetable, slots, faculty schedules & verification caches for tt=%s dept=%s", timetable_id, department_id)

    async def invalidate_scheduling_config(self):
        """Invalidates academic-year, soft-constraint, and institutional-duty caches."""
        self._metrics.record_invalidation()
        await self.bump_scheduling_epoch("config")
        await self.delete_pattern(f"aqs:{self.version}:sched:*:config:*")

    async def _delete_workload_cache(self, department_id: Optional[str] = None):
        if department_id:
            dept_l = department_id.strip().lower()
            await self.delete_pattern(f"aqs:workload:list:{dept_l}:*")
            await self.delete_pattern("aqs:workload:list:global:*")
        else:
            await self.delete_pattern("aqs:workload:list:*")

    async def invalidate_workload_records(self):
        """Invalidates department and global workload-list cache entries."""
        self._metrics.record_invalidation()
        await self._delete_workload_cache()

    async def invalidate_dean_verification(self):
        """Invalidates Dean final timetable verification & utilization caches."""
        await self.delete_pattern("aqs:dean_verification:*")

    async def invalidate_user(self, uid: str):
        await self.delete(self.key_user_profile(uid))
        logger.info("Invalidated user profile cache for uid=%s", uid)

    def get_telemetry(self) -> Dict[str, Any]:
        """Returns synchronous cache metrics snapshot (no secrets exposed)."""
        data = self._metrics.to_dict()
        data["backend_type"] = self.backend_type
        data["redis_configured"] = settings.REDIS_ENABLED
        data["redis_target"] = sanitize_redis_target(settings.REDIS_URL)
        data["redis_connected"] = self._is_redis_ready
        data["memory_cache_entries"] = self._memory_cache.size()
        data["ttl_policy_seconds"] = {
            "departments": settings.CACHE_TTL_DEPARTMENTS,
            "sections": settings.CACHE_TTL_SECTIONS,
            "subjects": settings.CACHE_TTL_SUBJECTS,
            "rooms": settings.CACHE_TTL_ROOMS,
            "labs": settings.CACHE_TTL_LABS,
            "faculty": settings.CACHE_TTL_FACULTY,
            "preferences": settings.CACHE_TTL_PREFERENCES,
            "workload": settings.CACHE_TTL_WORKLOAD,
            "timetable_final": settings.CACHE_TTL_TIMETABLE_FINAL,
            "timetable_draft": settings.CACHE_TTL_TIMETABLE_DRAFT,
            "dean_verification": settings.CACHE_TTL_DEAN_VERIFICATION,
        }
        return data

    async def get_health_telemetry(self) -> Dict[str, Any]:
        """Returns rich async telemetry including Redis INFO memory usage when connected."""
        await self._maybe_recover_connection()
        data = self.get_telemetry()
        data["redis_memory_used_bytes"] = None
        data["redis_memory_human"] = None
        if self.is_redis_active:
            try:
                info = await self._redis_client.info("memory")
                data["redis_memory_used_bytes"] = info.get("used_memory")
                data["redis_memory_human"] = info.get("used_memory_human")
            except Exception as exc:
                self._metrics.record_error()
                logger.debug("Could not fetch Redis memory info: %s", str(exc))
        return data

    async def acquire_generation_lock(
        self, timetable_id: str, ttl_seconds: Optional[int] = None
    ) -> Optional[str]:
        """
        Acquires a generation lock for one timetable scope.
        - Uses atomic Redis SET NX EX when Redis is active (required in serverless mode).
        - In serverless mode, NEVER falls back to process-local memory; raises
          DistributedLockUnavailableError if Redis is disabled or unreachable.
        - On localhost (non-serverless) when Redis is disabled/unreachable, uses a
          process-local TTL lock dictionary (_mem_gen_locks).
        Returns the owner lock token on success, or None if already locked.
        """
        effective_ttl = max(30, int(ttl_seconds or settings.GENERATION_LOCK_TTL_SECONDS or 180))
        token = uuid.uuid4().hex
        lock_key = f"aqs:genlock:{timetable_id}"
        await self._maybe_recover_connection()
        if self.is_redis_active and self._redis_client is not None:
            try:
                acquired = await self._redis_client.set(
                    lock_key, token, nx=True, ex=effective_ttl
                )
                return token if acquired else None
            except Exception as exc:
                self._metrics.record_error()
                if settings.is_serverless:
                    raise DistributedLockUnavailableError(
                        "Distributed generation lock unavailable: Redis connection failed in serverless mode."
                    ) from exc
                logger.warning(
                    "Redis generation lock failed on localhost, using process-local lock: %s",
                    str(exc),
                )
        elif settings.is_serverless:
            raise DistributedLockUnavailableError(
                "Distributed generation lock unavailable: managed Redis is required in serverless mode."
            )

        now = time.monotonic()
        expired = [k for k, (_, exp) in self._mem_gen_locks.items() if exp <= now]
        for k in expired:
            self._mem_gen_locks.pop(k, None)
        if timetable_id in self._mem_gen_locks:
            return None
        self._mem_gen_locks[timetable_id] = (token, now + effective_ttl)
        return token

    async def renew_generation_lock(
        self, timetable_id: str, token: Optional[str], ttl_seconds: Optional[int] = None
    ) -> bool:
        """Renews lock TTL only if the caller still owns the lock token."""
        if not token:
            return False
        effective_ttl = max(30, int(ttl_seconds or settings.GENERATION_LOCK_TTL_SECONDS or 180))
        lock_key = f"aqs:genlock:{timetable_id}"
        if self.is_redis_active and self._redis_client is not None:
            try:
                lua = (
                    "if redis.call('get', KEYS[1]) == ARGV[1] then "
                    "return redis.call('expire', KEYS[1], tonumber(ARGV[2])) else return 0 end"
                )
                res = await self._redis_client.eval(lua, 1, lock_key, token, str(effective_ttl))
                return bool(res)
            except Exception as exc:
                self._metrics.record_error()
                logger.debug("Redis generation lock renew error: %s", str(exc))
                return False

        cur = self._mem_gen_locks.get(timetable_id)
        if cur and cur[0] == token and cur[1] > time.monotonic():
            self._mem_gen_locks[timetable_id] = (token, time.monotonic() + effective_ttl)
            return True
        return False

    async def release_generation_lock(
        self, timetable_id: str, token: Optional[str]
    ) -> None:
        """Releases a generation lock only if owned by the caller's token."""
        if not token:
            return
        lock_key = f"aqs:genlock:{timetable_id}"
        if self.is_redis_active and self._redis_client is not None:
            try:
                lua = (
                    "if redis.call('get', KEYS[1]) == ARGV[1] then "
                    "return redis.call('del', KEYS[1]) else return 0 end"
                )
                await self._redis_client.eval(lua, 1, lock_key, token)
                return
            except Exception as exc:
                self._metrics.record_error()
                logger.debug("Redis generation lock release error: %s", str(exc))

        cur = self._mem_gen_locks.get(timetable_id)
        if cur and cur[0] == token:
            self._mem_gen_locks.pop(timetable_id, None)


# Global singleton instance
cache_manager = CacheManager()
