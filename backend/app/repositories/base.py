"""
Base repository pattern for Cloud Firestore collections.
Provides atomic document creation, query-level pagination, aggregation counting,
and field protection.
"""

from typing import List, Dict, Any, Optional, Sequence, Tuple
from datetime import datetime, timezone
import logging
from app.core.firebase import firebase_manager
from app.core.exceptions import (
    EntityNotFoundError,
    DuplicateEntityError,
    DatabaseNotReadyError,
)

logger = logging.getLogger("faculty_timetable.repository")
MAX_FIRESTORE_IN_VALUES = 30
MAX_FIRESTORE_BATCH_GET_IDS = 100


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_COLLECTION_TO_SCHED_DOMAIN: Dict[str, str] = {
    "subjects": "subjects",
    "faculty": "faculty",
    "allotments": "allotments",
    "rooms": "facilities",
    "labs": "facilities",
    "fixedClassrooms": "facilities",
    "facultyPreferences": "preferences",
    "timetables": "timetables",
    "timetableSlots": "timetables",
    "workloadRecords": "workload",
    "commonInstitutionalEvents": "timetables",
    "institutionalAssignments": "timetables",
    "academicYears": "config",
    "softConstraints": "config",
    "constraintAuditHistory": "config",
    "institutionalDuties": "config",
}


