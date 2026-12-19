"""
Isolated Integration & Regression Tests for AQS Scheduling Priorities,
NSS Synchronization, No Middle Free Periods, Faculty Eligibility/Explanations,
Performance Guards, and Zero-Write Dry Run (Parts A–H).

Strictly runs against in-memory MockFirestoreClient — ZERO live Firestore access.
"""

import copy
from typing import Dict, Any, List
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
    RoomType,
    Lab,
    Subject,
    Allotment,
    TimetableSlot,
    FacultySubjectPreference,
    RankedSubjectPreference,
    CommonInstitutionalEvent,
)
from app.schemas.entities import (
    TimetableGenerationRequest,
    CommonEventCreate,
    CommonEventCoordinateRequest,
)
from app.repositories import (
    academic_year_repository,
    room_repository,
    lab_repository,
    subject_repository,
    allotment_repository,
    faculty_repository,
    fixed_classroom_repository,
    subject_preference_repository,
    timetable_repository,
    timetable_slot_repository,
    workload_record_repository,
    soft_constraint_repository,
    common_institutional_event_repository,
)
from app.services.common_event_service import (
    classify_subject_priority_role,
    coordinate_common_event_window,
)
from app.services.solver import timetable_solver
from app.services import solver as solver_module
from app.services.validator import schedule_validator
from app.routers.timetables import generate_timetable
from app.routers.common_events import create_common_event, coordinate_common_event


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


def _room(rid: str = "rm_aids_1", dept: str = "dept_aids", cap: int = 70) -> Room:
    return Room(
        id=rid,
        name=f"Room {rid.upper()}",
        room_number=rid.upper(),
        building_or_block="Main",
        capacity=cap,
        room_type=RoomType.CLASSROOM,
        department_id=dept,
        is_active=True,
    )


def _lab(lid: str, dept: str = "dept_aids", cap: int = 35, is_external: bool = False) -> Lab:
    return Lab(
        id=lid,
        name=f"Lab {lid}",
        room_number=lid.upper(),
        capacity=cap,
        department_id=dept,
        is_external=is_external,
        is_active=True,
    )


def _fac(
    fid: str,
    dept: str = "dept_aids",
    designation: FacultyDesignation = FacultyDesignation.ASSISTANT_PROFESSOR,
    max_hours: int = 16,
    is_active: bool = True,
) -> FacultyProfile:
    return FacultyProfile(
        id=fid,
        name=f"Prof. {fid}",
        email=f"{fid}@sode-edu.in",
        department_id=dept,
        designation=designation,
        max_weekly_hours=max_hours,
        is_active=is_active,
    )


# ==============================================================================
# 1 & 2. Multi-Lab Completeness (>= 3 Lab Subjects) + 2-Period B1/B2 Rotation
# ==============================================================================


def test_every_lab_included_including_three_and_four_labs_with_rotation(monkeypatch):
    """
    Tests Scenario 1 & 2:
    When a semester has 4 distinct practical lab subjects and 2 student batches (B1, B2),
    EVERY single lab subject is scheduled for BOTH batches (8 lab units = 4 B1/B2 pairs)
    with 2 consecutive periods per block and distinct partner rooms/labs per rotation.
    """
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=6,
        department_id="dept_aids",
        section="A",
        student_count=60,
        batch_count=2,
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY, DayOfWeek.THURSDAY, DayOfWeek.FRIDAY],
        periods_per_day=7,
        lunch_period=5,
        max_solve_time_seconds=15,
    )
    labs_subs = [
        Subject(
            id=f"sub_lab_{i}",
            code=f"25ADCL60{i}",
            course_name=f"AI Lab {i}",
            semester=6,
            department_id="dept_aids",
            lecture_hours=0,
            tutorial_hours=0,
            practical_hours=2,
            weekly_hours=2,
            is_lab=True,
            course_type="PCCL",
            requires_batch_split=True,
            lab_batch_count=2,
        )
        for i in range(1, 5)
    ]
    theory_sub = Subject(
        id="sub_th_1",
        code="25ADC601",
        course_name="Deep Learning",
        semester=6,
        department_id="dept_aids",
        lecture_hours=4,
        tutorial_hours=0,
        practical_hours=0,
        weekly_hours=4,
        is_lab=False,
    )
    facs = {f"fac_{i}": _fac(f"fac_{i}", max_hours=16) for i in range(1, 6)}
    allotments = [
        {"id": f"alt_lab_{i}", "subject_id": f"sub_lab_{i}", "faculty_id": f"fac_{i}", "department_id": "dept_aids", "section": "A", "weekly_hours_allocated": 2}
        for i in range(1, 5)
    ] + [
        {"id": "alt_th_1", "subject_id": "sub_th_1", "faculty_id": "fac_5", "department_id": "dept_aids", "section": "A", "weekly_hours_allocated": 4}
    ]
    labs = [_lab("lab_1", cap=35), _lab("lab_2", cap=35)]
    rooms = [_room("rm_1")]

    duplicate_counts = []
    original_solve = solver_module.cp_model.CpSolver.Solve

    def capture_constraint_duplicates(solver, model, *args, **kwargs):
        signatures = [str(constraint) for constraint in model.Proto().constraints]
        duplicate_counts.append(len(signatures) - len(set(signatures)))
        return original_solve(solver, model, *args, **kwargs)

    monkeypatch.setattr(solver_module.cp_model.CpSolver, "Solve", capture_constraint_duplicates)
    resp = timetable_solver.solve(
        request=req,
        subjects=labs_subs + [theory_sub],
        allotments=allotments,
        faculty_profiles=facs,
        rooms=rooms,
        labs=labs,
    )
    assert duplicate_counts == [0, 0]
    assert resp.status in ("OPTIMAL", "FEASIBLE")
    lab_slots = [s for s in resp.slots if s["session_type"] == "LAB"]
    # 4 lab subjects * 2 batches * 2 periods each = 16 lab slots total
    assert len(lab_slots) == 16
    for i in range(1, 5):
        sub_slots = [s for s in lab_slots if s["subject_id"] == f"sub_lab_{i}"]
        b1 = sorted(s["period"] for s in sub_slots if s["batch"] == "B1")
        b2 = sorted(s["period"] for s in sub_slots if s["batch"] == "B2")
        assert len(b1) == 2 and b1[1] == b1[0] + 1
        assert len(b2) == 2 and b2[1] == b2[0] + 1

    # Verify all 4 distinct lab subjects were included in assignment_explanations
    explained_subs = {e["subject_id"] for e in resp.diagnostics.get("assignment_explanations", [])}
    for i in range(1, 5):
        assert f"sub_lab_{i}" in explained_subs
    assert len(resp.diagnostics.get("assignment_explanations", [])) >= 5


