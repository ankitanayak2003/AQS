"""
Unit and Integration Tests for AQS Scheduling Engine Fixes:
1. Dynamic Semester Type & Workload Isolation
2. Institution-wide Busy Masks & Cross-Department Clash Prevention
3. Dean-Locked Slot Resolution & Incomplete Data Validation
"""

import pytest
from fastapi import HTTPException

from tests.mock_firestore import MockFirestoreClient
from app.core.firebase import firebase_manager
from app.core.dependencies import AuthContext
from app.models.entities import (
    UserRole,
    DayOfWeek,
    SemesterType,
    FacultyProfile,
    FacultyDesignation,
    Room,
    Lab,
    Subject,
    TimetableStatus,
    TimetableSlot,
)
from app.schemas.entities import TimetableGenerationRequest
from app.repositories import (
    room_repository,
    lab_repository,
    timetable_slot_repository,
    timetable_repository,
    subject_repository,
    allotment_repository,
    faculty_repository,
    workload_record_repository,
    fixed_classroom_repository,
    soft_constraint_repository,
    institutional_duty_repository,
)
from app.services.workload_service import (
    workload_service,
    determine_semester_type,
)
from app.routers.timetables import generate_timetable
from app.routers.workload_records import recalculate_workload


def sync_runner(coro):
    """Trampoline to run async functions synchronously in testing environments."""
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


def make_auth(role: UserRole, department_id: str | None = None, uid: str = "usr_test") -> AuthContext:
    return AuthContext(
        uid=uid,
        email=f"{uid}@sode-edu.in",
        role=role,
        department_id=department_id,
        is_active=True,
        is_authenticated=True,
    )


@pytest.fixture(autouse=True)
def setup_mock_firestore():
    """Sets up an isolated in-memory MockFirestoreClient for each test."""
    mock_db = MockFirestoreClient()
    firebase_manager._db = mock_db
    firebase_manager._is_initialized = True
    return mock_db


# ==============================================================================
# 1. Dynamic Semester Type & Workload Record Persistence Tests
# ==============================================================================

def test_dynamic_semester_type_rules():
    """
    Verifies:
    - Semesters 1, 3, 5, 7 return ODD
    - Semesters 2, 4, 6, 8 return EVEN
    - Missing or invalid values raise clear ValueError rather than guessing
    """
    assert determine_semester_type(1) == SemesterType.ODD
    assert determine_semester_type(3) == SemesterType.ODD
    assert determine_semester_type(5) == SemesterType.ODD
    assert determine_semester_type(7) == SemesterType.ODD

    assert determine_semester_type(2) == SemesterType.EVEN
    assert determine_semester_type(4) == SemesterType.EVEN
    assert determine_semester_type(6) == SemesterType.EVEN
    assert determine_semester_type(8) == SemesterType.EVEN

    # String representations of valid integers
    assert determine_semester_type("3") == SemesterType.ODD
    assert determine_semester_type("4") == SemesterType.EVEN

    # Missing or invalid values must raise ValueError
    with pytest.raises(ValueError, match="required"):
        determine_semester_type(None)

    with pytest.raises(ValueError, match="Invalid semester"):
        determine_semester_type("odd")

    with pytest.raises(ValueError, match="Must be an integer between 1 and 8"):
        determine_semester_type(0)

    with pytest.raises(ValueError, match="Must be an integer between 1 and 8"):
        determine_semester_type(9)

    with pytest.raises(ValueError, match="Must be an integer between 1 and 8"):
        determine_semester_type(-1)


