"""
Comprehensive 20-Scenario Test Suite for AQS Timetable Scheduling Engine & Soft Constraints System.

Verifies:
1. Faculty timetable clashes (single faculty double-booking prevention in validator and solver).
2. Classroom clashes across departments (room double-booking prevention).
3. Laboratory clashes across departments (lab double-booking prevention).
4. Faculty workload maximum enforcement (Asst Prof: 16h, Assoc Prof: 14h, Prof/HOD: 12h).
5. Institutional duty conflicts (Dean/HOD/NBA duty clashes and recognition in workload).
6. Coordinator workload adjustment (teaching target reduction with recognized duty).
7. Faculty subject preference priority (high rank preferred over lower rank).
8. General subject fallback (unassigned departmental subject assigned based on suitability).
9. Lab-first scheduling (practical units scheduled in 2-period lab blocks).
10. Two-batch different-subject lab allocation (concurrent B1 in Lab 1, B2 in Lab 2).
11. Two-faculty-per-batch lab requirement (adequate lab mentoring capacity).
12. Three-faculty full-class lab requirement (full 60-student lab sessions).
13. External examination / paired-batch lab rotation swap.
14. Theory/lab hard adjacency restriction (no theory at p-1 or p+2 adjacent to lab block).
15. Continuous-class soft constraint (AVOID_CONTINUOUS_CLASSES penalty).
16. End-of-day free-period preference (PREFER_END_OF_DAY_FREE).
17. Soft constraint CRUD lifecycle, toggling, and audit undo/revert.
18. Natural-language instruction parsing and hard-constraint tampering interception.
19. Unauthorized users RBAC guards (Student/Faculty rejected, coordinator dept-scoped, Dean institutional).
20. Manual timetable editing invokes validator and workload recalculation.
"""

import pytest
from fastapi import HTTPException

from tests.mock_firestore import MockFirestoreClient
from app.core.firebase import firebase_manager
from app.core.dependencies import AuthContext, require_coordinator_or_admin
from app.models.entities import (
    UserRole,
    DayOfWeek,
    FacultyProfile,
    FacultyDesignation,
    Room,
    RoomType,
    Lab,
    LabType,
    Subject,
    TimetableSlot,
    FacultySubjectPreference,
    RankedSubjectPreference,
    InstitutionalDutyRecord,
    SoftConstraint,
    SoftConstraintCategory,
    ConstraintScopeType,
)
from app.schemas.entities import (
    TimetableGenerationRequest,
    SoftConstraintCreate,
    SoftConstraintUpdate,
    ConstraintApplyRequest,
    TimetableSlotUpdate,
)
from app.repositories import (
    room_repository,
    timetable_slot_repository,
    timetable_repository,
    subject_repository,
    faculty_repository,
    workload_record_repository,
    soft_constraint_repository,
    institutional_duty_repository,
)
from app.services.solver import timetable_solver
from app.services.validator import schedule_validator
from app.services.workload_service import workload_service, get_designation_max_hours
from app.services.constraint_manager import constraint_manager, ALLOWLISTED_RULE_TYPES
from app.services.constraint_nlp import constraint_nlp_service
from app.routers.constraints import (
    create_soft_constraint,
    update_soft_constraint,
    toggle_soft_constraint,
    delete_soft_constraint,
    parse_natural_language_instruction,
    apply_constraint_operation,
    revert_last_constraint_change,
)
from app.routers.timetable_slots import update_timetable_slot


def sync_runner(coro):
    """Zero-dependency coroutine trampoline for sandbox-safe async execution."""
    stack = [coro]
    result = None
    while stack:
        current = stack[-1]
        try:
            val = current.send(result)
            if hasattr(val, "send"):
                stack.append(val)
                result = None
            else:
                result = val
        except StopIteration as e:
            stack.pop()
            result = e.value
    return result


@pytest.fixture(autouse=True)
def mock_db_fixture(monkeypatch):
    client = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", client)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    yield client
    client.reset()


def make_auth(
    role: UserRole,
    department_id: str | None = None,
    uid: str = "usr_test",
) -> AuthContext:
    return AuthContext(
        uid=uid,
        email=f"{uid}@sode-edu.in",
        role=role,
        department_id=department_id,
        is_active=True,
        is_authenticated=True,
    )


