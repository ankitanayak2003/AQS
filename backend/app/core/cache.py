"""
AQS High-Performance Cache Layer with Asynchronous Redis and In-Memory Fallback.

Implements the Cache-Aside pattern with department-scoped authorization keys,
configurable TTLs, structured telemetry, and reliable invalidation.
Gracefully degrades to an in-memory TTL cache when Redis is unavailable or disabled,
ensuring the application never crashes while still reducing Firestore reads.
"""

import asyncio
import json
import logging
import time
from typing import Any, Dict, List, Optional, Set
from datetime import datetime, date

from app.core.config import settings

logger = logging.getLogger("aqs.cache")


def json_serializer(obj: Any) -> Any:
    """JSON serializer for objects not serializable by default json code."""
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    if isinstance(obj, set):
        return list(obj)
    raise TypeError(f"Type {type(obj)} not serializable")


class InMemoryFallbackCache:
    """
    Thread-safe in-memory TTL cache used as a fallback when Redis is unreachable
    or disabled. Preserves cache-aside semantics and avoids redundant Firestore queries.
    """

    def __init__(self, max_entries: int = 5000):
        self._store: Dict[str, tuple[float, Any]] = {}  # key -> (expires_at, value)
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
        # Simple eviction if oversized
        if len(self._store) >= self._max_entries:
            now = time.time()
            expired_keys = [k for k, (exp, _) in self._store.items() if now > exp]
            for k in expired_keys:
                self._store.pop(k, None)
            if len(self._store) >= self._max_entries:
                # Remove oldest 10%
                oldest_keys = sorted(self._store.keys(), key=lambda k: self._store[k][0])[:500]
                for k in oldest_keys:
                    self._store.pop(k, None)

        self._store[key] = (time.time() + ttl_seconds, value)
        return True

    async def delete(self, key: str) -> bool:
        return self._store.pop(key, None) is not None

    async def delete_pattern(self, pattern: str) -> int:
        """Deletes all keys matching a prefix or wildcard pattern."""
        prefix = pattern.replace("*", "")
        matching = [k for k in list(self._store.keys()) if k.startswith(prefix) or (prefix in k)]
        for k in matching:
            self._store.pop(k, None)
        return len(matching)

    async def clear(self):
        self._store.clear()

    def size(self) -> int:
        return len(self._store)


class CacheMetrics:
    """Tracks cache hits, misses, and operation telemetry."""

    def __init__(self):
        self.hits = 0
        self.misses = 0
        self.sets = 0
        self.deletes = 0
        self.errors = 0

    def record_hit(self):
        self.hits += 1

    def record_miss(self):
        self.misses += 1

    def record_set(self):
        self.sets += 1

    def record_delete(self):
        self.deletes += 1

    def record_error(self):
        self.errors += 1

    def to_dict(self) -> Dict[str, Any]:
        total_lookups = self.hits + self.misses
        hit_ratio = round((self.hits / total_lookups) * 100, 2) if total_lookups > 0 else 0.0
        return {
            "hits": self.hits,
            "misses": self.misses,
            "hit_ratio_percent": hit_ratio,
            "sets": self.sets,
            "deletes": self.deletes,
            "errors": self.errors,
            "total_lookups": total_lookups,
        }