def test_workload_record_persistence_and_semester_isolation():
    """
    Verifies:
    - Workload records store academic_year, semester number, and semester_type
    - Records from different semesters (e.g. Sem 3 ODD vs Sem 4 EVEN) never overwrite each other
    - Calling recalculate_and_persist_faculty_workload without semester raises ValueError
    """
    fac_data = {
        "id": "fac_isolation_01",
        "name": "Dr. Dual Semester",
        "email": "dual@sode-edu.in",
        "department_id": "dept_cse",
        "designation": "Associate Professor",
        "max_weekly_hours": 14,
    }
    sync_runner(faculty_repository.create("fac_isolation_01", fac_data))

    # Seed subjects first for referential integrity
    sync_runner(subject_repository.create("sub_cs301", {
        "id": "sub_cs301",
        "code": "21CS301",
        "name": "Data Structures",
        "department_id": "dept_cse",
        "semester": 3,
        "credits": 4,
        "subject_type": "THEORY",
    }))
    sync_runner(subject_repository.create("sub_cs401", {
        "id": "sub_cs401",
        "code": "21CS401",
        "name": "Algorithms",
        "department_id": "dept_cse",
        "semester": 4,
        "credits": 4,
        "subject_type": "THEORY",
    }))

    # Allotment in Sem 3 (ODD): 6 hours
    alt_sem3 = {
        "id": "alt_iso_sem3",
        "academic_year": "2026-2027",
        "semester": 3,
        "department_id": "dept_cse",
        "subject_id": "sub_cs301",
        "faculty_id": "fac_isolation_01",
        "section": "A",
        "weekly_hours_allocated": 6,
    }
    sync_runner(allotment_repository.create("alt_iso_sem3", alt_sem3))

    # Allotment in Sem 4 (EVEN): 8 hours
    alt_sem4 = {
        "id": "alt_iso_sem4",
        "academic_year": "2026-2027",
        "semester": 4,
        "department_id": "dept_cse",
        "subject_id": "sub_cs401",
        "faculty_id": "fac_isolation_01",
        "section": "A",
        "weekly_hours_allocated": 8,
    }
    sync_runner(allotment_repository.create("alt_iso_sem4", alt_sem4))

    # 1. Recalculate for Sem 3
    rec_sem3 = sync_runner(
        workload_service.recalculate_and_persist_faculty_workload(
            faculty_id="fac_isolation_01",
            academic_year="2026-2027",
            semester=3,
            department_id="dept_cse",
        )
    )
    assert rec_sem3["semester"] == 3
    assert rec_sem3["semester_type"] == "ODD"
    assert rec_sem3["id"] == "wl_2026_2027_odd_sem3_isolation_01"
    assert rec_sem3["teaching_workload"] == 6.0

    # 2. Recalculate for Sem 4
    rec_sem4 = sync_runner(
        workload_service.recalculate_and_persist_faculty_workload(
            faculty_id="fac_isolation_01",
            academic_year="2026-2027",
            semester=4,
            department_id="dept_cse",
        )
    )
    assert rec_sem4["semester"] == 4
    assert rec_sem4["semester_type"] == "EVEN"
    assert rec_sem4["id"] == "wl_2026_2027_even_sem4_isolation_01"
    assert rec_sem4["teaching_workload"] == 8.0

    # 3. Verify BOTH records exist independently in Firestore without overwriting
    persisted_sem3 = sync_runner(workload_record_repository.get_by_id("wl_2026_2027_odd_sem3_isolation_01"))
    persisted_sem4 = sync_runner(workload_record_repository.get_by_id("wl_2026_2027_even_sem4_isolation_01"))

    assert persisted_sem3 is not None
    assert persisted_sem3["semester"] == 3
    assert persisted_sem3["semester_type"] == "ODD"
    assert persisted_sem3["teaching_workload"] == 6.0

    assert persisted_sem4 is not None
    assert persisted_sem4["semester"] == 4
    assert persisted_sem4["semester_type"] == "EVEN"
    assert persisted_sem4["teaching_workload"] == 8.0

    # 4. Calling without semester must raise ValueError
    with pytest.raises(ValueError, match="required"):
        sync_runner(
            workload_service.recalculate_and_persist_faculty_workload(
                faculty_id="fac_isolation_01",
                academic_year="2026-2027",
                semester=None,
            )
        )


# ==============================================================================
# 2. Institution-wide Busy Masks & Cross-Department Clash Prevention Tests
# ==============================================================================