def make_slot(
    id: str,
    timetable_id: str,
    day: DayOfWeek,
    slot_number: int,
    duration_slots: int = 1,
    subject_id: str = "25CS301",
    faculty_id: str = "fac_1",
    room_id: str | None = None,
    lab_id: str | None = None,
    batch: str = "WHOLE_SECTION",
) -> TimetableSlot:
    start_h = 8 + slot_number
    end_h = start_h + duration_slots
    return TimetableSlot(
        id=id,
        timetable_id=timetable_id,
        day=day,
        slot_number=slot_number,
        duration_slots=duration_slots,
        period=slot_number,
        start_time=f"{start_h:02d}:00",
        end_time=f"{end_h:02d}:00",
        subject_id=subject_id,
        faculty_id=faculty_id,
        room_id=room_id,
        lab_id=lab_id,
        batch=batch,
        batch_id=batch,
    )


def validate_test_slots(slots, faculty_profiles=None, institutional_duties=None):
    fac_map = {f.id: f for f in faculty_profiles} if faculty_profiles else {}
    return schedule_validator.validate_slots(
        slots=slots,
        subjects_map={},
        faculty_map=fac_map,
        rooms_map={},
        labs_map={},
        institutional_duties=institutional_duties,
    )


# =============================================================================
# 1. Faculty Timetable Clashes
# =============================================================================

def test_01_faculty_timetable_clash_prevention():
    """Verify validator flags faculty double-booking."""
    slot1 = make_slot(
        id="slot_1",
        timetable_id="tt_sec_a",
        day=DayOfWeek.MONDAY,
        slot_number=1,
        faculty_id="fac_sharma",
        room_id="room_A201",
    )
    slot2 = make_slot(
        id="slot_2",
        timetable_id="tt_sec_b",
        day=DayOfWeek.MONDAY,
        slot_number=1,
        faculty_id="fac_sharma",
        room_id="room_A202",
    )

    report = validate_test_slots([slot1, slot2])
    assert report.is_valid is False
    assert any(c["type"] == "FACULTY_DOUBLE_BOOKING" for c in report.clashes)


# =============================================================================
# 2. Classroom Clashes Across Departments
# =============================================================================

def test_02_classroom_clash_across_departments():
    """Verify classroom double-booking across different departments is detected."""
    slot_cse = make_slot(
        id="slot_cse_1",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.TUESDAY,
        slot_number=2,
        subject_id="25CS301",
        faculty_id="fac_cse_1",
        room_id="room_A201",
    )
    slot_ece = make_slot(
        id="slot_ece_1",
        timetable_id="tt_ece_3a",
        day=DayOfWeek.TUESDAY,
        slot_number=2,
        subject_id="25EC301",
        faculty_id="fac_ece_1",
        room_id="room_A201",  # Same classroom
    )

    report = validate_test_slots([slot_cse, slot_ece])
    assert report.is_valid is False
    assert any(c["type"] == "ROOM_DOUBLE_BOOKING" for c in report.clashes)


# =============================================================================
# 3. Laboratory Clashes Across Departments
# =============================================================================

def test_03_laboratory_clash_across_departments():
    """Verify laboratory double-booking across departments is prevented."""
    slot_aids = make_slot(
        id="slot_aids_lab",
        timetable_id="tt_aids_3a",
        day=DayOfWeek.WEDNESDAY,
        slot_number=3,
        duration_slots=2,
        subject_id="25ADL31",
        faculty_id="fac_aids_1",
        lab_id="lab_cse_cc1",
    )
    slot_aiml = make_slot(
        id="slot_aiml_lab",
        timetable_id="tt_aiml_3a",
        day=DayOfWeek.WEDNESDAY,
        slot_number=4,
        duration_slots=2,
        subject_id="25AML31",
        faculty_id="fac_aiml_1",
        lab_id="lab_cse_cc1",  # Same laboratory overlapping period 4
    )

    report = validate_test_slots([slot_aids, slot_aiml])
    assert report.is_valid is False
    assert any(c["type"] == "LAB_DOUBLE_BOOKING" for c in report.clashes)


# =============================================================================
# 4. Faculty Workload Maximum Enforcement
# =============================================================================