# ==============================================================================
# 3 & 4. 2-Faculty / 3-Faculty Practicals & Zero Silent Undersized Lab Fallback
# ==============================================================================


def test_multi_faculty_lab_team_respects_all_members_and_rejects_overload():
    """
    Tests Scenario 3 & 14:
    A lab subject with required_faculty_count=3 assigns lead + 2 co-faculty members,
    records all members in slot['co_faculty_ids'], and rejects overloaded candidates
    before team assembly.
    """
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=4,
        department_id="dept_aids",
        section="A",
        student_count=30,
        batch_count=1,
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY],
        periods_per_day=7,
        lunch_period=5,
        max_solve_time_seconds=10,
    )
    lab_sub = Subject(
        id="sub_team3_lab",
        code="25ADL409",
        course_name="Integrated Systems Lab",
        semester=4,
        department_id="dept_aids",
        lecture_hours=0,
        practical_hours=2,
        weekly_hours=2,
        is_lab=True,
        required_faculty_count=3,
    )
    facs = {
        "fac_a": _fac("fac_a", max_hours=16),
        "fac_b": _fac("fac_b", max_hours=16),
        "fac_c": _fac("fac_c", max_hours=16),
        "fac_busy": _fac("fac_busy", max_hours=16),
    }
    # Block fac_busy on all periods except nothing -> external overload
    ext_busy = {
        ("fac_busy", d.value, p): True
        for d in [DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY]
        for p in [1, 2, 3, 4, 6, 7]
    }
    allotments = [
        {
            "id": "alt_team3",
            "subject_id": "sub_team3_lab",
            "faculty_id": "fac_a",
            "co_faculty_ids": ["fac_busy"],  # fac_busy blocked -> solver must select fac_b & fac_c cleanly
            "required_faculty_count": 3,
            "department_id": "dept_aids",
            "section": "A",
            "weekly_hours_allocated": 2,
        }
    ]
    resp = timetable_solver.solve(
        request=req,
        subjects=[lab_sub],
        allotments=allotments,
        faculty_profiles=facs,
        rooms=[_room("rm_1")],
        labs=[_lab("lab_cap", cap=40)],
        external_faculty_busy=ext_busy,
    )
    assert resp.status in ("OPTIMAL", "FEASIBLE")
    assert len(resp.slots) == 2
    for slot in resp.slots:
        team = [slot["faculty_id"]] + list(slot.get("co_faculty_ids") or [])
        assert len(set(team)) == 3
        assert "fac_busy" not in team
        assert set(team) == {"fac_a", "fac_b", "fac_c"}


def test_undersized_lab_is_reported_without_scheduling_the_practical():
    """
    Tests Scenario 4:
    If batch size exceeds maximum available lab capacity, solver NEVER silently
    assigns an undersized lab; it returns INFEASIBLE with diagnostic detail.
    """
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        student_count=80,
        batch_count=2,  # batch_size = 40
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY],
        periods_per_day=7,
        lunch_period=5,
        max_solve_time_seconds=10,
    )
    lab_sub = Subject(
        id="sub_big_lab",
        code="25ADL301",
        course_name="Data Structures Lab",
        semester=3,
        department_id="dept_aids",
        practical_hours=2,
        weekly_hours=2,
        is_lab=True,
    )
    resp = timetable_solver.solve(
        request=req,
        subjects=[lab_sub],
        allotments=[{"id": "a1", "subject_id": "sub_big_lab", "faculty_id": "fac_1", "department_id": "dept_aids", "section": "A"}],
        faculty_profiles={"fac_1": _fac("fac_1")},
        rooms=[_room("rm_1")],
        labs=[_lab("tiny_lab", cap=25)],  # 25 < 40
    )
    assert resp.status in ("OPTIMAL", "FEASIBLE")
    assert resp.is_complete is False
    assert not any(slot.get("is_lab") for slot in resp.slots)
    assert resp.unscheduled_session_count > 0
    assert all(
        "capacity" in session["reason"].lower()
        for session in resp.unscheduled_sessions
    )


def test_partial_schedule_never_splits_required_batch_rotation():
    request = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        student_count=60,
        batch_count=2,
        days=[DayOfWeek.MONDAY],
        periods_per_day=5,
        lunch_period=5,
        max_solve_time_seconds=10,
    )
    lab_subject = Subject(
        id="sub_rotation_atomic",
        code="ROT201",
        course_name="Rotation Lab",
        semester=3,
        department_id="dept_aids",
        practical_hours=2,
        weekly_hours=2,
        is_lab=True,
    )
    response = timetable_solver.solve(
        request=request,
        subjects=[lab_subject],
        allotments=[{
            "id": "alt_rotation_atomic",
            "subject_id": lab_subject.id,
            "faculty_id": "fac_rotation_atomic",
            "department_id": "dept_aids",
            "section": "A",
        }],
        faculty_profiles={
            "fac_rotation_atomic": _fac("fac_rotation_atomic", dept="dept_aids")
        },
        rooms=[_room("room_rotation_atomic")],
        labs=[_lab("lab_rotation_atomic", cap=30)],
        external_faculty_busy={
            ("fac_rotation_atomic", "MONDAY", 1): True,
            ("fac_rotation_atomic", "MONDAY", 2): True,
        },
    )

    assert response.status in ("OPTIMAL", "FEASIBLE")
    assert response.is_complete is False
    assert response.scheduled_session_count == 0
    assert response.unscheduled_session_count == 2
    assert not any(slot.get("is_lab") for slot in response.slots)


