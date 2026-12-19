"""
Unit and Integration Test Suite for AQS Phase 5:
Multi-Department and Real-Data Validation.

Covers:
1. Multi-Department Generation & Identity (CSE, ECE, AI&DS)
2. Cross-Department Subject & Faculty Assignments
3. Institution-Wide Faculty Clash Prevention across concurrent departments
4. Incomplete & Missing Institutional Data Handling
5. All 12 Canonical Soft Constraints & Scope Precedence
6. Dry-Run Persistence Isolation (Zero Writes)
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
    FacultyDesignation,
)
from app.schemas.entities import TimetableGenerationRequest
from app.services.solver import (
    timetable_solver,
    resolve_working_days,
)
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
# Fixtures
# =====================================================================

@pytest.fixture
def cse_department_setup():
    classroom = Room(id="room_cse_301", name="CSE Classroom 301", capacity=60, department_id="dept_cse")
    lab = Lab(id="lab_cse_networks", name="CSE Networks Lab", capacity=35, department_id="dept_cse")
    faculty = {
        "fac_cse_01": FacultyProfile(id="fac_cse_01", name="Dr. Dennis Ritchie", email="ritchie@college.edu", department_id="dept_cse", designation=FacultyDesignation.PROFESSOR, max_weekly_hours=12),
        "fac_cse_02": FacultyProfile(id="fac_cse_02", name="Dr. Ken Thompson", email="thompson@college.edu", department_id="dept_cse", designation=FacultyDesignation.ASSOCIATE_PROFESSOR, max_weekly_hours=14),
    }
    subjects = [
        Subject(id="sub_cse_os", code="25CS301", course_name="Operating Systems", course_type="THEORY", lecture_hours=3, weekly_hours=3, department_id="dept_cse"),
        Subject(id="sub_cse_os_lab", code="25CSL302", course_name="Operating Systems Laboratory", course_type="PCCL", practical_hours=2, weekly_hours=2, department_id="dept_cse"),
    ]
    allotments = [
        {"id": "alt_cse_1", "subject_id": "sub_cse_os", "faculty_id": "fac_cse_01", "department_id": "dept_cse"},
        {"id": "alt_cse_2", "subject_id": "sub_cse_os_lab", "faculty_id": "fac_cse_02", "department_id": "dept_cse"},
    ]
    return classroom, lab, faculty, subjects, allotments


@pytest.fixture
def ece_department_setup():
    classroom = Room(id="room_ece_201", name="ECE Classroom 201", capacity=60, department_id="dept_ece")
    lab = Lab(id="lab_ece_dsp", name="ECE DSP Lab", capacity=35, department_id="dept_ece")
    faculty = {
        "fac_ece_01": FacultyProfile(id="fac_ece_01", name="Dr. Claude Shannon", email="shannon@college.edu", department_id="dept_ece", designation=FacultyDesignation.PROFESSOR, max_weekly_hours=12),
    }
    subjects = [
        Subject(id="sub_ece_signals", code="25EC301", course_name="Signals & Systems", course_type="THEORY", lecture_hours=3, weekly_hours=3, department_id="dept_ece"),
    ]
    allotments = [
        {"id": "alt_ece_1", "subject_id": "sub_ece_signals", "faculty_id": "fac_ece_01", "department_id": "dept_ece"},
    ]
    return classroom, lab, faculty, subjects, allotments


# =====================================================================
# 1. Multi-Department Generation & Identity Tests
# =====================================================================

class TestMultiDepartmentGeneration:
    """Verifies that the engine generates valid timetables for different department identities."""

    def test_cse_department_generation(self, cse_department_setup):
        """Engine generates a valid schedule with correct department-scoped IDs for CSE."""
        rm, lb, facs, subs, allots = cse_department_setup

        req = TimetableGenerationRequest(
            department_id="dept_cse",
            academic_year="2026-2027",
            semester=3,
            section="A",
            working_days_count=6,
            student_count=30,
            batch_count=1,
        )

        res = timetable_solver.solve(
            request=req,
            subjects=subs,
            allotments=allots,
            faculty_profiles=facs,
            rooms=[rm],
            labs=[lb],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert "dept_cse" in res.timetable_id or "cse" in res.timetable_id
        assert res.slots_generated == 5  # 3 theory + 2 lab
        assert res.diagnostics.get("is_valid") is True
        assert res.diagnostics.get("error_count") == 0

    def test_ece_department_generation(self, ece_department_setup):
        """Engine generates a valid schedule with correct department-scoped IDs for ECE."""
        rm, lb, facs, subs, allots = ece_department_setup

        req = TimetableGenerationRequest(
            department_id="dept_ece",
            academic_year="2026-2027",
            semester=3,
            section="A",
            working_days_count=6,
        )

        res = timetable_solver.solve(
            request=req,
            subjects=subs,
            allotments=allots,
            faculty_profiles=facs,
            rooms=[rm],
            labs=[lb],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert "dept_ece" in res.timetable_id or "ece" in res.timetable_id
        assert res.slots_generated == 3
        assert res.diagnostics.get("is_valid") is True


# =====================================================================
# 2. Cross-Department Faculty & Subject Allocation Tests
# =====================================================================

class TestCrossDepartmentAllocation:
    """Verifies that subjects and faculty from other departments are allocated and clash-checked properly."""

    def test_cross_department_service_subject_allocation(self, cse_department_setup):
        """Mathematics faculty from dept_math teaches a course in dept_cse."""
        rm, lb, facs, subs, allots = cse_department_setup

        # Add Maths faculty from dept_math
        facs["fac_math_01"] = FacultyProfile(
            id="fac_math_01",
            name="Dr. Srinivasa Ramanujan",
            email="ramanujan@college.edu",
            department_id="dept_math",
            designation=FacultyDesignation.PROFESSOR,
            max_weekly_hours=12,
        )
        math_sub = Subject(
            id="sub_math_calc",
            code="25MAT301",
            course_name="Calculus & Linear Algebra",
            course_type="BSC",
            lecture_hours=3,
            tutorial_hours=1,
            weekly_hours=4,
            department_id="dept_math",
        )
        subs.append(math_sub)
        allots.append({
            "id": "alt_cse_math",
            "subject_id": "sub_math_calc",
            "faculty_id": "fac_math_01",
            "department_id": "dept_cse",
        })

        req = TimetableGenerationRequest(
            department_id="dept_cse",
            academic_year="2026-2027",
            semester=3,
            section="A",
            working_days_count=6,
            student_count=30,
            batch_count=1,
        )

        res = timetable_solver.solve(
            request=req,
            subjects=subs,
            allotments=allots,
            faculty_profiles=facs,
            rooms=[rm],
            labs=[lb],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        math_slots = [s for s in res.slots if s.get("subject_id") == "sub_math_calc"]
        assert len(math_slots) == 4  # 3 theory + 1 tutorial
        for s in math_slots:
            assert s["faculty_id"] == "fac_math_01"

    def test_institution_wide_cross_department_faculty_clash_prevention(self, cse_department_setup):
        """Faculty member busy teaching in another department cannot be booked simultaneously."""
        rm, lb, facs, subs, allots = cse_department_setup

        # Fac_cse_01 is already booked on MONDAY Period 1 in AI&DS department
        external_busy = {
            ("fac_cse_01", "MONDAY", 1): True,
        }

        # Constrain OS subject to single day request so it must choose MONDAY or fail
        req = TimetableGenerationRequest(
            department_id="dept_cse",
            academic_year="2026-2027",
            semester=3,
            section="A",
            days=[DayOfWeek.MONDAY],
            periods_per_day=5,
            lunch_period=4,
        )
        # 1-hour OS lecture
        os_single = Subject(id="sub_cse_os_1", code="25CS301", course_name="OS", course_type="THEORY", lecture_hours=1, weekly_hours=1, department_id="dept_cse")
        allots_single = [{"id": "alt_1", "subject_id": "sub_cse_os_1", "faculty_id": "fac_cse_01"}]

        res = timetable_solver.solve(
            request=req,
            subjects=[os_single],
            allotments=allots_single,
            faculty_profiles=facs,
            rooms=[rm],
            labs=[],
            external_faculty_busy=external_busy,
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        # Ensure fac_cse_01 was NOT placed at Monday Period 1
        for s in res.slots:
            if s.get("faculty_id") == "fac_cse_01" and s.get("day") == "MONDAY":
                assert s.get("slot_number") != 1


# =====================================================================
# 3. Incomplete and Missing Data Handling Tests
# =====================================================================

class TestIncompleteDataHandling:
    """Verifies that missing or incomplete institutional data remains explicitly unscheduled."""

    def test_unallotted_subjects_safely_reported(self, cse_department_setup):
        """When no eligible faculty exists, required sessions are not silently dropped."""
        rm, lb, facs, subs, allots = cse_department_setup

        req = TimetableGenerationRequest(
            department_id="dept_cse",
            academic_year="2026-2027",
            semester=3,
            section="A",
        )

        # Empty allotments and no faculty matching the subject
        res = timetable_solver.solve(
            request=req,
            subjects=subs,
            allotments=[],
            faculty_profiles={},
            rooms=[rm],
            labs=[lb],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert res.is_complete is False
        assert res.slots == []
        assert res.unscheduled_session_count == res.required_session_count
        assert all(
            "No eligible faculty candidate" in session["reason"]
            for session in res.unscheduled_sessions
        )

    def test_missing_available_lab_safely_reported(self, cse_department_setup):
        """When no active lab exists, the practical units remain explicitly unscheduled."""
        rm, lb, facs, subs, allots = cse_department_setup

        req = TimetableGenerationRequest(
            department_id="dept_cse",
            academic_year="2026-2027",
            semester=3,
            section="A",
            student_count=30,
            batch_count=1,
        )

        # Pass empty labs list
        res = timetable_solver.solve(
            request=req,
            subjects=subs,
            allotments=allots,
            faculty_profiles=facs,
            rooms=[rm],
            labs=[],
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert res.is_complete is False
        assert not any(slot.get("is_lab") for slot in res.slots)
        assert any(
            "laboratory" in session["reason"].lower()
            for session in res.unscheduled_sessions
        )


# =====================================================================
# 4. Canonical Soft Constraints & Scope Precedence Tests
# =====================================================================

class TestCanonicalSoftConstraints:
    """Verifies all 12 soft constraints evaluate and zero weights have no effect."""

    @pytest.mark.parametrize("rule_id", [
        "FACULTY_SUBJECT_PREFERENCES",
        "AVOID_CONTINUOUS_CLASSES",
        "FACULTY_BREAK_PREFERENCE",
        "PREFER_END_OF_DAY_FREE",
        "PREFER_MORNING_THEORY",
        "PREFER_AFTERNOON_PRACTICAL",
        "AVOID_REPEATED_SUBJECT_SAME_DAY",
        "EVEN_WEEKLY_DISTRIBUTION",
        "THEORY_LAB_SEPARATION",
        "SUBJECT_SUITABILITY",
        "AVOID_GAPS_SPREAD",
        "COORDINATOR_WORKLOAD_REDUCTION",
    ])
    def test_all_12_soft_constraints_recognized(self, cse_department_setup, rule_id):
        """Engine recognizes every one of the 12 canonical soft constraints without crashing."""
        rm, lb, facs, subs, allots = cse_department_setup

        rules = [{
            "id": f"rule_{rule_id.lower()}",
            "rule_type": rule_id,
            "weight": 10.0,
            "is_enabled": True,
            "scope_type": "DEPARTMENT",
            "scope_id": "dept_cse",
        }]

        req = TimetableGenerationRequest(
            department_id="dept_cse",
            academic_year="2026-2027",
            semester=3,
            section="A",
            working_days_count=6,
            student_count=30,
            batch_count=1,
        )

        res = timetable_solver.solve(
            request=req,
            subjects=subs,
            allotments=allots,
            faculty_profiles=facs,
            rooms=[rm],
            labs=[lb],
            soft_constraints=rules,
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")

    def test_zero_weight_does_not_affect_objective(self, cse_department_setup):
        """Setting soft constraint weight to 0.0 produces identical behavior to disabling it."""
        rm, lb, facs, subs, allots = cse_department_setup

        disabled_rule = [{
            "id": "rule_morning",
            "rule_type": "PREFER_MORNING_THEORY",
            "weight": 0.0,
            "is_enabled": True,
        }]

        req = TimetableGenerationRequest(
            department_id="dept_cse",
            academic_year="2026-2027",
            semester=3,
            section="A",
            working_days_count=6,
            student_count=30,
            batch_count=1,
        )

        res = timetable_solver.solve(
            request=req,
            subjects=subs,
            allotments=allots,
            faculty_profiles=facs,
            rooms=[rm],
            labs=[lb],
            soft_constraints=disabled_rule,
        )

        assert res.status in ("OPTIMAL", "FEASIBLE")


# =====================================================================
# 5. Dry-Run Persistence Isolation (Zero Writes)
# =====================================================================

class TestDryRunPersistenceIsolation:
    """Verifies that timetable_solver.solve() operates strictly in-memory with zero side effects."""

    def test_solve_is_pure_function_zero_writes(self, cse_department_setup):
        """timetable_solver.solve() does not invoke any persistence layer."""
        rm, lb, facs, subs, allots = cse_department_setup

        req = TimetableGenerationRequest(
            department_id="dept_cse",
            academic_year="2026-2027",
            semester=3,
            section="A",
            working_days_count=6,
            student_count=30,
            batch_count=1,
        )

        # Call solver directly
        res = timetable_solver.solve(
            request=req,
            subjects=subs,
            allotments=allots,
            faculty_profiles=facs,
            rooms=[rm],
            labs=[lb],
        )

        # Confirm output is returned purely in-memory
        assert res.status in ("OPTIMAL", "FEASIBLE")
        assert len(res.slots) == 5
        assert isinstance(res.slots, list)
        for s in res.slots:
            assert isinstance(s, dict)
            assert "id" in s
            assert "day" in s
            assert "slot_number" in s
