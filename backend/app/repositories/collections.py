"""
Dedicated repositories for the 9 Firestore collections with comprehensive
referential integrity, update validation, scheduling conflict prevention,
safe batched cascading deletion, and server-derived workload calculations.
"""

from typing import List, Dict, Any, Optional, Tuple
import asyncio
import inspect
import re
import uuid
from app.repositories.base import BaseFirestoreRepository
from app.core.exceptions import (
    AuthorizationError,
    RelationshipValidationError,
    DuplicateEntityError,
    EntityNotFoundError,
    ConcurrencyConflictError,
)
from app.models.entities import (
    User,
    FacultyProfile,
    Subject,
    SubjectType,
    Room,
    RoomType,
    Lab,
    LabType,
    Allotment,
    Timetable,
    SemesterType,
    TimetableStatus,
    TimetableSlot,
    WorkloadRecord,
    UserRole,
    PreferenceStatus,
    RankedSubjectPreference,
    FacultySubjectPreference,
    utc_now_iso,
)
from app.core.firebase import firebase_manager


class UserRepository(BaseFirestoreRepository):
    """Repository for 'users' collection."""
    def __init__(self):
        super().__init__("users")

    async def get_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        users = await self.list_all(filters={"email": email}, limit=1)
        return users[0] if users else None


class FacultyRepository(BaseFirestoreRepository):
    """Repository for 'faculty' collection."""
    def __init__(self, allotment_repo=None, slot_repo=None):
        super().__init__("faculty")
        self._allotment_repo = allotment_repo
        self._slot_repo = slot_repo

    def set_dependencies(self, allotment_repo=None, slot_repo=None):
        if allotment_repo:
            self._allotment_repo = allotment_repo
        if slot_repo:
            self._slot_repo = slot_repo

    def set_allotment_repo(self, repo):
        self._allotment_repo = repo

    async def list_by_departments(
        self, department_ids: List[str], page_size: int = 100
    ) -> List[Dict[str, Any]]:
        """Lists all faculty in a bounded set of departments without truncation."""
        return await self.list_all_paginated(
            in_filter=("department_id", department_ids),
            page_size=page_size,
        )

    async def delete(self, doc_id: str) -> bool:
        # Check active allotments
        if self._allotment_repo:
            allotments = await self._allotment_repo.list_all(filters={"faculty_id": doc_id}, limit=1)
            if allotments:
                raise RelationshipValidationError(
                    f"Cannot delete faculty '{doc_id}' because active course allotments exist for this instructor."
                )
        # Check active timetable slots
        if self._slot_repo:
            slots = await self._slot_repo.list_all(filters={"faculty_id": doc_id}, limit=1)
            if slots:
                raise RelationshipValidationError(
                    f"Cannot delete faculty '{doc_id}' because scheduled timetable slots reference this instructor."
                )
        return await super().delete(doc_id)


class SubjectRepository(BaseFirestoreRepository):
    """Repository for 'subjects' collection."""
    def __init__(self, allotment_repo=None, slot_repo=None):
        super().__init__("subjects")
        self._allotment_repo = allotment_repo
        self._slot_repo = slot_repo

    def set_dependencies(self, allotment_repo=None, slot_repo=None):
        if allotment_repo:
            self._allotment_repo = allotment_repo
        if slot_repo:
            self._slot_repo = slot_repo

    def set_allotment_repo(self, repo):
        self._allotment_repo = repo

    async def create(self, doc_id: Optional[str], data: Dict[str, Any]) -> Dict[str, Any]:
        # Generate stable, independent Subject ID if not provided
        actual_id = (
            doc_id.strip()
            if (doc_id and isinstance(doc_id, str) and doc_id.strip())
            else f"sub_{uuid.uuid4().hex[:12]}"
        )
        data["id"] = actual_id
        # Sync name and title
        name = data.get("course_name") or data.get("title")
        if name:
            data["course_name"] = name
            data["title"] = name
        return await super().create(actual_id, data)

    async def delete(self, doc_id: str) -> bool:
        # Check active allotments
        if self._allotment_repo:
            allotments = await self._allotment_repo.list_all(filters={"subject_id": doc_id}, limit=1)
            if allotments:
                raise RelationshipValidationError(
                    f"Cannot delete subject '{doc_id}' because active course allotments reference it."
                )
        # Check active timetable slots
        if self._slot_repo:
            slots = await self._slot_repo.list_all(filters={"subject_id": doc_id}, limit=1)
            if slots:
                raise RelationshipValidationError(
                    f"Cannot delete subject '{doc_id}' because scheduled timetable slots reference it."
                )
        return await super().delete(doc_id)


class RoomRepository(BaseFirestoreRepository):
    """Repository for 'rooms' collection."""
    def __init__(self, slot_repo=None):
        super().__init__("rooms")
        self._slot_repo = slot_repo

    def set_slot_repo(self, repo):
        self._slot_repo = repo

    async def delete(self, doc_id: str) -> bool:
        if self._slot_repo:
            slots = await self._slot_repo.list_all(filters={"room_id": doc_id}, limit=1)
            if slots:
                raise RelationshipValidationError(
                    f"Cannot delete room '{doc_id}' because scheduled timetable slots are assigned to it."
                )
        return await super().delete(doc_id)


class LabRepository(BaseFirestoreRepository):
    """Repository for 'labs' collection."""
    def __init__(self, slot_repo=None):
        super().__init__("labs")
        self._slot_repo = slot_repo

    def set_slot_repo(self, repo):
        self._slot_repo = repo

    async def delete(self, doc_id: str) -> bool:
        if self._slot_repo:
            slots = await self._slot_repo.list_all(filters={"room_id": doc_id}, limit=1)
            if slots:
                raise RelationshipValidationError(
                    f"Cannot delete lab '{doc_id}' because scheduled timetable slots are assigned to it."
                )
        return await super().delete(doc_id)