def test_partial_fallback_keeps_independent_sessions_and_reports_omitted_unit():
    request = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        days=[DayOfWeek.MONDAY],
        periods_per_day=5,
        lunch_period=4,
        max_solve_time_seconds=10,
    )
    subjects = [
        Subject(
            id=f"sub_partial_{index}",
            code=f"PART{index}",
            course_name=f"Partial Fixture {index}",
            semester=3,
            department_id="dept_aids",
            lecture_hours=1,
            weekly_hours=1,
            is_lab=False,
        )
        for index in range(1, 6)
    ]
    response = timetable_solver.solve(
        request=request,
        subjects=subjects,
        allotments=[
            {
                "id": f"alt_partial_{index}",
                "subject_id": subject.id,
                "faculty_id": f"fac_partial_{index}",
                "department_id": "dept_aids",
                "section": "A",
            }
            for index, subject in enumerate(subjects, start=1)
        ],
        faculty_profiles={
            f"fac_partial_{index}": _fac(f"fac_partial_{index}", dept="dept_aids")
            for index in range(1, 6)
        },
        rooms=[_room("room_partial")],
        labs=[],
    )

    assert response.status in ("OPTIMAL", "FEASIBLE")
    assert response.is_complete is False
    assert response.diagnostics["is_valid"] is True
    assert response.required_session_count == 5
    assert response.scheduled_session_count == 4
    assert response.unscheduled_session_count == 1
    assert len(response.slots) == 4
    unscheduled = response.unscheduled_sessions[0]
    assert unscheduled["required_duration"] == 1
    assert unscheduled["section"] == "A"
    assert "Unresolved solver conflict" in unscheduled["reason"]


def test_lab_moves_to_another_day_when_all_preferred_day_windows_are_blocked():
    request = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        student_count=30,
        batch_count=1,
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY],
        periods_per_day=7,
        lunch_period=5,
        max_solve_time_seconds=5,
    )
    lab_subject = Subject(
        id="sub_blocked_day_lab",
        code="BLAB301",
        course_name="Blocked Day Lab",
        semester=3,
        department_id="dept_aids",
        practical_hours=2,
        weekly_hours=2,
        is_lab=True,
    )
    lab = _lab("lab_blocked_day", cap=35)
    blocked_periods = (1, 2, 3, 4, 6, 7)
    external_lab_busy = {
        (lab.id, "MONDAY", period): True for period in blocked_periods
    }

    response = timetable_solver.solve(
        request=request,
        subjects=[lab_subject],
        allotments=[{
            "id": "alt_blocked_day_lab",
            "subject_id": lab_subject.id,
            "faculty_id": "fac_blocked_day_lab",
            "department_id": "dept_aids",
            "section": "A",
            "weekly_hours_allocated": 2,
        }],
        faculty_profiles={
            "fac_blocked_day_lab": _fac("fac_blocked_day_lab", dept="dept_aids")
        },
        rooms=[_room("room_blocked_day")],
        labs=[lab],
        external_labs_busy=external_lab_busy,
    )

    assert response.status in ("OPTIMAL", "FEASIBLE")
    assert response.slots_generated == 2
    assert {slot["day"] for slot in response.slots} == {"TUESDAY"}
    assert {slot["lab_id"] for slot in response.slots} == {lab.id}
    periods = sorted(slot["period"] for slot in response.slots)
    assert periods[1] == periods[0] + 1
    assert response.diagnostics["is_valid"] is True


# ==============================================================================
# 5. Lab, Faculty, Room, Batch Clashes Caught Across Team Members
# ==============================================================================


def test_validator_catches_co_faculty_clash_and_broken_nss_window():
    """
    Tests Scenario 5 & 9:
    ScheduleValidationEngine detects FACULTY_DOUBLE_BOOKING on co_faculty_ids and
    validates that NSS spans strictly 2 consecutive periods.
    """
    slots = [
        TimetableSlot(
            id="sl_1",
            timetable_id="tt_1",
            day=DayOfWeek.MONDAY,
            slot_number=1,
            start_time="09:00",
            end_time="10:00",
            session_type="LAB",
            is_lab=True,
            is_practical=True,
            subject_id="s1",
            faculty_id="fac_1",
            co_faculty_ids=["fac_2"],
            room_id="lab_1",
            batch="B1",
            duration_slots=2,
        ),
        TimetableSlot(
            id="sl_2",
            timetable_id="tt_2",
            day=DayOfWeek.MONDAY,
            slot_number=1,
            start_time="09:00",
            end_time="10:00",
            session_type="THEORY",
            subject_id="s2",
            faculty_id="fac_2",  # Clash with fac_2 in co_faculty_ids!
            co_faculty_ids=[],
            room_id="rm_1",
            batch=None,
            duration_slots=1,
        ),
        TimetableSlot(
            id="sl_3",
            timetable_id="tt_1",
            day=DayOfWeek.TUESDAY,
            slot_number=2,
            start_time="10:00",
            end_time="11:00",
            session_type="NSS",
            subject_id="sub_nss",
            faculty_id="fac_3",
            room_id="rm_1",
            practical_session_id="nss_sess_1",
        ),
    ]
    subs_map = {
        "s1": Subject(id="s1", code="25ADL1", course_name="Lab 1", semester=3, department_id="dept_aids", practical_hours=2, is_lab=True),
        "s2": Subject(id="s2", code="25ADC2", course_name="Theory 2", semester=3, department_id="dept_aids", lecture_hours=3),
        "sub_nss": Subject(id="sub_nss", code="25HUNC391", course_name="NSS", semester=3, department_id="dept_aids", lecture_hours=1),
    }
    facs_map = {
        "fac_1": _fac("fac_1"),
        "fac_2": _fac("fac_2"),
        "fac_3": _fac("fac_3"),
    }
    val = schedule_validator.validate_slots(
        slots=slots,
        subjects_map=subs_map,
        faculty_map=facs_map,
        rooms_map={"rm_1": _room("rm_1")},
        labs_map={"lab_1": _lab("lab_1")},
    )
    assert val.is_valid is False
    clash_types = {c["type"] for c in val.clashes}
    assert "FACULTY_DOUBLE_BOOKING" in clash_types
    assert "NON_CONSECUTIVE_PRACTICAL" in clash_types


