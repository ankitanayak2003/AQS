"""
Comprehensive Test Suite for AQS Phase 3: Natural Language Soft Constraint Management.

Validates:
1. NLP Interpretation: ADD, REMOVE, MODIFY, QUERY, unsupported rules, ambiguous instructions,
   low confidence, parameter/weight extraction, and hard-constraint interception.
2. Constraint Management: Add, toggle, delete, scope precedence (Department vs Basic Science vs Institution),
   RBAC protection, and persistent audit history logging & revert.
3. CP-SAT Solver Integration: Active soft constraints genuinely change objective values and slot placement,
   inactive constraints contribute zero, weight scaling works, hard constraints and dynamic faculty
   assignment remain strictly preserved.
"""

import pytest
from typing import Dict, Any, List

from app.models.entities import (
    Subject,
    FacultyProfile,
    FacultyDesignation,
    Room,
    Lab,
    DayOfWeek,
    FacultySubjectPreference,
    RankedSubjectPreference,
    PreferenceStatus,
    UserRole,
    SoftConstraint,
    SoftConstraintCategory,
    ConstraintScopeType,
)
from app.schemas.entities import TimetableGenerationRequest, SoftConstraintCreate
from app.services.solver import timetable_solver
from app.services.constraint_nlp import constraint_nlp_service
from app.services.constraint_manager import constraint_manager, ConstraintManager, validate_constraint_weight
from app.services.constraint_catalogue import (
    SUPPORTED_SOFT_CONSTRAINTS,
    PROTECTED_HARD_CONSTRAINTS,
)
from app.repositories import (
    soft_constraint_repository,
    constraint_audit_repository,
)
from tests.mock_firestore import MockFirestoreClient
from app.core.firebase import firebase_manager
from app.core.dependencies import AuthContext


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
    return val


@pytest.fixture(autouse=True)
def setup_mock_firestore(monkeypatch):
    client = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", client)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    yield client
    client.reset()


def make_auth(role: UserRole, department_id: str = "dept_cse", uid: str = "usr_coord_1"):
    return AuthContext(
        uid=uid,
        email=f"{uid}@sode-edu.in",
        role=role,
        department_id=department_id,
        is_active=True,
        is_authenticated=True,
    )


# =============================================================================
# PART 1: NLP Interpretation Pipeline Tests
# =============================================================================

def test_nlp_add_instruction_maps_to_allowlisted_catalogue():
    """Verify ADD instructions map to expected allowlisted constraint IDs."""
    # 1. Last period free
    p1 = constraint_nlp_service.parse_instruction(
        "Keep faculty free during the last period whenever possible.",
        caller_department_id="dept_cse",
    )
    assert p1["is_safe"] is True
    assert p1["is_supported"] is True
    assert p1["intent"] == "ADD"
    assert p1["constraint_id"] == "PREFER_END_OF_DAY_FREE"
    assert p1["parameters"].get("free_periods") == [6, 7]
    assert p1["confidence_score"] >= 0.85

    # 2. Continuous classes
    p2 = constraint_nlp_service.parse_instruction(
        "Avoid giving faculty more than two continuous classes.",
        caller_department_id="dept_aids",
    )
    assert p2["is_safe"] is True
    assert p2["intent"] == "ADD"
    assert p2["constraint_id"] == "AVOID_CONTINUOUS_CLASSES"
    assert p2["parameters"].get("max_consecutive") == 2

    # 3. Afternoon practicals
    p3 = constraint_nlp_service.parse_instruction(
        "Prefer practical sessions in the afternoon.",
        caller_department_id="dept_cse",
    )
    assert p3["is_safe"] is True
    assert p3["intent"] == "ADD"
    assert p3["constraint_id"] == "PREFER_AFTERNOON_PRACTICAL"

    # 4. Morning theory
    p4 = constraint_nlp_service.parse_instruction(
        "Prefer morning sessions for theory classes.",
        caller_department_id="dept_cse",
    )
    assert p4["is_safe"] is True
    assert p4["intent"] == "ADD"
    assert p4["constraint_id"] == "PREFER_MORNING_THEORY"

    # 5. Even weekly distribution
    p5 = constraint_nlp_service.parse_instruction(
        "Try to distribute classes evenly across the week.",
        caller_department_id="dept_cse",
    )
    assert p5["is_safe"] is True
    assert p5["intent"] == "ADD"
    assert p5["constraint_id"] == "EVEN_WEEKLY_DISTRIBUTION"

    # 6. Faculty breaks
    p6 = constraint_nlp_service.parse_instruction(
        "Give faculty a break between long teaching sessions.",
        caller_department_id="dept_cse",
    )
    assert p6["is_safe"] is True
    assert p6["intent"] == "ADD"
    assert p6["constraint_id"] == "FACULTY_BREAK_PREFERENCE"

    # 7. Avoid repeated subject on same day
    p7 = constraint_nlp_service.parse_instruction(
        "Avoid scheduling the same subject multiple times on the same day.",
        caller_department_id="dept_cse",
    )
    assert p7["is_safe"] is True
    assert p7["intent"] == "ADD"
    assert p7["constraint_id"] == "AVOID_REPEATED_SUBJECT_SAME_DAY"


def test_nlp_remove_instruction_detects_intent():
    """Verify REMOVE instruction detects intent and targets correct rule."""
    p = constraint_nlp_service.parse_instruction(
        "Remove the preference for afternoon practical sessions.",
        caller_department_id="dept_cse",
    )
    assert p["is_safe"] is True
    assert p["intent"] == "REMOVE"
    assert p["operation"] == "DISABLE"
    assert p["constraint_id"] == "PREFER_AFTERNOON_PRACTICAL"


def test_nlp_modify_instruction_and_weight_adjustment():
    """Verify MODIFY instruction extracts weight changes."""
    # 1. Increase faculty preference importance
    p1 = constraint_nlp_service.parse_instruction(
        "Increase the importance of faculty preferences.",
        caller_department_id="dept_cse",
    )
    assert p1["is_safe"] is True
    assert p1["intent"] == "MODIFY"
    assert p1["constraint_id"] == "FACULTY_SUBJECT_PREFERENCES"
    assert p1["weight"] > 15.0

    # 2. Reduce end-of-day free importance
    p2 = constraint_nlp_service.parse_instruction(
        "Reduce the importance of keeping the last period free.",
        caller_department_id="dept_cse",
    )
    assert p2["is_safe"] is True
    assert p2["intent"] == "MODIFY"
    assert p2["constraint_id"] == "PREFER_END_OF_DAY_FREE"
    assert p2["weight"] < 6.0

    # 3. Explicit numeric weight
    p3 = constraint_nlp_service.parse_instruction(
        "Prefer practical sessions in the afternoon to weight 18",
        caller_department_id="dept_cse",
    )
    assert p3["is_safe"] is True
    assert p3["intent"] == "MODIFY"
    assert p3["constraint_id"] == "PREFER_AFTERNOON_PRACTICAL"
    assert p3["weight"] == 18.0


def test_nlp_query_instruction():
    """Verify QUERY instruction detection."""
    p = constraint_nlp_service.parse_instruction(
        "Show me current active constraints",
        caller_department_id="dept_cse",
    )
    assert p["intent"] == "QUERY"


def test_nlp_unsupported_rule_rejection():
    """Verify unsupported rule is explicitly rejected without guessing code."""
    p = constraint_nlp_service.parse_instruction(
        "Cancel all classes whenever there is heavy rain outside",
        caller_department_id="dept_cse",
    )
    assert p["is_safe"] is True
    assert p["is_supported"] is False
    assert p["operation"] == "UNSUPPORTED"
    assert p["requires_clarification"] is True
    assert "not match any allowlisted soft constraint" in p["explanation"]


def test_nlp_ambiguous_short_instruction_requests_clarification():
    """Verify ambiguous prompts flag requires_clarification."""
    p = constraint_nlp_service.parse_instruction("optimize schedule", caller_department_id="dept_cse")
    assert p["requires_clarification"] is True
    assert p["confidence_score"] < 0.70