class CacheManager:
    """
    Central Cache Manager for AQS.
    Handles Redis connection lifecycle, cache key generation, TTL dispatch,
    automatic JSON serialization, metrics, and graceful degradation.
    """

    def __init__(self):
        self._redis_client = None
        self._is_redis_ready = False
        self._memory_cache = InMemoryFallbackCache()
        self._metrics = CacheMetrics()
        self._lock: Optional[asyncio.Lock] = None

    @property
    def is_redis_active(self) -> bool:
        return self._is_redis_ready and self._redis_client is not None

    @property
    def backend_type(self) -> str:
        return "redis" if self.is_redis_active else "memory_fallback"

    async def initialize(self):
        """Initializes the Redis client on FastAPI startup."""
        if not settings.REDIS_ENABLED:
            logger.info("Redis cache is disabled via REDIS_ENABLED=False. Using high-performance memory fallback.")
            self._is_redis_ready = False
            return

        try:
            # Rapid socket probe before initializing asyncio connection pool
            import socket
            from urllib.parse import urlparse
            parsed = urlparse(settings.REDIS_URL)
            host = parsed.hostname or "127.0.0.1"
            port = parsed.port or 6379
            
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.3)
            err = s.connect_ex((host, port))
            s.close()
            if err != 0:
                self._is_redis_ready = False
                self._redis_client = None
                logger.info(
                    "Redis server at %s:%d is not reachable (socket code %d). Using high-performance in-memory fallback cache.",
                    host,
                    port,
                    err,
                )
                return

            import redis.asyncio as aioredis
            logger.info("Attempting connection to Redis at %s...", settings.REDIS_URL)
            self._redis_client = aioredis.from_url(
                settings.REDIS_URL,
                decode_responses=True,
                socket_timeout=1.5,
                socket_connect_timeout=1.5,
            )
            # Test connectivity
            await self._redis_client.ping()
            self._is_redis_ready = True
            logger.info("Redis cache connected successfully. Active cache backend: redis.")
        except Exception as exc:
            self._is_redis_ready = False
            self._redis_client = None
            logger.warning(
                "Redis connection failed or unavailable: %s. Gracefully degraded to memory fallback cache.",
                str(exc),
            )

    async def close(self):
        """Closes Redis connection gracefully on application shutdown."""
        if self._redis_client:
            try:
                await self._redis_client.close()
                logger.info("Redis connection closed cleanly.")
            except Exception as exc:
                logger.debug("Error closing Redis client: %s", str(exc))
            finally:
                self._redis_client = None
                self._is_redis_ready = False

    # -----------------------------------------------------------------
    # Core Cache Operations
    # -----------------------------------------------------------------

    async def get(self, key: str) -> Optional[Any]:
        """Retrieves a cached item by key, recording hit/miss metrics."""
        if self.is_redis_active:
            try:
                raw = await self._redis_client.get(key)
                if raw is not None:
                    self._metrics.record_hit()
                    return json.loads(raw)
                self._metrics.record_miss()
                return None
            except Exception as exc:
                self._metrics.record_error()
                logger.debug("Redis get error for key %s: %s. Falling back to memory.", key, str(exc))

        # Memory fallback
        val = await self._memory_cache.get(key)
        if val is not None:
            self._metrics.record_hit()
            return val
        self._metrics.record_miss()
        return None

    async def set(self, key: str, value: Any, ttl_seconds: Optional[int] = None) -> bool:
        """Stores a serialized value in cache with the given TTL."""
        effective_ttl = ttl_seconds if (ttl_seconds and ttl_seconds > 0) else settings.CACHE_TTL_FACULTY
        self._metrics.record_set()

        if self.is_redis_active:
            try:
                serialized = json.dumps(value, default=json_serializer)
                await self._redis_client.set(key, serialized, ex=effective_ttl)
                return True
            except Exception as exc:
                self._metrics.record_error()
                logger.debug("Redis set error for key %s: %s. Falling back to memory.", key, str(exc))

        # Memory fallback
        return await self._memory_cache.set(key, value, effective_ttl)

    async def delete(self, key: str) -> bool:
        """Deletes an exact key from cache."""
        self._metrics.record_delete()
        success = False
        if self.is_redis_active:
            try:
                res = await self._redis_client.delete(key)
                success = bool(res > 0)
            except Exception as exc:
                self._metrics.record_error()
                logger.debug("Redis delete error for key %s: %s", key, str(exc))

        mem_res = await self._memory_cache.delete(key)
        return success or mem_res

    async def delete_pattern(self, pattern: str) -> int:
        """Invalidates all cache entries matching a pattern (e.g. 'aqs:faculty:*')."""
        self._metrics.record_delete()
        count = 0
        if self.is_redis_active:
            try:
                keys = []
                async for k in self._redis_client.scan_iter(match=pattern):
                    keys.append(k)
                if keys:
                    count += await self._redis_client.delete(*keys)
            except Exception as exc:
                self._metrics.record_error()
                logger.debug("Redis delete_pattern error for pattern %s: %s", pattern, str(exc))

        mem_count = await self._memory_cache.delete_pattern(pattern)
        return max(count, mem_count)

    # -----------------------------------------------------------------
    # Deterministic Cache Key Builders (Scoped by Role and Department)
    # -----------------------------------------------------------------

    @staticmethod
    def key_departments(category: Optional[str] = None) -> str:
        cat_tag = category.strip().lower() if category else "all"
        return f"aqs:depts:{cat_tag}"

    @staticmethod
    def key_faculty_list(department_id: Optional[str] = None, scope_role: Optional[str] = None) -> str:
        dept_tag = department_id.strip().lower() if department_id else "global"
        role_tag = scope_role.strip().lower() if scope_role else "any"
        return f"aqs:faculty:list:{dept_tag}:{role_tag}"

    @staticmethod
    def key_faculty_detail(faculty_id: str) -> str:
        return f"aqs:faculty:item:{faculty_id.strip()}"

    @staticmethod
    def key_subjects_list(department_id: Optional[str] = None, semester: Optional[int] = None, scope_role: Optional[str] = None) -> str:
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
    def key_workload_list(department_id: Optional[str] = None, academic_year: Optional[str] = None) -> str:
        dept_tag = department_id.strip().lower() if department_id else "global"
        ay_tag = (academic_year or "all").replace("–", "-").strip()
        return f"aqs:workload:list:{dept_tag}:{ay_tag}"

    @staticmethod
    def key_timetable_item(timetable_id: str) -> str:
        return f"aqs:timetable:item:{timetable_id.strip()}"

    @staticmethod
    def key_timetable_slots(timetable_id: str) -> str:
        return f"aqs:timetable:slots:{timetable_id.strip()}"

    @staticmethod
    def key_department_timetables(department_id: Optional[str], academic_year: Optional[str]) -> str:
        dept_tag = department_id.strip().lower() if department_id else "firstyear"
        ay_tag = (academic_year or "all").replace("–", "-").strip()
        return f"aqs:timetables:dept:{dept_tag}:{ay_tag}"

    @staticmethod
    def key_user_profile(uid: str) -> str:
        return f"aqs:auth:user:{uid.strip()}"

    # -----------------------------------------------------------------
    # Granular Invalidation Operations (Never invalidate unrelated scopes)
    # -----------------------------------------------------------------

    async def invalidate_departments(self):
        """Invalidates department lists."""
        await self.delete_pattern("aqs:depts:*")
        logger.info("Invalidated departments cache.")

    async def invalidate_faculty(self, department_id: Optional[str] = None, faculty_id: Optional[str] = None):
        """Invalidates faculty directory and affected workload caches."""
        if department_id:
            await self.delete_pattern(f"aqs:faculty:list:{department_id.strip().lower()}:*")
            await self.delete_pattern(f"aqs:workload:list:{department_id.strip().lower()}:*")
        else:
            await self.delete_pattern("aqs:faculty:*")
            await self.delete_pattern("aqs:workload:*")

        # Global faculty lists (viewable by Dean/Principal/BasicScience) must also refresh
        await self.delete_pattern("aqs:faculty:list:global:*")
        if faculty_id:
            await self.delete(self.key_faculty_detail(faculty_id))
        logger.info("Invalidated faculty cache for dept=%s, faculty_id=%s", department_id, faculty_id)

    async def invalidate_subjects(self, department_id: Optional[str] = None, subject_id: Optional[str] = None):
        """Invalidates subject catalog and affected timetable caches."""
        if department_id:
            await self.delete_pattern(f"aqs:subjects:list:{department_id.strip().lower()}:*")
        else:
            await self.delete_pattern("aqs:subjects:*")

        await self.delete_pattern("aqs:subjects:list:global:*")
        if subject_id:
            await self.delete(self.key_subject_detail(subject_id))
        logger.info("Invalidated subjects cache for dept=%s, subject_id=%s", department_id, subject_id)

    async def invalidate_facilities(self):
        """Invalidates rooms, labs, and fixed classrooms."""
        await self.delete(self.key_rooms())
        await self.delete(self.key_labs())
        await self.delete(self.key_fixed_classrooms())
        logger.info("Invalidated rooms and labs facilities cache.")

    async def invalidate_allotments(self, department_id: Optional[str] = None):
        """Invalidates allotments and dependent workload/timetable caches."""
        if department_id:
            await self.delete_pattern(f"aqs:allotments:list:*:{department_id.strip().lower()}:*")
            await self.delete_pattern(f"aqs:workload:list:{department_id.strip().lower()}:*")
            await self.delete_pattern(f"aqs:timetables:dept:{department_id.strip().lower()}:*")
        else:
            await self.delete_pattern("aqs:allotments:*")
            await self.delete_pattern("aqs:workload:*")
            await self.delete_pattern("aqs:timetables:*")

        await self.delete_pattern("aqs:allotments:list:*:global:*")
        logger.info("Invalidated allotments cache for dept=%s", department_id)

    async def invalidate_timetable(self, timetable_id: str, department_id: Optional[str] = None):
        """Invalidates a specific timetable, its child slots, and department lists."""
        await self.delete(self.key_timetable_item(timetable_id))
        await self.delete(self.key_timetable_slots(timetable_id))
        if department_id:
            await self.delete_pattern(f"aqs:timetables:dept:{department_id.strip().lower()}:*")
        else:
            await self.delete_pattern("aqs:timetables:*")
        logger.info("Invalidated timetable cache for timetable_id=%s, dept=%s", timetable_id, department_id)

    async def invalidate_user(self, uid: str):
        """Invalidates cached user identity profile."""
        await self.delete(self.key_user_profile(uid))
        logger.info("Invalidated user profile cache for uid=%s", uid)

    def get_telemetry(self) -> Dict[str, Any]:
        """Provides cache telemetry and hit/miss statistics."""
        data = self._metrics.to_dict()
        data["backend_type"] = self.backend_type
        data["redis_configured"] = settings.REDIS_ENABLED
        data["redis_connected"] = self._is_redis_ready
        data["memory_cache_entries"] = self._memory_cache.size()
        return data


# Global singleton instance
cache_manager = CacheManager()
