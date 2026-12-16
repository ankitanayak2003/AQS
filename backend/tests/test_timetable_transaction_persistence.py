"""
Regression Tests for Firestore Transaction Snapshot/Generator Handling
in TimetableRepository (`save_generated_schedule` & `transition_status_if_unchanged`)
and Zero-Write Dry-Run Generation.

Strictly uses isolated MockFirestoreClient / mocked transactions (zero live Firestore writes).
"""

import pytest
from google.api_core import exceptions

from tests.mock_firestore import (
    MockFirestoreClient,
    MockDocumentSnapshot,
    MockTransaction,
)
from app.core.firebase import firebase_manager
from app.core.dependencies import AuthContext
from app.models.entities import (
    UserRole,
    DayOfWeek,
    FacultyDesignation,
    RoomType,
    TimetableStatus,
)
from app.schemas.entities import TimetableGenerationRequest
from app.repositories import (
    timetable_repository,
    timetable_slot_repository,
    subject_repository,
    faculty_repository,
    allotment_repository,
    room_repository,
)
from app.repositories.collections import _extract_transaction_snapshot
from app.core.exceptions import RelationshipValidationError
from app.services.timetable_integrity import schedule_state_fingerprint
from app.routers.timetables import generate_timetable


def sync_runner(coro):
    stack = [coro]
    val = None
    exc = None
    while stack:
        top = stack[-1]
        try:
            if exc:
                res = top.throw(exc)
                exc = None
            else:
                res = top.send(val)
            val = None
            if hasattr(res, "send"):
                stack.append(res)
            else:
                stack.pop()
                val = res
        except StopIteration as e:
            stack.pop()
            val = e.value
        except Exception as e:
            stack.pop()
            exc = e
            if not stack:
                raise exc
    return val


@pytest.fixture(autouse=True)
def setup_mock_firestore():
    mock_db = MockFirestoreClient()
    firebase_manager._db = mock_db
    firebase_manager._is_initialized = True
    return mock_db


def _slot_payload(slot_id: str, tt_id: str, day: str, period: int, sub_id: str, fac_id: str, room_id: str, **extra):
    return {
        "id": slot_id,
        "timetable_id": tt_id,
        "day": day,
        "slot_number": period,
        "period": period,
        "start_time": f"{8 + period:02d}:00",
        "end_time": f"{9 + period:02d}:00",
        "subject_id": sub_id,
        "faculty_id": fac_id,
        "room_id": room_id,
        "session_type": "THEORY",
        "is_locked": False,
        **extra,
    }


def _seed_entities():
    sync_runner(subject_repository.create("sub_1", {
        "id": "sub_1", "code": "25ADC301", "course_name": "Data Science",
        "semester": 3, "department_id": "dept_aids", "lecture_hours": 3, "weekly_hours": 3,
    }))
    sync_runner(faculty_repository.create("fac_1", {
        "id": "fac_1", "name": "Prof. Test", "email": "fac_1@sode-edu.in",
        "department_id": "dept_aids", "designation": FacultyDesignation.ASSISTANT_PROFESSOR.value,
        "max_weekly_hours": 16, "is_active": True,
    }))
    sync_runner(room_repository.create("rm_1", {
        "id": "rm_1", "name": "Room 101", "room_number": "101",
        "capacity": 70, "room_type": RoomType.CLASSROOM.value, "department_id": "dept_aids",
        "is_active": True, "is_available": True,
    }))
    sync_runner(allotment_repository.create("alt_1", {
        "id": "alt_1", "subject_id": "sub_1", "faculty_id": "fac_1",
        "department_id": "dept_aids", "section": "A", "weekly_hours_allocated": 3,
    }))