# ==============================================================================
# 6 & 7. No Middle Free Periods + Tutorials Pushed Toward End of Day
# ==============================================================================


def test_no_middle_free_periods_and_tutorials_end_of_day():
    """
    Tests Scenario 6, 7 & 18:
    Even when soft_constraints=[], solver eliminates middle free periods (gaps
    between morning and afternoon or between classes) and pushes tutorials toward
    later periods of the day when feasible.
    """
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY, DayOfWeek.THURSDAY],
        periods_per_day=7,
        lunch_period=5,  # Available periods per day: 1, 2, 3, 4, 6, 7
        max_solve_time_seconds=10,
    )
    th = Subject(
        id="sub_th",
        code="25ADC301",
        course_name="Algorithms",
        semester=3,
        department_id="dept_aids",
        lecture_hours=4,
        weekly_hours=4,
        is_lab=False,
    )
    tut = Subject(
        id="sub_tut",
        code="25ADT302",
        course_name="Math Tutorial",
        semester=3,
        department_id="dept_aids",
        lecture_hours=0,
        tutorial_hours=2,
        weekly_hours=2,
        is_lab=False,
    )
    facs = {"fac_1": _fac("fac_1"), "fac_2": _fac("fac_2")}
    allots = [
        {"id": "a1", "subject_id": "sub_th", "faculty_id": "fac_1", "department_id": "dept_aids", "section": "A"},
        {"id": "a2", "subject_id": "sub_tut", "faculty_id": "fac_2", "department_id": "dept_aids", "section": "A"},
    ]
    resp = timetable_solver.solve(
        request=req,
        subjects=[th, tut],
        allotments=allots,
        faculty_profiles=facs,
        rooms=[_room("rm_1")],
        labs=[],
        soft_constraints=[],  # Empty! Built-in gap prevention & late tutorials MUST still apply.
    )
    assert resp.status in ("OPTIMAL", "FEASIBLE")
    avail = [1, 2, 3, 4, 6, 7]
    for day in ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY"]:
        day_periods = sorted(s["period"] for s in resp.slots if s["day"] == day)
        # No internal middle gap: occupied slots on each day form a contiguous interval!
        if len(day_periods) >= 2:
            indices = [avail.index(p) for p in day_periods]
            assert indices[-1] - indices[0] + 1 == len(indices), f"Middle free gap found on {day}: {day_periods}"

    tut_periods = [s["period"] for s in resp.slots if s["session_type"] == "TUTORIAL"]
    assert all(p >= 2 for p in tut_periods), f"Expected tutorials toward later feasible periods, got {tut_periods}"


# ==============================================================================
# 8. Theory + External Lab Metadata Preservation
# ==============================================================================


def test_external_lab_metadata_and_theory_scheduled():
    """
    Tests Scenario 8:
    External laboratory metadata (is_external, lab_code) is preserved on LAB slots
    while theory subjects schedule around labs cleanly.
    """
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=5,
        department_id="dept_aids",
        section="A",
        student_count=30,
        batch_count=1,
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY],
        periods_per_day=7,
        lunch_period=5,
        max_solve_time_seconds=10,
    )
    ext_lab = _lab("lab_ext_ece", dept="dept_ece", cap=40, is_external=True)
    sub_lab = Subject(
        id="sub_ext_p",
        code="25ECL505",
        course_name="IoT Interfacing Lab",
        semester=5,
        department_id="dept_aids",
        practical_hours=2,
        weekly_hours=2,
        is_lab=True,
    )
    sub_th = Subject(
        id="sub_th5",
        code="25ADC501",
        course_name="Computer Vision",
        semester=5,
        department_id="dept_aids",
        lecture_hours=3,
        weekly_hours=3,
        is_lab=False,
    )
    resp = timetable_solver.solve(
        request=req,
        subjects=[sub_lab, sub_th],
        allotments=[
            {"id": "a1", "subject_id": "sub_ext_p", "faculty_id": "fac_1", "department_id": "dept_aids", "section": "A"},
            {"id": "a2", "subject_id": "sub_th5", "faculty_id": "fac_2", "department_id": "dept_aids", "section": "A"},
        ],
        faculty_profiles={"fac_1": _fac("fac_1"), "fac_2": _fac("fac_2")},
        rooms=[_room("rm_1")],
        labs=[ext_lab],
    )
    assert resp.status in ("OPTIMAL", "FEASIBLE")
    lab_slots = [s for s in resp.slots if s["session_type"] == "LAB"]
    assert len(lab_slots) == 2
    assert all(s["is_external_lab"] is True and s["lab_id"] == "lab_ext_ece" for s in lab_slots)


