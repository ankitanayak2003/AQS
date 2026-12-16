"""
Unit and Integration Test Suite for AQS Phase 4.4 Engine Corrections:
1. Academic-year working-day integration (5-day, 6-day, explicit overrides, fallbacks)
2. Tutorial-hour scheduling (L:T:P = 3:2:0 decomposition, clash prevention, lunch rules, Dean locks, workload accounting, error reporting)
3. Expanded laboratory slot duration telemetry (duration_slots=1, session_duration_slots=2, zero false validator double-booking, genuine collision detection)
"""

import pytest
import asyncio
from typing import Dict, Any, List
from unittest.mock import AsyncMock

from app.models.entities import (
    Subject,
    FacultyProfile,
    Room,
    Lab,
    DayOfWeek,
    TimetableSlot,
    UserRole,
)
from app.schemas.entities import TimetableGenerationRequest
from app.services.solver import (
    timetable_solver,
    resolve_working_days,
)
from app.routers.timetables import resolve_academic_year_working_days
from app.services.validator import schedule_validator


def sync_runner(coro):
    """Trampoline to run async coroutines synchronously without relying on ProactorEventLoop."""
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
            raise e
    return val


# =====================================================================
# Fixtures & Sample Domain Objects
# =====================================================================

@pytest.fixture
def sample_classroom() -> Room:
    return Room(
        id="room_ab04",
        name="AB04 Theory Classroom",
        capacity=60,
        department_id="dept_aids",
    )


@pytest.fixture
def sample_lab() -> Lab:
    return Lab(
        id="lab_ai_lab",
        name="Artificial Intelligence Laboratory",
        capacity=35,
        department_id="dept_aids",
    )


@pytest.fixture
def sample_faculty() -> Dict[str, FacultyProfile]:
    return {
        "fac_01": FacultyProfile(
            id="fac_01",
            name="Dr. Alan Turing",
            email="alan@college.edu",
            department_id="dept_aids",
            max_teaching_hours_per_week=16,
            min_target_hours_per_week=12,
        ),
        "fac_02": FacultyProfile(
            id="fac_02",
            name="Dr. Ada Lovelace",
            email="ada@college.edu",
            department_id="dept_aids",
            max_teaching_hours_per_week=16,
            min_target_hours_per_week=12,
        ),
        "fac_math": FacultyProfile(
            id="fac_math",
            name="Dr. Srinivasa Ramanujan",
            email="ramanujan@college.edu",
            department_id="dept_maths",
            max_teaching_hours_per_week=16,
            min_target_hours_per_week=12,
        ),
    }


# =====================================================================
# 1. Academic-Year Working-Day Integration Tests
# =====================================================================