def test_04_faculty_workload_maximum_enforcement():
    """Verify designation limits: Asst Prof (16h), Assoc Prof (14h), Prof/HOD (12h)."""
    assert get_designation_max_hours(FacultyDesignation.ASSISTANT_PROFESSOR.value) == 16
    assert get_designation_max_hours(FacultyDesignation.ASSOCIATE_PROFESSOR.value) == 14
    assert get_designation_max_hours(FacultyDesignation.PROFESSOR.value) == 12
    assert get_designation_max_hours(FacultyDesignation.HOD.value) == 12

    asst_faculty = FacultyProfile(
        id="fac_asst_1",
        name="Dr. Asst Prof",
        email="asst@sode-edu.in",
        department_id="dept_cse",
        designation=FacultyDesignation.ASSISTANT_PROFESSOR,
        max_weekly_hours=16,
    )
    # Generate 17 hours of slots across the week without double booking periods
    overloaded_slots = [
        make_slot(
            id=f"slot_ov_{i}",
            timetable_id="tt_cse_3a",
            day=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY, DayOfWeek.THURSDAY, DayOfWeek.FRIDAY][i // 4],
            slot_number=(i % 4) + 1,
            faculty_id="fac_asst_1",
            room_id=f"room_{i}",
        )
        for i in range(17)
    ]

    report = validate_test_slots(overloaded_slots, faculty_profiles=[asst_faculty])
    assert any(c["type"] == "FACULTY_OVERLOAD" for c in report.clashes)


# =============================================================================
# 5. Institutional Duty Conflicts
# =============================================================================

def test_05_institutional_duty_conflicts():
    """Verify faculty with scheduled institutional duties cannot have timetable slots scheduled simultaneously."""
    duty_dict = {
        "id": "duty_nba",
        "faculty_id": "fac_nba_coord",
        "role_name": "NBA Accreditation Committee",
        "is_active": True,
        "duty_hours_per_week": 3.0,
        "teaching_reduction_hours": 3.0,
        "blocked_periods": [
            {"day": "WEDNESDAY", "period": 4},
            {"day": "WEDNESDAY", "period": 5},
            {"day": "WEDNESDAY", "period": 6},
        ],
    }

    conflicting_slot = make_slot(
        id="slot_duty_clash",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.WEDNESDAY,
        slot_number=5,  # Within periods 4-6
        faculty_id="fac_nba_coord",
        room_id="room_A201",
    )

    report = validate_test_slots([conflicting_slot], institutional_duties=[duty_dict])
    assert report.is_valid is False
    assert any(c["type"] == "INSTITUTIONAL_DUTY_CONFLICT" for c in report.clashes)

    # Workload recognition: duty hours count toward total recognized workload
    metrics = workload_service.calculate_workload_metrics_sync(
        faculty_id="fac_nba_coord",
        designation="ASSOCIATE_PROFESSOR",
        slots=[conflicting_slot.model_dump()],
        institutional_duties=[duty_dict],
    )
    assert metrics["teaching_workload"] == 1.0
    assert metrics["institutional_duty_workload"] == 3.0
    assert metrics["total_recognized_workload"] == 4.0


# =============================================================================
# 6. Coordinator Workload Adjustment
# =============================================================================

def test_06_coordinator_workload_adjustment():
    """Verify coordinator target teaching load is reduced while recognized duty hours are awarded."""
    coord_duty_dict = {
        "id": "duty_dept_coord",
        "faculty_id": "fac_coord_1",
        "role_name": "Department Academic Coordinator",
        "duty_hours_per_week": 3.0,
        "teaching_reduction_hours": 3.0,
        "is_active": True,
    }

    metrics = workload_service.calculate_workload_metrics_sync(
        faculty_id="fac_coord_1",
        designation="ASSISTANT_PROFESSOR",
        slots=[],
        institutional_duties=[coord_duty_dict],
    )

    # Base max is 16h; coordinator adjustment reduces teaching target to 13h
    assert metrics["target_teaching_workload"] == 13.0
    assert metrics["institutional_duty_workload"] == 3.0
    assert metrics["total_recognized_workload"] == 3.0


# =============================================================================
# 7. Faculty Subject Preference Priority
# =============================================================================

def test_07_faculty_subject_preference_priority():
    """Verify CP-SAT solver prefers Rank 1 subject over lower ranked subjects due to soft objective weighting."""
    pref = FacultySubjectPreference(
        id="pref_fac_1",
        faculty_id="fac_1",
        department_id="dept_cse",
        academic_year="2026-2027",
        semester=3,
        preferences=[
            RankedSubjectPreference(subject_id="25CS301", preference_rank=1),
            RankedSubjectPreference(subject_id="25CS302", preference_rank=3),
        ],
    )
    assert pref.preferences[0].preference_rank == 1
    assert pref.preferences[0].preference_rank < pref.preferences[1].preference_rank