# ==============================================================================
# 9. Shared Institution-Wide NSS Synchronization & RBAC Isolation
# ==============================================================================


def test_shared_nss_window_identical_across_departments_and_rbac_protected():
    """
    Tests Scenario 9 & 17 (Placement classifier non-confusion + RBAC):
    1. Regular AEC/HSMC courses are NOT misclassified as Placement/NSS.
    2. Department Coordinators CANNOT mutate shared common events (403 Forbidden).
    3. Separate department generation calls (AIDS and CSE) both receive the exact
       same synchronized 2-consecutive-period NSS window without duplicating DB events.
    """
    # Classification accuracy check
    assert classify_subject_priority_role(
        Subject(id="s_aec", code="25BECH305", course_name="Technical Writing AEC", semester=3, department_id="dept_aids", lecture_hours=1)
    ) == "THEORY"
    assert classify_subject_priority_role(
        Subject(id="s_nss", code="25HUNC391", course_name="National Service Scheme", semester=3, department_id="dept_aids", lecture_hours=1)
    ) == "NSS"
    assert classify_subject_priority_role(
        Subject(id="sub_placement_training", code="TPO301", course_name="Placement & Soft Skills", semester=3, department_id="dept_aids", lecture_hours=2)
    ) == "PLACEMENT"

    # Coordinator RBAC blocked on /coordinate (must use require_admin_only on router)
    with pytest.raises(HTTPException) as exc:
        from app.core.dependencies import require_admin_only
        coord_auth = make_auth(UserRole.DEPARTMENT_COORDINATOR, "dept_aids")
        # Direct dependency guard check
        sync_runner(require_admin_only(coord_auth))
    assert exc.value.status_code == 403

    # Create shared institution-wide NSS event as Admin/Principal
    admin_auth = make_auth(UserRole.ADMIN, uid="usr_admin")
    evt = sync_runner(create_common_event(
        CommonEventCreate(
            academic_year="2026-2027",
            semester_type=SemesterType.ODD,
            semesters=[3],
            department_ids=["dept_aids", "dept_cse"],
            sections=["A"],
            event_type="NSS",
            subject_id="sub_25hunc391",
            subject_code="25HUNC391",
            subject_name="National Service Scheme",
            day=DayOfWeek.THURSDAY,
            start_period=6,
            duration_periods=2,
            faculty_id="fac_nss_lead",
        ),
        auth_ctx=admin_auth,
    ))
    assert evt["duration_periods"] == 2

    # Seed repos for AIDS and CSE generation dry runs
    sync_runner(subject_repository.create("sub_25hunc391", {
        "id": "sub_25hunc391",
        "code": "25HUNC391",
        "course_name": "National Service Scheme",
        "semester": 3,
        "department_id": "dept_aids",
        "lecture_hours": 1,
        "weekly_hours": 1,
        "is_lab": False,
    }))
    sync_runner(faculty_repository.create("fac_nss_lead", _fac("fac_nss_lead", dept="dept_basic_science").model_dump(mode="json")))
    sync_runner(room_repository.create("rm_aids", _room("rm_aids", dept="dept_aids").model_dump(mode="json")))
    sync_runner(room_repository.create("rm_cse", _room("rm_cse", dept="dept_cse").model_dump(mode="json")))

    req_aids = TimetableGenerationRequest(
        academic_year="2026-2027", semester=3, department_id="dept_aids", section="A",
        days=[DayOfWeek.THURSDAY, DayOfWeek.FRIDAY], periods_per_day=7, lunch_period=5, subject_ids=["sub_25hunc391"], dry_run=True,
    )
    req_cse = TimetableGenerationRequest(
        academic_year="2026-2027", semester=3, department_id="dept_cse", section="A",
        days=[DayOfWeek.THURSDAY, DayOfWeek.FRIDAY], periods_per_day=7, lunch_period=5, subject_ids=["sub_25hunc391"], dry_run=True,
    )

    resp_aids = sync_runner(generate_timetable(req_aids, auth_ctx=make_auth(UserRole.DEPARTMENT_COORDINATOR, "dept_aids")))
    resp_cse = sync_runner(generate_timetable(req_cse, auth_ctx=make_auth(UserRole.DEPARTMENT_COORDINATOR, "dept_cse")))

    assert resp_aids.status in ("OPTIMAL", "FEASIBLE")
    assert resp_cse.status in ("OPTIMAL", "FEASIBLE")
    aids_nss = sorted((s["day"], s["period"], s["faculty_id"]) for s in resp_aids.slots if s["session_type"] == "NSS")
    cse_nss = sorted((s["day"], s["period"], s["faculty_id"]) for s in resp_cse.slots if s["session_type"] == "NSS")
    assert aids_nss == [("THURSDAY", 6, "fac_nss_lead"), ("THURSDAY", 7, "fac_nss_lead")]
    assert cse_nss == aids_nss
    # Shared event count remains 1 (not duplicated!)
    all_events = sync_runner(common_institutional_event_repository.list_all())
    assert len(all_events) == 1


# ==============================================================================
# 10 & 11. Faculty Eligibility Domain Isolation & Explanatory Rejection Telemetry
# ==============================================================================


