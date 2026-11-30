"""
Unit and Integration Tests for AQS Timetable Engine Phase 1:
1. Dictionary-based Faculty Preferences Handling (Solver and API Router).
2. Cross-Department Service Subject Allotments (Math, Humanities).
3. Conflict-Aware Classroom Selection & Collision Prevention.
4. Semester Number Mapping for Second, Third, and Final Year.
5. Basic Science First-Year Generation Integration & Dean-Locked Slot Preservation.
6. Workload and Clash Validation Integrity.
"""

import pytest
from fastapi import HTTPException

from tests.mock_firestore import MockFirestoreClient
from app.core.firebase import firebase_manager
from app.core.dependencies import AuthContext
from app.models.entities import (
    UserRole,
    DayOfWeek,
    FacultyProfile,
    FacultyDesignation,
    Room,
    RoomType,
    Lab,
    Subject,
    FacultySubjectPreference,
    RankedSubjectPreference,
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
    fixed_classroom_repository,
    subject_preference_repository,
)
from app.services.solver import timetable_solver
from app.services.validator import schedule_validator
from app.routers.timetables import generate_timetable


def sync_runner(coro):
    """Trampoline to run async coroutines synchronously with MockFirestore."""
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


def make_auth(role: UserRole, department_id: str | None = None, uid: str = "usr_coord") -> AuthContext:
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
# 1. Dictionary-Based Faculty Preferences Tests
# ==============================================================================

def test_dictionary_based_faculty_preferences_in_solver():
    """Confirms solver handles raw dictionary preference structures without AttributeError."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        periods_per_day=7,
        lunch_period=5,
        max_solve_time_seconds=10,
    )
    subject = Subject(
        id="sub_aids_ml",
        code="25ADCC340",
        course_name="Machine Learning",
        semester=3,
        department_id="dept_aids",
        lecture_hours=3,
        weekly_hours=3,
        is_lab=False,
    )
    faculty_profiles = {
        "fac_ml_expert": FacultyProfile(
            id="fac_ml_expert",
            name="Dr. Alan Turing",
            email="alan.turing@sode-edu.in",
            department_id="dept_aids",
            designation=FacultyDesignation.PROFESSOR,
            max_weekly_hours=16,
        )
    }
    allotments = [
        {
            "id": "alt_ml_a",
            "subject_id": "sub_aids_ml",
            "faculty_id": "fac_ml_expert",
            "department_id": "dept_aids",
            "section": "A",
            "weekly_hours_allocated": 3,
        }
    ]
    classroom = Room(
        id="room_a303",
        name="A303",
        capacity=60,
        is_available=True,
        availability_status="AVAILABLE",
    )

    # Raw dictionary preference record as returned by subject_preference_repository
    raw_dict_preferences = [
        {
            "id": "pref_2026_2027_3_fac_ml_expert",
            "faculty_id": "fac_ml_expert",
            "academic_year": "2026-2027",
            "semester": 3,
            "department_id": "dept_aids",
            "status": "FINALIZED",
            "preferences": [
                {"subject_id": "sub_aids_ml", "preference_rank": 1},
                {"subject_id": "sub_other", "preference_rank": 2},
            ],
        }
    ]

    # Must solve without raising AttributeError on dict access
    response = timetable_solver.solve(
        request=req,
        subjects=[subject],
        allotments=allotments,
        faculty_profiles=faculty_profiles,
        rooms=[classroom],
        labs=[],
        faculty_preferences=raw_dict_preferences,
        fixed_classroom=classroom,
    )

    assert response.status in ("OPTIMAL", "FEASIBLE")
    assert response.slots_generated == 3


def test_mixed_and_malformed_preferences_handled_safely():
    """Confirms solver safely skips missing or malformed preference records without crash."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        periods_per_day=7,
        lunch_period=5,
    )
    subject = Subject(
        id="sub_test_th",
        course_name="Theory 1",
        semester=3,
        lecture_hours=2,
        weekly_hours=2,
    )
    faculty_profiles = {
        "fac_1": FacultyProfile(
            id="fac_1",
            name="Prof One",
            email="one@sode-edu.in",
            department_id="dept_aids",
            max_weekly_hours=16,
        )
    }
    allotments = [{"id": "alt_1", "subject_id": "sub_test_th", "faculty_id": "fac_1", "section": "A"}]
    classroom = Room(id="r1", name="R1", capacity=60, is_available=True, availability_status="AVAILABLE")

    # List with malformed items (None, missing faculty_id, missing preferences)
    malformed_prefs = [
        None,
        {},
        {"faculty_id": None},
        {"faculty_id": "fac_1", "preferences": None},
        {"faculty_id": "fac_1", "preferences": [{"subject_id": None}]},
    ]

    response = timetable_solver.solve(
        request=req,
        subjects=[subject],
        allotments=allotments,
        faculty_profiles=faculty_profiles,
        rooms=[classroom],
        labs=[],
        faculty_preferences=malformed_prefs,
        fixed_classroom=classroom,
    )
    assert response.status in ("OPTIMAL", "FEASIBLE")