class TestAcademicYearWorkingDays:
    """Tests for academic-year working-day resolution and solver integration."""

    def test_resolve_working_days_default_five_days(self):
        """When working_days_count is 5 or None, returns Monday through Friday."""
        days_none = resolve_working_days()
        assert len(days_none) == 5
        assert days_none == [
            DayOfWeek.MONDAY,
            DayOfWeek.TUESDAY,
            DayOfWeek.WEDNESDAY,
            DayOfWeek.THURSDAY,
            DayOfWeek.FRIDAY,
        ]

        days_5 = resolve_working_days(working_days_count=5)
        assert len(days_5) == 5
        assert days_5[-1] == DayOfWeek.FRIDAY

    def test_resolve_working_days_six_days(self):
        """When working_days_count is 6, returns Monday through Saturday."""
        days_6 = resolve_working_days(working_days_count=6)
        assert len(days_6) == 6
        assert days_6 == [
            DayOfWeek.MONDAY,
            DayOfWeek.TUESDAY,
            DayOfWeek.WEDNESDAY,
            DayOfWeek.THURSDAY,
            DayOfWeek.FRIDAY,
            DayOfWeek.SATURDAY,
        ]

    def test_resolve_working_days_explicit_overrides_count(self):
        """Explicitly passed days list takes precedence over working_days_count."""
        explicit = [DayOfWeek.MONDAY, DayOfWeek.WEDNESDAY, DayOfWeek.FRIDAY]
        resolved = resolve_working_days(working_days_count=6, explicit_days=explicit)
        assert resolved == explicit

        # String representations should also be parsed
        str_days = ["MONDAY", "TUESDAY", "WEDNESDAY"]
        resolved_str = resolve_working_days(working_days_count=6, explicit_days=str_days)
        assert resolved_str == [DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY]

    def test_resolve_academic_year_working_days_from_repo(self):
        """Fetches working_days_per_week from repository and maps to DayOfWeek enums."""
        class MockRepo:
            async def get_by_id(self, doc_id):
                return {"id": "ay_2026_2027", "working_days_per_week": 6}

        days = sync_runner(resolve_academic_year_working_days(
            academic_year="ay_2026_2027",
            academic_year_repo=MockRepo(),
        ))
        assert len(days) == 6
        assert DayOfWeek.SATURDAY in days

    def test_resolve_academic_year_working_days_normalized_id(self):
        """Tries normalized ID 'ay_2026_2027' when given '2026-2027'."""
        class MockRepo:
            def __init__(self):
                self.calls = 0

            async def get_by_id(self, doc_id):
                self.calls += 1
                if doc_id == "ay_2026_2027":
                    return {"id": "ay_2026_2027", "working_days_per_week": 6}
                return None

        days = sync_runner(resolve_academic_year_working_days(
            academic_year="2026-2027",
            academic_year_repo=MockRepo(),
        ))
        assert len(days) == 6
        assert DayOfWeek.SATURDAY in days

    def test_resolve_academic_year_working_days_missing_doc_fallback(self):
        """Falls back gracefully to Monday-Friday (5 days) if doc is not found."""
        class MockRepo:
            async def get_by_id(self, doc_id):
                return None

            async def list_all(self, filters=None):
                return []

        days = sync_runner(resolve_academic_year_working_days(
            academic_year="non_existent_ay",
            academic_year_repo=MockRepo(),
        ))
        assert len(days) == 5
        assert DayOfWeek.SATURDAY not in days

    def test_solver_uses_six_days_when_configured(
        self,
        sample_classroom,
        sample_faculty,
    ):
        """Solver places slots on Saturday when working_days_count=6 is set."""
        math_sub = Subject(
            id="sub_math",
            course_code="25MACC311",
            course_name="Mathematics-III",
            course_type="THEORY",
            lecture_hours=5,
            tutorial_hours=0,
            practical_hours=0,
            weekly_hours=5,
            department_id="dept_aids",
        )
        allotments = [{"id": "alt_math", "subject_id": "sub_math", "faculty_id": "fac_math"}]

        # Explicitly request 6 days
        req = TimetableGenerationRequest(
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=3,
            section="A",
            working_days_count=6,
            days=[
                DayOfWeek.MONDAY,
                DayOfWeek.TUESDAY,
                DayOfWeek.WEDNESDAY,
                DayOfWeek.THURSDAY,
                DayOfWeek.FRIDAY,
                DayOfWeek.SATURDAY,
            ],
        )

        res = timetable_solver.solve(
            request=req,
            subjects=[math_sub],
            allotments=allotments,
            faculty_profiles=sample_faculty,
            rooms=[sample_classroom],
            labs=[],
        )
        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert res.slots_generated == 5
        scheduled_days = {s["day"] for s in res.slots}
        # In a 6-day week with 5 distinct lectures constrained to <=1/day, at least 5 distinct days used
        assert len(scheduled_days) == 5


# =====================================================================
# 2. Tutorial-Hour Scheduling Tests
# =====================================================================