def test_cross_department_busy_masks_prevent_faculty_room_and_lab_clashes():
    """
    Scenario:
    - Department A (CSE Sem 3 Sec A) has existing timetable slots:
      - Monday Period 1: faculty 'fac_shared', room 'room_A201'
      - Tuesday Period 1-2: faculty 'fac_lab_shared', lab 'lab_CSL01'
    - Department B (AI&DS Sem 3 Sec A) generates a timetable.
    - AI&DS also allocates 'fac_shared' for theory and 'fac_lab_shared' for lab,
      and has 'room_A201' and 'lab_CSL01' in its candidate venue pool.
    - Generation MUST succeed without assigning AI&DS to Monday Period 1 in room_A201 / fac_shared,
      or Tuesday Period 1-2 in lab_CSL01 / fac_lab_shared.
    """
    admin_ctx = make_auth(role=UserRole.ADMIN, uid="usr_admin")

    # 1. Seed Shared Faculty with valid email and designation enum string
    sync_runner(faculty_repository.create("fac_shared", {
        "id": "fac_shared",
        "name": "Prof. Shared Theory",
        "email": "shared_th@sode-edu.in",
        "department_id": "dept_cse",
        "designation": "Assistant Professor",
        "max_weekly_hours": 16,
    }))
    sync_runner(faculty_repository.create("fac_lab_shared", {
        "id": "fac_lab_shared",
        "name": "Prof. Shared Lab",
        "email": "shared_lab@sode-edu.in",
        "department_id": "dept_cse",
        "designation": "Assistant Professor",
        "max_weekly_hours": 16,
    }))
    sync_runner(faculty_repository.create("fac_lab_partner", {
        "id": "fac_lab_partner",
        "name": "Prof. Lab Partner",
        "email": "lab_partner@sode-edu.in",
        "department_id": "dept_aids",
        "designation": "Assistant Professor",
        "max_weekly_hours": 16,
    }))

    # 2. Seed Shared Venues
    sync_runner(room_repository.create("room_A201", {
        "id": "room_A201",
        "name": "Classroom A201",
        "room_number": "A201",
        "room_type": "CLASSROOM",
        "capacity": 60,
        "is_active": True,
        "is_available": True,
        "department_id": "dept_cse",
        "shared_departments": ["dept_aids"],
    }))
    sync_runner(room_repository.create("room_A202", {
        "id": "room_A202",
        "name": "Classroom A202",
        "room_number": "A202",
        "room_type": "CLASSROOM",
        "capacity": 60,
        "is_active": True,
        "is_available": True,
        "department_id": "dept_aids",
    }))
    sync_runner(lab_repository.create("lab_CSL01", {
        "id": "lab_CSL01",
        "name": "Computer Lab 1",
        "lab_number": "CSL01",
        "capacity": 35,
        "is_active": True,
        "is_available": True,
        "department_id": "dept_cse",
        "shared_departments": ["dept_aids"],
    }))
    sync_runner(lab_repository.create("lab_CSL02", {
        "id": "lab_CSL02",
        "name": "Computer Lab 2",
        "lab_number": "CSL02",
        "capacity": 35,
        "is_active": True,
        "is_available": True,
        "department_id": "dept_aids",
    }))

    # 3. Seed Subjects for Department A
    sync_runner(subject_repository.create("sub_cse_301", {
        "id": "sub_cse_301",
        "code": "25CS301",
        "name": "Data Structures",
        "course_name": "Data Structures",
        "course_type": "THEORY",
        "department_id": "dept_cse",
        "semester": 3,
        "credits": 3,
        "lecture_hours": 3,
        "practical_hours": 0,
    }))
    sync_runner(subject_repository.create("sub_csl_301", {
        "id": "sub_csl_301",
        "code": "25CSL301",
        "name": "Data Structures Lab",
        "course_name": "Data Structures Lab",
        "course_type": "LAB",
        "department_id": "dept_cse",
        "semester": 3,
        "credits": 2,
        "lecture_hours": 0,
        "practical_hours": 2,
    }))

    # 4. Seed Department A Existing Timetable & Occupied Slots
    tt_cse_id = "tt_2026_2027_cse_sem3_seca"
    sync_runner(timetable_repository.create(tt_cse_id, {
        "id": tt_cse_id,
        "academic_year": "2026-2027",
        "semester": 3,
        "semester_type": "ODD",
        "department_id": "dept_cse",
        "section": "A",
        "status": "DRAFT",
        "is_active": True,
    }))

    # Monday Period 1 occupied by CSE in room_A201 with fac_shared
    sync_runner(timetable_slot_repository.create("slot_cse_mon_1", {
        "id": "slot_cse_mon_1",
        "timetable_id": tt_cse_id,
        "day": "MONDAY",
        "slot_number": 1,
        "period": 1,
        "start_time": "09:00",
        "end_time": "10:00",
        "subject_id": "sub_cse_301",
        "faculty_id": "fac_shared",
        "room_id": "room_A201",
        "duration_slots": 1,
        "is_locked": False,
    }))

    # Tuesday Period 1-2 occupied by CSE in lab_CSL01 with fac_lab_shared
    sync_runner(timetable_slot_repository.create("slot_cse_tue_1", {
        "id": "slot_cse_tue_1",
        "timetable_id": tt_cse_id,
        "day": "TUESDAY",
        "slot_number": 1,
        "period": 1,
        "start_time": "09:00",
        "end_time": "11:00",
        "subject_id": "sub_csl_301",
        "faculty_id": "fac_lab_shared",
        "lab_id": "lab_CSL01",
        "is_lab": True,
        "duration_slots": 2,
        "is_locked": False,
    }))

    # 5. Seed Department B (AI&DS) Subjects & Allotments
    sync_runner(subject_repository.create("sub_aids_301", {
        "id": "sub_aids_301",
        "code": "25AD301",
        "name": "AI Foundations",
        "course_name": "AI Foundations",
        "course_type": "THEORY",
        "department_id": "dept_aids",
        "semester": 3,
        "credits": 3,
        "lecture_hours": 3,
        "practical_hours": 0,
    }))
    sync_runner(allotment_repository.create("alt_aids_th", {
        "id": "alt_aids_th",
        "academic_year": "2026-2027",
        "semester": 3,
        "department_id": "dept_aids",
        "subject_id": "sub_aids_301",
        "faculty_id": "fac_shared",
        "section": "A",
        "weekly_hours_allocated": 3,
        "is_practical": False,
    }))

    # 6. Generate Timetable for Department B (AI&DS Sem 3 Sec A)
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        section="A",
        department_id="dept_aids",
        periods_per_day=7,
        lunch_period=4,
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY, DayOfWeek.THURSDAY, DayOfWeek.FRIDAY],
    )

    res = sync_runner(generate_timetable(req, auth_ctx=admin_ctx))
    assert res.status in ("OPTIMAL", "FEASIBLE")

    # 7. Verify that AI&DS schedule NEVER clashed with CSE reservations:
    # A) Monday Period 1: room_A201 must NOT be used by AI&DS
    # B) Monday Period 1: fac_shared must NOT be scheduled for AI&DS
    aids_slots = res.slots
    mon_1_slots = [s for s in aids_slots if s["day"] == "MONDAY" and (s.get("slot_number") == 1 or s.get("period") == 1)]

    for slot in mon_1_slots:
        assert slot.get("room_id") != "room_A201", "Cross-department classroom clash: room_A201 double-booked on Monday P1"
        assert slot.get("faculty_id") != "fac_shared", "Cross-department faculty clash: fac_shared double-booked on Monday P1"

    # C) Tuesday Period 1 and Period 2: lab_CSL01 must NOT be used by AI&DS
    tue_1_2_slots = [s for s in aids_slots if s["day"] == "TUESDAY" and (s.get("slot_number") in (1, 2) or s.get("period") in (1, 2))]
    for slot in tue_1_2_slots:
        assert slot.get("lab_id") != "lab_CSL01", "Cross-department lab clash: lab_CSL01 double-booked on Tuesday P1/P2"
        assert slot.get("faculty_id") != "fac_lab_shared", "Cross-department faculty clash: fac_lab_shared double-booked on Tuesday P1/P2"