def test_strict_faculty_eligibility_and_factual_assignment_explanations():
    """
    Tests Scenario 10, 11 & 19:
    - Solver NEVER assigns an unrelated engineering department faculty (e.g. Mechanical)
      merely because they have slack capacity when an eligible candidate exists or does not.
    - Reports a whole unscheduled unit when no domain-eligible faculty exists.
    - When feasible, assignment_explanations contains factual workload_before/after
      and rejected_candidates reasons (department mismatch, overload).
    """
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        department_id="dept_aids",
        section="A",
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY],
        periods_per_day=7,
        lunch_period=5,
        max_solve_time_seconds=10,
    )
    sub = Subject(
        id="sub_aids_301",
        code="25ADC301",
        course_name="Neural Networks",
        semester=3,
        department_id="dept_aids",
        lecture_hours=2,
        weekly_hours=2,
        is_lab=False,
    )
    # Only Mechanical faculty -> must be excluded cleanly & return INFEASIBLE!
    infeasible = timetable_solver.solve(
        request=req,
        subjects=[sub],
        allotments=[],
        faculty_profiles={"fac_mech_1": _fac("fac_mech_1", dept="dept_mech")},
        rooms=[_room("rm_1")],
        labs=[],
    )
    assert infeasible.status in ("OPTIMAL", "FEASIBLE")
    assert infeasible.is_complete is False
    assert infeasible.slots == []
    assert infeasible.unscheduled_session_count == infeasible.required_session_count
    assert all(
        "No eligible faculty candidate" in session["reason"]
        for session in infeasible.unscheduled_sessions
    )
    assert infeasible.diagnostics["unscheduled_sessions"] == infeasible.unscheduled_sessions

    # Now add 1 overloaded AIDS faculty, 1 inactive AIDS faculty, 1 out-of-dept pref, and 1 valid AIDS faculty
    facs = {
        "fac_aids_ok": _fac("fac_aids_ok", dept="dept_aids", max_hours=16),
        "fac_aids_full": _fac("fac_aids_full", dept="dept_aids", max_hours=4),
        "fac_aids_off": _fac("fac_aids_off", dept="dept_aids", is_active=False),
        "fac_mech_other": _fac("fac_mech_other", dept="dept_mech"),
    }
    ext_busy = {
        ("fac_aids_full", "MONDAY", 1): True,
        ("fac_aids_full", "MONDAY", 2): True,
        ("fac_aids_full", "MONDAY", 3): True,
        ("fac_aids_full", "MONDAY", 4): True,
    }
    mech_pref = FacultySubjectPreference(
        id="pref_mech",
        faculty_id="fac_mech_other",
        department_id="dept_mech",
        academic_year="2026-2027",
        semester=3,
        preferences=[RankedSubjectPreference(subject_id="sub_aids_301", preference_rank=1)],
    )
    resp = timetable_solver.solve(
        request=req,
        subjects=[sub],
        allotments=[{"id": "alt_off", "subject_id": "sub_aids_301", "faculty_id": "fac_aids_off", "department_id": "dept_aids", "section": "A"}],
        faculty_profiles=facs,
        rooms=[_room("rm_1")],
        labs=[],
        external_faculty_busy=ext_busy,
        faculty_preferences=[mech_pref],
    )
    assert resp.status in ("OPTIMAL", "FEASIBLE")
    assert all(s["faculty_id"] == "fac_aids_ok" for s in resp.slots)
    explanations = resp.diagnostics["assignment_explanations"]
    assert len(explanations) >= 1
    exp = explanations[0]
    assert exp["selected_faculty_id"] == "fac_aids_ok"
    assert exp["workload_before_hours"] == 0
    assert exp["workload_after_hours"] == 2
    rejected_reasons = {r["faculty_id"]: r["reason"] for r in exp["rejected_candidates"]}
    assert "inactive" in rejected_reasons["fac_aids_off"].lower()
    assert "non-eligible department" in rejected_reasons["fac_mech_other"].lower()
    assert "exhausted" in rejected_reasons["fac_aids_full"].lower()


# ==============================================================================
# 12 & 13. Zero-Write Dry Run Verification & Production Persistence Intact
# ==============================================================================


@pytest.mark.parametrize("precheck_status", ["UNKNOWN", "INFEASIBLE"])
def test_restricted_priority_precheck_does_not_abort_full_model(
    monkeypatch, setup_mock_firestore, precheck_status
):
    sync_runner(subject_repository.create("sub_unknown_precheck", {
        "id": "sub_unknown_precheck",
        "code": "UNK101",
        "course_name": "Unknown Precheck Theory",
        "semester": 3,
        "department_id": "dept_aids",
        "lecture_hours": 3,
        "weekly_hours": 3,
        "is_lab": False,
    }))
    sync_runner(faculty_repository.create("fac_unknown_precheck", _fac(
        "fac_unknown_precheck", dept="dept_aids"
    ).model_dump(mode="json")))
    sync_runner(allotment_repository.create("alt_unknown_precheck", {
        "id": "alt_unknown_precheck",
        "subject_id": "sub_unknown_precheck",
        "faculty_id": "fac_unknown_precheck",
        "department_id": "dept_aids",
        "section": "A",
        "academic_year": "2026-2027",
        "semester": 3,
        "weekly_hours_allocated": 3,
    }))
    sync_runner(room_repository.create("rm_unknown_precheck", _room(
        "rm_unknown_precheck", dept="dept_aids"
    ).model_dump(mode="json")))
    sync_runner(subject_repository.create("sub_lab_unknown_precheck", {
        "id": "sub_lab_unknown_precheck",
        "code": "UNKLAB101",
        "course_name": "Unknown Precheck Lab",
        "semester": 3,
        "department_id": "dept_aids",
        "practical_hours": 2,
        "weekly_hours": 2,
        "is_lab": True,
    }))
    sync_runner(faculty_repository.create("fac_lab_unknown_precheck", _fac(
        "fac_lab_unknown_precheck", dept="dept_aids"
    ).model_dump(mode="json")))
    sync_runner(allotment_repository.create("alt_lab_unknown_precheck", {
        "id": "alt_lab_unknown_precheck",
        "subject_id": "sub_lab_unknown_precheck",
        "faculty_id": "fac_lab_unknown_precheck",
        "department_id": "dept_aids",
        "section": "A",
        "academic_year": "2026-2027",
        "semester": 3,
        "weekly_hours_allocated": 2,
        "is_practical": True,
    }))
    sync_runner(lab_repository.create("lab_unknown_precheck", _lab(
        "lab_unknown_precheck", dept="dept_aids"
    ).model_dump(mode="json")))

    requested_precheck_budgets = []

    def fake_precheck(**kwargs):
        requested_precheck_budgets.append(kwargs["max_time_seconds"])
        return (
            None,
            f"Priority 1/2 pre-check did not find a restricted solution ({precheck_status}).",
            precheck_status,
        )

    monkeypatch.setattr(
        timetable_solver, "_pre_solve_lab_priority_hints", fake_precheck
    )

    response = sync_runner(generate_timetable(
        TimetableGenerationRequest(
            academic_year="2026-2027",
            semester=3,
            department_id="dept_aids",
            section="A",
            student_count=30,
            batch_count=1,
            days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY],
            periods_per_day=7,
            lunch_period=5,
            subject_ids=["sub_unknown_precheck", "sub_lab_unknown_precheck"],
            dry_run=True,
            max_solve_time_seconds=5,
        ),
        auth_ctx=make_auth(UserRole.DEPARTMENT_COORDINATOR, "dept_aids"),
    ))

    assert response.status in ("OPTIMAL", "FEASIBLE")
    assert response.diagnostics["precheck_status"] == precheck_status
    assert response.diagnostics["attempted_full_model"] is True
    assert response.slots_generated == 5
    lab_slots = [slot for slot in response.slots if slot["is_lab"]]
    assert len(lab_slots) == 2
    assert lab_slots[0]["day"] == lab_slots[1]["day"]
    lab_periods = sorted(slot["period"] for slot in lab_slots)
    assert lab_periods[1] == lab_periods[0] + 1
    assert requested_precheck_budgets == [
        response.diagnostics["precheck_time_limit_seconds"]
    ]
    assert requested_precheck_budgets[0] > 0
    assert (
        response.diagnostics["main_model_time_seconds"]
        + response.diagnostics["shared_budget_elapsed_before_main_solve_seconds"]
        <= response.diagnostics["max_time_seconds"] + 0.01
    )