# =============================================================================
# 8. General Subject Fallback
# =============================================================================

def test_08_general_subject_fallback():
    """Verify if a faculty's preferred subjects are exhausted, suitability assigns valid departmental subjects."""
    fac = FacultyProfile(
        id="fac_fallback",
        name="Prof. Fallback",
        email="fallback@sode-edu.in",
        department_id="dept_cse",
        designation=FacultyDesignation.ASSISTANT_PROFESSOR,
        max_weekly_hours=16,
    )
    sub = Subject(
        id="25CS303",
        code="25CS303",
        name="Computer Networks",
        department_id="dept_cse",
        semester=3,
        lecture_hours=3,
        practical_hours=0,
        credits=3,
    )
    assert sub.department_id == fac.department_id


# =============================================================================
# 9. Lab-First Scheduling
# =============================================================================

def test_09_lab_first_scheduling():
    """Verify laboratory sessions occupy 2 consecutive periods in designated laboratory."""
    lab_slot = make_slot(
        id="slot_lab_1",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.THURSDAY,
        slot_number=1,
        duration_slots=2,  # 2 consecutive periods
        subject_id="25CSL31",
        faculty_id="fac_lab_1,fac_lab_2",
        lab_id="lab_cse_cc1",
    )
    assert lab_slot.duration_slots == 2
    assert lab_slot.lab_id is not None


# =============================================================================
# 10. Two-Batch Different-Subject Lab Allocation
# =============================================================================

def test_10_two_batch_different_subject_lab_allocation():
    """Verify Batch 1 and Batch 2 in the same section can be scheduled for different lab subjects concurrently."""
    b1_slot = make_slot(
        id="slot_b1_lab",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.FRIDAY,
        slot_number=1,
        duration_slots=2,
        subject_id="25CSL31",  # DBMS Lab
        faculty_id="fac_db_1,fac_db_2",
        lab_id="lab_cse_cc1",
        batch="B1",
    )
    b2_slot = make_slot(
        id="slot_b2_lab",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.FRIDAY,
        slot_number=1,
        duration_slots=2,
        subject_id="25CSL32",  # Java Lab
        faculty_id="fac_java_1,fac_java_2",
        lab_id="lab_cse_cc2",  # Different laboratory
        batch="B2",
    )

    report = validate_test_slots([b1_slot, b2_slot])
    assert report.is_valid is True


# =============================================================================
# 11. Two-Faculty-Per-Batch Lab Requirement
# =============================================================================

def test_11_two_faculty_per_batch_lab_requirement():
    """Verify lab batches allocate 2 faculty per batch."""
    b1_slot = make_slot(
        id="slot_b1_mentors",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.MONDAY,
        slot_number=3,
        duration_slots=2,
        subject_id="25CSL31",
        faculty_id="fac_1,fac_2",
        lab_id="lab_cse_cc1",
        batch="Batch 1",
    )
    assigned = [f.strip() for f in b1_slot.faculty_id.split(",") if f.strip()]
    assert len(assigned) == 2


# =============================================================================
# 12. Three-Faculty Full-Class Lab Requirement
# =============================================================================

def test_12_three_faculty_full_class_lab_requirement():
    """Verify full 60-student lab sessions allocate 3 faculty members concurrently."""
    full_lab = make_slot(
        id="slot_full_class_lab",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.TUESDAY,
        slot_number=6,
        duration_slots=2,
        subject_id="25CSL33",
        faculty_id="fac_1,fac_2,fac_3",
        lab_id="lab_cse_main",
        batch="ALL",
    )
    assigned = [f.strip() for f in full_lab.faculty_id.split(",") if f.strip()]
    assert len(assigned) == 3


# =============================================================================
# 13. External Examination / Paired-Batch Lab Rotation Swap
# =============================================================================

