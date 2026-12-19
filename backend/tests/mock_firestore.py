"""
In-memory Mock Firestore client for isolated unit and repository testing.
Supports atomic .create(), pagination .limit() / .offset() / .start_after(),
multi-field .order_by(), .count() aggregations, batched writes, and genuine
cross-collection transactional semantics with OCC conflict detection.
"""

from typing import Dict, Any, List, Optional, Tuple
import functools
from google.api_core import exceptions


class MockDocumentSnapshot:
    def __init__(self, doc_id: str, data: Optional[Dict[str, Any]] = None):
        self.id = doc_id
        self._data = dict(data) if data is not None else None

    @property
    def exists(self) -> bool:
        return self._data is not None

    def to_dict(self) -> Dict[str, Any]:
        return dict(self._data) if self._data is not None else {}


class MockDocumentReference:
    def __init__(
        self,
        collection_data: Dict[str, Dict[str, Any]],
        doc_id: str,
        collection_name: str = "default",
    ):
        self._store = collection_data
        self.id = doc_id
        self._collection_name = collection_name

    def get(self, transaction: Optional[Any] = None) -> MockDocumentSnapshot:
        if transaction is not None:
            res = transaction.get(self)
            if hasattr(res, "exists") and hasattr(res, "to_dict"):
                return res
            for snap in res:
                return snap
            return MockDocumentSnapshot(self.id, None)
        data = self._store.get(self.id)
        return MockDocumentSnapshot(self.id, data)

    def create(self, data: Dict[str, Any]):
        """Atomic creation: fails if document already exists."""
        if self.id in self._store:
            raise exceptions.AlreadyExists(f"409 Document already exists: {self.id}")
        self._store[self.id] = dict(data)

    def set(self, data: Dict[str, Any], merge: bool = False):
        if merge and self.id in self._store:
            self._store[self.id].update(data)
        else:
            self._store[self.id] = dict(data)

    def update(self, updates: Dict[str, Any]):
        if self.id not in self._store:
            raise exceptions.NotFound(f"404 Document not found: {self.id}")
        self._store[self.id].update(updates)

    def delete(self):
        if self.id in self._store:
            del self._store[self.id]


class MockAggregationResult:
    def __init__(self, value: int):
        self.value = value


class MockAggregationQuery:
    def __init__(self, count_val: int):
        self._count = count_val

    def get(self):
        return [[MockAggregationResult(self._count)]]