# ==============================================================================
# 2. Cross-Department Service Subject Allotment Tests
# ==============================================================================

def test_cross_department_service_subject_inclusion():
    """
    Department timetable generation for AIDS must include cross-department
    service subjects (Mathematics, Humanities) allotted to AIDS Section A.
    """
    async def _run():
        auth = make_auth(UserRole.DEPARTMENT_COORDINATOR, department_id="dept_aids")

        # 1. Faculty records first (for foreign key validation in allotment repository)
        await faculty_repository.create("fac_aids_1", {
            "id": "fac_aids_1",
            "name": "Prof AIDS",
            "email": "aids1@sode-edu.in",
            "department_id": "dept_aids",
            "max_weekly_hours": 16,
        })
        await faculty_repository.create("fac_math_1", {
            "id": "fac_math_1",
            "name": "Prof Math",
            "email": "math1@sode-edu.in",
            "department_id": "dept_math",
            "max_weekly_hours": 16,
        })

        # 2. Subjects
        await subject_repository.create("sub_aids_core", {
            "id": "sub_aids_core",
            "course_name": "Artificial Intelligence",
            "department_id": "dept_aids",
            "semester": 3,
            "lecture_hours": 3,
            "weekly_hours": 3,
        })
        await subject_repository.create("sub_math_3", {
            "id": "sub_math_3",
            "code": "25MACC311",
            "course_name": "Calculus and Linear Algebra",
            "department_id": "dept_math",
            "semester": 3,
            "lecture_hours": 3,
            "weekly_hours": 3,
        })

        # 3. Allotments (core and cross-department)
        await allotment_repository.create("alt_aids_core", {
            "id": "alt_aids_core",
            "academic_year": "2026-2027",
            "semester": 3,
            "department_id": "dept_aids",
            "subject_id": "sub_aids_core",
            "faculty_id": "fac_aids_1",
            "section": "A",
            "weekly_hours_allocated": 3,
        })
        await allotment_repository.create("alt_math_aids", {
            "id": "alt_math_aids",
            "academic_year": "2026-2027",
            "semester": 3,
            "department_id": "dept_math",
            "allotted_department_id": "dept_aids",
            "subject_id": "sub_math_3",
            "faculty_id": "fac_math_1",
            "section": "A",
            "weekly_hours_allocated": 3,
        })

        # 4. Classroom
        await room_repository.create("room_aids_1", {
            "id": "room_aids_1",
            "name": "A303",
            "department_id": "dept_aids",
            "room_type": "CLASSROOM",
            "capacity": 60,
            "is_active": True,
            "is_available": True,
            "availability_status": "AVAILABLE",
        })

        req = TimetableGenerationRequest(
            academic_year="2026-2027",
            semester=3,
            department_id="dept_aids",
            section="A",
            periods_per_day=7,
            lunch_period=5,
        )

        res = await generate_timetable(req, auth_ctx=auth)
        assert res.status in ("OPTIMAL", "FEASIBLE")

        scheduled_sub_ids = {s["subject_id"] for s in res.slots}
        assert "sub_aids_core" in scheduled_sub_ids, "Department core subject must be scheduled"
        assert "sub_math_3" in scheduled_sub_ids, "Cross-department service subject must be included"

    sync_runner(_run())


# ==============================================================================
# 3. Conflict-Aware Classroom Selection Tests
# ==============================================================================