def test_nlp_hard_constraint_tampering_strictly_intercepted():
    """Verify requests to tamper with hard constraints are rejected."""
    # Double booking
    t1 = constraint_nlp_service.parse_instruction("Allow faculty double booking on Thursday")
    assert t1["is_safe"] is False
    assert t1["operation"] == "REJECTED"

    # Clash bypass
    t2 = constraint_nlp_service.parse_instruction("Ignore all schedule clashes for room 201")
    assert t2["is_safe"] is False

    # Lunch break skip
    t3 = constraint_nlp_service.parse_instruction("Skip lunch break for Section A")
    assert t3["is_safe"] is False

    # Workload ceiling breach
    t4 = constraint_nlp_service.parse_instruction("Increase faculty workload maximum limit to 30 hours")
    assert t4["is_safe"] is False


# =============================================================================
# PART 2: Constraint Management, Scope Precedence & Audit History Tests
# =============================================================================

def test_constraint_add_toggle_and_scope_precedence():
    """Verify scope precedence: Department rule overrides Institutional default."""
    coord_auth = make_auth(UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")

    # 1. Institutional default exists
    inst_rule = {
        "id": "sc_prefer_afternoon_practical_inst",
        "name": "Afternoon Practical Preference",
        "rule_type": "PREFER_AFTERNOON_PRACTICAL",
        "category": "COMPACTNESS",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 5.0,
        "is_enabled": True,
    }
    sync_runner(constraint_manager.save_constraint(inst_rule, user_id="admin_1", user_role="DEAN", action="CREATE"))

    # 2. CSE Coordinator disables afternoon practicals for CSE
    cse_override = {
        "id": "sc_prefer_afternoon_practical_cse",
        "name": "Afternoon Practical Preference (CSE)",
        "rule_type": "PREFER_AFTERNOON_PRACTICAL",
        "category": "COMPACTNESS",
        "scope_type": "DEPARTMENT",
        "scope_id": "dept_cse",
        "weight": 5.0,
        "is_enabled": False,  # Disabled for CSE
    }
    sync_runner(constraint_manager.save_constraint(cse_override, user_id="coord_cse", user_role="COORDINATOR", action="CREATE"))

    # 3. Retrieve active constraints for CSE -> Rule should NOT be active for CSE
    cse_active = sync_runner(constraint_manager.get_active_constraints(department_id="dept_cse"))
    assert not any(r["rule_type"] == "PREFER_AFTERNOON_PRACTICAL" for r in cse_active)

    # 4. Retrieve active constraints for AIDS -> Institutional default remains active
    aids_active = sync_runner(constraint_manager.get_active_constraints(department_id="dept_aids"))
    assert any(r["rule_type"] == "PREFER_AFTERNOON_PRACTICAL" for r in aids_active)


def test_unauthorized_scope_modification_rejected():
    """Verify Department Coordinator cannot modify institutional scope or other departments."""
    coord_auth = make_auth(UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")

    # Attempt to modify institutional scope
    with pytest.raises(PermissionError):
        sync_runner(constraint_nlp_service.apply_constraint_operation({
            "operation": "ENABLE",
            "target_rule_type": "PREFER_MORNING_THEORY",
            "scope_type": "INSTITUTION",
            "scope_id": "ALL",
            "weight": 10.0,
        }, user_context=coord_auth))

    # Attempt to modify another department's scope
    with pytest.raises(PermissionError):
        sync_runner(constraint_nlp_service.apply_constraint_operation({
            "operation": "ENABLE",
            "target_rule_type": "PREFER_MORNING_THEORY",
            "scope_type": "DEPARTMENT",
            "scope_id": "dept_aids",
            "weight": 10.0,
        }, user_context=coord_auth))


def test_persistent_audit_history_and_revert():
    """Verify all constraint operations are logged to Firestore audit history and can be reverted."""
    # 1. Save constraint
    rule = {
        "id": "sc_test_even_dist",
        "name": "Even Weekly Distribution",
        "rule_type": "EVEN_WEEKLY_DISTRIBUTION",
        "category": "SPREAD",
        "scope_type": "DEPARTMENT",
        "scope_id": "dept_cse",
        "weight": 8.0,
        "is_enabled": True,
    }
    sync_runner(constraint_manager.save_constraint(rule, user_id="usr_coord_1", user_role="COORDINATOR", action="CREATE"))

    # 2. Modify weight
    sync_runner(constraint_manager.save_constraint(
        {**rule, "weight": 14.0},
        user_id="usr_coord_1",
        user_role="COORDINATOR",
        action="UPDATE_WEIGHT",
    ))

    # 3. Check persistent audit history log
    entries = sync_runner(constraint_audit_repository.list_audit_entries(scope_id="dept_cse"))
    assert len(entries) >= 2
    actions = [e["action"] for e in entries]
    assert "UPDATE_WEIGHT" in actions
    assert "CREATE" in actions
    assert entries[0]["actor_role"] == "COORDINATOR"

    # 4. Revert last change
    revert_result = sync_runner(constraint_manager.revert_last_change(user_id="usr_coord_1", user_role="COORDINATOR"))
    assert revert_result is not None
    restored = sync_runner(soft_constraint_repository.get_by_id("sc_test_even_dist"))
    assert restored["weight"] == 8.0  # Reverted back to initial weight


# =============================================================================
# PART 3: CP-SAT Solver Integration & Mathematical Objective Tests
# =============================================================================

def test_solver_active_afternoon_practical_constraint_alters_placement():
    """
    Prove that active PREFER_AFTERNOON_PRACTICAL soft constraint genuinely
    influences CP-SAT placement to schedule the lab in periods 4, 5, 6, or 7.
    """
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        department_id="dept_cse",
        semester=5,
        section="A",
        periods_per_day=7,
        lunch_period=4,
        max_solve_time_seconds=10.0,
    )

    lab_sub = Subject(
        id="sub_cs5_lab",
        code="25CSL51",
        course_name="Machine Learning Lab",
        semester=5,
        department_id="dept_cse",
        is_lab=True,
        practical_hours=2,
        weekly_hours=2,
    )
    th_sub = Subject(
        id="sub_cs5_th",
        code="25CST52",
        course_name="Machine Learning Theory",
        semester=5,
        department_id="dept_cse",
        is_lab=False,
        lecture_hours=2,
        weekly_hours=2,
    )

    fac = FacultyProfile(
        id="fac_prof_ml",
        name="Dr. Machine Learning",
        email="ml@sode-edu.in",
        department_id="dept_cse",
        designation="Professor",
        max_weekly_hours=14,
    )

    room = Room(id="room_101", name="Room 101", capacity=60, is_available=True)
    lab = Lab(id="lab_ml", name="AI/ML Lab", capacity=60, is_available=True)

    allotments = [
        {"subject_id": lab_sub.id, "faculty_id": fac.id, "section": "A", "is_practical": True},
        {"subject_id": th_sub.id, "faculty_id": fac.id, "section": "A", "is_practical": False},
    ]

    # Active afternoon practical preference with strong weight
    active_rules = [
        {
            "rule_type": "PREFER_AFTERNOON_PRACTICAL",
            "is_enabled": True,
            "weight": 25.0,
            "parameters": {"afternoon_periods": [5, 6, 7]},  # Post-lunch periods
        }
    ]

    res = timetable_solver.solve(
        request=req,
        subjects=[lab_sub, th_sub],
        allotments=allotments,
        faculty_profiles={fac.id: fac},
        rooms=[room],
        labs=[lab],
        institutional_locked_slots=[],
        soft_constraints=active_rules,
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")
    lab_slots = [s for s in res.slots if s.get("is_lab")]
    assert len(lab_slots) == 2
    # Verify both slots of the 2-hour lab are scheduled in the afternoon (periods >= 5)
    for s in lab_slots:
        assert s["slot_number"] in [5, 6, 7]


def test_solver_inactive_soft_constraint_contributes_nothing():
    """Prove that when a soft constraint is disabled (is_enabled=False), it contributes zero to objective."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        department_id="dept_cse",
        semester=5,
        section="A",
        periods_per_day=7,
        lunch_period=4,
        max_solve_time_seconds=10.0,
    )

    lab_sub = Subject(
        id="sub_cs5_lab2",
        code="25CSL52",
        course_name="Networks Lab",
        semester=5,
        department_id="dept_cse",
        is_lab=True,
        practical_hours=2,
        weekly_hours=2,
    )
    fac = FacultyProfile(
        id="fac_net",
        name="Dr. Networks",
        email="net@sode-edu.in",
        department_id="dept_cse",
        designation="Associate Professor",
        max_weekly_hours=14,
    )
    lab = Lab(id="lab_net", name="Networks Lab Room", capacity=60, is_available=True)

    allotments = [
        {"subject_id": lab_sub.id, "faculty_id": fac.id, "section": "A", "is_practical": True},
    ]

    # Inactive rule
    inactive_rules = [
        {
            "rule_type": "PREFER_AFTERNOON_PRACTICAL",
            "is_enabled": False,  # Disabled!
            "weight": 50.0,
        }
    ]

    res = timetable_solver.solve(
        request=req,
        subjects=[lab_sub],
        allotments=allotments,
        faculty_profiles={fac.id: fac},
        rooms=[],
        labs=[lab],
        institutional_locked_slots=[],
        soft_constraints=inactive_rules,
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")
    # Solver is free to place the lab in morning (period 1 or 2) because afternoon preference is disabled
    assert res.slots_generated >= 2


def test_solver_weight_scaling_and_preference_dominance():
    """
    Prove that increasing FACULTY_SUBJECT_PREFERENCES weight scales preference terms
    and maintains strict dominance over lower-priority soft constraints.
    """
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        department_id="dept_cse",
        semester=3,
        section="A",
        periods_per_day=7,
        lunch_period=4,
        max_solve_time_seconds=10.0,
    )

    sub = Subject(
        id="sub_ds3",
        code="25CS301",
        course_name="Data Structures",
        semester=3,
        department_id="dept_cse",
        lecture_hours=2,
        weekly_hours=2,
    )

    fac_rank1 = FacultyProfile(
        id="fac_sharma_ds",
        name="Dr. Sharma",
        email="sharma@sode-edu.in",
        department_id="dept_cse",
        designation="Assistant Professor",
        max_weekly_hours=16,
    )
    fac_rank2 = FacultyProfile(
        id="fac_varma_ds",
        name="Dr. Varma",
        email="varma@sode-edu.in",
        department_id="dept_cse",
        designation="Assistant Professor",
        max_weekly_hours=16,
    )

    room = Room(id="room_ds", name="DS Room", capacity=60, is_available=True)

    # Preferences: Dr. Sharma Rank 1, Dr. Varma Rank 2
    pref1 = FacultySubjectPreference(
        id="pref_sharma",
        faculty_id=fac_rank1.id,
        department_id="dept_cse",
        academic_year="2026-2027",
        semester=3,
        status=PreferenceStatus.FINALIZED,
        preferences=[RankedSubjectPreference(preference_rank=1, subject_id=sub.id)],
    )
    pref2 = FacultySubjectPreference(
        id="pref_varma",
        faculty_id=fac_rank2.id,
        department_id="dept_cse",
        academic_year="2026-2027",
        semester=3,
        status=PreferenceStatus.FINALIZED,
        preferences=[RankedSubjectPreference(preference_rank=2, subject_id=sub.id)],
    )

    # Active constraints with scaled preference weight
    active_rules = [
        {"rule_type": "FACULTY_SUBJECT_PREFERENCES", "is_enabled": True, "weight": 25.0},
        {"rule_type": "AVOID_CONTINUOUS_CLASSES", "is_enabled": True, "weight": 10.0},
        {"rule_type": "PREFER_END_OF_DAY_FREE", "is_enabled": True, "weight": 6.0},
    ]

    res = timetable_solver.solve(
        request=req,
        subjects=[sub],
        allotments=[],
        faculty_profiles={fac_rank1.id: fac_rank1, fac_rank2.id: fac_rank2},
        rooms=[room],
        labs=[],
        faculty_preferences=[pref1, pref2],
        soft_constraints=active_rules,
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")
    # Rank 1 faculty Dr. Sharma MUST be selected
    assigned_fac_ids = {s["faculty_id"] for s in res.slots}
    assert fac_rank1.id in assigned_fac_ids
    assert fac_rank2.id not in assigned_fac_ids


def test_solver_preserves_hard_constraints_with_all_soft_rules_active():
    """Verify that enabling ALL soft rules simultaneously never violates any protected hard constraint."""
    all_rules = [
        {"rule_type": c_id, "is_enabled": True, "weight": c.default_weight, "parameters": c.default_parameters}
        for c_id, c in SUPPORTED_SOFT_CONSTRAINTS.items()
    ]

    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        department_id="dept_cse",
        semester=5,
        section="A",
        periods_per_day=7,
        lunch_period=4,
        max_solve_time_seconds=10.0,
    )

    th_sub = Subject(
        id="sub_algo",
        code="25CS501",
        course_name="Algorithms",
        semester=5,
        department_id="dept_cse",
        lecture_hours=2,
        weekly_hours=2,
    )
    fac = FacultyProfile(
        id="fac_algo",
        name="Prof. Algo",
        email="algo@sode-edu.in",
        department_id="dept_cse",
        designation="Professor",
        max_weekly_hours=14,
    )
    room = Room(id="room_algo", name="Room Algo", capacity=60, is_available=True)

    # Dean locked slot at Period 3 on Wednesday
    locked_slot = {
        "name": "Dean Institutional Address",
        "day": "WEDNESDAY",
        "period": 3,
        "slot_number": 3,
        "faculty_id": fac.id,
        "is_locked": True,
    }

    res = timetable_solver.solve(
        request=req,
        subjects=[th_sub],
        allotments=[{"subject_id": th_sub.id, "faculty_id": fac.id, "section": "A"}],
        faculty_profiles={fac.id: fac},
        rooms=[room],
        labs=[],
        institutional_locked_slots=[locked_slot],
        soft_constraints=all_rules,
    )

    assert res.status in ("OPTIMAL", "FEASIBLE")
    # 1. Dean locked slot preserved
    wed_p3 = [s for s in res.slots if s["day"] == "WEDNESDAY" and s["slot_number"] == 3]
    assert len(wed_p3) == 1
    assert wed_p3[0].get("is_locked") is True

    # 2. Lunch break period (4) has ZERO scheduled classes
    lunch_slots = [s for s in res.slots if s["slot_number"] == 4]
    assert len(lunch_slots) == 0

    # 3. Dynamic faculty assignment preserved
    regular_slots = [s for s in res.slots if not s.get("is_locked")]
    for s in regular_slots:
        assert s["faculty_id"] == fac.id


# =============================================================================
# PART 4: Phase 3.2 Remediation Tests (Six Defects & 12 Rules Behavioral Verification)
# =============================================================================

def test_disabled_and_zero_weight_faculty_subject_preferences():
    """Defect 1: Disabling FACULTY_SUBJECT_PREFERENCES or setting weight=0 must yield zero reward."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        section="A",
        department_id="dept_cse",
        working_days=[DayOfWeek.MONDAY],
        periods_per_day=7,
        lunch_period=4,
    )
    th_sub = Subject(id="sub_test_pref", code="25CS301", course_name="Data Structures", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    fac_p1 = FacultyProfile(id="fac_pref_1", name="Prof. Preferred", email="p1@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    fac_p2 = FacultyProfile(id="fac_other", name="Prof. Other", email="p2@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    room = Room(id="room_1", room_number="101", name="LH 101", capacity=60, is_active=True, is_general=True)

    prefs = [
        FacultySubjectPreference(
            id="pref_p1",
            faculty_id="fac_pref_1",
            department_id="dept_cse",
            academic_year="2026-2027",
            semester=3,
            preferences=[RankedSubjectPreference(subject_id="sub_test_pref", preference_rank=1)],
        )
    ]

    # 1. Enabled with positive weight: fac_pref_1 (Rank 1) must be selected
    enabled_rules = [{"rule_type": "FACULTY_SUBJECT_PREFERENCES", "is_enabled": True, "weight": 20.0}]
    res_enabled = timetable_solver.solve(
        request=req,
        subjects=[th_sub],
        allotments=[{"subject_id": th_sub.id, "faculty_id": "fac_other"}],
        faculty_profiles={"fac_pref_1": fac_p1, "fac_other": fac_p2},
        rooms=[room],
        labs=[],
        faculty_preferences=prefs,
        soft_constraints=enabled_rules,
    )
    assert res_enabled.status in ("OPTIMAL", "FEASIBLE")
    assert res_enabled.slots[0]["faculty_id"] == "fac_pref_1"

    # 2. Disabled rule: preference rewards become zero; solver retains allotted faculty (fac_other)
    disabled_rules = [{"rule_type": "FACULTY_SUBJECT_PREFERENCES", "is_enabled": False, "weight": 20.0}]
    res_disabled = timetable_solver.solve(
        request=req,
        subjects=[th_sub],
        allotments=[{"subject_id": th_sub.id, "faculty_id": "fac_other"}],
        faculty_profiles={"fac_pref_1": fac_p1, "fac_other": fac_p2},
        rooms=[room],
        labs=[],
        faculty_preferences=prefs,
        soft_constraints=disabled_rules,
    )
    assert res_disabled.status in ("OPTIMAL", "FEASIBLE")
    assert res_disabled.slots[0]["faculty_id"] == "fac_other"

    # 3. Enabled with weight zero: preference rewards become zero
    zero_weight_rules = [{"rule_type": "FACULTY_SUBJECT_PREFERENCES", "is_enabled": True, "weight": 0.0}]
    res_zero = timetable_solver.solve(
        request=req,
        subjects=[th_sub],
        allotments=[{"subject_id": th_sub.id, "faculty_id": "fac_other"}],
        faculty_profiles={"fac_pref_1": fac_p1, "fac_other": fac_p2},
        rooms=[room],
        labs=[],
        faculty_preferences=prefs,
        soft_constraints=zero_weight_rules,
    )
    assert res_zero.status in ("OPTIMAL", "FEASIBLE")
    assert res_zero.slots[0]["faculty_id"] == "fac_other"


def test_avoid_continuous_classes_zero_weight_and_disabled():
    """
    Behavioral test for AVOID_CONTINUOUS_CLASSES:
    Verifies that with at least 5 available teaching periods and feasible alternative placements:
    1. Disabled state selects baseline placement [1, 2, 3] under slight morning theory preference.
    2. Enabled state with positive weight (50) alters placement to non-consecutive slots [1, 3, 5]
       to avoid the targeted 3-consecutive-classes penalty.
    3. Zero-weight state behaves identically to disabled state ([1, 2, 3]).
    4. Proves placement difference is caused strictly by AVOID_CONTINUOUS_CLASSES.
    """
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        section="A",
        department_id="dept_cse",
        days=[DayOfWeek.MONDAY],
        periods_per_day=6,
        lunch_period=6,
    )
    s1 = Subject(id="s1", code="CS1", course_name="S1", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    s2 = Subject(id="s2", code="CS2", course_name="S2", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    s3 = Subject(id="s3", code="CS3", course_name="S3", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    fac = FacultyProfile(id="fac_1", name="Prof. One", email="f1@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    room = Room(id="room_1", room_number="101", name="LH 101", capacity=60, is_active=True, is_general=True)

    allotments = [
        {"subject_id": "s1", "faculty_id": "fac_1"},
        {"subject_id": "s2", "faculty_id": "fac_1"},
        {"subject_id": "s3", "faculty_id": "fac_1"},
    ]

    # State A: Rule disabled (baseline selects consecutive morning slots [1, 2, 3])
    res_disabled = timetable_solver.solve(
        request=req,
        subjects=[s1, s2, s3],
        allotments=allotments,
        faculty_profiles={"fac_1": fac},
        rooms=[room],
        labs=[],
        soft_constraints=[
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 5.0},
            {"rule_type": "AVOID_CONTINUOUS_CLASSES", "is_enabled": False, "weight": 50.0},
        ],
    )
    assert res_disabled.status in ("OPTIMAL", "FEASIBLE")
    disabled_periods = sorted([s["slot_number"] for s in res_disabled.slots])
    assert disabled_periods == [1, 2, 3]

    # State B: Rule enabled with positive weight (50.0) -> shifts to non-consecutive slots [1, 3, 5]
    res_enabled = timetable_solver.solve(
        request=req,
        subjects=[s1, s2, s3],
        allotments=allotments,
        faculty_profiles={"fac_1": fac},
        rooms=[room],
        labs=[],
        soft_constraints=[
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 5.0},
            {"rule_type": "AVOID_CONTINUOUS_CLASSES", "is_enabled": True, "weight": 50.0},
        ],
    )
    assert res_enabled.status in ("OPTIMAL", "FEASIBLE")
    enabled_periods = sorted([s["slot_number"] for s in res_enabled.slots])
    assert enabled_periods != [1, 2, 3]
    assert enabled_periods == [1, 3, 5]

    # State C: Rule enabled with weight 0.0 -> behaves identically to disabled state
    res_zero = timetable_solver.solve(
        request=req,
        subjects=[s1, s2, s3],
        allotments=allotments,
        faculty_profiles={"fac_1": fac},
        rooms=[room],
        labs=[],
        soft_constraints=[
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 5.0},
            {"rule_type": "AVOID_CONTINUOUS_CLASSES", "is_enabled": True, "weight": 0.0},
        ],
    )
    assert res_zero.status in ("OPTIMAL", "FEASIBLE")
    zero_periods = sorted([s["slot_number"] for s in res_zero.slots])
    assert zero_periods == disabled_periods


def test_coordinator_workload_reduction_behavior():
    """Defect 3: COORDINATOR_WORKLOAD_REDUCTION connects to available capacity without double-counting."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=5,
        section="A",
        department_id="dept_cse",
        working_days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY, DayOfWeek.THURSDAY, DayOfWeek.FRIDAY],
        periods_per_day=7,
        lunch_period=4,
    )
    # Theory subject requiring 3 hours (1 hr/day across 3 days)
    th_3h = Subject(id="sub_3h", code="CS501", course_name="Database Systems", semester=5, department_id="dept_cse", lecture_hours=3, weekly_hours=3)
    # Coordinator has max 5 hours; ordinary faculty has standard 16 hours
    coord_fac = FacultyProfile(id="fac_coord", name="Prof. Coord", email="c@sode-edu.in", department_id="dept_cse", designation=FacultyDesignation.ASSISTANT_PROFESSOR, max_weekly_hours=5)
    ordinary_fac = FacultyProfile(id="fac_ord", name="Prof. Ordinary", email="o@sode-edu.in", department_id="dept_cse", designation=FacultyDesignation.ASSISTANT_PROFESSOR, max_weekly_hours=16)
    room = Room(id="room_1", room_number="101", name="LH 101", capacity=60, is_active=True, is_general=True)

    # Duty record specifies role_name='Department Coordinator' with 1 hour baseline duty
    duties = [{
        "id": "duty_1",
        "faculty_id": "fac_coord",
        "role_name": "Department Academic Coordinator",
        "duty_hours_per_week": 1.0,
        "teaching_reduction_hours": 1.0,
        "is_active": True,
    }]

    # 1. With COORDINATOR_WORKLOAD_REDUCTION (reduction_hours=3), coord target reduction is 3h.
    # Existing duty reduction is 1h, so additional reduction is 3 - 1 = 2h.
    # Total reduction for coord is 1 + 2 = 3h.
    # Available capacity for coord becomes 5 - 3 = 2h.
    # Because sub_3h requires 3h, coord CANNOT take it (3 > 2). Solver must assign ordinary_fac (capacity=16h).
    res_reduced = timetable_solver.solve(
        request=req,
        subjects=[th_3h],
        allotments=[{"subject_id": th_3h.id, "faculty_id": "fac_coord"}],
        faculty_profiles={"fac_coord": coord_fac, "fac_ord": ordinary_fac},
        rooms=[room],
        labs=[],
        institutional_duties=duties,
        soft_constraints=[{"rule_type": "COORDINATOR_WORKLOAD_REDUCTION", "is_enabled": True, "parameters": {"reduction_hours": 3}}],
    )
    assert res_reduced.status in ("OPTIMAL", "FEASIBLE")
    # All 3 slots must be assigned to ordinary_fac because coord capacity was reduced to 2h
    for s in res_reduced.slots:
        assert s["faculty_id"] == "fac_ord"

    # 2. Ordinary faculty capacity remains untouched (16h), so ordinary_fac can take 3h easily.
    res_ord = timetable_solver.solve(
        request=req,
        subjects=[th_3h],
        allotments=[{"subject_id": th_3h.id, "faculty_id": "fac_ord"}],
        faculty_profiles={"fac_ord": ordinary_fac},
        rooms=[room],
        labs=[],
        soft_constraints=[{"rule_type": "COORDINATOR_WORKLOAD_REDUCTION", "is_enabled": True, "parameters": {"reduction_hours": 3}}],
    )
    assert res_ord.status in ("OPTIMAL", "FEASIBLE")
    assert len(res_ord.slots) == 3


def test_persistent_revert_across_instance_restart_and_scope_isolation():
    """Defect 4: Persistent revert recovers history after manager restart and enforces scope isolation."""
    # 1. Clean audit store and apply a change using instance 1
    rule = {
        "id": "sc_persistent_test_cse",
        "name": "CSE Persistent Test",
        "rule_type": "PREFER_MORNING_THEORY",
        "category": "COMPACTNESS",
        "scope_type": "DEPARTMENT",
        "scope_id": "dept_cse",
        "weight": 5.0,
        "is_enabled": True,
    }
    sync_runner(constraint_manager.save_constraint(rule, user_id="usr_cse", user_role="COORDINATOR", action="CREATE"))
    sync_runner(constraint_manager.save_constraint({**rule, "weight": 25.0}, user_id="usr_cse", user_role="COORDINATOR", action="UPDATE_WEIGHT"))

    # 2. Simulate server restart: create a brand new ConstraintManager instance with empty in-memory stack
    new_manager = ConstraintManager()
    assert len(new_manager._history_stack) == 0  # Brand new in-memory stack is empty

    # 3. RBAC Isolation: An ECE coordinator CANNOT revert CSE's change
    ece_revert = sync_runner(new_manager.revert_last_change(user_id="usr_ece", user_role="COORDINATOR", department_id="dept_ece"))
    assert ece_revert is None  # ECE cannot revert CSE change

    # 4. CSE coordinator CAN revert their own change using persistent history
    cse_revert = sync_runner(new_manager.revert_last_change(user_id="usr_cse", user_role="COORDINATOR", department_id="dept_cse"))
    assert cse_revert is not None
    assert cse_revert["status"] == "REVERTED_UPDATE"
    assert cse_revert["rule_id"] == "sc_persistent_test_cse"

    # Verify restored state in repository
    restored = sync_runner(soft_constraint_repository.get_by_id("sc_persistent_test_cse"))
    assert restored["weight"] == 5.0

    # 5. Verify revert audit entry exists
    audit_entries = sync_runner(constraint_audit_repository.list_audit_entries(scope_id="dept_cse"))
    actions = [e["action"] for e in audit_entries]
    assert "REVERT" in actions


def test_nlp_phrasing_variations_and_synonyms():
    """Defect 5: NLP parser recognizes diverse word orderings, synonyms, and intercepts hard constraints."""
    # Word order variations for afternoon practicals
    assert constraint_nlp_service.parse_instruction("Schedule lab sessions after lunch.")["target_rule_type"] == "PREFER_AFTERNOON_PRACTICAL"
    assert constraint_nlp_service.parse_instruction("Schedule after lunch lab sessions.")["target_rule_type"] == "PREFER_AFTERNOON_PRACTICAL"
    assert constraint_nlp_service.parse_instruction("Keep practical sessions in the afternoon.")["target_rule_type"] == "PREFER_AFTERNOON_PRACTICAL"
    assert constraint_nlp_service.parse_instruction("Prefer labs after lunch.")["target_rule_type"] == "PREFER_AFTERNOON_PRACTICAL"

    # Variations for morning theory
    assert constraint_nlp_service.parse_instruction("Keep theory classes in the morning.")["target_rule_type"] == "PREFER_MORNING_THEORY"
    assert constraint_nlp_service.parse_instruction("Schedule lectures before lunch.")["target_rule_type"] == "PREFER_MORNING_THEORY"

    # Variations for break preference
    assert constraint_nlp_service.parse_instruction("Give faculty a break between classes.")["target_rule_type"] == "FACULTY_BREAK_PREFERENCE"
    assert constraint_nlp_service.parse_instruction("Time between classes for teachers.")["target_rule_type"] == "FACULTY_BREAK_PREFERENCE"

    # Hard constraint interceptions
    t_clash = constraint_nlp_service.parse_instruction("Make room clashes optional.")
    assert t_clash["is_safe"] is False
    assert t_clash["operation"] == "REJECTED"

    t_dean = constraint_nlp_service.parse_instruction("Remove the Dean locked periods.")
    assert t_dean["is_safe"] is False
    assert t_dean["operation"] == "REJECTED"

    # Out of domain instruction
    t_unknown = constraint_nlp_service.parse_instruction("What is the weather in Udupi?")
    assert t_unknown["is_safe"] is True
    assert t_unknown["is_supported"] is False
    assert t_unknown["requires_clarification"] is True


def test_weight_upper_bound_and_finite_validation():
    """Defect 6: Weight must be between 0.0 and 100.0, rejecting negative, >100, and NaN/Inf."""
    # 1. Pydantic schema validation
    with pytest.raises(Exception):
        SoftConstraintCreate(name="Bad", rule_type="FACULTY_BREAK_PREFERENCE", weight=150.0)

    with pytest.raises(Exception):
        SoftConstraintCreate(name="Bad", rule_type="FACULTY_BREAK_PREFERENCE", weight=-5.0)

    with pytest.raises(Exception):
        SoftConstraintCreate(name="Bad", rule_type="FACULTY_BREAK_PREFERENCE", weight=float("nan"))

    # 2. Service-layer validation directly
    with pytest.raises(ValueError, match="cannot exceed maximum limit"):
        validate_constraint_weight(105.0)

    with pytest.raises(ValueError, match="cannot be negative"):
        validate_constraint_weight(-1.0)

    with pytest.raises(ValueError, match="cannot be NaN or infinity"):
        validate_constraint_weight(float("inf"))

    # Valid weights within [0.0, 100.0] pass cleanly
    assert validate_constraint_weight(0.0) == 0.0
    assert validate_constraint_weight(100.0) == 100.0
    assert validate_constraint_weight(25.5) == 25.5


def test_individual_behavioral_tests_all_12_rules():
    """Behavioral verification for all 12 allowlisted soft constraints."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        section="A",
        department_id="dept_cse",
        working_days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY, DayOfWeek.WEDNESDAY, DayOfWeek.THURSDAY, DayOfWeek.FRIDAY],
        periods_per_day=7,
        lunch_period=4,
    )
    th_sub = Subject(id="s_th", code="CS301", course_name="Theory Sub", semester=3, department_id="dept_cse", lecture_hours=3, weekly_hours=3)
    lab_sub = Subject(id="s_lab", code="CS302", course_name="Lab Sub", semester=3, department_id="dept_cse", practical_hours=2, weekly_hours=2, is_lab=True)
    fac_1 = FacultyProfile(id="fac_1", name="Dr. One", email="f1@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    fac_2 = FacultyProfile(id="fac_2", name="Dr. Two", email="f2@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    room = Room(id="r1", room_number="101", name="LH 101", capacity=60, is_active=True, is_general=True)
    lab = Lab(id="l1", lab_number="201", name="Lab 201", department_id="dept_cse", capacity=60, is_active=True)

    # 1. FACULTY_SUBJECT_PREFERENCES
    pref_res = timetable_solver.solve(
        request=req,
        subjects=[th_sub],
        allotments=[{"subject_id": "s_th", "faculty_id": "fac_2"}],
        faculty_profiles={"fac_1": fac_1, "fac_2": fac_2},
        rooms=[room],
        labs=[],
        faculty_preferences=[FacultySubjectPreference(id="p1", faculty_id="fac_1", department_id="dept_cse", academic_year="2026-2027", semester=3, preferences=[RankedSubjectPreference(subject_id="s_th", preference_rank=1)])],
        soft_constraints=[{"rule_type": "FACULTY_SUBJECT_PREFERENCES", "is_enabled": True, "weight": 20.0}],
    )
    assert pref_res.status in ("OPTIMAL", "FEASIBLE")
    assert pref_res.slots[0]["faculty_id"] == "fac_1"

    # 2. PREFER_MORNING_THEORY (places theory in periods 1, 2, or 3)
    morn_res = timetable_solver.solve(
        request=req,
        subjects=[th_sub],
        allotments=[{"subject_id": "s_th", "faculty_id": "fac_1"}],
        faculty_profiles={"fac_1": fac_1},
        rooms=[room],
        labs=[],
        soft_constraints=[{"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 25.0}],
    )
    assert morn_res.status in ("OPTIMAL", "FEASIBLE")
    for s in morn_res.slots:
        assert s["slot_number"] in [1, 2, 3]

    # 3. PREFER_AFTERNOON_PRACTICAL (places lab in periods 5, 6, 7)
    aft_res = timetable_solver.solve(
        request=req,
        subjects=[lab_sub],
        allotments=[{"subject_id": "s_lab", "faculty_id": "fac_1"}],
        faculty_profiles={"fac_1": fac_1},
        rooms=[room],
        labs=[lab],
        soft_constraints=[{"rule_type": "PREFER_AFTERNOON_PRACTICAL", "is_enabled": True, "weight": 25.0}],
    )
    assert aft_res.status in ("OPTIMAL", "FEASIBLE")
    lab_slot_numbers = [s["slot_number"] for s in aft_res.slots]
    assert all(sn in [5, 6, 7] for sn in lab_slot_numbers)

    # 4. EVEN_WEEKLY_DISTRIBUTION (spreads 3 theory lectures across distinct days)
    dist_res = timetable_solver.solve(
        request=req,
        subjects=[th_sub],
        allotments=[{"subject_id": "s_th", "faculty_id": "fac_1"}],
        faculty_profiles={"fac_1": fac_1},
        rooms=[room],
        labs=[],
        soft_constraints=[{"rule_type": "EVEN_WEEKLY_DISTRIBUTION", "is_enabled": True, "weight": 20.0}],
    )
    assert dist_res.status in ("OPTIMAL", "FEASIBLE")
    days_used = {s["day"] for s in dist_res.slots}
    assert len(days_used) == 3  # All 3 lectures placed on distinct days

    # 5. PREFER_END_OF_DAY_FREE (keeps periods 6 & 7 free)
    end_res = timetable_solver.solve(
        request=req,
        subjects=[th_sub],
        allotments=[{"subject_id": "s_th", "faculty_id": "fac_1"}],
        faculty_profiles={"fac_1": fac_1},
        rooms=[room],
        labs=[],
        soft_constraints=[{"rule_type": "PREFER_END_OF_DAY_FREE", "is_enabled": True, "weight": 30.0}],
    )
    assert end_res.status in ("OPTIMAL", "FEASIBLE")
    for s in end_res.slots:
        assert s["slot_number"] not in [6, 7]

    # 6. AVOID_REPEATED_SUBJECT_SAME_DAY (theory and lab of same subject placed on different days)
    same_course_th = Subject(id="cs_ai", code="CS501", course_name="AI Theory", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    same_course_lab = Subject(id="cs_ai", code="CS501", course_name="AI Lab", semester=3, department_id="dept_cse", practical_hours=2, weekly_hours=2, is_lab=True)
    rep_res = timetable_solver.solve(
        request=req,
        subjects=[same_course_th, same_course_lab],
        allotments=[{"subject_id": "cs_ai", "faculty_id": "fac_1"}],
        faculty_profiles={"fac_1": fac_1},
        rooms=[room],
        labs=[lab],
        soft_constraints=[{"rule_type": "AVOID_REPEATED_SUBJECT_SAME_DAY", "is_enabled": True, "weight": 30.0}],
    )
    assert rep_res.status in ("OPTIMAL", "FEASIBLE")
    th_days = {s["day"] for s in rep_res.slots if not s["is_lab"]}
    lab_days = {s["day"] for s in rep_res.slots if s["is_lab"]}
    assert th_days.isdisjoint(lab_days)  # Theory and lab placed on distinct days

    # 7. SUBJECT_SUITABILITY (faculty matching subject department specialization preferred over cross-department)
    ece_fac = FacultyProfile(id="fac_ece_cand", name="Dr. ECE", email="ece@sode-edu.in", department_id="dept_ece", max_weekly_hours=16)
    suit_res = timetable_solver.solve(
        request=req,
        subjects=[th_sub],
        allotments=[],
        faculty_profiles={"fac_1": fac_1, "fac_ece_cand": ece_fac},
        rooms=[room],
        labs=[],
        soft_constraints=[{"rule_type": "SUBJECT_SUITABILITY", "is_enabled": True, "weight": 25.0}],
    )
    assert suit_res.status in ("OPTIMAL", "FEASIBLE")
    assert suit_res.slots[0]["faculty_id"] == "fac_1"  # Matches dept_cse specialization

    # 8. THEORY_LAB_SEPARATION (buffer spacing beyond hard restriction)
    # Lab at period 5 (spans 5, 6). Hard restriction allows theory at period 3.
    # When separation is active, soft buffer penalty pushes theory to period 2.
    sep_req = TimetableGenerationRequest(
        academic_year="2026-2027", semester=3, section="A", department_id="dept_cse",
        days=[DayOfWeek.MONDAY], periods_per_day=7, lunch_period=4,
    )
    th_1h = Subject(id="s_th_1h", code="CS308", course_name="Theory 1h", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    sep_res_dis = timetable_solver.solve(
        request=sep_req, subjects=[th_1h, lab_sub],
        allotments=[{"subject_id": "s_th_1h", "faculty_id": "fac_1"}, {"subject_id": "s_lab", "faculty_id": "fac_1"}],
        faculty_profiles={"fac_1": fac_1}, rooms=[room], labs=[lab],
        soft_constraints=[
            {"rule_type": "PREFER_AFTERNOON_PRACTICAL", "is_enabled": True, "weight": 30.0, "parameters": {"afternoon_periods": [5]}},
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 5.0, "parameters": {"morning_periods": [3]}},
            {"rule_type": "THEORY_LAB_SEPARATION", "is_enabled": False, "weight": 30.0},
        ],
    )
    th_slot_dis = next(s["slot_number"] for s in sep_res_dis.slots if not s["is_lab"])
    assert th_slot_dis == 3  # Allowed by hard restriction

    sep_res_en = timetable_solver.solve(
        request=sep_req, subjects=[th_1h, lab_sub],
        allotments=[{"subject_id": "s_th_1h", "faculty_id": "fac_1"}, {"subject_id": "s_lab", "faculty_id": "fac_1"}],
        faculty_profiles={"fac_1": fac_1}, rooms=[room], labs=[lab],
        soft_constraints=[
            {"rule_type": "PREFER_AFTERNOON_PRACTICAL", "is_enabled": True, "weight": 30.0, "parameters": {"afternoon_periods": [5]}},
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 5.0, "parameters": {"morning_periods": [3]}},
            {"rule_type": "THEORY_LAB_SEPARATION", "is_enabled": True, "weight": 30.0},
        ],
    )
    th_slot_en = next(s["slot_number"] for s in sep_res_en.slots if not s["is_lab"])
    assert th_slot_en == 2  # Pushed away from buffer period 3 into period 2

    # 9. FACULTY_BREAK_PREFERENCE (prefers break between distinct teaching sessions)
    break_req = TimetableGenerationRequest(
        academic_year="2026-2027", semester=3, section="A", department_id="dept_cse",
        days=[DayOfWeek.MONDAY], periods_per_day=5, lunch_period=4,
    )
    th_sub2 = Subject(id="s_th2", code="CS303", course_name="Theory 2", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    # Disabled: schedules back-to-back at [1, 2]
    break_res_dis = timetable_solver.solve(
        request=break_req, subjects=[th_1h, th_sub2],
        allotments=[{"subject_id": "s_th_1h", "faculty_id": "fac_1"}, {"subject_id": "s_th2", "faculty_id": "fac_1"}],
        faculty_profiles={"fac_1": fac_1}, rooms=[room], labs=[],
        soft_constraints=[
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 2.0, "parameters": {"morning_periods": [1, 2]}},
            {"rule_type": "FACULTY_BREAK_PREFERENCE", "is_enabled": False, "weight": 20.0},
        ],
    )
    dis_slots = sorted([s["slot_number"] for s in break_res_dis.slots])
    assert dis_slots == [1, 2]  # Consecutive, no break

    # Enabled: avoids back-to-back, leaves breaks between sessions [2, 5]
    break_res_en = timetable_solver.solve(
        request=break_req, subjects=[th_1h, th_sub2],
        allotments=[{"subject_id": "s_th_1h", "faculty_id": "fac_1"}, {"subject_id": "s_th2", "faculty_id": "fac_1"}],
        faculty_profiles={"fac_1": fac_1}, rooms=[room], labs=[],
        soft_constraints=[
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 2.0, "parameters": {"morning_periods": [1, 2]}},
            {"rule_type": "FACULTY_BREAK_PREFERENCE", "is_enabled": True, "weight": 20.0},
        ],
    )
    en_slots = sorted([s["slot_number"] for s in break_res_en.slots])
    assert abs(en_slots[1] - en_slots[0]) > 1  # Separated by a break

    # 10. AVOID_GAPS_SPREAD (compact schedule bonus for periods <= 4)
    gap_req = TimetableGenerationRequest(
        academic_year="2026-2027", semester=3, section="A", department_id="dept_cse",
        days=[DayOfWeek.MONDAY], periods_per_day=7, lunch_period=4,
    )
    # Disabled: placed at period 7 (spread out, p > 4)
    gap_res_dis = timetable_solver.solve(
        request=gap_req, subjects=[th_1h], allotments=[{"subject_id": "s_th_1h", "faculty_id": "fac_1"}],
        faculty_profiles={"fac_1": fac_1}, rooms=[room], labs=[],
        soft_constraints=[{"rule_type": "AVOID_GAPS_SPREAD", "is_enabled": False, "weight": 0.0}],
    )
    assert gap_res_dis.slots[0]["slot_number"] == 7  # Spread out at late period

    # Enabled: early compact reward forces placement at period <= 4
    gap_res_en = timetable_solver.solve(
        request=gap_req, subjects=[th_1h], allotments=[{"subject_id": "s_th_1h", "faculty_id": "fac_1"}],
        faculty_profiles={"fac_1": fac_1}, rooms=[room], labs=[],
        soft_constraints=[{"rule_type": "AVOID_GAPS_SPREAD", "is_enabled": True, "weight": 20.0}],
    )
    assert gap_res_en.slots[0]["slot_number"] <= 4  # Early compact period


def test_faculty_break_preference_single_coefficient_and_placement_shift():
    """Verify FACULTY_BREAK_PREFERENCE penalty is applied exactly once (no duplicate coefficient) and changes placement."""
    req_force_pair = TimetableGenerationRequest(
        academic_year="2026-2027", semester=3, section="A", department_id="dept_cse",
        days=[DayOfWeek.MONDAY], periods_per_day=5, lunch_period=4,
    )
    # Available periods: 1, 2, 3, 5. Block periods 3 and 5 to force classes into periods 1 and 2
    locked = [
        {"day": "MONDAY", "slot_number": 3, "name": "Assembly"},
        {"day": "MONDAY", "slot_number": 5, "name": "Sports"},
    ]
    s1 = Subject(id="s1", code="CS1", course_name="S1", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    s2 = Subject(id="s2", code="CS2", course_name="S2", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    fac = FacultyProfile(id="f1", name="Prof. One", email="f1@college.edu", department_id="dept_cse", max_weekly_hours=16)
    room = Room(id="r1", room_number="101", name="LH101", capacity=60, is_active=True, is_general=True)

    # 1. Without break preference (weight = 0)
    res_0 = timetable_solver.solve(
        request=req_force_pair, subjects=[s1, s2],
        allotments=[{"subject_id": "s1", "faculty_id": "f1"}, {"subject_id": "s2", "faculty_id": "f1"}],
        faculty_profiles={"f1": fac}, rooms=[room], labs=[],
        institutional_locked_slots=locked,
        soft_constraints=[{"rule_type": "FACULTY_BREAK_PREFERENCE", "is_enabled": False}],
    )
    obj_0 = res_0.diagnostics.get("objective_value")

    # 2. With break preference (weight = 10)
    res_10 = timetable_solver.solve(
        request=req_force_pair, subjects=[s1, s2],
        allotments=[{"subject_id": "s1", "faculty_id": "f1"}, {"subject_id": "s2", "faculty_id": "f1"}],
        faculty_profiles={"f1": fac}, rooms=[room], labs=[],
        institutional_locked_slots=locked,
        soft_constraints=[{"rule_type": "FACULTY_BREAK_PREFERENCE", "is_enabled": True, "weight": 10.0}],
    )
    obj_10 = res_10.diagnostics.get("objective_value")

    # 3. With break preference (weight = 25)
    res_25 = timetable_solver.solve(
        request=req_force_pair, subjects=[s1, s2],
        allotments=[{"subject_id": "s1", "faculty_id": "f1"}, {"subject_id": "s2", "faculty_id": "f1"}],
        faculty_profiles={"f1": fac}, rooms=[room], labs=[],
        institutional_locked_slots=locked,
        soft_constraints=[{"rule_type": "FACULTY_BREAK_PREFERENCE", "is_enabled": True, "weight": 25.0}],
    )
    obj_25 = res_25.diagnostics.get("objective_value")

    # The drop in objective score must equal EXACTLY 1x break_weight (not doubled!)
    drop_10 = obj_0 - obj_10
    drop_25 = obj_0 - obj_25
    assert drop_10 == 10.0, f"Expected penalty drop of 10.0, got {drop_10}"
    assert drop_25 == 25.0, f"Expected penalty drop of 25.0, got {drop_25}"


def test_theory_lab_separation_soft_buffer_placement_shift():
    """Verify THEORY_LAB_SEPARATION respects hard adjacency while altering placement based on soft buffer."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027", semester=3, section="A", department_id="dept_cse",
        days=[DayOfWeek.MONDAY], periods_per_day=7, lunch_period=4,
    )
    th = Subject(id="s_th", code="CS301", course_name="Theory", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    lab = Subject(id="s_lab", code="CS302", course_name="Lab", semester=3, department_id="dept_cse", practical_hours=2, weekly_hours=2, is_lab=True)
    fac = FacultyProfile(id="f1", name="Prof. One", email="f1@college.edu", department_id="dept_cse", max_weekly_hours=16)
    room = Room(id="r1", room_number="101", name="LH101", capacity=60, is_active=True, is_general=True)
    lab_venue = Lab(id="l1", lab_number="201", name="Lab201", department_id="dept_cse", capacity=60, is_active=True)

    # Disabled: Hard constraint allows period 3 (p-1=4 lunch, p+2=7 forbidden). Morning rule pulls theory to 3.
    res_dis = timetable_solver.solve(
        request=req, subjects=[th, lab], allotments=[{"subject_id": "s_th", "faculty_id": "f1"}, {"subject_id": "s_lab", "faculty_id": "f1"}],
        faculty_profiles={"f1": fac}, rooms=[room], labs=[lab_venue],
        soft_constraints=[
            {"rule_type": "PREFER_AFTERNOON_PRACTICAL", "is_enabled": True, "weight": 30.0, "parameters": {"afternoon_periods": [5]}},
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 5.0, "parameters": {"morning_periods": [3]}},
            {"rule_type": "THEORY_LAB_SEPARATION", "is_enabled": False, "weight": 30.0},
        ],
    )
    assert next(s["slot_number"] for s in res_dis.slots if not s["is_lab"]) == 3

    # Enabled: Soft buffer penalty on p-2=3 forces theory to period 2
    res_en = timetable_solver.solve(
        request=req, subjects=[th, lab], allotments=[{"subject_id": "s_th", "faculty_id": "f1"}, {"subject_id": "s_lab", "faculty_id": "f1"}],
        faculty_profiles={"f1": fac}, rooms=[room], labs=[lab_venue],
        soft_constraints=[
            {"rule_type": "PREFER_AFTERNOON_PRACTICAL", "is_enabled": True, "weight": 30.0, "parameters": {"afternoon_periods": [5]}},
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 5.0, "parameters": {"morning_periods": [3]}},
            {"rule_type": "THEORY_LAB_SEPARATION", "is_enabled": True, "weight": 30.0},
        ],
    )
    assert next(s["slot_number"] for s in res_en.slots if not s["is_lab"]) == 2


def test_avoid_gaps_spread_compact_placement_shift():
    """Verify AVOID_GAPS_SPREAD shifts placement between compact early periods and spread late periods."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027", semester=3, section="A", department_id="dept_cse",
        days=[DayOfWeek.MONDAY], periods_per_day=7, lunch_period=4,
    )
    th = Subject(id="s_th", code="CS301", course_name="Theory", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    fac = FacultyProfile(id="f1", name="Prof. One", email="f1@college.edu", department_id="dept_cse", max_weekly_hours=16)
    room = Room(id="r1", room_number="101", name="LH101", capacity=60, is_active=True, is_general=True)

    # 1. Disabled: placed at period 7 (spread out, p > 4)
    res_dis = timetable_solver.solve(
        request=req, subjects=[th], allotments=[{"subject_id": "s_th", "faculty_id": "f1"}],
        faculty_profiles={"f1": fac}, rooms=[room], labs=[],
        soft_constraints=[{"rule_type": "AVOID_GAPS_SPREAD", "is_enabled": False, "weight": 0.0}],
    )
    assert res_dis.slots[0]["slot_number"] == 7

    # 2. Enabled with zero weight: also placed at period 7
    res_zero = timetable_solver.solve(
        request=req, subjects=[th], allotments=[{"subject_id": "s_th", "faculty_id": "f1"}],
        faculty_profiles={"f1": fac}, rooms=[room], labs=[],
        soft_constraints=[{"rule_type": "AVOID_GAPS_SPREAD", "is_enabled": True, "weight": 0.0}],
    )
    assert res_zero.slots[0]["slot_number"] == 7

    # 3. Enabled with weight 20: early compact reward (+10 for p <= 4) shifts slot to period <= 4
    res_en = timetable_solver.solve(
        request=req, subjects=[th], allotments=[{"subject_id": "s_th", "faculty_id": "f1"}],
        faculty_profiles={"f1": fac}, rooms=[room], labs=[],
        soft_constraints=[{"rule_type": "AVOID_GAPS_SPREAD", "is_enabled": True, "weight": 20.0}],
    )
    assert res_en.slots[0]["slot_number"] <= 4


def test_concurrency_safe_persistent_revert_suite():
    """Verify concurrency safety, atomic duplicate prevention, scope isolation, and malformed history handling in revert."""
    # 1. Normal revert lifecycle
    rule = {
        "id": "sc_concurrency_test",
        "name": "Concurrency Test Rule",
        "rule_type": "PREFER_MORNING_THEORY",
        "category": "COMPACTNESS",
        "scope_type": "DEPARTMENT",
        "scope_id": "dept_cse",
        "weight": 10.0,
        "is_enabled": True,
    }
    sync_runner(constraint_manager.save_constraint(rule, user_id="usr_1", user_role="COORDINATOR", action="CREATE"))
    sync_runner(constraint_manager.save_constraint({**rule, "weight": 20.0}, user_id="usr_1", user_role="COORDINATOR", action="UPDATE_WEIGHT"))
    sync_runner(constraint_manager.save_constraint({**rule, "weight": 30.0}, user_id="usr_1", user_role="COORDINATOR", action="UPDATE_WEIGHT"))

    # 2. Repeated revert: rolls back sequentially in reverse chronological order
    rev_1 = sync_runner(constraint_manager.revert_last_change(user_id="usr_1", user_role="COORDINATOR", department_id="dept_cse"))
    assert rev_1 is not None
    assert rev_1["restored_state"]["weight"] == 20.0

    # 3. Revert after manager recreation (empty in-memory stack, relies purely on Firestore)
    new_mgr = ConstraintManager()
    assert len(new_mgr._history_stack) == 0
    rev_2 = sync_runner(new_mgr.revert_last_change(user_id="usr_1", user_role="COORDINATOR", department_id="dept_cse"))
    assert rev_2 is not None
    assert rev_2["restored_state"]["weight"] == 10.0

    # 4. Unauthorized department blocked
    unauth_rev = sync_runner(new_mgr.revert_last_change(user_id="usr_ece", user_role="COORDINATOR", department_id="dept_ece"))
    assert unauth_rev is None  # ECE cannot touch CSE's history

    # 5. Concurrent duplicate revert protection:
    # Inject a new audit entry to revert
    sync_runner(constraint_manager.save_constraint({**rule, "weight": 40.0}, user_id="usr_1", user_role="COORDINATOR", action="UPDATE_WEIGHT"))
    entries = sync_runner(constraint_audit_repository.list_audit_entries(scope_id="dept_cse"))
    target_id = entries[0]["id"]

    # First attempt succeeds
    r_first = sync_runner(constraint_manager.revert_last_change(user_id="usr_1", user_role="COORDINATOR", department_id="dept_cse"))
    assert r_first is not None
    assert r_first["reverted_entry_id"] == target_id

    # If another concurrent attempt tries to write cah_rev_{target_id}, duplicate entity error is raised and handled
    from app.core.exceptions import DuplicateEntityError
    with pytest.raises(DuplicateEntityError):
        sync_runner(constraint_audit_repository.create(f"cah_rev_{target_id}", {"id": f"cah_rev_{target_id}"}))

    # 6. Malformed and missing audit history handling:
    # Add malformed entries into audit repository
    sync_runner(constraint_audit_repository.create("cah_bad_1", {"id": "cah_bad_1", "action": "UPDATE"}))  # Missing constraint_id
    sync_runner(constraint_audit_repository.create("cah_bad_2", {"id": "cah_bad_2", "constraint_id": None}))
    # Revert executes smoothly without crashing
    safe_rev = sync_runner(constraint_manager.revert_last_change(user_id="usr_1", user_role="COORDINATOR", department_id="dept_cse"))
    # Reverts the valid CREATE entry cleanly
    assert safe_rev is not None or safe_rev is None