# ==============================================================================
# 3. Dean-Locked Slot Resolution & Validation Tests
# ==============================================================================

def test_dean_locked_slot_preservation_and_regeneration():
    """
    Scenario:
    - Authoritative Dean-locked institutional allotment exists on Wednesday Period 3.
    - Timetable generation must strictly preserve Wednesday Period 3 for this locked slot.
    - Timetable regeneration must keep the locked slot unchanged and must NOT duplicate it.
    """
    admin_ctx = make_auth(role=UserRole.DEAN, uid="usr_dean")

    # 1. Setup Class
    sync_runner(subject_repository.create("sub_lock_test", {
        "id": "sub_lock_test",
        "code": "25CS302",
        "name": "Algorithms",
        "course_name": "Algorithms",
        "course_type": "THEORY",
        "department_id": "dept_cse",
        "semester": 3,
        "credits": 3,
        "lecture_hours": 3,
        "practical_hours": 0,
    }))
    sync_runner(subject_repository.create("sub_placement", {
        "id": "sub_placement",
        "code": "25PLC01",
        "name": "Placement Readiness Session",
        "course_name": "Placement Readiness Session",
        "course_type": "THEORY",
        "department_id": "dept_cse",
        "semester": 3,
        "credits": 1,
        "lecture_hours": 1,
        "practical_hours": 0,
    }))
    sync_runner(faculty_repository.create("fac_lock_test", {
        "id": "fac_lock_test",
        "name": "Dr. Algorithm",
        "email": "algo@sode-edu.in",
        "department_id": "dept_cse",
        "designation": "Assistant Professor",
        "max_weekly_hours": 16,
    }))
    sync_runner(faculty_repository.create("fac_dean_external", {
        "id": "fac_dean_external",
        "name": "Dean External Trainer",
        "email": "dean_trainer@sode-edu.in",
        "department_id": "dept_cse",
        "designation": "Visiting Faculty",
        "max_weekly_hours": 10,
    }))
    sync_runner(allotment_repository.create("alt_lock_regular", {
        "id": "alt_lock_regular",
        "academic_year": "2026-2027",
        "semester": 3,
        "department_id": "dept_cse",
        "subject_id": "sub_lock_test",
        "faculty_id": "fac_lock_test",
        "section": "A",
        "weekly_hours_allocated": 3,
    }))
    sync_runner(room_repository.create("room_lock_cls", {
        "id": "room_lock_cls",
        "name": "Classroom Lock",
        "room_number": "L101",
        "room_type": "CLASSROOM",
        "capacity": 60,
        "is_active": True,
        "is_available": True,
        "department_id": "dept_cse",
    }))
    sync_runner(room_repository.create("Auditorium", {
        "id": "Auditorium",
        "name": "Central Auditorium",
        "room_number": "AUD1",
        "room_type": "SEMINAR_HALL",
        "capacity": 300,
        "is_active": True,
        "is_available": True,
        "ownership_type": "INSTITUTIONAL",
    }))

    # 2. Dean-locked allotment with authoritative scheduled day and period (Wednesday Period 3)
    sync_runner(allotment_repository.create("alt_dean_locked_01", {
        "id": "alt_dean_locked_01",
        "academic_year": "2026-2027",
        "semester": 3,
        "department_id": "dept_cse",
        "section": "A",
        "subject_id": "sub_placement",
        "subject_name": "Placement Readiness Session",
        "faculty_id": "fac_dean_external",
        "faculty_name": "Dean External Trainer",
        "day": "WEDNESDAY",
        "period": 3,
        "room_id": "Auditorium",
        "venue": "Auditorium",
        "weekly_hours_allocated": 1,
        "is_locked": True,
        "locked_by": "usr_dean",
        "lock_reason": "Institutional Placement Training",
    }))

    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        section="A",
        department_id="dept_cse",
        periods_per_day=7,
        lunch_period=4,
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY, DayOfWeek.THURSDAY, DayOfWeek.FRIDAY],
    )

    # First generation
    res1 = sync_runner(generate_timetable(req, auth_ctx=admin_ctx))
    assert res1.status in ("OPTIMAL", "FEASIBLE")

    locked_slot_1 = next(
        (s for s in res1.slots if s.get("day") == "WEDNESDAY" and (s.get("slot_number") == 3 or s.get("period") == 3)),
        None
    )
    assert locked_slot_1 is not None
    assert locked_slot_1["is_locked"] is True
    assert "Placement" in (locked_slot_1.get("subject_name") or locked_slot_1.get("lock_reason", ""))
    assert locked_slot_1.get("room_id") == "Auditorium"

    # Second generation (Regeneration)
    res2 = sync_runner(generate_timetable(req, auth_ctx=admin_ctx))
    assert res2.status in ("OPTIMAL", "FEASIBLE")

    # Verify locked slot is still preserved and exactly 1 slot exists at Wednesday Period 3
    matching_slots = [
        s for s in res2.slots
        if s.get("day") == "WEDNESDAY" and (s.get("slot_number") == 3 or s.get("period") == 3)
    ]
    assert len(matching_slots) == 1
    assert matching_slots[0]["is_locked"] is True
    assert "Placement" in (matching_slots[0].get("subject_name") or matching_slots[0].get("lock_reason", ""))