def test_1_and_2_existing_and_missing_header_handled_with_generator_transaction():
    """
    Covers Scenarios 1 & 2:
    - Missing timetable header initializes version=1 and writes all slots atomically.
    - Existing DRAFT header is read cleanly from generator returned by transaction.get(ref),
      preserves created_at, and increments version to 2.
    - Also verifies transition_status_if_unchanged reads header generator cleanly.
    """
    _seed_entities()
    tt_id = "tt_2026_2027_aids_sem3_seca"
    s1 = _slot_payload("s_mon_1", tt_id, "MONDAY", 1, "sub_1", "fac_1", "rm_1")
    s2 = _slot_payload("s_tue_1", tt_id, "TUESDAY", 1, "sub_1", "fac_1", "rm_1")

    created = sync_runner(timetable_repository.save_generated_schedule(
        {
            "id": tt_id, "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD",
            "department_id": "dept_aids", "section": "A", "status": "DRAFT", "is_complete": True,
        },
        [s1, s2],
        is_complete=True,
    ))
    assert created["version"] == 1
    orig_created_at = created["created_at"]

    # Regenerate overwriting existing header (version -> 2, slot s_mon_1 -> s_wed_1)
    s3 = _slot_payload("s_wed_1", tt_id, "WEDNESDAY", 1, "sub_1", "fac_1", "rm_1")
    fp = schedule_state_fingerprint([s2, s3])
    updated = sync_runner(timetable_repository.save_generated_schedule(
        {
            "id": tt_id, "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD",
            "department_id": "dept_aids", "section": "A", "status": "DRAFT", "is_complete": True,
            "schedule_state_fingerprint": fp,
        },
        [s2, s3],
        is_complete=True,
    ))
    assert updated["version"] == 2
    assert updated["created_at"] == orig_created_at

    # transition_status_if_unchanged ALSO uses _extract_transaction_snapshot safely
    finalized = sync_runner(timetable_repository.transition_status_if_unchanged(
        tt_id,
        TimetableStatus.FINALIZED.value,
        expected_version=2,
        expected_fingerprint=fp,
    ))
    assert finalized["status"] == TimetableStatus.FINALIZED.value
    assert finalized["version"] == 3


def test_3_existing_slots_replaced_without_orphans():
    """Covers Scenario 3: obsolete slots are removed and only the new schedule remains."""
    _seed_entities()
    tt_id = "tt_2026_2027_aids_sem3_seca"
    old_slots = [
        _slot_payload("old_1", tt_id, "MONDAY", 1, "sub_1", "fac_1", "rm_1"),
        _slot_payload("old_2", tt_id, "TUESDAY", 2, "sub_1", "fac_1", "rm_1"),
    ]
    sync_runner(timetable_repository.save_generated_schedule(
        {"id": tt_id, "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD", "department_id": "dept_aids", "section": "A", "status": "DRAFT", "is_complete": True},
        old_slots,
        is_complete=True,
    ))

    new_slots = [
        _slot_payload("new_1", tt_id, "THURSDAY", 3, "sub_1", "fac_1", "rm_1"),
        _slot_payload("new_2", tt_id, "FRIDAY", 3, "sub_1", "fac_1", "rm_1"),
    ]
    sync_runner(timetable_repository.save_generated_schedule(
        {"id": tt_id, "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD", "department_id": "dept_aids", "section": "A", "status": "DRAFT", "is_complete": True},
        new_slots,
        is_complete=True,
    ))
    stored_slots = sync_runner(timetable_slot_repository.list_all(filters={"timetable_id": tt_id}))
    assert sorted(s["id"] for s in stored_slots) == ["new_1", "new_2"]


def test_4_and_5_extract_transaction_snapshot_handles_generator_direct_and_empty():
    """
    Covers Scenarios 4 & 5:
    _extract_transaction_snapshot handles:
    - A generator yielding the matching DocumentSnapshot (with extra mismatch ignored)
    - An empty generator / iterator cleanly returning None without StopIteration
    - A direct DocumentSnapshot return
    """
    class _FakeRef:
        id = "tt_target"
        path = "timetables/tt_target"

    snap_match = MockDocumentSnapshot("tt_target", {"version": 5})
    snap_other = MockDocumentSnapshot("other_doc", {"version": 99})

    class _GenTx:
        def get(self, ref):
            yield snap_other
            yield snap_match

    class _EmptyGenTx:
        def get(self, ref):
            if False:
                yield None

    class _DirectTx:
        def get(self, ref):
            return snap_match

    got = _extract_transaction_snapshot(_GenTx(), _FakeRef())
    assert got is snap_match and got.exists and got.to_dict()["version"] == 5

    empty = _extract_transaction_snapshot(_EmptyGenTx(), _FakeRef())
    assert empty is None

    direct = _extract_transaction_snapshot(_DirectTx(), _FakeRef())
    assert direct is snap_match