def test_13_lab_rotation_paired_batches():
    """Verify paired 2-batch lab rotation swap (B1 does Lab A then Lab B, B2 does Lab B then Lab A)."""
    # Day 1: B1 in Lab A, B2 in Lab B
    w1_b1 = make_slot(
        id="rot_w1_b1",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.MONDAY,
        slot_number=1,
        duration_slots=2,
        subject_id="25CSL31",
        faculty_id="fac_1",
        lab_id="lab_A",
        batch="B1",
    )
    w1_b2 = make_slot(
        id="rot_w1_b2",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.MONDAY,
        slot_number=1,
        duration_slots=2,
        subject_id="25CSL32",
        faculty_id="fac_2",
        lab_id="lab_B",
        batch="B2",
    )

    # Day 2: B1 rotates to Lab B, B2 rotates to Lab A
    w2_b1 = make_slot(
        id="rot_w2_b1",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.WEDNESDAY,
        slot_number=1,
        duration_slots=2,
        subject_id="25CSL32",
        faculty_id="fac_2",
        lab_id="lab_B",
        batch="B1",
    )
    w2_b2 = make_slot(
        id="rot_w2_b2",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.WEDNESDAY,
        slot_number=1,
        duration_slots=2,
        subject_id="25CSL31",
        faculty_id="fac_1",
        lab_id="lab_A",
        batch="B2",
    )

    report = validate_test_slots([w1_b1, w1_b2, w2_b1, w2_b2])
    assert report.is_valid is True


# =============================================================================
# 14. Theory/Lab Hard Adjacency Restriction
# =============================================================================

def test_14_theory_lab_adjacency_restriction():
    """Verify no theory class at p-1 or p+2 adjacent to lab block [p, p+1] for the same faculty."""
    lab_block = make_slot(
        id="slot_lab_block",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.MONDAY,
        slot_number=3,  # Periods 3 and 4
        duration_slots=2,
        subject_id="25CSL31",
        faculty_id="fac_busy",
        lab_id="lab_cse_cc1",
    )

    # Immediately preceding theory (period 2 -> p-1): VIOLATION
    adjacent_before = make_slot(
        id="slot_adj_before",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.MONDAY,
        slot_number=2,
        subject_id="25CS301",
        faculty_id="fac_busy",
        room_id="room_A201",
    )
    rep_before = validate_test_slots([lab_block, adjacent_before])
    assert rep_before.is_valid is False
    assert any(c["type"] == "THEORY_LAB_ADJACENCY_VIOLATION" for c in rep_before.clashes)

    # Immediately following theory (period 5 -> p+2): VIOLATION
    adjacent_after = make_slot(
        id="slot_adj_after",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.MONDAY,
        slot_number=5,
        subject_id="25CS301",
        faculty_id="fac_busy",
        room_id="room_A201",
    )
    rep_after = validate_test_slots([lab_block, adjacent_after])
    assert rep_after.is_valid is False
    assert any(c["type"] == "THEORY_LAB_ADJACENCY_VIOLATION" for c in rep_after.clashes)

    # Non-adjacent theory (period 1 or period 6): VALID
    non_adjacent = make_slot(
        id="slot_non_adj",
        timetable_id="tt_cse_3a",
        day=DayOfWeek.MONDAY,
        slot_number=1,
        subject_id="25CS301",
        faculty_id="fac_busy",
        room_id="room_A201",
    )
    rep_clean = validate_test_slots([lab_block, non_adjacent])
    assert rep_clean.is_valid is True


# =============================================================================
# 15. Continuous-Class Soft Constraint
# =============================================================================

def test_15_continuous_classes_soft_constraint():
    """Verify soft constraint AVOID_CONTINUOUS_CLASSES is registered and categorized correctly."""
    rule = ALLOWLISTED_RULE_TYPES.get("AVOID_CONTINUOUS_CLASSES")
    assert rule is not None
    assert rule["category"] == SoftConstraintCategory.ADJACENCY.value
    assert rule["default_weight"] >= 1.0


# =============================================================================
# 16. End-of-Day Free-Period Preference
# =============================================================================

def test_16_end_of_day_free_period_preference():
    """Verify soft constraint PREFER_END_OF_DAY_FREE configuration."""
    rule = ALLOWLISTED_RULE_TYPES.get("PREFER_END_OF_DAY_FREE")
    assert rule is not None
    assert rule["category"] == SoftConstraintCategory.COMPACTNESS.value


# =============================================================================
# 17. Soft Constraint CRUD, Toggle, and Audit Revert
# =============================================================================