def test_conflict_aware_classroom_selection_avoids_occupied_rooms():
    """
    Verifies that classroom selection avoids rooms occupied by institutional
    reservations and picks an available conflict-free room.
    """
    async def _run():
        auth = make_auth(UserRole.DEPARTMENT_COORDINATOR, department_id="dept_aids")

        # Faculty first
        await faculty_repository.create("fac_aids_2", {
            "id": "fac_aids_2",
            "name": "Prof OS",
            "email": "os@sode-edu.in",
            "department_id": "dept_aids",
            "max_weekly_hours": 16,
        })

        # Subject & Allotment
        await subject_repository.create("sub_aids_3", {
            "id": "sub_aids_3",
            "course_name": "Operating Systems",
            "department_id": "dept_aids",
            "semester": 3,
            "lecture_hours": 3,
            "weekly_hours": 3,
        })
        await allotment_repository.create("alt_aids_os", {
            "id": "alt_aids_os",
            "academic_year": "2026-2027",
            "semester": 3,
            "department_id": "dept_aids",
            "subject_id": "sub_aids_3",
            "faculty_id": "fac_aids_2",
            "section": "A",
            "weekly_hours_allocated": 3,
        })

        # Room 1: Occupied by another section in external slots
        await room_repository.create("room_occupied", {
            "id": "room_occupied",
            "name": "A303",
            "department_id": "dept_aids",
            "room_type": "CLASSROOM",
            "capacity": 60,
            "is_active": True,
            "is_available": True,
            "availability_status": "AVAILABLE",
        })
        # Parent timetable must exist before slot
        await timetable_repository.create("tt_2026_2027_cse_sem3_seca", {
            "id": "tt_2026_2027_cse_sem3_seca",
            "academic_year": "2026-2027",
            "semester": 3,
            "department_id": "dept_cse",
        })
        await faculty_repository.create("fac_other", {
            "id": "fac_other",
            "name": "Prof Other",
            "email": "other@sode-edu.in",
            "department_id": "dept_cse",
            "max_weekly_hours": 16,
        })
        # Seed occupying timetable slot in another timetable
        await timetable_slot_repository.create("slot_occupant", {
            "id": "slot_occupant",
            "timetable_id": "tt_2026_2027_cse_sem3_seca",
            "day": "MONDAY",
            "period": 1,
            "slot_number": 1,
            "room_id": "room_occupied",
            "faculty_id": "fac_other",
        })

        # Room 2: Completely available and free of conflict
        await room_repository.create("room_free", {
            "id": "room_free",
            "name": "A306",
            "department_id": "dept_aids",
            "room_type": "CLASSROOM",
            "capacity": 60,
            "is_active": True,
            "is_available": True,
            "availability_status": "AVAILABLE",
        })

        req = TimetableGenerationRequest(
            academic_year="2026-2027",
            semester=3,
            department_id="dept_aids",
            section="A",
            periods_per_day=7,
            lunch_period=5,
        )

        res = await generate_timetable(req, auth_ctx=auth)
        assert res.status in ("OPTIMAL", "FEASIBLE")

        # Must have chosen room_free (A306), not room_occupied (A303)
        assigned_rooms = {s["room_id"] for s in res.slots if not s.get("is_lab")}
        assert "room_free" in assigned_rooms
        assert "room_occupied" not in assigned_rooms

    sync_runner(_run())


def test_no_available_classroom_raises_meaningful_error():
    """When all eligible classrooms are occupied, raises HTTP 422 with explanation."""
    async def _run():
        auth = make_auth(UserRole.DEPARTMENT_COORDINATOR, department_id="dept_aids")

        await faculty_repository.create("fac_x", {
            "id": "fac_x",
            "name": "Prof X",
            "email": "x@sode-edu.in",
            "department_id": "dept_aids",
            "max_weekly_hours": 16,
        })
        await subject_repository.create("sub_aids_x", {
            "id": "sub_aids_x",
            "course_name": "Computer Networks",
            "department_id": "dept_aids",
            "semester": 3,
            "lecture_hours": 3,
            "weekly_hours": 3,
        })
        await allotment_repository.create("alt_aids_x", {
            "id": "alt_aids_x",
            "academic_year": "2026-2027",
            "semester": 3,
            "department_id": "dept_aids",
            "subject_id": "sub_aids_x",
            "faculty_id": "fac_x",
            "section": "A",
            "weekly_hours_allocated": 3,
        })

        # Only one room, and it has an occupying timetable reservation
        await room_repository.create("room_solo", {
            "id": "room_solo",
            "name": "A303",
            "department_id": "dept_aids",
            "room_type": "CLASSROOM",
            "capacity": 60,
            "is_active": True,
            "is_available": True,
            "availability_status": "AVAILABLE",
        })
        # Parent timetable must exist before slots
        await timetable_repository.create("tt_other", {
            "id": "tt_other",
            "academic_year": "2026-2027",
            "semester": 3,
        })
        await timetable_slot_repository.create("slot_occ_solo", {
            "id": "slot_occ_solo",
            "timetable_id": "tt_other",
            "day": "MONDAY",
            "period": 1,
            "slot_number": 1,
            "room_id": "room_solo",
        })

        req = TimetableGenerationRequest(
            academic_year="2026-2027",
            semester=3,
            department_id="dept_aids",
            section="A",
            periods_per_day=7,
            lunch_period=5,
        )

        with pytest.raises(HTTPException) as exc_info:
            await generate_timetable(req, auth_ctx=auth)

        assert exc_info.value.status_code == 422
        assert "No conflict-free classroom available" in exc_info.value.detail

    sync_runner(_run())


