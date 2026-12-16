"""
Phase 2: Comprehensive Tests for Dynamic Faculty Assignment & Intelligent CP-SAT Optimization.

Covers Tests A through J:
- Test A: Rank 1 preference selection
- Test B: Rank 2 and Rank 3 priority respecting
- Test C: Fallback assignment when allotted/preferred faculty is unavailable
- Test D: Faculty clash prevention across concurrent slots
- Test E: Workload calculation based on dynamically selected faculty
- Test F: Preference conflict resolution under workload capacity limits
- Test G: Cross-department institution-wide faculty clash prevention
- Test H: Laboratory dynamic assignment and parallel batch rotation
- Test I: Generation without preference records
- Test J: Clear diagnostic when no candidate pool exists
"""

import pytest
import asyncio
from typing import Dict, Any, List

from app.models.entities import (
    Subject,
    FacultyProfile,
    Room,
    Lab,
    DayOfWeek,
    FacultySubjectPreference,
    RankedSubjectPreference,
    PreferenceStatus,
    UserRole,
    TimetableStatus,
)
from app.schemas.entities import TimetableGenerationRequest
from app.services.solver import timetable_solver
from app.routers.timetables import generate_timetable
from app.core.dependencies import AuthContext
from tests.mock_firestore import MockFirestoreClient
from app.core.firebase import firebase_manager
from app.repositories import (
    timetable_repository,
    timetable_slot_repository,
    subject_repository,
    faculty_repository,
    room_repository,
    lab_repository,
    allotment_repository,
    subject_preference_repository,
    workload_record_repository,
)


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


def make_auth(role: UserRole, department_id: str | None = "dept_aids", uid: str = "usr_tester") -> AuthContext:
    return AuthContext(
        uid=uid,
        email=f"{uid}@sode-edu.in",
        role=role,
        department_id=department_id,
        is_active=True,
    )


@pytest.fixture(autouse=True)
def setup_mock_firestore():
    """Sets up an isolated in-memory MockFirestoreClient for each test."""
    mock_db = MockFirestoreClient()
    firebase_manager._db = mock_db
    firebase_manager._is_initialized = True
    return mock_db