class BaseFirestoreRepository:
    """Base class providing typed CRUD operations on a single Firestore collection."""

    def __init__(self, collection_name: str):
        self.collection_name = collection_name

    @property
    def is_ready(self) -> bool:
        """Checks if Firestore client is initialized and ready."""
        return firebase_manager.is_initialized

    def _get_collection_ref(self):
        """Returns the Firestore collection reference or raises clean exception."""
        if not firebase_manager.is_initialized:
            raise DatabaseNotReadyError(
                f"Firestore is not initialized. Please verify credentials in backend/.env"
            )
        db = firebase_manager.get_db()
        return db.collection(self.collection_name)

    async def get_by_id(self, doc_id: str) -> Optional[Dict[str, Any]]:
        """Fetch a single document by ID from Firestore, returning None if not found."""
        col = self._get_collection_ref()
        doc = col.document(doc_id).get()
        if doc.exists:
            data = doc.to_dict()
            data["id"] = doc.id
            return data
        return None

    async def get_many_by_ids(self, doc_ids: Sequence[str]) -> List[Optional[Dict[str, Any]]]:
        """Fetches distinct documents in bounded Firestore BatchGet requests."""
        unique_ids = list(dict.fromkeys(doc_id for doc_id in doc_ids if doc_id))
        if not unique_ids:
            return []

        collection = self._get_collection_ref()
        db = firebase_manager.get_db()
        documents: Dict[str, Dict[str, Any]] = {}
        for start in range(0, len(unique_ids), MAX_FIRESTORE_BATCH_GET_IDS):
            ids = unique_ids[start : start + MAX_FIRESTORE_BATCH_GET_IDS]
            references = [collection.document(doc_id) for doc_id in ids]
            for snapshot in db.get_all(references):
                if snapshot.exists:
                    data = snapshot.to_dict() or {}
                    data["id"] = snapshot.id
                    documents[snapshot.id] = data

        return [documents.get(doc_id) for doc_id in unique_ids]

    async def get_or_raise(self, doc_id: str) -> Dict[str, Any]:
        """Fetch a single document by ID, raising EntityNotFoundError if missing."""
        data = await self.get_by_id(doc_id)
        if not data:
            raise EntityNotFoundError(self.collection_name, doc_id)
        return data

    async def _bump_sched_epoch(self):
        domain = _COLLECTION_TO_SCHED_DOMAIN.get(self.collection_name)
        if not domain:
            return
        from app.core.cache import cache_manager
        db = getattr(firebase_manager, "_db", None)
        db_scope = f"mock_{id(db)}" if (db is not None and db.__class__.__name__ == "MockFirestoreClient") else "prod"
        await cache_manager.bump_scheduling_epoch(domain, db_scope=db_scope)

    async def exists(self, doc_id: str) -> bool:
        """Check whether a document with the given ID exists."""
        col = self._get_collection_ref()
        doc = col.document(doc_id).get()
        return bool(doc.exists)

    async def create(self, doc_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Creates a new document in Firestore using an ATOMIC create operation.
        Concurrent attempts to create the same document ID will fail atomically
        without overwriting existing documents.
        """
        col = self._get_collection_ref()
        doc_ref = col.document(doc_id)

        payload = dict(data)
        now = utc_now_iso()
        if "created_at" not in payload:
            payload["created_at"] = now
        payload["updated_at"] = now
        payload["id"] = doc_id

        # Use atomic create if available on the document reference
        try:
            if hasattr(doc_ref, "create"):
                doc_ref.create(payload)
            else:
                # Fallback for environments lacking .create(): check-then-set
                existing = doc_ref.get()
                if existing.exists:
                    raise DuplicateEntityError(self.collection_name, doc_id)
                doc_ref.set(payload)
        except Exception as exc:
            err_msg = str(exc).lower()
            if "already exists" in err_msg or "409" in err_msg or "conflict" in err_msg:
                raise DuplicateEntityError(self.collection_name, doc_id)
            raise

        await self._bump_sched_epoch()
        return payload

    async def update(self, doc_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        """
        Updates an existing document in Firestore.
        Protects system fields (id, created_at) from being overwritten.
        Raises EntityNotFoundError if document does not exist.
        """
        col = self._get_collection_ref()
        doc_ref = col.document(doc_id)

        existing = doc_ref.get()
        if not existing.exists:
            raise EntityNotFoundError(self.collection_name, doc_id)

        # Protect immutable system fields
        payload = {k: v for k, v in updates.items() if v is not None}
        payload.pop("id", None)
        payload.pop("created_at", None)
        payload["updated_at"] = utc_now_iso()

        doc_ref.update(payload)

        # Return merged full document
        updated_doc = doc_ref.get().to_dict()
        updated_doc["id"] = doc_id
        await self._bump_sched_epoch()
        return updated_doc

    async def delete(self, doc_id: str) -> bool:
        """
        Deletes a document from Firestore.
        Raises EntityNotFoundError if document does not exist.
        """
        col = self._get_collection_ref()
        doc_ref = col.document(doc_id)

        existing = doc_ref.get()
        if not existing.exists:
            raise EntityNotFoundError(self.collection_name, doc_id)

        doc_ref.delete()
        await self._bump_sched_epoch()
        return True

    async def list_all(
        self,
        filters: Optional[Dict[str, Any]] = None,
        limit: int = 100,
        offset: int = 0,
        order_by: Optional[List[Tuple[str, str]]] = None,
        start_after: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """
        Queries documents with optional equality filters, multi-field ordering,
        cursor-based start_after, and query-level pagination.
        """
        query = self._get_collection_ref()

        if filters:
            for field, val in filters.items():
                if val is not None:
                    query = query.where(field, "==", val)

        # Apply multi-field server-side ordering where supported
        if order_by and hasattr(query, "order_by"):
            from firebase_admin import firestore
            for field, direction in order_by:
                dir_val = getattr(firestore.Query, direction.upper(), firestore.Query.ASCENDING) if hasattr(firestore, "Query") else direction
                query = query.order_by(field, direction=dir_val)

        # Apply cursor-based pagination where supported
        if start_after is not None and hasattr(query, "start_after"):
            query = query.start_after(start_after)

        # Ensure limit and offset are integers (e.g. if Query object passed when invoked directly)
        actual_limit = getattr(limit, "default", limit) if not isinstance(limit, int) else limit
        actual_offset = getattr(offset, "default", offset) if not isinstance(offset, int) else offset

        # Apply query-level offset and limit where supported
        if hasattr(query, "offset") and actual_offset > 0:
            query = query.offset(actual_offset)
        if hasattr(query, "limit") and actual_limit > 0:
            query = query.limit(actual_limit)

        stream = query.stream()
        results: List[Dict[str, Any]] = []

        for doc in stream:
            data = doc.to_dict()
            data["id"] = doc.id
            results.append(data)

        return results

    async def list_all_paginated(
        self,
        filters: Optional[Dict[str, Any]] = None,
        *,
        in_filter: Optional[Tuple[str, Sequence[Any]]] = None,
        page_size: int = 100,
    ) -> List[Dict[str, Any]]:
        """Fetches every matching document using stable, bounded cursor pages."""
        if page_size < 1:
            raise ValueError("page_size must be greater than zero")

        in_values = list(dict.fromkeys(value for value in (in_filter[1] if in_filter else []) if value is not None))
        if in_filter and not in_values:
            return []

        value_chunks = [
            in_values[start : start + MAX_FIRESTORE_IN_VALUES]
            for start in range(0, len(in_values), MAX_FIRESTORE_IN_VALUES)
        ] if in_filter else [None]
        results_by_id: Dict[str, Dict[str, Any]] = {}

        for value_chunk in value_chunks:
            query = self._get_collection_ref()
            for field, value in (filters or {}).items():
                if value is not None:
                    query = query.where(field, "==", value)
            if in_filter and value_chunk is not None:
                query = query.where(in_filter[0], "in", value_chunk)
            if hasattr(query, "order_by"):
                query = query.order_by("__name__")

            cursor = None
            last_cursor_id = None
            while True:
                page_query = query
                if cursor is not None:
                    page_query = page_query.start_after(cursor)
                snapshots = list(page_query.limit(page_size).stream())
                for snapshot in snapshots:
                    data = snapshot.to_dict() or {}
                    data["id"] = snapshot.id
                    results_by_id[snapshot.id] = data
                if len(snapshots) < page_size:
                    break
                cursor = snapshots[-1]
                if cursor.id == last_cursor_id:
                    raise RuntimeError(
                        f"Firestore pagination did not advance for collection '{self.collection_name}'."
                    )
                last_cursor_id = cursor.id

        return list(results_by_id.values())

    async def count(self, filters: Optional[Dict[str, Any]] = None) -> int:
        """
        Counts documents using Firestore aggregation query where supported,
        avoiding reading entire documents into memory.
        """
        query = self._get_collection_ref()

        if filters:
            for field, val in filters.items():
                if val is not None:
                    query = query.where(field, "==", val)

        # Use native Firestore aggregation count if supported
        if hasattr(query, "count"):
            try:
                agg_result = query.count().get()
                # Returns [[AggregationResult(value=N)]]
                return agg_result[0][0].value
            except Exception as exc:
                logger.debug("Aggregation count query fallback: %s", str(exc))

        # Safe fallback
        docs = await self.list_all(filters=filters, limit=1000)
        return len(docs)