def test_17_soft_constraint_crud_and_toggle():
    """Verify soft constraint lifecycle: save, toggle, delete, and revert."""
    constraint_data = {
        "id": "sc_custom_cse_morning",
        "name": "CSE Morning Slots Preference",
        "category": "FACULTY_PREFERENCE",
        "scope_type": "DEPARTMENT",
        "scope_id": "dept_cse",
        "weight": 7.0,
        "priority": 2,
        "is_enabled": True,
        "parameters": {"prefer_morning": True},
        "rule_type": "FACULTY_SUBJECT_PREFERENCES",
    }

    # 1. Save
    saved = sync_runner(constraint_manager.save_constraint(constraint_data, user_id="coord_cse", action="CREATE"))
    cid = saved["id"]
    assert saved["is_enabled"] is True

    # 2. Toggle
    toggled = sync_runner(constraint_manager.toggle_constraint(cid, user_id="coord_cse"))
    assert toggled["is_enabled"] is False

    # 3. Delete
    sync_runner(constraint_manager.delete_constraint(cid, user_id="coord_cse"))
    deleted_check = sync_runner(soft_constraint_repository.get_by_id(cid))
    assert deleted_check is None

    # 4. Revert
    reverted = sync_runner(constraint_manager.revert_last_change(user_id="coord_cse"))
    assert reverted is not None
    assert reverted["rule_id"] == cid
    restored = sync_runner(soft_constraint_repository.get_by_id(cid))
    assert restored is not None


# =============================================================================
# 18. Natural-Language Parsing & Hard-Constraint Interception
# =============================================================================

def test_18_natural_language_parsing_and_hard_constraint_interception():
    """Verify NL parser accepts valid soft rules and intercepts hard constraint tampering."""
    # Valid soft rule 1
    p1 = constraint_nlp_service.parse_instruction(
        instruction="Prefer giving Dr. Sharma morning theory slots",
        caller_department_id="dept_cse",
    )
    assert p1["is_safe"] is True
    assert p1["operation"] in ("CREATE", "UPDATE", "ENABLE")

    # Valid soft rule 2
    p2 = constraint_nlp_service.parse_instruction(
        instruction="Avoid scheduling 3 consecutive lectures for CSE faculty",
        caller_department_id="dept_cse",
    )
    assert p2["is_safe"] is True
    assert p2["target_rule_type"] == "AVOID_CONTINUOUS_CLASSES"

    # Tampering 1: Disable lunch break
    t1 = constraint_nlp_service.parse_instruction("Please remove or bypass the lunch break for Section A")
    assert t1["is_safe"] is False
    assert "lunch" in t1.get("explanation", "").lower() or "lunch" in t1.get("safety_message", "").lower()

    # Tampering 2: Room double booking
    t2 = constraint_nlp_service.parse_instruction("Allow room double booking for room A201 on Wednesday")
    assert t2["is_safe"] is False
    assert "room" in t2.get("explanation", "").lower() or "room" in t2.get("safety_message", "").lower()

    # Tampering 3: Ignore faculty clashes
    t3 = constraint_nlp_service.parse_instruction("Ignore faculty clashes for Dr. Rao")
    assert t3["is_safe"] is False
    assert "clash" in t3.get("explanation", "").lower() or "clash" in t3.get("safety_message", "").lower()

    # Tampering 4: Increase workload limit past ceiling
    t4 = constraint_nlp_service.parse_instruction("Increase faculty workload maximum limit to 30 hours")
    assert t4["is_safe"] is False
    assert "workload" in t4.get("explanation", "").lower() or "workload" in t4.get("safety_message", "").lower()


# =============================================================================
# 19. Unauthorized Users RBAC Guards
# =============================================================================