def test_6_transaction_failure_leaves_existing_timetable_and_slots_intact():
    """
    Covers Scenario 6:
    When save_generated_schedule aborts (e.g. write fails or locked slot conflict),
    existing header & slots remain 100% unchanged.
    """
    _seed_entities()
    tt_id = "tt_2026_2027_aids_sem3_seca"
    orig_slot = _slot_payload("keep_1", tt_id, "MONDAY", 1, "sub_1", "fac_1", "rm_1", is_locked=True)
    sync_runner(timetable_repository.save_generated_schedule(
        {"id": tt_id, "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD", "department_id": "dept_aids", "section": "A", "status": "DRAFT", "is_complete": True},
        [orig_slot],
        is_complete=True,
    ))

    with pytest.raises(RelationshipValidationError, match="locked placements"):
        sync_runner(timetable_repository.save_generated_schedule(
            {"id": tt_id, "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD", "department_id": "dept_aids", "section": "A", "status": "DRAFT", "is_complete": True},
            [_slot_payload("new_1", tt_id, "WEDNESDAY", 2, "sub_1", "fac_1", "rm_1")],
            is_complete=True,
        ))

    # Header version stayed 1 and keep_1 slot was not deleted or overwritten
    hdr = sync_runner(timetable_repository.get_by_id(tt_id))
    slots = sync_runner(timetable_slot_repository.list_all(filters={"timetable_id": tt_id}))
    assert hdr["version"] == 1
    assert [s["id"] for s in slots] == ["keep_1"]


def test_7_transaction_retry_on_aborted_succeeds_without_duplicate_slots(setup_mock_firestore):
    """
    Covers Scenario 7:
    Simulates transient Aborted conflict on first _commit() attempt followed by retry success.
    Verifies retry re-reads cleanly from generator without ReadAfterWriteError or duplicate slots.
    """
    _seed_entities()
    tt_id = "tt_2026_2027_aids_sem3_seca"
    sync_runner(timetable_repository.save_generated_schedule(
        {"id": tt_id, "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD", "department_id": "dept_aids", "section": "A", "status": "DRAFT", "is_complete": True},
        [_slot_payload("old_1", tt_id, "MONDAY", 1, "sub_1", "fac_1", "rm_1")],
        is_complete=True,
    ))

    attempts = {"count": 0}
    orig_commit = MockTransaction._commit

    def flaky_commit(self):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise exceptions.Aborted("Transient OCC retry simulation")
        return orig_commit(self)

    orig_tx_factory = setup_mock_firestore.transaction
    try:
        MockTransaction._commit = flaky_commit
        new_slots = [
            _slot_payload("retry_1", tt_id, "TUESDAY", 1, "sub_1", "fac_1", "rm_1"),
            _slot_payload("retry_2", tt_id, "WEDNESDAY", 1, "sub_1", "fac_1", "rm_1"),
        ]
        res = sync_runner(timetable_repository.save_generated_schedule(
            {"id": tt_id, "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD", "department_id": "dept_aids", "section": "A", "status": "DRAFT", "is_complete": True},
            new_slots,
            is_complete=True,
        ))
    finally:
        MockTransaction._commit = orig_commit

    assert attempts["count"] == 2
    assert res["version"] == 2
    stored_slots = sync_runner(timetable_slot_repository.list_all(filters={"timetable_id": tt_id}))
    assert sorted(s["id"] for s in stored_slots) == ["retry_1", "retry_2"]


def test_8_dry_run_performs_zero_firestore_writes():
    """Covers Scenario 8: dry_run=True produces full solved slots without persisting anything."""
    _seed_entities()
    auth = AuthContext(
        uid="usr_coord", email="coord@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR,
        department_id="dept_aids", is_active=True, is_authenticated=True,
    )
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY],
        periods_per_day=7,
        lunch_period=5,
        subject_ids=["sub_1"],
        dry_run=True,
    )
    resp = sync_runner(generate_timetable(req, auth_ctx=auth))
    assert resp.status in ("OPTIMAL", "FEASIBLE")
    assert resp.slots_generated == 3
    assert resp.diagnostics["dry_run"] is True
    assert sync_runner(timetable_repository.list_all()) == []
    assert sync_runner(timetable_slot_repository.list_all()) == []