class MockCollectionReference:
    def __init__(
        self,
        collection_data: Dict[str, Dict[str, Any]],
        filters: Optional[List[tuple]] = None,
        offset_val: int = 0,
        limit_val: Optional[int] = None,
        collection_name: str = "default",
        orders: Optional[List[Tuple[str, str]]] = None,
        start_after_val: Optional[Any] = None,
    ):
        self._store = collection_data
        self._filters = filters or []
        self._offset_val = offset_val
        self._limit_val = limit_val
        self._name = collection_name
        self._orders = orders or []
        self._start_after = start_after_val

    def document(self, doc_id: str) -> MockDocumentReference:
        return MockDocumentReference(self._store, doc_id, collection_name=self._name)

    def where(self, field: str, op: str, value: Any) -> "MockCollectionReference":
        new_filters = list(self._filters)
        new_filters.append((field, op, value))
        return MockCollectionReference(
            self._store,
            new_filters,
            self._offset_val,
            self._limit_val,
            collection_name=self._name,
            orders=self._orders,
            start_after_val=self._start_after,
        )

    def order_by(self, field: str, direction: str = "ASCENDING") -> "MockCollectionReference":
        new_orders = list(self._orders)
        new_orders.append((field, direction))
        return MockCollectionReference(
            self._store,
            self._filters,
            self._offset_val,
            self._limit_val,
            collection_name=self._name,
            orders=new_orders,
            start_after_val=self._start_after,
        )

    def start_after(self, cursor: Any) -> "MockCollectionReference":
        return MockCollectionReference(
            self._store,
            self._filters,
            self._offset_val,
            self._limit_val,
            collection_name=self._name,
            orders=self._orders,
            start_after_val=cursor,
        )

    def offset(self, offset: int) -> "MockCollectionReference":
        return MockCollectionReference(
            self._store,
            self._filters,
            offset,
            self._limit_val,
            collection_name=self._name,
            orders=self._orders,
            start_after_val=self._start_after,
        )

    def limit(self, limit: int) -> "MockCollectionReference":
        return MockCollectionReference(
            self._store,
            self._filters,
            self._offset_val,
            limit,
            collection_name=self._name,
            orders=self._orders,
            start_after_val=self._start_after,
        )

    def count(self) -> MockAggregationQuery:
        matched = 0
        for doc_id, data in self._store.items():
            match = True
            for field, op, val in self._filters:
                if op == "==" and data.get(field) != val:
                    match = False
                    break
                if op == "in" and data.get(field) not in val:
                    match = False
                    break
            if match:
                matched += 1
        return MockAggregationQuery(matched)

    def stream(self):
        matched_docs: List[MockDocumentSnapshot] = []
        for doc_id, data in list(self._store.items()):
            match = True
            for field, op, val in self._filters:
                if op == "==" and data.get(field) != val:
                    match = False
                    break
                if op == "in" and data.get(field) not in val:
                    match = False
                    break
            if match:
                matched_docs.append(MockDocumentSnapshot(doc_id, data))

        # Apply multi-field server-side ordering
        if self._orders:
            def compare_snapshots(s1: MockDocumentSnapshot, s2: MockDocumentSnapshot):
                d1 = s1.to_dict()
                d2 = s2.to_dict()
                for field, direction in self._orders:
                    if field in ("id", "__name__"):
                        v1, v2 = s1.id, s2.id
                    else:
                        v1, v2 = d1.get(field), d2.get(field)

                    # Handle missing or malformed fields safely by standardizing to string comparison
                    v1 = str(v1) if v1 is not None else ""
                    v2 = str(v2) if v2 is not None else ""

                    dir_upper = str(direction).upper()
                    is_desc = "DESC" in dir_upper

                    if v1 < v2:
                        return 1 if is_desc else -1
                    elif v1 > v2:
                        return -1 if is_desc else 1
                return 0

            matched_docs = sorted(matched_docs, key=functools.cmp_to_key(compare_snapshots))

        # Apply start_after cursor
        if self._start_after is not None:
            cursor_id = None
            if hasattr(self._start_after, "id"):
                cursor_id = self._start_after.id
            elif isinstance(self._start_after, dict):
                cursor_id = self._start_after.get("id")
            elif isinstance(self._start_after, (list, tuple)) and len(self._start_after) > 0:
                # If tuple of values (e.g. [timestamp, id]), match by secondary field or id
                cursor_id = str(self._start_after[-1])
            elif isinstance(self._start_after, str):
                cursor_id = self._start_after

            found_idx = -1
            if cursor_id:
                for idx, doc in enumerate(matched_docs):
                    if doc.id == cursor_id:
                        found_idx = idx
                        break
            if found_idx != -1:
                matched_docs = matched_docs[found_idx + 1:]

        # Apply offset and limit
        if self._offset_val > 0:
            matched_docs = matched_docs[self._offset_val:]
        if self._limit_val is not None:
            matched_docs = matched_docs[:self._limit_val]

        for doc in matched_docs:
            yield doc


class MockBatch:
    """Emulates Firestore WriteBatch."""
    def __init__(self):
        self._operations = []

    def set(self, doc_ref: MockDocumentReference, data: Dict[str, Any], merge: bool = False):
        self._operations.append(("set", doc_ref, (data, merge)))

    def update(self, doc_ref: MockDocumentReference, data: Dict[str, Any]):
        self._operations.append(("update", doc_ref, data))

    def delete(self, doc_ref: MockDocumentReference):
        self._operations.append(("delete", doc_ref, None))

    def commit(self):
        for op, doc_ref, payload in self._operations:
            if op == "delete":
                doc_ref.delete()
            elif op == "set":
                data, merge = payload
                if merge and doc_ref.get().exists:
                    merged = doc_ref.get().to_dict()
                    merged.update(data)
                    doc_ref.set(merged)
                else:
                    doc_ref.set(data)
            elif op == "update":
                doc_ref.update(payload)
        self._operations.clear()