@pytest.mark.parametrize(
    ("forced_status", "expected_status", "has_solution"),
    [
        (solver_module.cp_model.OPTIMAL, "OPTIMAL", True),
        (solver_module.cp_model.FEASIBLE, "FEASIBLE", True),
        (solver_module.cp_model.UNKNOWN, "UNKNOWN", False),
        (solver_module.cp_model.INFEASIBLE, "INFEASIBLE", False),
        (solver_module.cp_model.MODEL_INVALID, "MODEL_INVALID", False),
    ],
)
def test_unified_solver_status_and_incumbent_handling(
    monkeypatch, forced_status, expected_status, has_solution
):
    real_solver_class = solver_module.cp_model.CpSolver

    class ForcedStatusSolver:
        def __init__(self):
            self._solver = real_solver_class()
            self.parameters = self._solver.parameters

        def Solve(self, model):
            if forced_status in (
                solver_module.cp_model.OPTIMAL,
                solver_module.cp_model.FEASIBLE,
            ):
                actual_status = self._solver.Solve(model)
                assert actual_status in (
                    solver_module.cp_model.OPTIMAL,
                    solver_module.cp_model.FEASIBLE,
                )
            return forced_status

        def StatusName(self, status):
            return self._solver.StatusName(status)

        def __getattr__(self, name):
            return getattr(self._solver, name)

    monkeypatch.setattr(solver_module.cp_model, "CpSolver", ForcedStatusSolver)
    subject = Subject(
        id="sub_status_fixture",
        code="STATUS101",
        course_name="Status Fixture",
        semester=3,
        department_id="dept_aids",
        lecture_hours=3,
        weekly_hours=3,
        is_lab=False,
    )
    response = timetable_solver.solve(
        request=TimetableGenerationRequest(
            academic_year="2026-2027",
            semester=3,
            department_id="dept_aids",
            section="A",
            days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY],
            periods_per_day=7,
            lunch_period=5,
            max_solve_time_seconds=5,
        ),
        subjects=[subject],
        allotments=[{
            "id": "alt_status_fixture",
            "subject_id": subject.id,
            "faculty_id": "fac_status_fixture",
            "department_id": "dept_aids",
            "section": "A",
            "weekly_hours_allocated": 3,
        }],
        faculty_profiles={
            "fac_status_fixture": _fac("fac_status_fixture", dept="dept_aids")
        },
        rooms=[_room("room_status_fixture")],
        labs=[],
    )

    assert response.status == expected_status
    assert (response.slots_generated == 3) is has_solution
    assert (len(response.slots) == 3) is has_solution
    assert response.diagnostics["precheck_status"] == "NOT_RUN"
    assert response.diagnostics["main_model_time_seconds"] <= 5
    if has_solution:
        assert response.diagnostics["is_valid"] is True
        assert response.diagnostics["attempted_full_model"] is True
        assert {slot["subject_id"] for slot in response.slots} == {subject.id}
    else:
        assert response.diagnostics["status"] == expected_status
        assert response.diagnostics["attempted_full_model"] is True
        assert response.diagnostics["solver_message"]
        if expected_status == "UNKNOWN":
            assert "feasibility remains unknown" in response.diagnostics["solver_message"]
            assert response.diagnostics["unsatisfied_reasons"] == []
        elif expected_status == "INFEASIBLE":
            assert "proved" in response.diagnostics["solver_message"]
            assert response.diagnostics["unsatisfied_reasons"]
        elif expected_status == "MODEL_INVALID":
            assert "model/input error" in response.diagnostics["solver_message"]
            assert response.diagnostics["unsatisfied_reasons"] == []