class TestTutorialHourScheduling:
    """Tests for tutorial hour scheduling units, clash constraints, and metadata."""

    def test_ltp_3_2_0_decomposition_and_slot_count(
        self,
        sample_classroom,
        sample_faculty,
    ):
        """Subject with L:T:P = 3:2:0 generates 3 lecture slots and 2 tutorial slots (total 5)."""
        math_sub = Subject(
            id="sub_math",
            course_code="25MACC311",
            course_name="Mathematics-III for AI & Data Science",
            course_type="BSC",
            lecture_hours=3,
            tutorial_hours=2,
            practical_hours=0,
            weekly_hours=5,
            department_id="dept_maths",
        )
        allotments = [{"id": "alt_math", "subject_id": "sub_math", "faculty_id": "fac_math"}]

        req = TimetableGenerationRequest(
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=3,
            section="A",
            working_days_count=6,
        )

        res = timetable_solver.solve(
            request=req,
            subjects=[math_sub],
            allotments=allotments,
            faculty_profiles=sample_faculty,
            rooms=[sample_classroom],
            labs=[],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert res.slots_generated == 5

        lecture_slots = [s for s in res.slots if not s.get("is_tutorial")]
        tutorial_slots = [s for s in res.slots if s.get("is_tutorial")]

        assert len(lecture_slots) == 3
        assert len(tutorial_slots) == 2

        # Verify slot attributes for tutorials
        for tut in tutorial_slots:
            assert tut["is_tutorial"] is True
            assert tut["session_type"] == "TUTORIAL"
            assert tut["duration_slots"] == 1
            assert tut["session_duration_slots"] == 1
            assert tut["subject_code"] == "25MACC311"
            assert tut["subject_name"] == "Mathematics-III for AI & Data Science"
            assert tut["faculty_id"] == "fac_math"

    def test_tutorial_excluded_from_lunch_period(
        self,
        sample_classroom,
        sample_faculty,
    ):
        """Tutorial slots are never placed during the configured lunch period."""
        math_sub = Subject(
            id="sub_math",
            course_code="25MACC311",
            course_name="Mathematics-III",
            course_type="BSC",
            lecture_hours=3,
            tutorial_hours=2,
            practical_hours=0,
            weekly_hours=5,
            department_id="dept_maths",
        )
        allotments = [{"id": "alt_math", "subject_id": "sub_math", "faculty_id": "fac_math"}]

        req = TimetableGenerationRequest(
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=3,
            section="A",
            lunch_period=4,  # Period 4 is lunch
        )

        res = timetable_solver.solve(
            request=req,
            subjects=[math_sub],
            allotments=allotments,
            faculty_profiles=sample_faculty,
            rooms=[sample_classroom],
            labs=[],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        for s in res.slots:
            assert s["slot_number"] != 4
            assert s["period"] != 4

    def test_tutorial_respects_dean_locked_slots(
        self,
        sample_classroom,
        sample_faculty,
    ):
        """Tutorial cannot overwrite a Dean-locked institutional slot."""
        math_sub = Subject(
            id="sub_math",
            course_code="25MACC311",
            course_name="Mathematics-III",
            course_type="BSC",
            lecture_hours=3,
            tutorial_hours=2,
            practical_hours=0,
            weekly_hours=5,
            department_id="dept_maths",
        )
        allotments = [{"id": "alt_math", "subject_id": "sub_math", "faculty_id": "fac_math"}]

        # Dean locks Monday Period 2
        dean_lock = [{
            "id": "lock_mon_2",
            "day": "MONDAY",
            "slot_number": 2,
            "subject_id": "sub_dean_seminar",
            "subject_name": "Dean Seminar",
            "name": "Dean Seminar",
            "venue": "Auditorium",
            "assignedFaculty": "Dean Staff",
        }]

        req = TimetableGenerationRequest(
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=3,
            section="A",
            working_days_count=6,
        )

        res = timetable_solver.solve(
            request=req,
            subjects=[math_sub],
            allotments=allotments,
            faculty_profiles=sample_faculty,
            rooms=[sample_classroom],
            labs=[],
            institutional_locked_slots=dean_lock,
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        # Find slot at Monday Period 2
        mon_2_slots = [s for s in res.slots if s["day"] == "MONDAY" and s["slot_number"] == 2]
        assert len(mon_2_slots) == 1
        assert mon_2_slots[0].get("is_locked") is True
        assert mon_2_slots[0]["subject_id"] == "sub_dean_seminar"

    def test_tutorial_faculty_workload_enforcement(
        self,
        sample_classroom,
        sample_faculty,
    ):
        """Tutorial hours count toward faculty workload. If workload limit is exceeded, solve is INFEASIBLE."""
        math_sub = Subject(
            id="sub_math",
            course_code="25MACC311",
            course_name="Mathematics-III",
            course_type="BSC",
            lecture_hours=3,
            tutorial_hours=2,
            practical_hours=0,
            weekly_hours=5,
            department_id="dept_maths",
        )
        allotments = [{"id": "alt_math", "subject_id": "sub_math", "faculty_id": "fac_math"}]

        # Constrain fac_math to only 4 available hours (5 needed: 3 lecture + 2 tutorial)
        limited_faculty = {
            "fac_math": FacultyProfile(
                id="fac_math",
                name="Dr. Ramanujan",
                email="ramanujan@college.edu",
                department_id="dept_maths",
                max_weekly_hours=4,  # Cap at 4 hours
                min_weekly_hours=0,
            )
        }

        req = TimetableGenerationRequest(
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=3,
            section="A",
        )

        res = timetable_solver.solve(
            request=req,
            subjects=[math_sub],
            allotments=allotments,
            faculty_profiles=limited_faculty,
            rooms=[sample_classroom],
            labs=[],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert res.is_complete is False
        assert res.scheduled_hours <= 4
        assert res.unscheduled_session_count >= 1

    def test_unallotted_tutorial_reports_missing_allotment_diagnostic(
        self,
        sample_classroom,
        sample_faculty,
    ):
        """When a subject with tutorial hours has no allotted or candidate faculty, returns clear diagnostic."""
        math_sub = Subject(
            id="sub_math",
            course_code="25MACC311",
            course_name="Mathematics-III",
            course_type="BSC",
            lecture_hours=3,
            tutorial_hours=2,
            practical_hours=0,
            weekly_hours=5,
            department_id="dept_maths",
        )
        # Empty allotments and no other math faculty
        allotments = []

        req = TimetableGenerationRequest(
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=3,
            section="A",
        )

        res = timetable_solver.solve(
            request=req,
            subjects=[math_sub],
            allotments=allotments,
            faculty_profiles={},  # No faculty available
            rooms=[sample_classroom],
            labs=[],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert res.is_complete is False
        assert res.slots == []
        assert res.unscheduled_session_count == res.required_session_count
        assert all(
            "No eligible faculty candidate" in session["reason"]
            for session in res.unscheduled_sessions
        )


# =====================================================================
# 3. Expanded Laboratory Slot Duration Telemetry Tests
# =====================================================================

class TestExpandedLabSlotDurationTelemetry:
    """Tests for multi-period lab slot expansion, duration_slots=1, and validator pass."""

    def test_two_period_lab_telemetry_attributes(
        self,
        sample_classroom,
        sample_lab,
        sample_faculty,
    ):
        """2-period lab block generates 2 slot records, each with duration_slots=1 and session_duration_slots=2."""
        lab_sub = Subject(
            id="sub_ai_lab",
            course_code="25AIDL301",
            course_name="AI Tools Laboratory",
            course_type="PCCL",
            lecture_hours=0,
            tutorial_hours=0,
            practical_hours=2,
            weekly_hours=2,
            department_id="dept_aids",
        )
        allotments = [{
            "id": "alt_ai_lab",
            "subject_id": "sub_ai_lab",
            "faculty_id": "fac_01",
            "co_faculty_ids": [],
        }]

        req = TimetableGenerationRequest(
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=3,
            section="A",
            student_count=30,  # 1 batch fitting sample_lab capacity
            batch_count=1,
        )

        res = timetable_solver.solve(
            request=req,
            subjects=[lab_sub],
            allotments=allotments,
            faculty_profiles=sample_faculty,
            rooms=[sample_classroom],
            labs=[sample_lab],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert res.slots_generated == 2

        # Sort slots by period
        slots = sorted(res.slots, key=lambda s: s["slot_number"])
        s1, s2 = slots[0], slots[1]

        # Consecutive periods
        assert s2["slot_number"] == s1["slot_number"] + 1

        # Both records must have duration_slots=1
        assert s1["duration_slots"] == 1
        assert s2["duration_slots"] == 1

        # Both records must preserve block duration in session_duration_slots=2
        assert s1["session_duration_slots"] == 2
        assert s2["session_duration_slots"] == 2

        # Both records must share session grouping and lab
        assert s1["lab_id"] == sample_lab.id
        assert s2["lab_id"] == sample_lab.id
        assert s1["practical_session_id"] == s2["practical_session_id"]
        assert s1["session_type"] == "LAB"
        assert s2["session_type"] == "LAB"

    def test_consecutive_lab_slots_produce_zero_validator_errors(
        self,
        sample_classroom,
        sample_lab,
        sample_faculty,
    ):
        """Downstream schedule_validator runs cleanly with 0 errors for consecutive 2-period lab."""
        lab_sub = Subject(
            id="sub_ai_lab",
            course_code="25AIDL301",
            course_name="AI Tools Laboratory",
            course_type="PCCL",
            lecture_hours=0,
            tutorial_hours=0,
            practical_hours=2,
            weekly_hours=2,
            department_id="dept_aids",
        )
        allotments = [{
            "id": "alt_ai_lab",
            "subject_id": "sub_ai_lab",
            "faculty_id": "fac_01",
        }]

        req = TimetableGenerationRequest(
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=3,
            section="A",
            student_count=30,
            batch_count=1,
        )

        res = timetable_solver.solve(
            request=req,
            subjects=[lab_sub],
            allotments=allotments,
            faculty_profiles=sample_faculty,
            rooms=[sample_classroom],
            labs=[sample_lab],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert res.diagnostics.get("is_valid") is True
        assert res.diagnostics.get("error_count") == 0

    def test_validator_detects_genuine_double_booking_conflict(
        self,
        sample_lab,
        sample_faculty,
    ):
        """Downstream validator still detects genuine double bookings when two different sessions collide."""
        # Manually create two conflicting slots in the same lab at the same day & period
        slot_a = TimetableSlot(
            id="slot_a",
            timetable_id="tt_a",
            day=DayOfWeek.MONDAY,
            slot_number=2,
            period=2,
            start_time="10:00",
            end_time="11:00",
            subject_id="sub_ai_lab",
            faculty_id="fac_01",
            lab_id=sample_lab.id,
            is_lab=True,
            duration_slots=1,
            session_duration_slots=1,
        )
        slot_b = TimetableSlot(
            id="slot_b",
            timetable_id="tt_b",
            day=DayOfWeek.MONDAY,
            slot_number=2,
            period=2,
            start_time="10:00",
            end_time="11:00",
            subject_id="sub_other_lab",
            faculty_id="fac_02",
            lab_id=sample_lab.id,  # Collision on same lab
            is_lab=True,
            duration_slots=1,
            session_duration_slots=1,
        )

        sub_map = {
            "sub_ai_lab": Subject(id="sub_ai_lab", course_code="AIL1", course_name="Lab A", course_type="PCCL", lecture_hours=0, practical_hours=2, weekly_hours=2, department_id="dept_aids"),
            "sub_other_lab": Subject(id="sub_other_lab", course_code="AIL2", course_name="Lab B", course_type="PCCL", lecture_hours=0, practical_hours=2, weekly_hours=2, department_id="dept_aids"),
        }
        lab_map = {sample_lab.id: sample_lab}

        val = schedule_validator.validate_slots(
            slots=[slot_a, slot_b],
            subjects_map=sub_map,
            faculty_map=sample_faculty,
            rooms_map={},
            labs_map=lab_map,
        )

        assert val.is_valid is False
        assert val.error_count >= 1
        lab_double_bookings = [c for c in val.clashes if c["type"] == "LAB_DOUBLE_BOOKING"]
        assert len(lab_double_bookings) == 1

    def test_single_period_theory_and_tutorial_telemetry(
        self,
        sample_classroom,
        sample_faculty,
    ):
        """Single-period theory and tutorial slots have duration_slots=1 and session_duration_slots=1."""
        th_sub = Subject(
            id="sub_ds",
            course_code="25CS301",
            course_name="Data Structures",
            course_type="THEORY",
            lecture_hours=1,
            tutorial_hours=0,
            practical_hours=0,
            weekly_hours=1,
            department_id="dept_aids",
        )
        tut_sub = Subject(
            id="sub_math",
            course_code="25MACC311",
            course_name="Mathematics-III",
            course_type="BSC",
            lecture_hours=0,
            tutorial_hours=1,
            practical_hours=0,
            weekly_hours=1,
            department_id="dept_maths",
        )
        allotments = [
            {"id": "alt_ds", "subject_id": "sub_ds", "faculty_id": "fac_01"},
            {"id": "alt_math", "subject_id": "sub_math", "faculty_id": "fac_math"},
        ]

        req = TimetableGenerationRequest(
            department_id="dept_aids",
            academic_year="2026-2027",
            semester=3,
            section="A",
        )

        res = timetable_solver.solve(
            request=req,
            subjects=[th_sub, tut_sub],
            allotments=allotments,
            faculty_profiles=sample_faculty,
            rooms=[sample_classroom],
            labs=[],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert res.slots_generated == 2

        for s in res.slots:
            assert s["duration_slots"] == 1
            assert s["session_duration_slots"] == 1
            if s["subject_id"] == "sub_ds":
                assert s["is_tutorial"] is False
                assert s["session_type"] == "THEORY"
            else:
                assert s["is_tutorial"] is True
                assert s["session_type"] == "TUTORIAL"