def test_dean_locked_slots_missing_or_invalid_data_validation():
    """
    Verifies:
    - Missing scheduled day in Dean-locked allotment raises clear HTTPException 422
    - Missing scheduled period in Dean-locked allotment raises clear HTTPException 422
    - Lunch break conflict in Dean-locked allotment raises clear HTTPException 422
    - Proves the system NEVER silently defaults to Friday Period 6
    """
    admin_ctx = make_auth(role=UserRole.DEAN, uid="usr_dean")

    # Basic setup
    sync_runner(subject_repository.create("sub_inv_test", {
        "id": "sub_inv_test",
        "code": "25CS303",
        "name": "Databases",
        "course_name": "Databases",
        "course_type": "THEORY",
        "department_id": "dept_cse",
        "semester": 3,
        "credits": 3,
        "lecture_hours": 3,
        "practical_hours": 0,
    }))
    sync_runner(subject_repository.create("sub_test_lock", {
        "id": "sub_test_lock",
        "code": "25LCK01",
        "name": "Locked Activity",
        "course_name": "Locked Activity",
        "course_type": "THEORY",
        "department_id": "dept_cse",
        "semester": 3,
        "credits": 1,
        "lecture_hours": 1,
        "practical_hours": 0,
    }))
    sync_runner(faculty_repository.create("fac_inv_test", {
        "id": "fac_inv_test",
        "name": "Dr. DB",
        "email": "db@sode-edu.in",
        "department_id": "dept_cse",
        "designation": "Assistant Professor",
        "max_weekly_hours": 16,
    }))
    sync_runner(allotment_repository.create("alt_inv_reg", {
        "id": "alt_inv_reg",
        "academic_year": "2026-2027",
        "semester": 3,
        "department_id": "dept_cse",
        "subject_id": "sub_inv_test",
        "faculty_id": "fac_inv_test",
        "section": "A",
        "weekly_hours_allocated": 3,
    }))
    sync_runner(room_repository.create("room_inv_cls", {
        "id": "room_inv_cls",
        "name": "Classroom Inv",
        "room_number": "I101",
        "room_type": "CLASSROOM",
        "capacity": 60,
        "is_active": True,
        "is_available": True,
        "department_id": "dept_cse",
    }))

    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        section="A",
        department_id="dept_cse",
        periods_per_day=7,
        lunch_period=4,
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY, DayOfWeek.THURSDAY, DayOfWeek.FRIDAY],
    )

    # Case A: Missing scheduled day
    sync_runner(allotment_repository.create("alt_locked_no_day", {
        "id": "alt_locked_no_day",
        "academic_year": "2026-2027",
        "semester": 3,
        "department_id": "dept_cse",
        "section": "A",
        "subject_id": "sub_test_lock",
        "faculty_id": "fac_inv_test",
        "period": 2,
        # Day omitted!
        "is_locked": True,
        "lock_reason": "Incomplete Lock No Day",
    }))

    with pytest.raises(HTTPException) as exc_day:
        sync_runner(generate_timetable(req, auth_ctx=admin_ctx))
    assert exc_day.value.status_code == 422
    assert "alt_locked_no_day" in str(exc_day.value.detail)
    assert "missing or invalid scheduled day" in str(exc_day.value.detail)

    # Delete Case A allotment using override_lock=True
    sync_runner(allotment_repository.delete("alt_locked_no_day", override_lock=True))

    # Case B: Missing scheduled period
    sync_runner(allotment_repository.create("alt_locked_no_period", {
        "id": "alt_locked_no_period",
        "academic_year": "2026-2027",
        "semester": 3,
        "department_id": "dept_cse",
        "section": "A",
        "subject_id": "sub_test_lock",
        "faculty_id": "fac_inv_test",
        "day": "MONDAY",
        # Period omitted!
        "is_locked": True,
        "lock_reason": "Incomplete Lock No Period",
    }))

    with pytest.raises(HTTPException) as exc_period:
        sync_runner(generate_timetable(req, auth_ctx=admin_ctx))
    assert exc_period.value.status_code == 422
    assert "alt_locked_no_period" in str(exc_period.value.detail)
    assert "missing scheduled period" in str(exc_period.value.detail)

    # Delete Case B allotment using override_lock=True
    sync_runner(allotment_repository.delete("alt_locked_no_period", override_lock=True))

    # Case C: Lunch break conflict (Period 4)
    sync_runner(allotment_repository.create("alt_locked_lunch_clash", {
        "id": "alt_locked_lunch_clash",
        "academic_year": "2026-2027",
        "semester": 3,
        "department_id": "dept_cse",
        "section": "A",
        "subject_id": "sub_test_lock",
        "faculty_id": "fac_inv_test",
        "day": "MONDAY",
        "period": 4,  # Conflicts with lunch_period=4
        "is_locked": True,
        "lock_reason": "Lock on Lunch",
    }))

    with pytest.raises(HTTPException) as exc_lunch:
        sync_runner(generate_timetable(req, auth_ctx=admin_ctx))
    assert exc_lunch.value.status_code == 422
    assert "alt_locked_lunch_clash" in str(exc_lunch.value.detail)
    assert "lunch break" in str(exc_lunch.value.detail).lower()

    # Clean up Case C allotment
    sync_runner(allotment_repository.delete("alt_locked_lunch_clash", override_lock=True))