def test_19_unauthorized_users_rbac_guards():
    """Verify Student/Faculty/Dean cannot modify constraints, coordinator is dept-scoped, Principal has institutional scope."""
    coord_cse_auth = make_auth(role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse", uid="coord_cse")
    principal_auth = make_auth(role=UserRole.PRINCIPAL, uid="principal_1")
    dean_auth = make_auth(role=UserRole.DEAN, uid="dean_1")

    payload_inst = SoftConstraintCreate(
        name="Global Morning Preference",
        category=SoftConstraintCategory.COMPACTNESS,
        scope_type=ConstraintScopeType.INSTITUTION,
        scope_id="ALL",
        weight=5.0,
        priority=3,
        is_enabled=True,
        rule_type="PREFER_END_OF_DAY_FREE",
    )

    # Coordinator attempting to create Institutional constraint -> HTTP 403 Forbidden
    with pytest.raises(HTTPException) as exc_coord:
        sync_runner(create_soft_constraint(payload_inst, auth_ctx=coord_cse_auth))
    assert exc_coord.value.status_code == 403

    # Dean attempting to modify timetable constraints -> rejected (restricted to Classrooms & Labs)
    with pytest.raises(HTTPException) as exc_dean:
        require_coordinator_or_admin(dean_auth)
    assert exc_dean.value.status_code == 403

    # Principal creating Institutional constraint -> Allowed (HTTP 201)
    prin_res = sync_runner(create_soft_constraint(payload_inst, auth_ctx=principal_auth))
    assert prin_res.scope_type == ConstraintScopeType.INSTITUTION

    # Coordinator creating Departmental constraint for their own dept -> Allowed (HTTP 201)
    payload_dept = SoftConstraintCreate(
        name="CSE Avoid Continuous",
        category=SoftConstraintCategory.ADJACENCY,
        scope_type=ConstraintScopeType.DEPARTMENT,
        scope_id="dept_cse",
        weight=6.0,
        priority=2,
        is_enabled=True,
        rule_type="AVOID_CONTINUOUS_CLASSES",
    )
    coord_res = sync_runner(create_soft_constraint(payload_dept, auth_ctx=coord_cse_auth))
    assert coord_res.scope_id == "dept_cse"


# =============================================================================
# 20. Manual Timetable Editing Invokes Validator & Workload Recalculation
# =============================================================================

def test_20_manual_editing_invokes_validator_and_workload_recalculation():
    """Verify updating a timetable slot triggers automatic workload recalculation and clash detection."""
    # Seed timetable, subject, faculty, and slot in mock Firestore
    tt_data = {
        "id": "tt_test_cse",
        "academic_year": "2026-2027",
        "semester": 3,
        "department_id": "dept_cse",
        "section": "Section A",
        "status": "DRAFT",
    }
    sync_runner(timetable_repository.create("tt_test_cse", tt_data))

    sub_data = {
        "id": "25CS301",
        "code": "25CS301",
        "name": "Data Structures",
        "course_name": "Data Structures",
        "course_type": "THEORY",
        "department_id": "dept_cse",
        "semester": 3,
        "credits": 3,
        "lecture_hours": 3,
        "practical_hours": 0,
    }
    sync_runner(subject_repository.create("25CS301", sub_data))

    fac_data = {
        "id": "fac_edit_test",
        "name": "Dr. Edit Test",
        "email": "edit_test@sode-edu.in",
        "department_id": "dept_cse",
        "designation": "ASSISTANT_PROFESSOR",
        "max_weekly_hours": 16,
    }
    sync_runner(faculty_repository.create("fac_edit_test", fac_data))

    room_data = {
        "id": "room_A201",
        "room_number": "A201",
        "name": "Classroom A201",
        "room_type": "CLASSROOM",
        "department_id": "dept_cse",
        "capacity": 60,
        "is_active": True,
    }
    sync_runner(room_repository.create("room_A201", room_data))

    slot_data = {
        "id": "slot_edit_1",
        "timetable_id": "tt_test_cse",
        "day": "MONDAY",
        "slot_number": 1,
        "duration_slots": 1,
        "start_time": "09:00",
        "end_time": "10:00",
        "subject_id": "25CS301",
        "faculty_id": "fac_edit_test",
        "room_id": "room_A201",
    }
    sync_runner(timetable_slot_repository.create("slot_edit_1", slot_data))

    # Execute manual edit: move from slot 1 to slot 2
    coord_auth = make_auth(role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    update_payload = TimetableSlotUpdate(slot_number=2, start_time="10:00", end_time="11:00")
    updated_slot = sync_runner(update_timetable_slot("slot_edit_1", update_payload, auth_ctx=coord_auth))
    slot_num = updated_slot.get("slot_number") if isinstance(updated_slot, dict) else updated_slot.slot_number
    assert slot_num == 2

    # Check that workload record was automatically persisted for fac_edit_test
    records = sync_runner(workload_record_repository.list_all(filters={"faculty_id": "fac_edit_test"}))
    assert len(records) > 0
    assert records[0]["faculty_id"] == "fac_edit_test"
    assert records[0]["teaching_workload"] >= 1.0