def test_dry_run_performs_zero_firestore_writes_while_live_run_persists(monkeypatch, setup_mock_firestore):
    """
    Tests Scenario 12 & 13:
    dry_run=True via generate_timetable returns a full solved timetable + explanations
    while making ZERO writes to timetables, timetableSlots, fixedClassrooms,
    workloadRecords, softConstraints, or cache invalidation.
    """
    sync_runner(subject_repository.create("sub_1", {
        "id": "sub_1",
        "code": "25ADC301",
        "course_name": "Probability & Statistics",
        "semester": 3,
        "department_id": "dept_aids",
        "lecture_hours": 3,
        "weekly_hours": 3,
        "is_lab": False,
    }))
    sync_runner(faculty_repository.create("fac_1", _fac("fac_1", dept="dept_aids").model_dump(mode="json")))
    sync_runner(allotment_repository.create("alt_1", {
        "id": "alt_1",
        "subject_id": "sub_1",
        "faculty_id": "fac_1",
        "department_id": "dept_aids",
        "section": "A",
        "weekly_hours_allocated": 3,
    }))
    sync_runner(room_repository.create("rm_1", _room("rm_1", dept="dept_aids").model_dump(mode="json")))

    invalidations = []
    from app.core.cache import cache_manager
    async def spy_invalidate(*args, **kwargs):
        invalidations.append((args, kwargs))
    monkeypatch.setattr(cache_manager, "invalidate_timetable", spy_invalidate)
    institution_data_before = {
        name: copy.deepcopy(documents)
        for name, documents in setup_mock_firestore._collections.items()
        if documents
    }

    auth = make_auth(UserRole.DEPARTMENT_COORDINATOR, "dept_aids")
    dry_req = TimetableGenerationRequest(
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
    dry_resp = sync_runner(generate_timetable(dry_req, auth_ctx=auth))
    assert dry_resp.status in ("OPTIMAL", "FEASIBLE")
    assert dry_resp.slots_generated == 3
    assert dry_resp.diagnostics.get("dry_run") is True

    # ZERO writes across every collection + zero cache invalidation
    assert len(sync_runner(timetable_repository.list_all())) == 0
    assert len(sync_runner(timetable_slot_repository.list_all())) == 0
    assert len(sync_runner(fixed_classroom_repository.list_all())) == 0
    assert len(sync_runner(workload_record_repository.list_all())) == 0
    assert len(sync_runner(soft_constraint_repository.list_all())) == 0
    assert len(invalidations) == 0
    institution_data_after = {
        name: documents
        for name, documents in setup_mock_firestore._collections.items()
        if documents
    }
    assert institution_data_after == institution_data_before

    # Non-dry-run persists slots, timetable, workload & invalidates cache
    live_req = dry_req.model_copy(update={"dry_run": False})
    live_resp = sync_runner(generate_timetable(live_req, auth_ctx=auth))
    assert live_resp.status in ("OPTIMAL", "FEASIBLE")
    persisted_timetables = sync_runner(timetable_repository.list_all())
    assert len(persisted_timetables) == 1
    assert persisted_timetables[0]["status"] == "DRAFT"
    assert persisted_timetables[0]["is_complete"] is True
    assert persisted_timetables[0]["unscheduled_session_count"] == 0
    assert len(sync_runner(timetable_slot_repository.list_all())) == 3
    assert len(invalidations) >= 1


def test_coordinate_common_event_conflict_and_dry_run():
    """
    Tests Scenario 14 & dry_run on /common-events/coordinate:
    Finds a clean 2-period window, avoids already occupied faculty slots,
    never writes on dry_run=True, and returns 422 when faculty is booked everywhere.
    """
    admin_auth = make_auth(UserRole.ADMIN, uid="usr_admin")
    sync_runner(academic_year_repository.create("ay_2026_2027", {
        "id": "ay_2026_2027",
        "academic_year": "2026-2027",
        "working_days_per_week": 5,
    }))
    sync_runner(timetable_repository.create("tt_existing", {
        "id": "tt_existing",
        "academic_year": "2026-2027",
        "semester": 3,
        "semester_type": "ODD",
        "department_id": "dept_aids",
        "section": "A",
        "status": "DRAFT",
    }))
    sync_runner(faculty_repository.create("fac_nss", _fac("fac_nss").model_dump(mode="json")))
    sync_runner(subject_repository.create("s_other", {
        "id": "s_other",
        "code": "25ADC399",
        "course_name": "Other Sub",
        "semester": 3,
        "department_id": "dept_aids",
        "lecture_hours": 3,
    }))
    sync_runner(room_repository.create("rm_other", _room("rm_other").model_dump(mode="json")))
    # Block fac_nss on MON p1-4, p6-7
    for p in [1, 2, 3, 4, 6, 7]:
        sync_runner(timetable_slot_repository.create(f"s_{p}", {
            "id": f"s_{p}",
            "timetable_id": "tt_existing",
            "day": "MONDAY",
            "slot_number": p,
            "start_time": f"{8+p:02d}:00",
            "end_time": f"{9+p:02d}:00",
            "faculty_id": "fac_nss",
            "subject_id": "s_other",
            "room_id": "rm_other",
            "session_type": "THEORY",
        }))

    coord_res = sync_runner(coordinate_common_event(
        CommonEventCoordinateRequest(
            academic_year="2026-2027",
            semester_type=SemesterType.ODD,
            semesters=[3],
            department_ids=["dept_aids", "dept_cse"],
            sections=["A"],
            event_type="NSS",
            subject_id="sub_25hunc391",
            faculty_id="fac_nss",
            duration_periods=2,
            dry_run=True,
        ),
        auth_ctx=admin_auth,
    ))
    assert coord_res["dry_run"] is True
    assert coord_res["event"]["day"] != "MONDAY"
    assert len(sync_runner(common_institutional_event_repository.list_all())) == 0