class MockTransaction:
    """
    Emulates Firestore Transaction with strict read-before-write validation,
    read tracking, OCC conflict detection on commit, and atomic commit/rollback.
    """
    def __init__(self, client: "MockFirestoreClient", max_attempts: int = 5, read_only: bool = False):
        self._client = client
        self._max_attempts = max_attempts
        self._read_only = read_only
        self._id = "mock_tx"
        self._reads: Dict[str, Optional[Dict[str, Any]]] = {}
        self._query_reads: List[Tuple[MockCollectionReference, Tuple[Tuple[str, Dict[str, Any]], ...]]] = []
        self._writes: List[tuple] = []
        self._has_written = False

    def _clean_up(self):
        self._reads.clear()
        self._query_reads.clear()
        self._writes.clear()
        self._has_written = False

    def _begin(self, retry_id=None):
        self._clean_up()

    def get(self, doc_ref):
        if self._has_written:
            from firebase_admin import firestore
            err_cls = getattr(firestore, "ReadAfterWriteError", RuntimeError)
            raise err_cls("Firestore transactions do not allow reads after writes.")
        if isinstance(doc_ref, MockCollectionReference):
            snapshots = list(doc_ref.stream())
            fingerprint = tuple(
                (snapshot.id, snapshot.to_dict())
                for snapshot in sorted(snapshots, key=lambda item: item.id)
            )
            self._query_reads.append((doc_ref, fingerprint))
            return (snap for snap in snapshots)
        snapshot = doc_ref.get()
        doc_key = f"{doc_ref._collection_name}/{doc_ref.id}"
        self._reads[doc_key] = snapshot.to_dict() if snapshot.exists else None
        return (snap for snap in (snapshot,))

    def create(self, doc_ref: MockDocumentReference, data: Dict[str, Any]):
        self._has_written = True
        self._writes.append(("create", doc_ref._collection_name, doc_ref.id, dict(data)))

    def set(self, doc_ref: MockDocumentReference, data: Dict[str, Any], merge: bool = False):
        self._has_written = True
        self._writes.append(("set", doc_ref._collection_name, doc_ref.id, (dict(data), merge)))

    def update(self, doc_ref: MockDocumentReference, data: Dict[str, Any]):
        self._has_written = True
        self._writes.append(("update", doc_ref._collection_name, doc_ref.id, dict(data)))

    def delete(self, doc_ref: MockDocumentReference):
        self._has_written = True
        self._writes.append(("delete", doc_ref._collection_name, doc_ref.id, None))

    def _commit(self):
        # 1. Concurrency conflict check: verify read documents haven't changed in client
        for doc_key, read_data in self._reads.items():
            col_name, doc_id = doc_key.split("/", 1)
            curr_store = self._client._collections.get(col_name, {})
            curr_data = curr_store.get(doc_id)
            if curr_data != read_data:
                raise exceptions.Aborted(f"Concurrent conflict on document '{doc_key}'")

        for query, read_fingerprint in self._query_reads:
            current_fingerprint = tuple(
                (snapshot.id, snapshot.to_dict())
                for snapshot in sorted(query.stream(), key=lambda item: item.id)
            )
            if current_fingerprint != read_fingerprint:
                raise exceptions.Aborted(
                    f"Concurrent conflict in query on collection '{query._name}'"
                )

        # 2. Check create constraints: fails if document exists
        for op, col_name, doc_id, payload in self._writes:
            if op == "create":
                store = self._client._collections.get(col_name, {})
                if doc_id in store:
                    raise exceptions.AlreadyExists(f"409 Document already exists: {doc_id}")

        # 3. Apply writes atomically
        for op, col_name, doc_id, payload in self._writes:
            store = self._client._collections.setdefault(col_name, {})
            if op == "delete":
                store.pop(doc_id, None)
            elif op == "create":
                store[doc_id] = dict(payload)
            elif op == "set":
                data, merge = payload
                if merge and doc_id in store:
                    store[doc_id].update(data)
                else:
                    store[doc_id] = dict(data)
            elif op == "update":
                if doc_id not in store:
                    raise exceptions.NotFound(f"404 Document not found: {doc_id}")
                store[doc_id].update(payload)

        self._clean_up()

    def _rollback(self):
        self._clean_up()


class MockFirestoreClient:
    """Mock client mimicking firebase_admin.firestore.Client."""
    def __init__(self):
        self._collections: Dict[str, Dict[str, Dict[str, Any]]] = {}

    def collection(self, name: str) -> MockCollectionReference:
        if name not in self._collections:
            self._collections[name] = {}
        return MockCollectionReference(self._collections[name], collection_name=name)

    def get_all(self, references):
        return (reference.get() for reference in references)

    def batch(self) -> MockBatch:
        return MockBatch()

    def transaction(self, max_attempts: int = 5, read_only: bool = False) -> MockTransaction:
        return MockTransaction(self, max_attempts=max_attempts, read_only=read_only)

    def reset(self):
        self._collections.clear()