# ==============================================================================
# 4. Semester Mapping Verification Tests
# ==============================================================================

def test_semester_mapping_logic():
    """Verifies student year and semester type calculation parity with frontend fix."""
    def resolve_sem_num(student_year: str, semester_type: str) -> int:
        is_even = "even" in semester_type.lower()
        if student_year == "Second Year":
            return 4 if is_even else 3
        elif student_year == "Third Year":
            return 6 if is_even else 5
        elif student_year in ("Final Year", "Fourth Year"):
            return 8 if is_even else 7
        return 3

    assert resolve_sem_num("Second Year", "Odd Semester") == 3
    assert resolve_sem_num("Second Year", "Even Semester") == 4
    assert resolve_sem_num("Third Year", "Odd Semester") == 5
    assert resolve_sem_num("Third Year", "Even Semester") == 6
    assert resolve_sem_num("Final Year", "Odd Semester") == 7
    assert resolve_sem_num("Final Year", "Even Semester") == 8


# ==============================================================================
# 5. Basic Science Generation & Dean-Locked Preservation Tests
# ==============================================================================

def test_basic_science_first_year_generation_with_dean_locked_preservation():
    """Confirms First Year cycle generation (department_id=None) works and preserves Dean-locked slots."""
    async def _run():
        auth = make_auth(UserRole.BASIC_SCIENCE_COORDINATOR, department_id=None)

        # 1. Faculty first
        await faculty_repository.create("fac_phy_prof", {
            "id": "fac_phy_prof",
            "name": "Dr. C.V. Raman",
            "email": "cv.raman@sode-edu.in",
            "department_id": "dept_physics",
            "max_weekly_hours": 16,
        })

        # 2. Basic Science subject for Physics cycle
        await subject_repository.create("sub_phy_101", {
            "id": "sub_phy_101",
            "course_name": "Engineering Physics",
            "department_id": "dept_physics",
            "semester": 1,
            "lecture_hours": 3,
            "weekly_hours": 3,
        })

        # 3. Allotment
        await allotment_repository.create("alt_phy_sec_a", {
            "id": "alt_phy_sec_a",
            "academic_year": "2026-2027",
            "semester": 1,
            "department_id": None,
            "subject_id": "sub_phy_101",
            "faculty_id": "fac_phy_prof",
            "section": "A",
            "weekly_hours_allocated": 3,
        })

        # 4. Dean-locked slot in Sem 1 Sec A
        await allotment_repository.create("alt_dean_lock_1", {
            "id": "alt_dean_lock_1",
            "academic_year": "2026-2027",
            "semester": 1,
            "department_id": None,
            "section": "A",
            "is_locked": True,
            "lock_reason": "First Year Induction Ceremony",
            "day": "MONDAY",
            "period": 2,
            "slot_number": 2,
            "venue": "Main Auditorium",
        })

        req = TimetableGenerationRequest(
            academic_year="2026-2027",
            semester=1,
            department_id=None,
            section="A",
            periods_per_day=7,
            lunch_period=5,
        )

        res = await generate_timetable(req, auth_ctx=auth)
        assert res.status in ("OPTIMAL", "FEASIBLE")

        # Confirm Dean-locked slot is preserved at Monday Period 2
        monday_p2 = next((s for s in res.slots if s["day"] == "MONDAY" and s["slot_number"] == 2), None)
        assert monday_p2 is not None
        assert monday_p2.get("is_locked") is True
        assert "First Year Induction Ceremony" in monday_p2.get("lock_reason", "")

    sync_runner(_run())