# =====================================================================
# Test A: Rank 1 Preference Selection
# =====================================================================
def test_rank_1_preference_selected_over_rank_2_and_allotted():
    """Confirms a faculty member with Rank 1 preference is selected over Rank 2 and allotted without preference."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=5,
        department_id="dept_aids",
        section="A",
        periods_per_day=7,
        lunch_period=5,
    )

    sub = Subject(id="sub_ml_501", course_name="Machine Learning", department_id="dept_aids", lecture_hours=3)

    prof1 = FacultyProfile(id="fac_prof_rank1", name="Dr. Rank One", email="r1@sode-edu.in", department_id="dept_aids", max_weekly_hours=16)
    prof2 = FacultyProfile(id="fac_prof_rank2", name="Dr. Rank Two", email="r2@sode-edu.in", department_id="dept_aids", max_weekly_hours=16)
    prof3 = FacultyProfile(id="fac_prof_allotted", name="Dr. Allotted", email="alt@sode-edu.in", department_id="dept_aids", max_weekly_hours=16)

    faculty_map = {p.id: p for p in (prof1, prof2, prof3)}
    allotments = [{"subject_id": "sub_ml_501", "faculty_id": "fac_prof_allotted"}]

    prefs = [
        FacultySubjectPreference(
            id="pref_f1",
            faculty_id="fac_prof_rank1",
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=5,
            preferences=[RankedSubjectPreference(preference_rank=1, subject_id="sub_ml_501")],
        ),
        FacultySubjectPreference(
            id="pref_f2",
            faculty_id="fac_prof_rank2",
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=5,
            preferences=[RankedSubjectPreference(preference_rank=2, subject_id="sub_ml_501")],
        ),
    ]

    res = timetable_solver.solve(
        request=req,
        subjects=[sub],
        allotments=allotments,
        faculty_profiles=faculty_map,
        rooms=[Room(id="room_aids_303", name="A303", capacity=60)],
        labs=[],
        faculty_preferences=prefs,
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert res.slots_generated >= 3

    # All generated slots for sub_ml_501 must be dynamically assigned to fac_prof_rank1
    sub_slots = [s for s in res.slots if s["subject_id"] == "sub_ml_501"]
    assert len(sub_slots) == 3
    for s in sub_slots:
        assert s["faculty_id"] == "fac_prof_rank1"
        assert s["preference_rank"] == 1
        assert s["is_fallback_faculty"] is False

    # Check assignment explanations in solver diagnostics
    exps = res.diagnostics.get("assignment_explanations", [])
    assert len(exps) >= 3
    for exp in exps:
        assert exp["selected_faculty_id"] == "fac_prof_rank1"
        assert exp["preference_rank"] == 1
        assert exp["assignment_type"] == "PREFERENCE"


# =====================================================================
# Test B: Rank 2 and Rank 3 Priority
# =====================================================================
def test_rank_2_and_rank_3_preferences_respected_over_fallback():
    """Confirms lower-ranked preferences (Rank 2 and Rank 3) are chosen over generic fallback candidates."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=5,
        department_id="dept_aids",
        section="A",
        periods_per_day=7,
        lunch_period=5,
    )

    sub_cv = Subject(id="sub_cv_502", course_name="Computer Vision", department_id="dept_aids", lecture_hours=3)
    sub_nlp = Subject(id="sub_nlp_503", course_name="Natural Language Processing", department_id="dept_aids", lecture_hours=3)

    prof_r2 = FacultyProfile(id="fac_rank2", name="Prof. Rank Two", email="r2@sode-edu.in", department_id="dept_aids", max_weekly_hours=16)
    prof_r3 = FacultyProfile(id="fac_rank3", name="Prof. Rank Three", email="r3@sode-edu.in", department_id="dept_aids", max_weekly_hours=16)
    prof_fb = FacultyProfile(id="fac_fallback", name="Prof. Fallback", email="fb@sode-edu.in", department_id="dept_aids", max_weekly_hours=16)

    faculty_map = {p.id: p for p in (prof_r2, prof_r3, prof_fb)}

    prefs = [
        FacultySubjectPreference(
            id="pref_r2",
            faculty_id="fac_rank2",
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=5,
            preferences=[RankedSubjectPreference(preference_rank=2, subject_id="sub_cv_502")],
        ),
        FacultySubjectPreference(
            id="pref_r3",
            faculty_id="fac_rank3",
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=5,
            preferences=[RankedSubjectPreference(preference_rank=3, subject_id="sub_nlp_503")],
        ),
    ]

    res = timetable_solver.solve(
        request=req,
        subjects=[sub_cv, sub_nlp],
        allotments=[],
        faculty_profiles=faculty_map,
        rooms=[Room(id="room_aids_303", name="A303", capacity=60)],
        labs=[],
        faculty_preferences=prefs,
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")

    cv_slots = [s for s in res.slots if s["subject_id"] == "sub_cv_502"]
    nlp_slots = [s for s in res.slots if s["subject_id"] == "sub_nlp_503"]

    assert len(cv_slots) == 3
    assert len(nlp_slots) == 3

    # Computer Vision must be assigned to Rank 2 faculty
    for s in cv_slots:
        assert s["faculty_id"] == "fac_rank2"
        assert s["preference_rank"] == 2

    # NLP must be assigned to Rank 3 faculty
    for s in nlp_slots:
        assert s["faculty_id"] == "fac_rank3"
        assert s["preference_rank"] == 3


# =====================================================================
# Test C: Fallback Assignment when Allotted/Preferred is Unavailable
# =====================================================================
def test_fallback_selected_when_allotted_faculty_unavailable():
    """Confirms solver falls back to an available departmental candidate when allotted faculty has external clash."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=5,
        department_id="dept_aids",
        section="A",
        periods_per_day=7,
        lunch_period=5,
    )

    sub = Subject(id="sub_math_501", course_name="Advanced Mathematics", department_id="dept_math", lecture_hours=3)

    prof_allotted = FacultyProfile(id="fac_math_allotted", name="Dr. Ramanujan", email="ram@sode-edu.in", department_id="dept_math", max_weekly_hours=16)
    prof_fallback = FacultyProfile(id="fac_math_fallback", name="Dr. Aryabhata", email="arya@sode-edu.in", department_id="dept_math", max_weekly_hours=16)

    faculty_map = {prof_allotted.id: prof_allotted, prof_fallback.id: prof_fallback}
    allotments = [{"subject_id": "sub_math_501", "faculty_id": "fac_math_allotted"}]

    # Allotted faculty is completely booked across all days and periods in external departments
    days = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY"]
    busy_mask = {}
    for d in days:
        for p in range(1, 8):
            busy_mask[("fac_math_allotted", d, p)] = True

    res = timetable_solver.solve(
        request=req,
        subjects=[sub],
        allotments=allotments,
        faculty_profiles=faculty_map,
        rooms=[Room(id="room_1", name="R1", capacity=60)],
        labs=[],
        external_faculty_busy=busy_mask,
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")
    sub_slots = [s for s in res.slots if s["subject_id"] == "sub_math_501"]
    assert len(sub_slots) == 3

    # Fallback faculty must be dynamically selected since allotted faculty has clash
    for s in sub_slots:
        assert s["faculty_id"] == "fac_math_fallback"
        assert s["is_fallback_faculty"] is True

    # Explanation must report fallback assignment
    exps = res.diagnostics.get("assignment_explanations", [])
    assert any(e["is_fallback"] and e["selected_faculty_id"] == "fac_math_fallback" for e in exps)


# =====================================================================
# Test D: Faculty Clash Prevention
# =====================================================================
def test_faculty_cannot_be_double_booked_across_concurrent_sessions():
    """Confirms solver never assigns one faculty member to teach concurrent units."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        periods_per_day=7,
        lunch_period=5,
    )

    s1 = Subject(id="sub_s1", course_name="Subject One", department_id="dept_aids", lecture_hours=3)
    s2 = Subject(id="sub_s2", course_name="Subject Two", department_id="dept_aids", lecture_hours=3)

    prof = FacultyProfile(id="fac_solo", name="Prof. Solo", email="solo@sode-edu.in", department_id="dept_aids", max_weekly_hours=16)

    # Only Prof. Solo is in the pool
    res = timetable_solver.solve(
        request=req,
        subjects=[s1, s2],
        allotments=[
            {"subject_id": "sub_s1", "faculty_id": "fac_solo"},
            {"subject_id": "sub_s2", "faculty_id": "fac_solo"},
        ],
        faculty_profiles={prof.id: prof},
        rooms=[Room(id="room_1", name="R1", capacity=60)],
        labs=[],
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")

    # Verify no two slots have the same (day, slot_number)
    occupied = set()
    for s in res.slots:
        key = (s["day"], s["slot_number"])
        assert key not in occupied, f"Faculty double-booked at {key}!"
        occupied.add(key)


# =====================================================================
# Test E: Workload Calculation for Dynamically Selected Faculty
# =====================================================================
def test_dynamically_selected_faculty_workload_recalculated_and_persisted():
    """Confirms that when solver dynamically selects a faculty, post-generation workload recalculation updates their record."""
    async def _run():
        auth = make_auth(UserRole.DEPARTMENT_COORDINATOR, "dept_aids")

        # 1. Seed faculty
        await faculty_repository.create("fac_dyn_workload_1", {
            "id": "fac_dyn_workload_1",
            "name": "Dr. Dynamic Workload",
            "email": "dyn.workload@sode-edu.in",
            "department_id": "dept_aids",
            "designation": "Assistant Professor",
            "max_weekly_hours": 16,
        })

        # 2. Seed subject
        await subject_repository.create("sub_dyn_wl", {
            "id": "sub_dyn_wl",
            "course_name": "Data Analysis",
            "department_id": "dept_aids",
            "semester": 3,
            "lecture_hours": 3,
            "weekly_hours": 3,
        })

        # 3. Seed allotment with fac_dyn_workload_1
        await allotment_repository.create("alt_dyn_wl", {
            "id": "alt_dyn_wl",
            "academic_year": "2026-2027",
            "semester": 3,
            "department_id": "dept_aids",
            "subject_id": "sub_dyn_wl",
            "faculty_id": "fac_dyn_workload_1",
            "section": "A",
            "weekly_hours_allocated": 3,
        })

        # 4. Seed room
        await room_repository.create("room_dyn_wl", {
            "id": "room_dyn_wl",
            "name": "A303",
            "room_number": "A303",
            "capacity": 60,
            "department_id": "dept_aids",
            "ownership_type": "DEPARTMENT",
            "is_active": True,
            "is_available": True,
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

        # Confirm slots have fac_dyn_workload_1
        fac_slots = [s for s in res.slots if s.get("faculty_id") == "fac_dyn_workload_1"]
        assert len(fac_slots) == 3

        # Verify WorkloadRecord in Firestore for fac_dyn_workload_1
        wl_records = await workload_record_repository.list_all(filters={"faculty_id": "fac_dyn_workload_1"})
        assert len(wl_records) >= 1
        wl_record = wl_records[0]
        assert wl_record.get("teaching_workload") == 3.0
        assert wl_record.get("faculty_id") == "fac_dyn_workload_1"

    sync_runner(_run())


# =====================================================================
# Test F: Preference Conflicts under Workload Limits
# =====================================================================
def test_preference_conflict_resolves_when_workload_capacity_exceeded():
    """Confirms that when a faculty member prefers two subjects but has capacity for only one, solver assigns alternative."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        periods_per_day=7,
        lunch_period=5,
    )

    s1 = Subject(id="sub_course_1", course_name="Course One", department_id="dept_aids", lecture_hours=3)
    s2 = Subject(id="sub_course_2", course_name="Course Two", department_id="dept_aids", lecture_hours=3)

    # Prof. Busy has maximum teaching capacity of 4 hours
    prof_busy = FacultyProfile(id="fac_cap_busy", name="Prof. Limited", email="busy@sode-edu.in", department_id="dept_aids", max_weekly_hours=4)
    # Alternative faculty available
    prof_alt = FacultyProfile(id="fac_cap_alt", name="Prof. Alternative", email="alt@sode-edu.in", department_id="dept_aids", max_weekly_hours=16)

    faculty_map = {prof_busy.id: prof_busy, prof_alt.id: prof_alt}

    # Prof. Busy submitted Rank 1 for Course 1 and Rank 2 for Course 2
    prefs = [
        FacultySubjectPreference(
            id="pref_busy",
            faculty_id="fac_cap_busy",
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=3,
            preferences=[
                RankedSubjectPreference(preference_rank=1, subject_id="sub_course_1"),
                RankedSubjectPreference(preference_rank=2, subject_id="sub_course_2"),
            ],
        )
    ]

    res = timetable_solver.solve(
        request=req,
        subjects=[s1, s2],
        allotments=[],
        faculty_profiles=faculty_map,
        rooms=[Room(id="room_1", name="R1", capacity=60)],
        labs=[],
        faculty_preferences=prefs,
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")

    busy_slots = [s for s in res.slots if s["faculty_id"] == "fac_cap_busy"]
    alt_slots = [s for s in res.slots if s["faculty_id"] == "fac_cap_alt"]

    # Since Course 1 is 3 hrs and Course 2 is 3 hrs (total 6 > 4), Prof. Busy can only be assigned to one course (3 hrs)
    assert len(busy_slots) == 3
    assert len(alt_slots) == 3


# =====================================================================
# Test G: Cross-Department Institution-Wide Faculty Clash Prevention
# =====================================================================
def test_cross_department_external_faculty_clash_prevented():
    """Confirms solver respects external timetable occupancy and never schedules faculty at occupied periods."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        periods_per_day=7,
        lunch_period=5,
    )

    sub = Subject(id="sub_eng_math", course_name="Mathematics III", department_id="dept_math", lecture_hours=3)
    prof = FacultyProfile(id="fac_math_shared", name="Prof. Shared Math", email="math@sode-edu.in", department_id="dept_math", max_weekly_hours=16)

    # Shared faculty is busy on Monday periods 1, 2, 3 in CSE department
    ext_busy = {
        ("fac_math_shared", "MONDAY", 1): True,
        ("fac_math_shared", "MONDAY", 2): True,
        ("fac_math_shared", "MONDAY", 3): True,
    }

    res = timetable_solver.solve(
        request=req,
        subjects=[sub],
        allotments=[{"subject_id": "sub_eng_math", "faculty_id": "fac_math_shared"}],
        faculty_profiles={prof.id: prof},
        rooms=[Room(id="room_1", name="R1", capacity=60)],
        labs=[],
        external_faculty_busy=ext_busy,
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")

    for s in res.slots:
        if s["faculty_id"] == "fac_math_shared":
            assert not (s["day"] == "MONDAY" and s["slot_number"] in (1, 2, 3)), (
                f"Clash: Scheduled on Monday Period {s['slot_number']} which is externally occupied!"
            )


# =====================================================================
# Test H: Laboratory Dynamic Assignment and Batch Rotation
# =====================================================================
def test_laboratory_dynamic_assignment_parallel_batches():
    """Confirms dynamic faculty assignment works for parallel practical laboratory sessions without collisions."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        student_count=60,
        batch_count=2,
        periods_per_day=7,
        lunch_period=5,
    )

    lab1 = Subject(id="lab_ds_301", course_name="Data Structures Lab", department_id="dept_aids", is_lab=True, practical_hours=2)
    lab2 = Subject(id="lab_dbms_302", course_name="DBMS Lab", department_id="dept_aids", is_lab=True, practical_hours=2)

    p1 = FacultyProfile(id="fac_lab_1", name="Dr. Lab Lead 1", email="l1@sode-edu.in", department_id="dept_aids", max_weekly_hours=16)
    p2 = FacultyProfile(id="fac_lab_2", name="Dr. Lab Lead 2", email="l2@sode-edu.in", department_id="dept_aids", max_weekly_hours=16)

    faculty_map = {p1.id: p1, p2.id: p2}

    l1 = Lab(id="lab_facility_1", name="Advanced Computing Lab", capacity=35, is_available=True, availability_status="AVAILABLE")
    l2 = Lab(id="lab_facility_2", name="Database Systems Lab", capacity=35, is_available=True, availability_status="AVAILABLE")

    res = timetable_solver.solve(
        request=req,
        subjects=[lab1, lab2],
        allotments=[
            {"subject_id": "lab_ds_301", "faculty_id": "fac_lab_1"},
            {"subject_id": "lab_dbms_302", "faculty_id": "fac_lab_2"},
        ],
        faculty_profiles=faculty_map,
        rooms=[Room(id="room_1", name="R1", capacity=60)],
        labs=[l1, l2],
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")

    # In parallel rotation, B1 attends Lab 1 while B2 attends Lab 2
    # Verify neither faculty member is double booked in the same period
    occupied_by_faculty = set()
    for s in res.slots:
        if s.get("is_lab"):
            f_key = (s["faculty_id"], s["day"], s["slot_number"])
            assert f_key not in occupied_by_faculty, f"Lab faculty collision at {f_key}!"
            occupied_by_faculty.add(f_key)


# =====================================================================
# Test I: Generation without Preference Records
# =====================================================================
def test_generation_without_preferences_assigns_allotted_or_fallback():
    """Confirms timetable generation succeeds cleanly when no finalized preferences exist."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        periods_per_day=7,
        lunch_period=5,
    )

    sub = Subject(id="sub_plain", course_name="Basic Electronics", department_id="dept_aids", lecture_hours=3)
    prof = FacultyProfile(id="fac_plain", name="Prof. Plain", email="plain@sode-edu.in", department_id="dept_aids", max_weekly_hours=16)

    res = timetable_solver.solve(
        request=req,
        subjects=[sub],
        allotments=[{"subject_id": "sub_plain", "faculty_id": "fac_plain"}],
        faculty_profiles={prof.id: prof},
        rooms=[Room(id="room_1", name="R1", capacity=60)],
        labs=[],
        faculty_preferences=None,
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert len(res.slots) == 3
    for s in res.slots:
        assert s["faculty_id"] == "fac_plain"


# =====================================================================
# Test J: Meaningful Diagnostic When No Candidate Pool Exists
# =====================================================================
def test_no_candidate_faculty_pool_is_reported_as_unscheduled():
    """A missing candidate is retained as an explicit incomplete scheduling unit."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        periods_per_day=7,
        lunch_period=5,
    )

    # Subject in dept_ece, but no faculty exists at all
    sub = Subject(id="sub_orphan", course_name="Orphaned Signals Course", department_id="dept_ece", lecture_hours=3)

    res = timetable_solver.solve(
        request=req,
        subjects=[sub],
        allotments=[],
        faculty_profiles={},
        rooms=[Room(id="room_1", name="R1", capacity=60)],
        labs=[],
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert res.is_complete is False
    assert res.slots == []
    assert res.unscheduled_session_count > 0
    assert all(
        "No eligible faculty candidate" in session["reason"]
        for session in res.unscheduled_sessions
    )
    assert all(session["subject_id"] == "sub_orphan" for session in res.unscheduled_sessions)