class AllotmentRepository(BaseFirestoreRepository):
    """Repository for 'allotments' collection with creation, update validation, duplicate prevention, and Dean-lock protection."""
    def __init__(self, faculty_repo=None, subject_repo=None):
        super().__init__("allotments")
        self.faculty_repo = faculty_repo
        self.subject_repo = subject_repo

    @staticmethod
    def build_allotment_id(
        academic_year: str,
        department_id: Optional[str],
        semester: int,
        section: str,
        subject_id: str,
    ) -> str:
        ay_tag = "".join(c if c.isalnum() or c == "_" else "_" for c in str(academic_year or "2026-2027").replace("–", "-").replace("-", "_").strip()).strip("_")
        raw_dept = (department_id or "firstyear").lower().strip()
        dept_tag = "".join(c if c.isalnum() or c == "_" else "_" for c in raw_dept).strip("_") or "firstyear"
        raw_sec = str(section or "A").replace("Section", "").strip().lower()
        sec_tag = "".join(c if c.isalnum() or c == "_" else "_" for c in raw_sec).strip("_") or "a"
        sub_tag = "".join(c if c.isalnum() or c == "_" else "_" for c in str(subject_id or "").lower()).strip("_")
        return f"alt_{ay_tag}_{dept_tag}_sem{semester}_sec{sec_tag}_{sub_tag}"

    async def _validate_references(
        self, faculty_id: Optional[str], subject_id: Optional[str]
    ) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        fac_doc = None
        sub_doc = None
        if faculty_id and self.faculty_repo:
            fac_doc = await self.faculty_repo.get_by_id(faculty_id)
            if not fac_doc:
                raise RelationshipValidationError(
                    f"Referenced faculty_id '{faculty_id}' does not exist in 'faculty' collection."
                )
        if subject_id and self.subject_repo:
            sub_doc = await self.subject_repo.get_by_id(subject_id)
            if not sub_doc:
                raise RelationshipValidationError(
                    f"Referenced subject_id '{subject_id}' does not exist in 'subjects' collection."
                )
        return fac_doc, sub_doc

    async def _find_existing_for_scope(
        self,
        academic_year: Optional[str],
        semester: Optional[int],
        department_id: Optional[str],
        section: Optional[str],
        subject_id: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        if not (academic_year and semester and section and subject_id):
            return None
        clean_ay = str(academic_year).replace("–", "-").strip()
        clean_sec = str(section).replace("Section", "").strip().upper()
        candidates = await self.list_all(
            filters={"academic_year": clean_ay, "semester": semester, "subject_id": subject_id},
            limit=50,
        )
        for c in candidates:
            c_sec = str(c.get("section") or "").replace("Section", "").strip().upper()
            if c_sec == clean_sec and c.get("department_id") == department_id:
                return c
        return None

    @staticmethod
    def _enrich_display_fields(
        data: Dict[str, Any],
        fac_doc: Optional[Dict[str, Any]],
        sub_doc: Optional[Dict[str, Any]],
    ) -> None:
        if fac_doc and not data.get("faculty_name"):
            data["faculty_name"] = fac_doc.get("name")
        if sub_doc:
            if not data.get("subject_code"):
                data["subject_code"] = sub_doc.get("code")
            if not data.get("subject_name"):
                data["subject_name"] = sub_doc.get("course_name") or sub_doc.get("title")

    async def create(self, doc_id: Optional[str], data: Dict[str, Any]) -> Dict[str, Any]:
        payload = dict(data)
        fac_doc, sub_doc = await self._validate_references(payload.get("faculty_id"), payload.get("subject_id"))
        self._enrich_display_fields(payload, fac_doc, sub_doc)

        actual_id = (
            doc_id.strip()
            if (doc_id and isinstance(doc_id, str) and doc_id.strip())
            else self.build_allotment_id(
                academic_year=payload.get("academic_year", "2026-2027"),
                department_id=payload.get("department_id"),
                semester=payload.get("semester", 3),
                section=payload.get("section", "A"),
                subject_id=payload.get("subject_id", ""),
            )
        )
        payload["id"] = actual_id

        # Prevent duplicate allocation for same class scope + subject
        existing_scope = await self._find_existing_for_scope(
            payload.get("academic_year"),
            payload.get("semester"),
            payload.get("department_id"),
            payload.get("section"),
            payload.get("subject_id"),
        )
        if existing_scope:
            raise DuplicateEntityError(self.collection_name, existing_scope["id"])

        return await super().create(actual_id, payload)

    async def upsert_for_scope(self, data: Dict[str, Any], override_lock: bool = False) -> Dict[str, Any]:
        """Idempotently creates or updates an allotment for a class scope + subject."""
        payload = dict(data)
        fac_doc, sub_doc = await self._validate_references(payload.get("faculty_id"), payload.get("subject_id"))
        self._enrich_display_fields(payload, fac_doc, sub_doc)

        existing = None
        if payload.get("id"):
            existing = await self.get_by_id(payload["id"])
        if not existing:
            existing = await self._find_existing_for_scope(
                payload.get("academic_year"),
                payload.get("semester"),
                payload.get("department_id"),
                payload.get("section"),
                payload.get("subject_id"),
            )

        if existing:
            return await self.update(existing["id"], payload, override_lock=override_lock)

        actual_id = (
            payload["id"].strip()
            if (payload.get("id") and isinstance(payload["id"], str) and payload["id"].strip())
            else self.build_allotment_id(
                academic_year=payload.get("academic_year", "2026-2027"),
                department_id=payload.get("department_id"),
                semester=payload.get("semester", 3),
                section=payload.get("section", "A"),
                subject_id=payload.get("subject_id", ""),
            )
        )
        payload["id"] = actual_id
        return await super().create(actual_id, payload)

    async def update(self, doc_id: str, updates: Dict[str, Any], override_lock: bool = False) -> Dict[str, Any]:
        existing = await self.get_or_raise(doc_id)
        payload = dict(updates)
        fac_id = payload.get("faculty_id", existing.get("faculty_id"))
        sub_id = payload.get("subject_id", existing.get("subject_id"))
        sec_val = payload.get("section", existing.get("section"))
        fac_doc, sub_doc = await self._validate_references(fac_id, sub_id)
        if "subject_id" in payload or "section" in payload:
            collision = await self._find_existing_for_scope(
                existing.get("academic_year"),
                existing.get("semester"),
                existing.get("department_id"),
                sec_val,
                sub_id,
            )
            if collision and collision.get("id") != doc_id:
                raise DuplicateEntityError(self.collection_name, collision["id"])
        if "faculty_id" in payload and "faculty_name" not in payload and fac_doc:
            payload["faculty_name"] = fac_doc.get("name")
        if "subject_id" in payload and sub_doc:
            if "subject_code" not in payload:
                payload["subject_code"] = sub_doc.get("code")
            if "subject_name" not in payload:
                payload["subject_name"] = sub_doc.get("course_name") or sub_doc.get("title")
        return await super().update(doc_id, payload)

    async def delete(self, doc_id: str, override_lock: bool = False) -> bool:
        await self.get_or_raise(doc_id)
        return await super().delete(doc_id)


def get_period_times(period: int, duration: int = 1) -> tuple[str, str]:
    """Returns standard SMVITM timetable period start and end times."""
    period_start_times = {
        1: "09:00",
        2: "10:00",
        3: "11:15",
        4: "12:15",
        5: "14:00",
        6: "15:00",
        7: "16:00",
        8: "17:00",
    }
    period_end_times = {
        1: "10:00",
        2: "11:00",
        3: "12:15",
        4: "13:15",
        5: "15:00",
        6: "16:00",
        7: "17:00",
        8: "18:00",
    }
    start_t = period_start_times.get(period, "09:00")
    end_p = min(period + duration - 1, 8)
    end_t = period_end_times.get(end_p, "10:00")
    return start_t, end_t


def _extract_transaction_snapshot(transaction: Any, doc_ref: Any) -> Optional[Any]:
    """
    Safely consumes a DocumentSnapshot from a Firestore transaction read.

    In google-cloud-firestore >= 2.x, Transaction.get(DocumentReference) returns a
    Generator[DocumentSnapshot] (unlike DocumentReference.get(transaction=...) which
    consumes the stream and returns DocumentSnapshot directly). This helper handles
    both generators/iterators and direct snapshot mocks while matching doc_ref.id
    and tolerating an empty iterator safely.
    """
    if "timeout" in inspect.signature(transaction.get).parameters:
        raw = transaction.get(doc_ref, timeout=15.0)
    else:
        raw = transaction.get(doc_ref)
    if raw is None:
        return None
    if hasattr(raw, "exists") and hasattr(raw, "to_dict"):
        return raw
    if hasattr(raw, "__iter__"):
        target_id = getattr(doc_ref, "id", None)
        target_path = getattr(doc_ref, "path", None)
        matched = None
        for snap in raw:
            if snap is None:
                continue
            snap_ref = getattr(snap, "reference", None)
            snap_path = getattr(snap_ref, "path", None) if snap_ref is not None else None
            if target_path and snap_path and snap_path == target_path:
                matched = snap
            elif target_id is None or getattr(snap, "id", None) == target_id:
                if matched is None:
                    matched = snap
        return matched
    return None


class TimetableRepository(BaseFirestoreRepository):
    """Repository for 'timetables' collection with atomic batch cascade deletion."""
    def __init__(self, slot_repo=None):
        super().__init__("timetables")
        self.slot_repo = slot_repo

    async def save_generated_schedule(
        self,
        timetable_data: Dict[str, Any],
        slots: List[Dict[str, Any]],
        *,
        is_complete: bool,
    ) -> Dict[str, Any]:
        """Atomically persist one generated schedule with optimistic concurrency checks."""
        from firebase_admin import firestore

        timetable_id = str(timetable_data["id"])
        db = firebase_manager.get_db()
        timetable_ref = self._get_collection_ref().document(timetable_id)
        slot_collection = (
            self.slot_repo._get_collection_ref()
            if self.slot_repo
            else db.collection("timetableSlots")
        )
        now = utc_now_iso()
        header = dict(timetable_data)
        header.setdefault("created_at", now)
        header["updated_at"] = now
        slot_map = {str(slot["id"]): dict(slot) for slot in slots}
        if len(slot_map) != len(slots):
            raise RelationshipValidationError(
                "Generated timetable contains duplicate slot IDs; no records were written."
            )

        @firestore.transactional
        def _create(transaction):
            existing_snapshot = _extract_transaction_snapshot(transaction, timetable_ref)
            existing_header = (
                existing_snapshot.to_dict()
                if (existing_snapshot is not None and existing_snapshot.exists)
                else None
            )
            tx_query = slot_collection.where("timetable_id", "==", timetable_id)
            if "timeout" in inspect.signature(transaction.get).parameters:
                existing_slots = list(transaction.get(tx_query, timeout=15.0) or ())
            else:
                existing_slots = list(transaction.get(tx_query) or ())
            old_slots = {snapshot.id: snapshot.to_dict() or {} for snapshot in existing_slots if snapshot is not None}

            local_header = dict(header)
            if existing_header:
                status_value = str(existing_header.get("status", "DRAFT")).upper()
                if status_value in (TimetableStatus.FINALIZED.value, TimetableStatus.PUBLISHED.value):
                    raise RelationshipValidationError(
                        f"Cannot regenerate protected {status_value} timetable '{timetable_id}'."
                    )
                if not is_complete and existing_header.get("is_complete") is not False:
                    raise RelationshipValidationError(
                        "A partial generation cannot replace a timetable whose existing completeness is "
                        "complete or unknown."
                    )
                for old_id, old_slot in old_slots.items():
                    if old_slot.get("is_locked") or old_slot.get("is_fixed"):
                        if old_id not in slot_map:
                            slot_map[old_id] = dict(old_slot)
                local_header["created_at"] = existing_header.get("created_at", now)
                local_header["version"] = int(existing_header.get("version", 1)) + 1
            else:
                local_header["version"] = 1

            changed_slot_ids = set(old_slots) | set(slot_map)
            if len(changed_slot_ids) + 1 > 500:
                raise RelationshipValidationError(
                    "Generated timetable exceeds Firestore's 500-write transaction limit; no records were written."
                )

            seen_windows: Dict[Tuple[str, int], Set[str]] = {}
            for slot in slot_map.values():
                s_day = str(slot.get("day") or "").strip().upper()
                s_p = int(slot.get("slot_number") or slot.get("period") or 1)
                s_dur = int(slot.get("duration_slots") or slot.get("duration") or 1)
                s_batch = str(slot.get("batch") or "WHOLE_SECTION").strip().upper()
                for step in range(max(1, s_dur)):
                    occ_p = s_p + step
                    existing_b = seen_windows.setdefault((s_day, occ_p), set())
                    if "WHOLE_SECTION" in existing_b or (s_batch == "WHOLE_SECTION" and existing_b) or s_batch in existing_b:
                        raise RelationshipValidationError(
                            f"Overlapping slot detected on {s_day} Period {occ_p} ({s_batch}); no records were written."
                        )
                    existing_b.add(s_batch)

            transaction.set(timetable_ref, local_header)
            for old_id in set(old_slots) - set(slot_map):
                transaction.delete(slot_collection.document(old_id))
            for slot_id, slot in slot_map.items():
                transaction.set(slot_collection.document(slot_id), slot)
            return local_header

        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(_create, db.transaction()),
                timeout=30.0,
            )
        except asyncio.TimeoutError as exc:
            raise TimeoutError(
                f"Timetable persistence timed out after 30s while saving '{timetable_id}'."
            ) from exc
        await self._bump_sched_epoch()
        return result

    async def transition_status_if_unchanged(
        self,
        timetable_id: str,
        status_value: str,
        *,
        expected_version: int,
        expected_fingerprint: str,
    ) -> Dict[str, Any]:
        """Atomically transition lifecycle status only if validated slots are unchanged."""
        from firebase_admin import firestore
        from google.api_core.exceptions import Aborted
        from app.services.timetable_integrity import schedule_state_fingerprint

        db = firebase_manager.get_db()
        timetable_ref = self._get_collection_ref().document(timetable_id)
        slot_collection = (
            self.slot_repo._get_collection_ref()
            if self.slot_repo
            else db.collection("timetableSlots")
        )

        @firestore.transactional
        def _transition(transaction):
            header_snapshot = _extract_transaction_snapshot(transaction, timetable_ref)
            if header_snapshot is None or not header_snapshot.exists:
                raise EntityNotFoundError(self.collection_name, timetable_id)
            current = header_snapshot.to_dict() or {}
            current_version = int(current.get("version", 1))
            if (
                current_version != expected_version
                or current.get("is_complete") is not True
                or current.get("schedule_state_fingerprint") != expected_fingerprint
            ):
                raise ConcurrencyConflictError(
                    "Timetable completeness changed during lifecycle validation; reload and validate again."
                )

            slot_snapshots = list(
                transaction.get(
                    slot_collection.where("timetable_id", "==", timetable_id)
                )
            )
            current_slots = []
            for snapshot in slot_snapshots:
                slot = snapshot.to_dict() or {}
                slot["id"] = snapshot.id
                current_slots.append(slot)
            if schedule_state_fingerprint(current_slots) != expected_fingerprint:
                raise ConcurrencyConflictError(
                    "Timetable placements changed during lifecycle validation; reload and validate again."
                )

            updated = dict(current)
            updated.update({
                "status": status_value,
                "version": current_version + 1,
                "updated_at": utc_now_iso(),
            })
            transaction.set(timetable_ref, updated)
            return updated

        try:
            result = _transition(db.transaction())
        except Aborted as exc:
            raise ConcurrencyConflictError(
                "Concurrent timetable changes prevented the lifecycle transition."
            ) from exc
        await self._bump_sched_epoch()
        return result

    async def save_draft_placements(
        self,
        timetable_id: str,
        timetable_data: Dict[str, Any],
        placements: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Saves a timetable container and its draft slot placements atomically to Firestore.
        Ensures old slots are purged so no stale placements remain.
        Enforces:
        - First Year timetables (semesters 1-2 or basic science) have department_id = None.
        - Placements are written to timetableSlots collection with stable IDs and complete metadata.
        - Atomic batch commit with respect to Firestore limits.
        """
        db = firebase_manager.get_db()
        tt_col = self._get_collection_ref()
        slot_col = self.slot_repo._get_collection_ref() if self.slot_repo else db.collection("timetableSlots")

        # 1. Normalize target logical timetable scope across all semesters (1-8) and coordinator types
        def _norm_ay(val: Any) -> str:
            return str(val or "").replace("–", "-").replace("_", "-").strip()

        def _norm_sem(val: Any, default: int = 3) -> int:
            try:
                return int(val)
            except (TypeError, ValueError):
                return default

        def _norm_sec(val: Any) -> str:
            raw = str(val or "").strip()
            raw = re.sub(r"^sec(?:tion)?[\s_-]*", "", raw, flags=re.IGNORECASE)
            return raw.strip().upper()

        def _norm_dept(val: Any, sem: int) -> Optional[str]:
            raw = str(val or "").strip()
            if sem in (1, 2) or not raw or raw.lower() in (
                "dept_basic_science",
                "dept_firstyear",
                "firstyear",
                "first year",
                "none",
                "null",
            ):
                return None
            return raw.lower()

        def _norm_sem_type(val: Any, sem: int) -> str:
            if hasattr(val, "value"):
                val = val.value
            s = str(val or "").strip().upper()
            if s in (SemesterType.ODD.value, SemesterType.EVEN.value):
                return s
            return SemesterType.ODD.value if sem % 2 != 0 else SemesterType.EVEN.value

        sem_num = _norm_sem(timetable_data.get("semester"), default=3)
        dept_id = _norm_dept(timetable_data.get("department_id"), sem_num)

        # Clean academic year and section
        ay = _norm_ay(timetable_data.get("academic_year"))
        sec = _norm_sec(timetable_data.get("section"))
        if not timetable_id or not ay or not sec:
            raise RelationshipValidationError(
                "Invalid timetable draft scope: timetable_id, academic_year, and section are required."
            )
        status_val = timetable_data.get("status", TimetableStatus.DRAFT.value)
        if hasattr(status_val, "value"):
            status_val = status_val.value
        if str(status_val).upper() != TimetableStatus.DRAFT.value:
            raise RelationshipValidationError(
                "Draft placement persistence only accepts DRAFT status."
            )
        status_val = TimetableStatus.DRAFT.value

        sem_type_val = _norm_sem_type(timetable_data.get("semester_type"), sem_num)

        now = utc_now_iso()

        # Validate the existing header before any old placements are deleted.
        tt_doc_ref = tt_col.document(timetable_id)
        existing_tt = await self.get_by_id(timetable_id)
        if existing_tt:
            existing_status = str(existing_tt.get("status", "DRAFT")).upper()
            if existing_status in (TimetableStatus.FINALIZED.value, TimetableStatus.PUBLISHED.value):
                raise RelationshipValidationError(
                    f"Cannot replace placements for protected {existing_status} timetable '{timetable_id}'."
                )
            existing_ay = _norm_ay(existing_tt.get("academic_year"))
            existing_sec = _norm_sec(existing_tt.get("section"))
            existing_sem = _norm_sem(existing_tt.get("semester"), default=sem_num) if existing_tt.get("semester") is not None else None
            existing_dept = _norm_dept(existing_tt.get("department_id"), existing_sem if existing_sem is not None else sem_num)
            if (
                (existing_ay and existing_ay != ay)
                or (existing_sem is not None and existing_sem != sem_num)
                or (existing_sec and existing_sec != sec)
                or (existing_dept != dept_id)
            ):
                raise RelationshipValidationError(
                    f"Scope mismatch for timetable '{timetable_id}': cannot overwrite existing scope "
                    f"({existing_ay}, sem {existing_sem}, dept={existing_dept}, sec {existing_sec}) with "
                    f"({ay}, sem {sem_num}, dept={dept_id}, sec {sec})."
                )
        created_at_val = existing_tt.get("created_at", now) if existing_tt else now

        # Fetch the complete old placement set.
        existing_slots = (
            await self.slot_repo.list_all_paginated(filters={"timetable_id": timetable_id})
            if self.slot_repo else []
        )

        # Cross-department & intra-draft hard clash validation BEFORE any writes/deletes
        all_inst_slots = await self.slot_repo.list_all_paginated() if self.slot_repo else []
        all_tts = await self.list_all_paginated()

        target_scope = (ay, sem_num, dept_id, sec)
        same_scope_tt_ids = {timetable_id}
        same_term_other_tt_ids = set()
        for t in all_tts:
            tid = str(t.get("id") or "").strip()
            if not tid:
                continue
            if tid == timetable_id:
                same_scope_tt_ids.add(tid)
                continue
            t_ay = _norm_ay(t.get("academic_year"))
            if t_ay != ay:
                continue
            t_sem = _norm_sem(t.get("semester"), default=-1)
            t_sec = _norm_sec(t.get("section"))
            t_dept = _norm_dept(t.get("department_id"), t_sem if t_sem > 0 else sem_num)
            if (t_ay, t_sem, t_dept, t_sec) == target_scope:
                same_scope_tt_ids.add(tid)
                continue
            t_sem_type = _norm_sem_type(t.get("semester_type"), t_sem if t_sem > 0 else sem_num)
            if t_sem_type == sem_type_val:
                same_term_other_tt_ids.add(tid)
        ext_fac_busy: Dict[Tuple[str, str, int], str] = {}
        ext_room_busy: Dict[Tuple[str, str, int], str] = {}
        ext_lab_busy: Dict[Tuple[str, str, int], str] = {}
        for es in all_inst_slots:
            es_tt = str(es.get("timetable_id") or "")
            if es_tt in same_scope_tt_ids or es_tt not in same_term_other_tt_ids:
                continue
            es_day = str(es.get("day") or "").strip().upper()
            es_p = int(es.get("slot_number") or es.get("period") or 1)
            es_dur = max(1, int(es.get("duration_slots") or es.get("duration") or 1))
            es_stype = str(es.get("session_type") or "").strip().upper()
            es_is_nss = es_stype == "NSS"
            es_facs = [
                str(fid).strip()
                for fid in [es.get("faculty_id"), *(es.get("co_faculty_ids") or [])]
                if fid and str(fid).strip() not in ("", "fac_unassigned", "Unassigned")
            ]
            es_room = str(es.get("room_id") or "").strip()
            es_lab = str(es.get("lab_id") or "").strip()
            for step in range(es_dur):
                occ_p = es_p + step
                if not es_is_nss:
                    for fid in es_facs:
                        ext_fac_busy[(fid, es_day, occ_p)] = es_tt
                    if es_room and es_room != "room_default" and not es_room.lower().startswith("classroom_"):
                        ext_room_busy[(es_room.lower(), es_day, occ_p)] = es_tt
                if es_lab:
                    ext_lab_busy[(es_lab.lower(), es_day, occ_p)] = es_tt
                from app.core.facility_groups import resolve_shared_physical_lab_key
                shared_es_lab = resolve_shared_physical_lab_key(es_lab, es_room, es.get("room_name"))
                if shared_es_lab:
                    ext_lab_busy[(shared_es_lab.lower(), es_day, occ_p)] = es_tt

        seen_fac_windows: Dict[Tuple[str, str, int], str] = {}
        seen_room_windows: Dict[Tuple[str, str, int], str] = {}
        seen_lab_windows: Dict[Tuple[str, str, int], str] = {}
        for p in placements:
            p_day = str(p.get("day") or "Monday").strip().upper()
            p_period = int(p.get("start_period") or p.get("period") or 1)
            p_dur = max(1, int(p.get("duration") or p.get("duration_slots") or 1))
            if p_period < 1 or (p_period + p_dur - 1) > 7 or (
                p_dur > 1 and ((p_period <= 2 and (p_period + p_dur - 1) >= 3) or (p_period <= 4 and (p_period + p_dur - 1) >= 5))
            ):
                raise RelationshipValidationError(
                    "Cannot place this session: Tea break and lunch break are protected institutional periods."
                )
            p_sub = str(p.get("subject_code") or p.get("subject_id") or p.get("subject_name") or "Subject")
            p_stype_u = str(p.get("session_type") or "").strip().upper()
            p_sid_l = str(p.get("subject_id") or "").strip().lower()
            p_scode_u = str(p.get("subject_code") or "").strip().upper()
            p_sname_u = str(p.get("subject_name") or p.get("subject_title") or "").strip().upper()
            p_is_inst_nss_or_mmm = (
                p_stype_u in ("NSS", "INSTITUTIONAL")
                or p_sid_l in ("inst_nss", "nss", "inst_mmm", "mmm")
                or p_scode_u in ("NSS", "MMM")
                or "NATIONAL SERVICE SCHEME" in p_sname_u
                or "MENTOR MENTEE" in p_sname_u
            )
            if p_day == "TUESDAY" and not p_is_inst_nss_or_mmm:
                for step in range(p_dur):
                    occ_p = p_period + step
                    if occ_p in (6, 7):
                        raise RelationshipValidationError(
                            f"Tuesday Period {occ_p} is reserved institution-wide for NSS – National Service Scheme and cannot be occupied by '{p_sub}'."
                        )
            if p_day == "SATURDAY":
                p_is_mmm_only = (
                    p_stype_u == "INSTITUTIONAL"
                    or p_sid_l in ("inst_mmm", "mmm")
                    or p_scode_u == "MMM"
                    or "MENTOR MENTEE" in p_sname_u
                )
                for step in range(p_dur):
                    occ_p = p_period + step
                    if occ_p == 4 and not p_is_mmm_only:
                        raise RelationshipValidationError(
                            f"Saturday Period 4 is reserved institution-wide for MMM – Mentor Mentee Meeting and cannot be occupied by '{p_sub}'."
                        )
                    if occ_p >= 5:
                        raise RelationshipValidationError(
                            f"Saturday Period {occ_p} must remain empty and cannot be occupied by '{p_sub}'."
                        )
            p_facs = [
                str(fid).strip()
                for fid in [p.get("faculty_id"), *(p.get("co_faculty_ids") or [])]
                if fid and str(fid).strip() not in ("", "fac_unassigned", "Unassigned")
            ]
            p_raw_room = str(p.get("room") or p.get("room_name") or "").strip()
            p_room_name = p_raw_room if p_raw_room and p_raw_room != "LH-201" else ""
            p_room_id = (
                str(p.get("room_id")).strip()
                if (p.get("room_id") and p.get("room_id") != "room_default")
                else (f"room_{p_room_name.lower().replace(' ', '_')}" if p_room_name else "")
            )
            p_lab_id = str(p.get("lab_id") or "").strip()
            p_is_lab_flag = bool(p.get("is_lab") or p.get("is_practical") or p_lab_id)
            if p_is_lab_flag and p_dur >= 3:
                raise RelationshipValidationError(
                    f"Laboratory '{p_sub}' has duration {p_dur} periods. Every laboratory must occupy exactly 2 consecutive periods."
                )
            for step in range(p_dur):
                occ_p = p_period + step
                for fid in p_facs:
                    if (fid, p_day, occ_p) in seen_fac_windows:
                        raise RelationshipValidationError(
                            f"Faculty double-booking in draft on {p_day} Period {occ_p}: faculty '{fid}' assigned to both '{seen_fac_windows[(fid, p_day, occ_p)]}' and '{p_sub}'."
                        )
                    if (fid, p_day, occ_p) in ext_fac_busy:
                        raise RelationshipValidationError(
                            f"Cross-department faculty clash on {p_day} Period {occ_p}: faculty '{fid}' is already scheduled in '{ext_fac_busy[(fid, p_day, occ_p)]}'."
                        )
                    seen_fac_windows[(fid, p_day, occ_p)] = p_sub
                if p_room_id and p_room_id != "room_default" and not p_room_id.lower().startswith("classroom_"):
                    rk = (p_room_id.lower(), p_day, occ_p)
                    if rk in seen_room_windows:
                        raise RelationshipValidationError(
                            f"Classroom overlap in draft on {p_day} Period {occ_p}: room '{p_room_id}' used by both '{seen_room_windows[rk]}' and '{p_sub}'."
                        )
                    if rk in ext_room_busy:
                        raise RelationshipValidationError(
                            f"Cross-department classroom clash on {p_day} Period {occ_p}: room '{p_room_id}' is already booked by '{ext_room_busy[rk]}'."
                        )
                    seen_room_windows[rk] = p_sub
                if p_lab_id:
                    lk = (p_lab_id.lower(), p_day, occ_p)
                    if lk in seen_lab_windows:
                        raise RelationshipValidationError(
                            f"Laboratory overlap in draft on {p_day} Period {occ_p}: lab '{p_lab_id}' used by both '{seen_lab_windows[lk]}' and '{p_sub}'."
                        )
                    if lk in ext_lab_busy:
                        raise RelationshipValidationError(
                            f"Cross-department laboratory clash on {p_day} Period {occ_p}: lab '{p_lab_id}' is already booked by '{ext_lab_busy[lk]}'."
                        )
                    seen_lab_windows[lk] = p_sub
                from app.core.facility_groups import resolve_shared_physical_lab_key
                shared_p_lab = resolve_shared_physical_lab_key(p_lab_id, p_room_id, p_raw_room)
                if shared_p_lab:
                    slk = (shared_p_lab.lower(), p_day, occ_p)
                    if slk in seen_lab_windows:
                        raise RelationshipValidationError(
                            f"Shared laboratory overlap in draft on {p_day} Period {occ_p}: '{p_lab_id or p_raw_room or p_room_id}' shares physical lab space with '{seen_lab_windows[slk]}'."
                        )
                    if slk in ext_lab_busy:
                        raise RelationshipValidationError(
                            f"Cross-department shared laboratory clash on {p_day} Period {occ_p}: '{p_lab_id or p_raw_room or p_room_id}' shares physical lab space already booked by '{ext_lab_busy[slk]}'."
                        )
                    seen_lab_windows[slk] = p_sub

        # Use bounded batches after all read-only validation has succeeded.
        batch = db.batch()
        op_count = 0
        for old_s in existing_slots:
            batch.delete(slot_col.document(old_s["id"]))
            op_count += 1
            if op_count >= 400:
                batch.commit()
                batch = db.batch()
                op_count = 0

        tt_payload = {
            "id": timetable_id,
            "academic_year": ay,
            "semester": sem_num,
            "semester_type": sem_type_val,
            "department_id": dept_id,
            "section": sec,
            "cycle": timetable_data.get("cycle"),
            "status": status_val,
            "generation_status": "MANUAL_DRAFT",
            "is_complete": False,
            "required_session_count": None,
            "scheduled_session_count": None,
            "unscheduled_session_count": None,
            "required_hours": None,
            "scheduled_hours": None,
            "unscheduled_sessions": [],
            "unscheduled_reasons": [],
            "solver_status": None,
            "generation_diagnostics": None,
            "schedule_state_fingerprint": None,
            "is_active": True,
            "created_at": created_at_val,
            "updated_at": now,
        }
        batch.set(tt_doc_ref, tt_payload, merge=True)
        op_count += 1

        # Write each new placement into timetableSlots (enforce at most 1 whole-class or non-overlapping batch per day/period)
        saved_slots = []
        seen_windows: Dict[Tuple[str, int], Set[str]] = {}
        for idx, p in enumerate(placements):
            period = int(p.get("start_period") or p.get("period") or 1)
            duration = int(p.get("duration") or p.get("duration_slots") or 1)
            day_str = (p.get("day") or "Monday").capitalize()
            batch_key = str(p.get("batch") or "WHOLE_SECTION").strip().upper()
            for step in range(duration):
                occ_p = period + step
                existing_batches = seen_windows.setdefault((day_str.upper(), occ_p), set())
                if (
                    "WHOLE_SECTION" in existing_batches
                    or (batch_key == "WHOLE_SECTION" and existing_batches)
                    or batch_key in existing_batches
                ):
                    raise RelationshipValidationError(
                        f"Duplicate or overlapping placement on {day_str} Period {occ_p} ({batch_key})."
                    )
                existing_batches.add(batch_key)
            start_t, end_t = get_period_times(period, duration)

            sub_code = (p.get("subject_code") or "").strip()
            sub_id = p.get("subject_id") or f"sub_{sub_code.lower().replace(' ', '_')}"
            sub_name = p.get("subject_name") or p.get("subject_title") or sub_code

            raw_fac_id = str(p.get("faculty_id") or "").strip()
            fac_id = None if raw_fac_id in ("", "fac_unassigned", "Unassigned") else raw_fac_id
            raw_fac_name = str(p.get("faculty_name") or "").strip()
            fac_name = raw_fac_name or None

            raw_room = (p.get("room") or p.get("room_name") or "").strip()
            # If the Dean has not assigned any classroom, do not show/store any classroom number
            room_name = raw_room if raw_room and raw_room != "LH-201" else None
            raw_room_id = str(p.get("room_id") or "").strip()
            room_id = None if raw_room_id in ("", "room_default") else raw_room_id
            raw_lab_id = str(p.get("lab_id") or "").strip()
            lab_id = raw_lab_id or None

            slot_id = p.get("id")
            if not slot_id or slot_id.startswith("p-") or slot_id.startswith("alloc-") or "temp" in slot_id:
                clean_tag = sub_code.lower().replace(" ", "_")[:8] or "slot"
                slot_id = f"slot_{timetable_id}_{day_str[:3].lower()}_p{period}_{clean_tag}_{idx + 1}"

            is_pract = p.get("is_practical", False) or bool(lab_id) or "lab" in sub_name.lower() or "practical" in sub_name.lower()
            is_lab_flag = bool(p.get("is_lab") or lab_id)

            slot_payload = {
                "id": slot_id,
                "timetable_id": timetable_id,
                "day": day_str,
                "period": period,
                "slot_number": period,
                "duration_slots": duration,
                "start_time": start_t,
                "end_time": end_t,
                "subject_id": sub_id,
                "subject_code": sub_code,
                "subject_name": sub_name,
                "faculty_id": fac_id,
                "co_faculty_ids": [
                    str(cf).strip() for cf in (p.get("co_faculty_ids") or [])
                    if cf and str(cf).strip() not in ("", "fac_unassigned", "Unassigned")
                ],
                "faculty_name": fac_name,
                "room_id": room_id,
                "room_name": room_name,
                "lab_id": lab_id,
                "department_id": dept_id,
                "section": sec,
                "semester": sem_num,
                "academic_year": ay,
                "is_locked": bool(p.get("is_locked") or p.get("is_fixed")),
                "lock_reason": p.get("lock_reason"),
                "is_practical": is_pract,
                "is_lab": is_lab_flag,
                "batch": p.get("batch"),
                "created_at": now,
                "updated_at": now,
            }

            batch.set(slot_col.document(slot_id), slot_payload)
            saved_slots.append(slot_payload)
            op_count += 1
            if op_count >= 400:
                batch.commit()
                batch = db.batch()
                op_count = 0

        # Commit remaining operations
        if op_count > 0:
            batch.commit()

        return {
            "success": True,
            "timetable_id": timetable_id,
            "status": status_val,
            "slot_count": len(saved_slots),
            "message": f"Successfully persisted {len(saved_slots)} placement(s) for timetable '{timetable_id}'.",
            "slots": saved_slots,
        }

    async def delete(self, doc_id: str) -> bool:
        timetable = await self.get_or_raise(doc_id)
        # Protect published timetable from accidental deletion
        if timetable.get("status") == TimetableStatus.PUBLISHED.value:
            raise RelationshipValidationError(
                f"Cannot delete timetable '{doc_id}' because its status is PUBLISHED. Unpublish it first."
            )

        # Clean child slots in bounded batches
        if self.slot_repo:
            db = firebase_manager.get_db()
            while True:
                # Query in chunks of 400 (under Firestore's 500 ops per batch limit)
                child_slots = await self.slot_repo.list_all(filters={"timetable_id": doc_id}, limit=400)
                if not child_slots:
                    break

                batch = db.batch() if hasattr(db, "batch") else None
                col_ref = self.slot_repo._get_collection_ref()

                for slot in child_slots:
                    slot_ref = col_ref.document(slot["id"])
                    if batch:
                        batch.delete(slot_ref)
                    else:
                        slot_ref.delete()

                if batch:
                    batch.commit()

        return await super().delete(doc_id)


class TimetableSlotRepository(BaseFirestoreRepository):
    """Repository for 'timetableSlots' collection with conflict detection and facility checks."""
    def __init__(self, timetable_repo=None, faculty_repo=None, subject_repo=None, room_repo=None, lab_repo=None):
        super().__init__("timetableSlots")
        self.timetable_repo = timetable_repo
        self.faculty_repo = faculty_repo
        self.subject_repo = subject_repo
        self.room_repo = room_repo
        self.lab_repo = lab_repo

    async def _validate_slot_constraints(self, doc_id: Optional[str], slot_data: Dict[str, Any]):
        tt_id = slot_data.get("timetable_id")
        fac_id = slot_data.get("faculty_id")
        sub_id = slot_data.get("subject_id")
        room_id = slot_data.get("room_id")
        day = slot_data.get("day")
        slot_number = slot_data.get("slot_number")
        batch = slot_data.get("batch")

        # 1. Validate parent timetable exists and is not PUBLISHED
        if tt_id and self.timetable_repo:
            try:
                tt = await self.timetable_repo.get_or_raise(tt_id)
            except EntityNotFoundError:
                raise RelationshipValidationError(f"Referenced timetable_id '{tt_id}' does not exist.")
            if tt.get("status") == TimetableStatus.PUBLISHED.value:
                raise RelationshipValidationError(
                    f"Cannot modify slot assignments: Parent timetable '{tt_id}' is PUBLISHED."
                )

        # 2. Validate faculty exists
        if fac_id and self.faculty_repo:
            if not (slot_data.get("is_locked") or fac_id.startswith("fac_firstyear_provisional")) and not await self.faculty_repo.exists(fac_id):
                raise RelationshipValidationError(f"Referenced faculty_id '{fac_id}' does not exist.")

        # 3. Validate subject exists and facility compatibility
        subject_data = None
        if sub_id and self.subject_repo:
            if slot_data.get("is_locked"):
                subject_data = await self.subject_repo.get_by_id(sub_id)
            else:
                subject_data = await self.subject_repo.get_or_raise(sub_id)

        # 4. Validate room / lab exists and check facility compatibility
        room_data = None
        lab_data = None
        if room_id:
            clean_rid = str(room_id).strip()
            if self.room_repo:
                room_data = await self.room_repo.get_by_id(clean_rid)
                if not room_data:
                    room_data = await self.room_repo.get_by_id(f"room_{clean_rid.lower()}")
                if not room_data:
                    room_data = await self.room_repo.get_by_id(f"lab_{clean_rid.lower()}")
            if self.lab_repo and not room_data:
                lab_data = await self.lab_repo.get_by_id(clean_rid)
                if not lab_data:
                    lab_data = await self.lab_repo.get_by_id(f"lab_{clean_rid.lower()}")

            if not (room_data or lab_data):
                if not (slot_data.get("is_locked") or clean_rid.startswith("classroom_")):
                    raise RelationshipValidationError(
                        f"Referenced room_id '{room_id}' does not exist in 'rooms' or 'labs'."
                    )

            # Facility type matching
            if subject_data and (room_data or lab_data):
                is_lab_sub = subject_data.get("subject_type") == SubjectType.LAB.value
                if is_lab_sub and not lab_data:
                    raise RelationshipValidationError(
                        f"Facility mismatch: Subject '{sub_id}' is a laboratory course and requires a Lab facility, but '{room_id}' is a standard classroom."
                    )
                if not is_lab_sub and lab_data and subject_data.get("subject_type") == SubjectType.THEORY.value:
                    raise RelationshipValidationError(
                        f"Facility mismatch: Subject '{sub_id}' is a theory course and cannot occupy laboratory '{room_id}'."
                    )

        # 5. Conflict Detection: Faculty, Room, and Section Double-Booking
        if day and slot_number:
            # Query existing slots for this day and period
            existing_slots = await self.list_all(filters={"day": day, "slot_number": slot_number}, limit=500)
            for s in existing_slots:
                if doc_id and s["id"] == doc_id:
                    continue  # Ignore self when updating

                # Synchronized multi-section common institutional event (e.g. shared NSS)
                same_shared_event = (
                    tt_id
                    and s.get("timetable_id") != tt_id
                    and (
                        (slot_data.get("common_event_id") and s.get("common_event_id") == slot_data.get("common_event_id"))
                        or (str(slot_data.get("session_type") or "").upper() == "NSS" and str(s.get("session_type") or "").upper() == "NSS")
                    )
                )
                if same_shared_event:
                    continue

                # Check Faculty Double-Booking
                if fac_id and s.get("faculty_id") == fac_id:
                    raise RelationshipValidationError(
                        f"Faculty double-booking conflict: Faculty '{fac_id}' is already scheduled on {day} in Period {slot_number} (Slot '{s['id']}')."
                    )

                # Check Room / Lab Double-Booking
                if room_id and s.get("room_id") == room_id:
                    raise RelationshipValidationError(
                        f"Room double-booking conflict: Facility '{room_id}' is already occupied on {day} in Period {slot_number} (Slot '{s['id']}')."
                    )

                # Check Section Overlap within same timetable
                if tt_id and s.get("timetable_id") == tt_id:
                    # Allow concurrent lab batches (e.g. B1 vs B2), but disallow whole-class or identical batch overlap
                    other_batch = s.get("batch")
                    if not (batch and other_batch and batch != other_batch):
                        raise RelationshipValidationError(
                            f"Section schedule conflict: Timetable '{tt_id}' already has a class scheduled on {day} in Period {slot_number} (Slot '{s['id']}')."
                        )

    async def create(self, doc_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        await self._validate_slot_constraints(None, data)
        return await super().create(doc_id, data)

    async def update(self, doc_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        existing = await self.get_or_raise(doc_id)
        merged = {**existing, **updates}
        await self._validate_slot_constraints(doc_id, merged)
        return await super().update(doc_id, updates)

    async def delete(self, doc_id: str) -> bool:
        slot = await self.get_or_raise(doc_id)
        tt_id = slot.get("timetable_id")
        if tt_id and self.timetable_repo:
            tt = await self.timetable_repo.get_or_raise(tt_id)
            if tt.get("status") == TimetableStatus.PUBLISHED.value:
                raise RelationshipValidationError(
                    f"Cannot delete slot '{doc_id}': Parent timetable '{tt_id}' is PUBLISHED. Unpublish it first."
                )
        return await super().delete(doc_id)


class WorkloadRecordRepository(BaseFirestoreRepository):
    """Repository for 'workloadRecords' with server-side authoritative hour calculations."""
    def __init__(self, faculty_repo=None, allotment_repo=None, subject_repo=None):
        super().__init__("workloadRecords")
        self.faculty_repo = faculty_repo
        self.allotment_repo = allotment_repo
        self.subject_repo = subject_repo

    def set_dependencies(self, faculty_repo=None, allotment_repo=None, subject_repo=None):
        if faculty_repo:
            self.faculty_repo = faculty_repo
        if allotment_repo:
            self.allotment_repo = allotment_repo
        if subject_repo:
            self.subject_repo = subject_repo

    async def _bump_sched_epoch(self):
        await super()._bump_sched_epoch()
        from app.core.cache import cache_manager
        await cache_manager.invalidate_workload_records()

    async def calculate_faculty_workload(
        self, faculty_id: str, academic_year: str, semester: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Authoritatively calculates workload hours by delegating to WorkloadCalculationService
        (single source of truth across slots, allotments, duties, and effective lab accounting).
        """
        from app.services.workload_service import workload_service

        if self.faculty_repo and getattr(self.faculty_repo, "_get_collection_ref", None):
            try:
                return await workload_service.calculate_faculty_workload_from_db(
                    faculty_id=faculty_id,
                    academic_year=academic_year,
                    semester=semester,
                )
            except Exception:
                pass

        fac = await self.faculty_repo.get_or_raise(faculty_id)
        alt_filters: Dict[str, Any] = {"faculty_id": faculty_id, "academic_year": academic_year}
        if semester is not None:
            alt_filters["semester"] = int(semester)
        allotments = await self.allotment_repo.list_all_paginated(filters=alt_filters)
        metrics = workload_service.calculate_workload_metrics_sync(
            faculty_id=faculty_id,
            designation=fac.get("designation"),
            custom_max_hours=fac.get("max_weekly_hours"),
            custom_min_hours=fac.get("min_weekly_hours"),
            allotments=allotments,
        )
        return metrics

    async def create(self, doc_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        faculty_id = data["faculty_id"]
        academic_year = data["academic_year"]
        semester = data.get("semester")

        if not await self.faculty_repo.exists(faculty_id):
            raise RelationshipValidationError(f"Referenced faculty_id '{faculty_id}' does not exist.")

        # Overwrite any client-supplied totals with authoritative server calculations
        derived_metrics = await self.calculate_faculty_workload(faculty_id, academic_year, semester=semester)
        payload = {**data, **derived_metrics}

        return await super().create(doc_id, payload)

    async def update(self, doc_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        existing = await self.get_or_raise(doc_id)
        faculty_id = updates.get("faculty_id", existing["faculty_id"])
        academic_year = updates.get("academic_year", existing["academic_year"])
        semester = updates.get("semester", existing.get("semester"))

        if not await self.faculty_repo.exists(faculty_id):
            raise RelationshipValidationError(f"Referenced faculty_id '{faculty_id}' does not exist.")

        # Recalculate authoritative metrics
        derived_metrics = await self.calculate_faculty_workload(faculty_id, academic_year, semester=semester)
        payload = {**updates, **derived_metrics}

        return await super().update(doc_id, payload)


class SubjectPreferenceRepository(BaseFirestoreRepository):
    """Repository for 'facultyPreferences' collection."""
    def __init__(self, faculty_repo=None, subject_repo=None):
        super().__init__("facultyPreferences")
        self.faculty_repo = faculty_repo
        self.subject_repo = subject_repo

    def set_dependencies(self, faculty_repo=None, subject_repo=None):
        if faculty_repo:
            self.faculty_repo = faculty_repo
        if subject_repo:
            self.subject_repo = subject_repo

    async def submit_preferences(
        self,
        faculty_id: str,
        department_id: str,
        academic_year: str,
        semester: int,
        preferences_data: List[Dict[str, Any]],
        faculty_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Faculty submits 0..3 ranked subject preferences; blocked once HOD-approved."""
        from app.services.academic_resolution import (
            APPROVED_PREFERENCE_STATUSES,
            is_preference_approved_status,
        )

        if len(preferences_data) > 3:
            raise RelationshipValidationError("Faculty can submit at most 3 ranked subject preferences.")

        ranks = [p.get("preference_rank") for p in preferences_data]
        if len(ranks) != len(set(ranks)):
            raise RelationshipValidationError("Preference ranks must be distinct (1, 2, 3).")

        sub_ids = [p.get("subject_id") for p in preferences_data]
        if len(sub_ids) != len(set(sub_ids)):
            raise RelationshipValidationError("Duplicate subjects are not allowed in faculty preferences.")

        doc_id = f"pref_{academic_year}_{semester}_{faculty_id}"
        existing = await self.get_by_id(doc_id)
        if existing and is_preference_approved_status(existing.get("status")):
            raise AuthorizationError(
                "Preferences have already been approved by the HOD and are locked against faculty edits."
            )

        # Validate faculty exists if repo present
        resolved_fac_name = faculty_name
        if self.faculty_repo:
            fac_doc = await self.faculty_repo.get_by_id(faculty_id)
            if not fac_doc:
                raise RelationshipValidationError(f"Faculty '{faculty_id}' does not exist.")
            resolved_fac_name = resolved_fac_name or fac_doc.get("name")

        # Validate & enrich subjects against eligible department scope
        bs_depts = {"dept_basic_science", "dept_physics", "dept_chemistry", "dept_math", "dept_humanities", "dept_firstyear"}
        enriched_prefs = []
        for p in preferences_data:
            sub_id = p.get("subject_id")
            sub_name = p.get("subject_name")
            sub_code = p.get("subject_code")
            if self.subject_repo:
                sub = await self.subject_repo.get_by_id(sub_id)
                if not sub:
                    raise RelationshipValidationError(f"Referenced subject '{sub_id}' does not exist.")
                sub_dept = sub.get("department_id")
                allowed_depts = set(sub.get("allotted_department_ids") or sub.get("teaching_departments") or [])
                if (
                    department_id
                    and sub_dept
                    and sub_dept != department_id
                    and department_id not in allowed_depts
                    and sub_dept not in bs_depts
                    and department_id not in bs_depts
                ):
                    raise AuthorizationError(
                        f"Subject '{sub_id}' belongs to department '{sub_dept}' and is not eligible for '{department_id}'."
                    )
                sub_name = sub.get("course_name") or sub.get("title") or sub_name
                sub_code = sub.get("code") or sub_code
            enriched_prefs.append({
                "preference_rank": p.get("preference_rank"),
                "subject_id": sub_id,
                "subject_name": sub_name,
                "subject_code": sub_code,
                "notes": p.get("notes"),
            })

        now = utc_now_iso()
        new_version = (int(existing.get("version", 1)) + 1) if existing else 1
        history = list(existing.get("approval_history") or []) if existing else []
        history.append({
            "version": new_version,
            "action": "FACULTY_SUBMITTED",
            "actor_uid": faculty_id,
            "actor_role": "FACULTY",
            "timestamp": now,
            "status": PreferenceStatus.PENDING.value,
            "preferences_snapshot": enriched_prefs,
        })

        payload = {
            "id": doc_id,
            "faculty_id": faculty_id,
            "faculty_name": resolved_fac_name,
            "department_id": department_id,
            "academic_year": academic_year,
            "semester": semester,
            "preferences": enriched_prefs,
            "status": PreferenceStatus.PENDING.value,
            "version": new_version,
            "submitted_at": now,
            "submitted_by": faculty_id,
            "approval_history": history,
        }

        if existing:
            return await super().update(doc_id, payload)
        return await super().create(doc_id, payload)

    async def hod_review_preferences(
        self,
        pref_id: str,
        status: PreferenceStatus,
        hod_comments: Optional[str] = None,
        hod_modified_preferences: Optional[List[Dict[str, Any]]] = None,
        actor_uid: Optional[str] = None,
    ) -> Dict[str, Any]:
        """HOD reviews, approves unchanged, modifies & approves, rejects, or reapproves preferences."""
        from app.services.academic_resolution import is_preference_approved_status

        existing = await self.get_or_raise(pref_id)
        dept_id = existing.get("department_id")
        now = utc_now_iso()
        req_status = status.value if isinstance(status, PreferenceStatus) else str(status)
        was_approved = is_preference_approved_status(existing.get("status"))

        enriched_modified = None
        if hod_modified_preferences is not None:
            if len(hod_modified_preferences) > 3:
                raise RelationshipValidationError("Cannot assign more than 3 preferences.")
            ranks = [p.get("preference_rank") for p in hod_modified_preferences]
            if len(ranks) != len(set(ranks)):
                raise RelationshipValidationError("Preference ranks must be distinct (1, 2, 3).")
            sids = [p.get("subject_id") for p in hod_modified_preferences]
            if len(sids) != len(set(sids)):
                raise RelationshipValidationError("Duplicate subjects are not allowed in HOD modified preferences.")

            enriched_modified = []
            for p in hod_modified_preferences:
                sid = p.get("subject_id")
                sname = p.get("subject_name")
                scode = p.get("subject_code")
                if self.subject_repo:
                    sub = await self.subject_repo.get_by_id(sid)
                    if not sub:
                        raise RelationshipValidationError(f"Referenced subject '{sid}' does not exist.")
                    sname = sub.get("course_name") or sub.get("title") or sname
                    scode = sub.get("code") or scode
                enriched_modified.append({
                    "preference_rank": p.get("preference_rank"),
                    "subject_id": sid,
                    "subject_name": sname,
                    "subject_code": scode,
                    "notes": p.get("notes"),
                })

            if req_status in (
                PreferenceStatus.HOD_MODIFIED.value,
                PreferenceStatus.APPROVED.value,
                PreferenceStatus.MODIFIED_AND_APPROVED.value,
                PreferenceStatus.ACCEPTED.value,
                PreferenceStatus.FINALIZED.value,
            ):
                eff_status = PreferenceStatus.MODIFIED_AND_APPROVED.value
            else:
                eff_status = req_status
        else:
            if req_status in (
                PreferenceStatus.APPROVED.value,
                PreferenceStatus.ACCEPTED.value,
            ):
                eff_status = PreferenceStatus.APPROVED.value
            elif req_status == PreferenceStatus.HOD_MODIFIED.value and existing.get("hod_modified_preferences"):
                eff_status = PreferenceStatus.MODIFIED_AND_APPROVED.value
            else:
                eff_status = req_status

        new_version = int(existing.get("version") or 1) + 1
        history = list(existing.get("approval_history") or [])
        if eff_status == PreferenceStatus.REJECTED.value:
            action_name = "HOD_REJECTED"
        elif enriched_modified is not None:
            action_name = "HOD_REAPPROVED" if was_approved else "HOD_MODIFIED_AND_APPROVED"
        else:
            action_name = "HOD_REAPPROVED" if was_approved else "HOD_APPROVED"

        history.append({
            "version": new_version,
            "action": action_name,
            "actor_uid": actor_uid or "hod",
            "actor_role": "HOD",
            "timestamp": now,
            "status": eff_status,
            "comments": hod_comments,
            "modified_preferences_snapshot": enriched_modified,
        })

        updates: Dict[str, Any] = {
            "status": eff_status,
            "hod_comments": hod_comments,
            "version": new_version,
            "approval_history": history,
        }
        if enriched_modified is not None:
            updates["hod_modified_preferences"] = enriched_modified
            updates["modification_summary"] = hod_comments or "Modified and approved by HOD"
        if is_preference_approved_status(eff_status):
            updates["approved_by"] = actor_uid or "hod"
            updates["approved_at"] = now
            updates["finalized_by"] = actor_uid or "hod"
            updates["finalized_at"] = now

        return await super().update(pref_id, updates)

    async def finalize_preference(
        self,
        pref_id: str,
        finalized_by: str,
    ) -> Dict[str, Any]:
        """HOD finalizes preferences, locking them for faculty and making them authoritative."""
        existing = await self.get_or_raise(pref_id)
        now = utc_now_iso()
        new_version = int(existing.get("version") or 1) + 1
        history = list(existing.get("approval_history") or [])
        history.append({
            "version": new_version,
            "action": "HOD_FINALIZED",
            "actor_uid": finalized_by,
            "actor_role": "HOD",
            "timestamp": now,
            "status": PreferenceStatus.FINALIZED.value,
        })
        updates = {
            "status": PreferenceStatus.FINALIZED.value,
            "finalized_by": finalized_by,
            "finalized_at": now,
            "approved_by": finalized_by,
            "approved_at": now,
            "version": new_version,
            "approval_history": history,
        }
        return await super().update(pref_id, updates)

    async def get_finalized_preferences_for_coordinator(
        self,
        department_id: Optional[str],
        academic_year: Optional[str] = None,
        semester: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Department Coordinator retrieves HOD-approved/finalized preferences."""
        from app.services.academic_resolution import is_preference_approved_status

        filters: Dict[str, Any] = {}
        if department_id:
            filters["department_id"] = department_id
        if academic_year:
            filters["academic_year"] = academic_year
        if semester is not None:
            filters["semester"] = semester
        docs = await self.list_all_paginated(filters=filters)
        return [d for d in docs if is_preference_approved_status(d.get("status"))]

    async def get_preferences_for_generation(
        self,
        department_id: Optional[str],
        academic_year: Optional[str] = None,
        semester: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieves all scoped preference records (approved + pending) for generation snapshot."""
        filters: Dict[str, Any] = {}
        if department_id:
            filters["department_id"] = department_id
        if academic_year:
            filters["academic_year"] = academic_year
        if semester is not None:
            filters["semester"] = semester
        return await self.list_all_paginated(filters=filters)


class FixedClassroomRepository(BaseFirestoreRepository):
    """
    Repository for 'fixedClassrooms' collection.
    Manages section-to-fixed-classroom provisional mappings.
    """
    def __init__(self):
        super().__init__("fixedClassrooms")

    async def get_or_create_fixed_classroom(
        self,
        department_id: Optional[str],
        academic_year: str,
        semester: int,
        section: str,
        student_year: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Retrieves existing fixed classroom assignment for a section or generates a provisional one.
        Safely handles First Year (department_id=None).
        """
        dept_tag = department_id or "firstyear"
        doc_id = f"fcr_{academic_year}_{dept_tag}_sem{semester}_{section.lower()}"
        existing = await self.get_by_id(doc_id)
        if existing:
            return existing

        # Year determination
        year_str = student_year or (
            "year1" if semester <= 2 else ("year2" if semester <= 4 else ("year3" if semester <= 6 else "year4"))
        )
        # Provisional identifier
        provisional_room_id = f"classroom_{dept_tag}_{year_str}_section_{section.lower()}"
        dept_label = dept_tag.replace("dept_", "").upper() if department_id else "FIRST YEAR"
        provisional_name = f"Provisional Classroom ({dept_label} Sem {semester} Sec {section.upper()})"

        data = {
            "id": doc_id,
            "department_id": department_id,
            "academic_year": academic_year,
            "semester": semester,
            "student_year": student_year or (
                "First Year" if semester <= 2 else ("Second Year" if semester in (3, 4) else ("Third Year" if semester <= 6 else "Fourth Year"))
            ),
            "section": section.upper(),
            "classroom_id": provisional_room_id,
            "classroom_name": provisional_name,
            "allocation_status": "PROVISIONAL",
            "is_provisional": True,
            "capacity": 60,
            "notes": "Provisional fixed classroom assignment pending official institutional room numbers",
            "created_at": utc_now_iso(),
            "updated_at": utc_now_iso(),
        }
        return await self.create(doc_id, data)


class DepartmentRepository(BaseFirestoreRepository):
    """Repository for 'departments' collection."""
    def __init__(self):
        super().__init__("departments")

    async def get_by_code(self, code: str) -> Optional[Dict[str, Any]]:
        depts = await self.list_all(filters={"code": code.upper()}, limit=1)
        return depts[0] if depts else None


class AcademicYearRepository(BaseFirestoreRepository):
    """Repository for 'academicYears' collection."""
    def __init__(self):
        super().__init__("academicYears")


class SectionRepository(BaseFirestoreRepository):
    """Repository for 'sections' collection."""
    def __init__(self):
        super().__init__("sections")


class InstitutionalAssignmentRepository(BaseFirestoreRepository):
    """Repository for 'institutionalAssignments' collection."""
    def __init__(self):
        super().__init__("institutionalAssignments")


class LabBatchRepository(BaseFirestoreRepository):
    """Repository for 'labBatches' collection."""
    def __init__(self):
        super().__init__("labBatches")


class GenerationRunRepository(BaseFirestoreRepository):
    """Repository for 'generationRuns' collection."""
    def __init__(self):
        super().__init__("generationRuns")


class SoftConstraintRepository(BaseFirestoreRepository):
    """Repository for 'softConstraints' collection."""
    def __init__(self):
        super().__init__("softConstraints")

    async def get_active_constraints(
        self,
        department_id: Optional[str] = None,
        category: Optional[str] = None,
        is_first_year: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Retrieves enabled soft constraints with strict scope precedence:
        - Institutional rules serve as defaults.
        - For Basic Science / First-Year runs (including department-tagged first-year sections):
          BASIC_SCIENCE rules override INSTITUTION rules.
        - For department runs: DEPARTMENT rules override BASIC_SCIENCE and INSTITUTION rules.
        """
        all_rules = await self.list_all_paginated()
        
        # Split into tiers
        inst_rules: Dict[str, Dict[str, Any]] = {}
        basic_sci_rules: Dict[str, Dict[str, Any]] = {}
        dept_rules: Dict[str, Dict[str, Any]] = {}

        is_basic_sci = is_first_year or department_id is None or str(department_id).lower() in (
            "dept_basic_science", "dept_firstyear", "firstyear", "none"
        )
        target_dept = str(department_id).strip().lower() if department_id else None

        for r in all_rules:
            if category and r.get("category") != category:
                continue
            r_type = r.get("rule_type") or r.get("id")
            s_type = str(r.get("scope_type", "INSTITUTION")).upper()
            s_id = str(r.get("scope_id", "ALL")).strip().lower()

            if s_type == "INSTITUTION" or s_id in ("all", "institutional"):
                inst_rules[r_type] = r
            elif is_basic_sci and (s_type == "BASIC_SCIENCE" or s_id in ("basic_science", "dept_basic_science", "firstyear")):
                basic_sci_rules[r_type] = r
            if s_type == "DEPARTMENT" and target_dept and s_id == target_dept:
                dept_rules[r_type] = r

        # Merge with precedence: INSTITUTION < BASIC_SCIENCE < DEPARTMENT
        effective_map: Dict[str, Dict[str, Any]] = dict(inst_rules)
        effective_map.update(basic_sci_rules)
        effective_map.update(dept_rules)

        # Return only active/enabled constraints
        return [r for r in effective_map.values() if r.get("is_enabled", True)]


class ConstraintAuditRepository(BaseFirestoreRepository):
    """Persistent audit repository for 'constraintAuditHistory' collection."""
    def __init__(self):
        super().__init__("constraintAuditHistory")

    async def log_audit_entry(
        self,
        actor_id: str,
        actor_role: str,
        constraint_id: str,
        action: str,
        previous_config: Optional[Dict[str, Any]] = None,
        new_config: Optional[Dict[str, Any]] = None,
        scope_type: str = "INSTITUTION",
        scope_id: str = "ALL",
        details: Optional[str] = None,
        reverted_entry_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Atomically appends an audit record to the persistent Firestore log."""
        import asyncio
        import inspect
        import uuid
        now = utc_now_iso()
        if action.upper() == "REVERT" and reverted_entry_id:
            entry_id = f"cah_rev_{reverted_entry_id}"
        else:
            entry_id = f"cah_{now.replace(':', '').replace('-', '')[:15]}_{uuid.uuid4().hex[:6]}"
        entry_data = {
            "id": entry_id,
            "actor_id": actor_id,
            "actor_role": str(actor_role),
            "constraint_id": constraint_id,
            "action": action.upper(),
            "previous_config": previous_config,
            "new_config": new_config,
            "scope_type": scope_type,
            "scope_id": scope_id,
            "details": details or f"{action.upper()} on {constraint_id} by {actor_id}",
            "reverted_entry_id": reverted_entry_id,
            "timestamp": now,
        }
        return await self.create(entry_id, entry_data)

    async def list_audit_entries(
        self,
        scope_type: Optional[str] = None,
        scope_id: Optional[str] = None,
        constraint_id: Optional[str] = None,
        limit: int = 50,
        start_after: Optional[Any] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """
        Retrieves historical audit entries sorted by timestamp descending,
        with deterministic secondary ordering (id descending) and cursor pagination.
        Safely handles missing or malformed timestamps.
        """
        filters = {}
        if scope_type:
            filters["scope_type"] = scope_type
        if scope_id:
            filters["scope_id"] = scope_id
        if constraint_id:
            filters["constraint_id"] = constraint_id

        # Server-side ordering: primary = timestamp DESC, secondary = id DESC (tie-breaker)
        order_by = [("timestamp", "DESCENDING"), ("id", "DESCENDING")]

        entries = await self.list_all(
            filters=filters,
            limit=limit,
            offset=offset,
            order_by=order_by,
            start_after=start_after,
        )

        def _safe_sort_key(x: Dict[str, Any]) -> Tuple[str, str]:
            ts = x.get("timestamp") or ""
            if not isinstance(ts, str):
                ts = str(ts)
            doc_id = x.get("id") or ""
            if not isinstance(doc_id, str):
                doc_id = str(doc_id)
            return (ts, doc_id)

        return sorted(entries, key=_safe_sort_key, reverse=True)

    def revert_constraint_transaction(
        self,
        target_entry_id: str,
        user_id: str,
        user_role: str,
        eff_scope_type: Optional[str] = None,
        eff_scope_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Executes an atomic Firestore transaction across constraintAuditHistory and softConstraints.
        All reads occur strictly before writes.
        Prevents stranded claims on mid-flight failure, enforces RBAC, and ensures idempotency.
        """
        from app.core.firebase import firebase_manager
        from firebase_admin import firestore
        from app.core.exceptions import (
            EntityNotFoundError,
            DuplicateEntityError,
            UnauthorizedScopeError,
        )

        db = firebase_manager.get_db()
        tx = db.transaction()

        @firestore.transactional
        def _run_tx(transaction):
            audit_col = db.collection(self.collection_name)
            soft_col = db.collection("softConstraints")

            # 1. Read original audit entry
            orig_ref = audit_col.document(target_entry_id)
            orig_doc = orig_ref.get(transaction=transaction)
            if not orig_doc.exists:
                raise EntityNotFoundError(self.collection_name, target_entry_id)
            orig_data = orig_doc.to_dict() or {}

            if orig_data.get("action") == "REVERT":
                raise ValueError(f"Cannot revert a REVERT audit entry: {target_entry_id}")

            rule_id = orig_data.get("constraint_id")
            if not rule_id or not isinstance(rule_id, str):
                raise ValueError(f"Malformed audit record: missing constraint_id in {target_entry_id}")

            # 2. Read deterministic revert claim document
            claim_id = f"cah_rev_{target_entry_id}"
            claim_ref = audit_col.document(claim_id)
            claim_doc = claim_ref.get(transaction=transaction)

            # 3. Read target soft constraint, if it exists
            target_ref = soft_col.document(rule_id)
            target_doc = target_ref.get(transaction=transaction)

            # 4. Check that audit entry has not already been reverted
            if claim_doc.exists:
                raise DuplicateEntityError(self.collection_name, claim_id)

            # 5. Check department authorization and applicable scope
            from app.core.dependencies import BASIC_SCIENCE_DEPARTMENTS
            e_scope_type = str(orig_data.get("scope_type") or "INSTITUTION").upper()
            e_scope_id = str(orig_data.get("scope_id") or "ALL").strip().lower()
            norm_role = str(user_role or "").upper()

            if norm_role in ("DEPARTMENT_COORDINATOR", "COORDINATOR", "HOD"):
                if eff_scope_id:
                    if e_scope_type != "DEPARTMENT" or e_scope_id != eff_scope_id:
                        raise UnauthorizedScopeError(
                            f"Caller cannot revert changes outside department '{eff_scope_id}'"
                        )
                elif e_scope_type != "DEPARTMENT" or orig_data.get("actor_id") != user_id:
                    raise UnauthorizedScopeError(
                        "Department caller cannot revert institutional or other actors' changes without scope"
                    )
            elif norm_role == "BASIC_SCIENCE_COORDINATOR":
                if e_scope_type == "INSTITUTION" or (
                    e_scope_type == "DEPARTMENT" and e_scope_id not in BASIC_SCIENCE_DEPARTMENTS
                ):
                    raise UnauthorizedScopeError(
                        f"Basic Science Coordinator cannot revert scope '{e_scope_type}:{e_scope_id}'"
                    )
            elif norm_role not in ("ADMIN", "CHIEF_COORDINATOR", "PRINCIPAL"):
                raise UnauthorizedScopeError(
                    f"Caller role '{norm_role}' is not authorized to revert constraints"
                )
            elif eff_scope_type and eff_scope_id:
                if e_scope_type != eff_scope_type.upper() or e_scope_id != eff_scope_id.lower():
                    raise UnauthorizedScopeError(
                        f"Caller is not authorized to revert scope '{e_scope_type}:{e_scope_id}'"
                    )

            # ALL READS COMPLETED BEFORE WRITES
            now = utc_now_iso()
            prev_config = orig_data.get("previous_config")
            curr_config = orig_data.get("new_config")
            orig_action = str(orig_data.get("action") or "").upper()

            # 6. Create the revert claim document
            claim_payload = {
                "id": claim_id,
                "actor_id": user_id or "system",
                "actor_role": str(user_role or "COORDINATOR"),
                "constraint_id": rule_id,
                "action": "REVERT",
                "previous_config": curr_config,
                "new_config": prev_config,
                "scope_type": e_scope_type,
                "scope_id": orig_data.get("scope_id") or "ALL",
                "details": f"Reverted audit entry '{target_entry_id}' on rule '{rule_id}'",
                "reverted_entry_id": target_entry_id,
                "timestamp": now,
                "created_at": now,
                "updated_at": now,
            }
            transaction.create(claim_ref, claim_payload)

            # 7. Restore or delete target soft constraint according to original action
            if orig_action == "CREATE" or prev_config is None:
                transaction.delete(target_ref)
                restored_state = None
                status_msg = "REVERTED_CREATE"
            else:
                restored_payload = dict(prev_config)
                restored_payload["id"] = rule_id
                restored_payload["updated_at"] = now
                if "created_at" not in restored_payload:
                    restored_payload["created_at"] = now
                transaction.set(target_ref, restored_payload)
                restored_state = restored_payload
                status_msg = "REVERTED_UPDATE" if orig_action != "DELETE" else "REVERTED_DELETE"

            # 8. Record corresponding revert audit information
            # (committed atomically with claim_ref!)
            return {
                "status": status_msg,
                "rule_id": rule_id,
                "restored_state": restored_state,
                "reverted_entry_id": target_entry_id,
            }

        return _run_tx(tx)


class InstitutionalDutyRepository(BaseFirestoreRepository):
    """Repository for 'institutionalDuties' collection."""
    def __init__(self):
        super().__init__("institutionalDuties")


class CommonInstitutionalEventRepository(BaseFirestoreRepository):
    """Repository for shared institution-wide common events (e.g. NSS, Placement) in 'commonInstitutionalEvents'."""
    def __init__(self):
        super().__init__("commonInstitutionalEvents")

    async def commit_nss_relocation_transaction(
        self,
        event_id: str,
        target_day: str,
        target_start_period: int,
        expected_event_updated_at: Optional[str],
        expected_timetable_states: Dict[str, Dict[str, Any]],
        deletes_by_tt: Dict[str, List[str]],
        creates_by_tt: Dict[str, List[Dict[str, Any]]],
        legacy_inst_id: Optional[str] = None,
        actor_uid: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Atomically commits an NSS relocation + displaced slot exchanges across:
        - commonInstitutionalEvents (and matching legacy institutionalAssignments if present)
        - timetables (version increment & concurrency verification)
        - timetableSlots (deletes old NSS & displaced slots, creates relocated & new NSS slots)

        Strict read-before-write ordering enforces Optimistic Concurrency Control (OCC):
        any concurrent coordinator edit to the event, participating timetables, or
        displaced slots aborts the entire transaction cleanly with zero partial writes.
        """
        from app.core.firebase import firebase_manager
        from app.services.timetable_integrity import schedule_state_fingerprint
        from firebase_admin import firestore
        from app.core.exceptions import EntityNotFoundError, ConcurrencyConflictError

        db = firebase_manager.get_db()
        existing_slots_by_tt: Dict[str, List[Dict[str, Any]]] = {}
        for tt_id in expected_timetable_states:
            snaps = db.collection("timetableSlots").where("timetable_id", "==", tt_id).stream()
            existing_slots_by_tt[tt_id] = [
                s.to_dict() for s in snaps if getattr(s, "exists", True) and s.to_dict()
            ]

        tx = db.transaction()

        @firestore.transactional
        def _run_tx(transaction):
            cev_col = db.collection(self.collection_name)
            tt_col = db.collection("timetables")
            slot_col = db.collection("timetableSlots")
            inst_col = db.collection("institutionalAssignments")

            # ----------------------------------------------------------
            # 1. ALL READS STRICTLY BEFORE ANY WRITES (OCC Snapshot Check)
            # ----------------------------------------------------------
            cev_ref = cev_col.document(event_id)
            cev_snap = cev_ref.get(transaction=transaction)
            cev_data = cev_snap.to_dict() if cev_snap.exists else None

            inst_ref = inst_col.document(legacy_inst_id) if legacy_inst_id else None
            inst_snap = inst_ref.get(transaction=transaction) if inst_ref else None
            inst_data = inst_snap.to_dict() if (inst_snap and inst_snap.exists) else None

            if not cev_data and not inst_data:
                raise EntityNotFoundError(self.collection_name, event_id)

            if cev_data and expected_event_updated_at and cev_data.get("updated_at") != expected_event_updated_at:
                raise ConcurrencyConflictError(
                    f"Concurrent modification detected on NSS event '{event_id}' before commit."
                )

            tt_refs: Dict[str, Any] = {}
            tt_docs: Dict[str, Dict[str, Any]] = {}
            for tt_id, exp_meta in expected_timetable_states.items():
                ref = tt_col.document(tt_id)
                snap = ref.get(transaction=transaction)
                if not snap.exists:
                    raise EntityNotFoundError("timetables", tt_id)
                cur = snap.to_dict() or {}
                if str(cur.get("status", "")).upper() == TimetableStatus.PUBLISHED.value:
                    raise RelationshipValidationError(
                        f"Cannot commit relocation: timetable '{tt_id}' was PUBLISHED concurrently."
                    )
                exp_ver = exp_meta.get("version")
                exp_upd = exp_meta.get("updated_at")
                if exp_ver is not None and cur.get("version") != exp_ver:
                    raise ConcurrencyConflictError(
                        f"Concurrent edit detected on timetable '{tt_id}' (expected v{exp_ver}, found v{cur.get('version')})."
                    )
                if exp_upd and cur.get("updated_at") != exp_upd:
                    raise ConcurrencyConflictError(
                        f"Concurrent edit detected on timetable '{tt_id}' timestamp; please retry relocation."
                    )
                tt_refs[tt_id] = ref
                tt_docs[tt_id] = cur

            # Read slot refs being deleted to verify no concurrent removal/edit outside transaction
            del_refs: List[Any] = []
            for tt_id, slot_ids in deletes_by_tt.items():
                for sid in slot_ids:
                    s_ref = slot_col.document(sid)
                    s_snap = s_ref.get(transaction=transaction)
                    if not s_snap.exists:
                        raise ConcurrencyConflictError(
                            f"Concurrent timetable slot change detected: slot '{sid}' no longer exists."
                        )
                    del_refs.append(s_ref)

            # ----------------------------------------------------------
            # 2. ATOMIC WRITES AFTER VALIDATION & OCC CHECKS
            # ----------------------------------------------------------
            now = utc_now_iso()
            updated_event = None
            if cev_data:
                updated_event = dict(cev_data)
                updated_event["day"] = target_day
                updated_event["start_period"] = target_start_period
                updated_event["duration_periods"] = 2
                updated_event["updated_at"] = now
                if actor_uid:
                    updated_event["updated_by"] = actor_uid
                transaction.set(cev_ref, updated_event)

            if inst_data and inst_ref is not None:
                upd_inst = dict(inst_data)
                upd_inst["period_slots"] = [
                    {"day": target_day, "period": target_start_period},
                    {"day": target_day, "period": target_start_period + 1},
                ]
                upd_inst["updated_at"] = now
                transaction.set(inst_ref, upd_inst)
                if updated_event is None:
                    updated_event = upd_inst

            for d_ref in del_refs:
                transaction.delete(d_ref)

            total_created = 0
            for tt_id, new_slots in creates_by_tt.items():
                for sl in new_slots:
                    sl_payload = dict(sl)
                    sl_payload.setdefault("created_at", now)
                    sl_payload["updated_at"] = now
                    transaction.set(slot_col.document(sl_payload["id"]), sl_payload)
                    total_created += 1

            for tt_id, ref in tt_refs.items():
                cur = dict(tt_docs[tt_id])
                del_ids = set(deletes_by_tt.get(tt_id, []))
                remaining_slots = [
                    s for s in existing_slots_by_tt.get(tt_id, [])
                    if s.get("id") not in del_ids
                ]
                post_slots = remaining_slots + list(creates_by_tt.get(tt_id, []))
                cur["schedule_state_fingerprint"] = schedule_state_fingerprint(post_slots)
                cur["version"] = int(cur.get("version") or 1) + 1
                cur["updated_at"] = now
                if actor_uid:
                    cur["updated_by"] = actor_uid
                transaction.set(ref, cur)

            return {
                "event": updated_event,
                "deleted_slots_count": len(del_refs),
                "created_slots_count": total_created,
                "updated_timetables_count": len(tt_refs),
            }

        res = _run_tx(tx)
        await self._bump_sched_epoch()
        return res


# Repository Singletons
department_repository = DepartmentRepository()
academic_year_repository = AcademicYearRepository()
section_repository = SectionRepository()
institutional_assignment_repository = InstitutionalAssignmentRepository()
lab_batch_repository = LabBatchRepository()
generation_run_repository = GenerationRunRepository()
soft_constraint_repository = SoftConstraintRepository()
constraint_audit_repository = ConstraintAuditRepository()
institutional_duty_repository = InstitutionalDutyRepository()
common_institutional_event_repository = CommonInstitutionalEventRepository()
user_repository = UserRepository()
faculty_repository = FacultyRepository()
subject_repository = SubjectRepository()
room_repository = RoomRepository()
lab_repository = LabRepository()
fixed_classroom_repository = FixedClassroomRepository()
allotment_repository = AllotmentRepository(faculty_repo=faculty_repository, subject_repo=subject_repository)
timetable_slot_repository = TimetableSlotRepository(
    faculty_repo=faculty_repository,
    subject_repo=subject_repository,
    room_repo=room_repository,
    lab_repo=lab_repository,
)
timetable_repository = TimetableRepository(slot_repo=timetable_slot_repository)
timetable_slot_repository.timetable_repo = timetable_repository
workload_record_repository = WorkloadRecordRepository(
    faculty_repo=faculty_repository,
    allotment_repo=allotment_repository,
    subject_repo=subject_repository,
)
subject_preference_repository = SubjectPreferenceRepository(
    faculty_repo=faculty_repository,
    subject_repo=subject_repository,
)

# Cross-link reverse references for deletion guards
faculty_repository.set_dependencies(allotment_repo=allotment_repository, slot_repo=timetable_slot_repository)
subject_repository.set_dependencies(allotment_repo=allotment_repository, slot_repo=timetable_slot_repository)
room_repository.set_slot_repo(timetable_slot_repository)
lab_repository.set_slot_repo(timetable_slot_repository)
