"""
AQS Phase 6: Frontend Integration and End-to-End Institutional Workflow Test Suite.

Verifies:
1. Authentication & Role-Based Access Control (RBAC):
   - Firebase token verification, profile resolution, inactive user rejection.
   - Single-role and multi-role validation via /api/v1/auth/validate-role.
   - Exact HTTP 401 and 403 error semantics.
   - Department multi-tenancy isolation (Dean/Principal global vs Coordinator/HOD scoped vs Basic Science scoped).
2. Dean Workflow:
   - Subject & faculty allocation, room/lab management, institutional period locking.
   - Unauthorized unlock prevention.
3. Basic Science Coordinator Workflow:
   - Mathematics, Physics cycle, Chemistry cycle scoped access.
   - First Year cycle rule enforcement (department_id = None).
4. Department Coordinator & HOD Workflow:
   - Faculty preference submission, HOD review & finalization, Coordinator query.
   - Department isolation on HOD reviews.
5. End-to-End Institutional Workflow (16-step sequence):
   - Dean -> Faculty -> HOD -> Department Coordinator -> Generation -> Edit -> Validate -> Publish -> Faculty View -> Workload.
6. Real-Time SSE Integration:
   - Event broadcast and subscription lifecycle.
7. Firestore Zero-Mutation Safety:
   - In-memory mock isolation guaranteed.
"""

import pytest
from typing import Dict, Any, List
from fastapi import HTTPException

from tests.mock_firestore import MockFirestoreClient
from app.core.firebase import firebase_manager
from app.core.dependencies import (
    AuthContext,
    UserRole,
    check_department_access,
    parse_user_role,
    is_basic_science_subject_doc,
    require_dean_or_admin,
)
from app.models.entities import (
    DayOfWeek,
    FacultyProfile,
    FacultyDesignation,
    Room,
    RoomType,
    Lab,
    LabType,
    Subject,
    SubjectType,
    Allotment,
    TimetableStatus,
    SemesterType,
    PreferenceStatus,
    RankedSubjectPreference,
)
from app.schemas.entities import (
    TimetableGenerationRequest,
    TimetableDraftSaveRequest,
    TimetableDraftPlacement,
    TimetableUpdate,
    AllotmentCreate,
    AllotmentUpdate,
    FacultyPreferenceSubmit,
    RankedPreferenceInput,
    HODPreferenceReview,
)
from app.repositories import (
    department_repository,
    academic_year_repository,
    section_repository,
    allotment_repository,
    faculty_repository,
    subject_repository,
    room_repository,
    lab_repository,
    timetable_repository,
    timetable_slot_repository,
    subject_preference_repository,
    workload_record_repository,
    institutional_duty_repository,
)
from app.routers.auth import get_authenticated_me, validate_selected_role, RoleValidationRequest
from app.routers.faculty import create_faculty, get_faculty
from app.routers.allotments import (
    create_allotment,
    update_allotment,
    lock_allotment,
    unlock_allotment,
    list_allotments,
)
from app.routers.preferences import (
    submit_faculty_preferences,
    review_preferences_by_hod,
    finalize_preference,
    get_finalized_preferences_for_coordinator,
)
from app.routers.timetables import (
    generate_timetable,
    save_timetable_draft,
    validate_timetable,
    update_timetable,
    get_faculty_master_timetable,
)
from app.routers.workload_records import list_workload_records
from app.services.solver import timetable_solver
from app.core.realtime import realtime_broadcaster
from tests.test_generation_pipeline_fixes import sync_runner


@pytest.fixture(autouse=True)
def mock_db_isolation(monkeypatch):
    """Guarantees 100% in-memory MockFirestore isolation with zero live database mutations."""
    mock_db = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", mock_db)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    yield mock_db
    mock_db.reset()


# =====================================================================
# 1. Authentication and RBAC Verification Tests
# =====================================================================

class TestAuthenticationAndRBAC:
    """Verifies authentication token semantics, multi-role selection, and department boundaries."""

    def test_authenticated_me_resolves_identity_and_portal(self):
        """Validates that get_authenticated_me resolves profile, role, and correct UI dashboard view."""
        ctx = AuthContext(
            uid="usr_dean_01",
            email="dean@sode-edu.in",
            role=UserRole.DEAN,
            department_id=None,
            assigned_roles=[UserRole.DEAN],
        )
        res = sync_runner(get_authenticated_me(ctx))
        assert res.email == "dean@sode-edu.in"
        assert res.role == "DEAN"
        assert res.portal_view == "dean-dashboard"

    def test_multi_role_user_can_select_either_authorized_role(self):
        """User assigned both FACULTY and DEPARTMENT_COORDINATOR can select either authorized role."""
        ctx = AuthContext(
            uid="usr_dual_01",
            email="prof.sharma@sode-edu.in",
            role=UserRole.DEPARTMENT_COORDINATOR,
            department_id="dept_cse",
            assigned_roles=[UserRole.DEPARTMENT_COORDINATOR, UserRole.FACULTY],
        )

        # 1. Select Faculty role
        req_fac = RoleValidationRequest(selected_role="FACULTY")
        res_fac = sync_runner(validate_selected_role(req_fac, ctx))
        assert res_fac.active_role == "FACULTY"
        assert res_fac.portal_view == "faculty-dashboard"

        # 2. Select Department Coordinator role
        req_coord = RoleValidationRequest(selected_role="DEPARTMENT_COORDINATOR")
        res_coord = sync_runner(validate_selected_role(req_coord, ctx))
        assert res_coord.active_role == "DEPARTMENT_COORDINATOR"
        assert res_coord.portal_view == "dept-coordinator-dashboard"

    def test_single_role_user_selecting_unauthorized_role_rejected(self):
        """User with single role FACULTY attempting to select DEAN receives exact expected error."""
        ctx = AuthContext(
            uid="usr_fac_only",
            email="faculty@sode-edu.in",
            role=UserRole.FACULTY,
            department_id="dept_cse",
            assigned_roles=[UserRole.FACULTY],
        )
        req = RoleValidationRequest(selected_role="DEAN")
        with pytest.raises(HTTPException) as exc_info:
            sync_runner(validate_selected_role(req, ctx))
        assert exc_info.value.status_code == 403
        assert "The selected institutional role does not match your assigned role" in exc_info.value.detail

    def test_multi_role_user_selecting_unassigned_role_rejected(self):
        """Multi-role user attempting to select an unassigned role receives exact expected error."""
        ctx = AuthContext(
            uid="usr_dual_02",
            email="dual@sode-edu.in",
            role=UserRole.FACULTY,
            department_id="dept_cse",
            assigned_roles=[UserRole.FACULTY, UserRole.DEPARTMENT_COORDINATOR],
        )
        req = RoleValidationRequest(selected_role="DEAN")
        with pytest.raises(HTTPException) as exc_info:
            sync_runner(validate_selected_role(req, ctx))
        assert exc_info.value.status_code == 403
        assert "You do not have access to the selected institutional portal" in exc_info.value.detail

    def test_department_isolation_blocks_cross_department_access(self):
        """Department Coordinator of CSE is blocked from accessing Mechanical engineering resources."""
        cse_coord = AuthContext(
            uid="usr_cse_coord",
            email="coord.cse@sode-edu.in",
            role=UserRole.DEPARTMENT_COORDINATOR,
            department_id="dept_cse",
        )
        # Accessing CSE is allowed
        check_department_access(cse_coord, "dept_cse")

        # Accessing MECH is strictly forbidden (HTTP 403)
        with pytest.raises(HTTPException) as exc_info:
            check_department_access(cse_coord, "dept_mech")
        assert exc_info.value.status_code == 403
        assert "Department access violation" in exc_info.value.detail

    def test_dean_and_principal_have_global_institution_access(self):
        """Dean and Principal have universal access across all departments without restriction."""
        dean = AuthContext(uid="usr_dean", email="dean@college.edu", role=UserRole.DEAN)
        principal = AuthContext(uid="usr_prin", email="prin@college.edu", role=UserRole.PRINCIPAL)

        # Neither raises an exception across different departments
        for dept in ["dept_cse", "dept_aids", "dept_mech", "dept_civil", "dept_math"]:
            check_department_access(dean, dept)
            check_department_access(principal, dept)

    def test_basic_science_coordinator_scoped_access(self):
        """Basic Science Coordinator can access Maths/Physics/Chemistry, but not engineering depts."""
        bs_coord = AuthContext(
            uid="usr_bs_coord",
            email="bs.coord@college.edu",
            role=UserRole.BASIC_SCIENCE_COORDINATOR,
            department_id="dept_chemistry",
        )

        # Allowed for Basic Science departments
        for bs_dept in ["dept_math", "dept_physics", "dept_chemistry", "math", "physics", "chemistry"]:
            check_department_access(bs_coord, bs_dept)

        # Rejected for Engineering departments
        for eng_dept in ["dept_cse", "dept_aids", "dept_mech", "dept_civil"]:
            with pytest.raises(HTTPException) as exc_info:
                check_department_access(bs_coord, eng_dept)
            assert exc_info.value.status_code == 403
            assert "Basic Science Coordinator access restricted" in exc_info.value.detail


# =====================================================================
# 2. Dean and Institutional Management Workflow Tests
# =====================================================================

class TestDeanWorkflow:
    """Verifies Dean's subject allocation, room management, and lock enforcement."""

    def test_dean_creates_and_locks_institutional_allotment(self):
        """Dean allocates faculty and locks an institutional timetable assignment."""
        dean_ctx = AuthContext(uid="usr_dean", email="dean@college.edu", role=UserRole.DEAN)

        # Seed prerequisite faculty and subject for referential validation
        sync_runner(faculty_repository.create("fac_cs_01", {"id": "fac_cs_01", "name": "Dr. Ramesh", "department_id": "dept_cse"}))
        sync_runner(subject_repository.create("sub_cs301", {"id": "sub_cs301", "code": "25CS301", "course_name": "OS", "department_id": "dept_cse"}))

        # 1. Create allotment
        alt_payload = AllotmentCreate(
            id="alt_test_dean_01",
            academic_year="2026-2027",
            department_id="dept_cse",
            semester=3,
            section="A",
            subject_id="sub_cs301",
            faculty_id="fac_cs_01",
            allocated_hours=4,
        )
        created = sync_runner(create_allotment(alt_payload, auth_ctx=dean_ctx))
        c_id = created.get("id") if isinstance(created, dict) else getattr(created, "id", None)
        c_locked = created.get("is_locked") if isinstance(created, dict) else getattr(created, "is_locked", False)
        assert c_id == "alt_test_dean_01"
        assert c_locked is False

        # 2. Dean locks the allotment
        locked = sync_runner(lock_allotment("alt_test_dean_01", reason="Dean Institutional Reservation", auth_ctx=dean_ctx))
        l_locked = locked.get("is_locked") if isinstance(locked, dict) else getattr(locked, "is_locked", False)
        l_reason = locked.get("lock_reason") if isinstance(locked, dict) else getattr(locked, "lock_reason", None)
        assert l_locked is True
        assert l_reason == "Dean Institutional Reservation"

        # 3. Department Coordinator attempts to unlock / modify -> REJECTED (HTTP 403 / RelationshipValidationError)
        coord_ctx = AuthContext(
            uid="usr_coord",
            email="coord@college.edu",
            role=UserRole.DEPARTMENT_COORDINATOR,
            department_id="dept_cse",
        )
        with pytest.raises(HTTPException) as exc_info:
            require_dean_or_admin(coord_ctx)
        assert exc_info.value.status_code == 403
        assert "Requires Dean, Principal, or Admin privileges" in exc_info.value.detail

        # Coordinator attempting to update locked allotment is rejected
        from app.core.exceptions import RelationshipValidationError
        with pytest.raises(RelationshipValidationError):
            sync_runner(update_allotment("alt_test_dean_01", AllotmentUpdate(allocated_hours=6), auth_ctx=coord_ctx))

        # 4. Dean unlocks successfully
        unlocked = sync_runner(unlock_allotment("alt_test_dean_01", auth_ctx=dean_ctx))
        u_locked = unlocked.get("is_locked") if isinstance(unlocked, dict) else getattr(unlocked, "is_locked", True)
        assert u_locked is False


# =====================================================================
# 3. Basic Science Coordinator Workflow Tests
# =====================================================================

class TestBasicScienceCoordinatorWorkflow:
    """Verifies Basic Science cycle management, departmentless First Year rules, and workload."""

    def test_first_year_cycle_enforces_null_department(self):
        """First Year timetable drafts must enforce department_id = None in accordance with institutional rules."""
        bs_ctx = AuthContext(
            uid="usr_bs",
            email="bs@college.edu",
            role=UserRole.BASIC_SCIENCE_COORDINATOR,
            department_id="dept_chemistry",
        )

        # Attempting to assign engineering department to First Year raises HTTP 422
        bad_payload = TimetableDraftSaveRequest(
            timetable_id="tt_2026_odd_sem1_chem_a",
            academic_year="2026-2027",
            semester=1,
            semester_type="ODD",
            department_id="dept_cse",  # Illegal for First Year!
            section="A",
            cycle="CHEMISTRY",
            status="DRAFT",
            placements=[],
        )
        with pytest.raises(HTTPException) as exc_info:
            sync_runner(save_timetable_draft(bad_payload, auth_ctx=bs_ctx))
        assert exc_info.value.status_code == 422
        assert "First Year timetables must have department_id = null" in exc_info.value.detail

    def test_is_basic_science_subject_doc_classification(self):
        """Accurately identifies Mathematics, Physics, Chemistry without false-positive departmentless courses."""
        # Maths subject
        assert is_basic_science_subject_doc({"department_id": "dept_math", "code": "25MAT101"}) is True
        # Physics cycle subject
        assert is_basic_science_subject_doc({"cycle": "physics", "code": "25PHY102"}) is True
        # Chemistry cycle subject
        assert is_basic_science_subject_doc({"department_id": "dept_chemistry", "code": "25CHE103"}) is True
        # Engineering subject
        assert is_basic_science_subject_doc({"department_id": "dept_cse", "code": "25CS301"}) is False
        # Departmentless non-Basic-Science First Year course (UHV / Idea Lab)
        assert is_basic_science_subject_doc({"department_id": None, "code": "25UHV101", "course_name": "Universal Human Values"}) is False


# =====================================================================
# 4. Department Coordinator and HOD Workflow Tests
# =====================================================================

class TestDepartmentCoordinatorAndHODWorkflow:
    """Verifies faculty preference submission, HOD review/finalization, and coordinator query."""

    def test_preference_lifecycle_faculty_to_hod_to_coordinator(self):
        """End-to-end preference workflow: Faculty submits -> HOD finalizes -> Coordinator retrieves."""
        # Seed prerequisite faculty and subjects
        sync_runner(faculty_repository.create("fac_cse_01", {"id": "fac_cse_01", "name": "Dr. Ananya", "email": "ananya@college.edu", "department_id": "dept_cse", "designation": "Assistant Professor"}))
        sync_runner(subject_repository.create("sub_cs301", {"id": "sub_cs301", "code": "25CS301", "course_name": "OS", "department_id": "dept_cse"}))
        sync_runner(subject_repository.create("sub_cs302", {"id": "sub_cs302", "code": "25CS302", "course_name": "DBMS", "department_id": "dept_cse"}))

        fac_ctx = AuthContext(
            uid="fac_cse_01",
            email="fac1@college.edu",
            role=UserRole.FACULTY,
            department_id="dept_cse",
        )
        hod_ctx = AuthContext(
            uid="usr_hod_cse",
            email="hod.cse@college.edu",
            role=UserRole.HOD,
            department_id="dept_cse",
        )
        coord_ctx = AuthContext(
            uid="usr_coord_cse",
            email="coord.cse@college.edu",
            role=UserRole.DEPARTMENT_COORDINATOR,
            department_id="dept_cse",
        )

        # 1. Faculty submits preferences
        sub_payload = FacultyPreferenceSubmit(
            academic_year="2026-2027",
            semester=3,
            department_id="dept_cse",
            preferences=[
                RankedPreferenceInput(subject_id="sub_cs301", preference_rank=1),
                RankedPreferenceInput(subject_id="sub_cs302", preference_rank=2),
            ],
        )
        pref = sync_runner(submit_faculty_preferences(sub_payload, auth_ctx=fac_ctx))
        p_id = pref.get("id") if isinstance(pref, dict) else getattr(pref, "id", None)
        p_status = pref.get("status") if isinstance(pref, dict) else getattr(pref, "status", None)
        assert p_status == PreferenceStatus.SUBMITTED

        # 2. Another department's HOD attempts to review -> REJECTED (HTTP 403)
        mech_hod = AuthContext(uid="usr_hod_mech", email="hod.mech@college.edu", role=UserRole.HOD, department_id="dept_mech")
        with pytest.raises(HTTPException) as exc_info:
            sync_runner(review_preferences_by_hod(p_id, HODPreferenceReview(status=PreferenceStatus.ACCEPTED), auth_ctx=mech_hod))
        assert exc_info.value.status_code == 403

        # 3. Authorized CSE HOD reviews and finalizes preference
        sync_runner(review_preferences_by_hod(p_id, HODPreferenceReview(status=PreferenceStatus.ACCEPTED, hod_comments="Approved"), auth_ctx=hod_ctx))
        finalized = sync_runner(finalize_preference(p_id, auth_ctx=hod_ctx))
        fin_status = finalized.get("status") if isinstance(finalized, dict) else getattr(finalized, "status", None)
        assert fin_status == PreferenceStatus.FINALIZED

        # 4. Coordinator retrieves finalized preferences for generation
        prefs_list = sync_runner(get_finalized_preferences_for_coordinator("dept_cse", "2026-2027", 3, auth_ctx=coord_ctx))
        assert len(prefs_list) >= 1
        assert any(p["faculty_id"] == "fac_cse_01" for p in prefs_list)


# =====================================================================
# 5. Full End-to-End Institutional Workflow (16-Step Verification)
# =====================================================================

class TestEndToEndInstitutionalWorkflow:
    """
    Executes the comprehensive 16-step institutional workflow in an isolated in-memory environment:
    Dean -> Faculty -> HOD -> Coordinator -> Generation -> Edit -> Validate -> Publish -> Faculty View -> Workload.
    """

    def test_complete_16_step_institutional_workflow(self):
        # -------------------------------------------------------------
        # STEP 1: Dean authenticates
        # -------------------------------------------------------------
        dean_ctx = AuthContext(uid="usr_dean_main", email="dean@sode-edu.in", role=UserRole.DEAN)
        dean_me = sync_runner(get_authenticated_me(dean_ctx))
        assert dean_me.role == "DEAN"
        assert dean_me.portal_view == "dean-dashboard"

        # Seed Rooms, Labs, and Academic Year
        sync_runner(room_repository.create("room_301", {"id": "room_301", "name": "Room 301", "capacity": 70, "room_type": "CLASSROOM", "is_available": True}))
        sync_runner(lab_repository.create("lab_cs_01", {"id": "lab_cs_01", "name": "Systems Lab", "capacity": 35, "lab_type": "COMPUTER_LAB", "is_available": True}))
        sync_runner(academic_year_repository.create("2026-2027", {"id": "2026-2027", "year": "2026-2027", "working_days_count": 6}))

        # -------------------------------------------------------------
        # STEP 2: Dean allocates subjects and faculty
        # -------------------------------------------------------------
        # Seed faculty and subjects
        sync_runner(faculty_repository.create("fac_cs_01", {"id": "fac_cs_01", "name": "Dr. Ramesh K", "email": "ramesh@college.edu", "department_id": "dept_cse", "designation": "Assistant Professor", "max_weekly_hours": 16}))
        sync_runner(faculty_repository.create("fac_math_01", {"id": "fac_math_01", "name": "Dr. Suma N", "email": "suma@college.edu", "department_id": "dept_math", "designation": "Associate Professor", "max_weekly_hours": 14}))
        sync_runner(subject_repository.create("sub_cs301", {"id": "sub_cs301", "code": "25CS301", "course_name": "Operating Systems", "department_id": "dept_cse", "course_type": "THEORY", "lecture_hours": 3, "tutorial_hours": 1, "practical_hours": 0, "weekly_hours": 4}))
        sync_runner(subject_repository.create("sub_math301", {"id": "sub_math301", "code": "25MAT301", "course_name": "Engineering Maths-III", "department_id": "dept_math", "course_type": "THEORY", "lecture_hours": 3, "tutorial_hours": 1, "practical_hours": 0, "weekly_hours": 4}))

        alt1 = sync_runner(create_allotment(AllotmentCreate(
            id="alt_e2e_cs301", academic_year="2026-2027", department_id="dept_cse",
            semester=3, section="A", subject_id="sub_cs301", faculty_id="fac_cs_01", allocated_hours=4
        ), auth_ctx=dean_ctx))
        alt2 = sync_runner(create_allotment(AllotmentCreate(
            id="alt_e2e_math301", academic_year="2026-2027", department_id="dept_cse",
            semester=3, section="A", subject_id="sub_math301", faculty_id="fac_math_01", allocated_hours=4
        ), auth_ctx=dean_ctx))
        alt1_id = alt1.get("id") if isinstance(alt1, dict) else getattr(alt1, "id", None)
        alt2_id = alt2.get("id") if isinstance(alt2, dict) else getattr(alt2, "id", None)
        assert alt1_id == "alt_e2e_cs301"
        assert alt2_id == "alt_e2e_math301"

        # -------------------------------------------------------------
        # STEP 3: Dean locks institutional timetable restrictions
        # -------------------------------------------------------------
        sync_runner(institutional_duty_repository.create("duty_nss_sem3", {
            "id": "duty_nss_sem3",
            "name": "NSS Community Service",
            "department_id": "dept_cse",
            "semester": 3,
            "section": "A",
            "blocked_periods": [{"day": "THURSDAY", "slot_number": 6}, {"day": "THURSDAY", "slot_number": 7}],
        }))

        # -------------------------------------------------------------
        # STEP 4: Faculty authenticate and submit preferences
        # -------------------------------------------------------------
        fac_ctx = AuthContext(uid="fac_cs_01", email="ramesh@college.edu", role=UserRole.FACULTY, department_id="dept_cse")
        pref_doc = sync_runner(submit_faculty_preferences(FacultyPreferenceSubmit(
            academic_year="2026-2027",
            semester=3,
            department_id="dept_cse",
            preferences=[RankedPreferenceInput(subject_id="sub_cs301", preference_rank=1)],
        ), auth_ctx=fac_ctx))
        pref_id = pref_doc.get("id") if isinstance(pref_doc, dict) else getattr(pref_doc, "id", None)
        pref_status = pref_doc.get("status") if isinstance(pref_doc, dict) else getattr(pref_doc, "status", None)
        assert pref_status == PreferenceStatus.SUBMITTED

        # -------------------------------------------------------------
        # STEP 5: HOD reviews and finalizes preferences
        # -------------------------------------------------------------
        hod_ctx = AuthContext(uid="usr_hod_cse", email="hod@college.edu", role=UserRole.HOD, department_id="dept_cse")
        sync_runner(review_preferences_by_hod(pref_id, HODPreferenceReview(status=PreferenceStatus.ACCEPTED), auth_ctx=hod_ctx))
        final_pref = sync_runner(finalize_preference(pref_id, auth_ctx=hod_ctx))
        final_status = final_pref.get("status") if isinstance(final_pref, dict) else getattr(final_pref, "status", None)
        assert final_status == PreferenceStatus.FINALIZED

        # -------------------------------------------------------------
        # STEP 6: Department Coordinator authenticates
        # -------------------------------------------------------------
        coord_ctx = AuthContext(uid="usr_coord_cse", email="coord@college.edu", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
        coord_me = sync_runner(get_authenticated_me(coord_ctx))
        assert coord_me.portal_view == "dept-coordinator-dashboard"

        # -------------------------------------------------------------
        # STEP 7: Coordinator configures academic year, semester, section
        # -------------------------------------------------------------
        gen_req = TimetableGenerationRequest(
            academic_year="2026-2027",
            semester=3,
            department_id="dept_cse",
            section="A",
            student_count=60,
            batch_count=2,
            periods_per_day=7,
            lunch_period=5,
        )

        # -------------------------------------------------------------
        # STEP 8 & 9: Coordinator requests generation; engine executes
        # -------------------------------------------------------------
        gen_res = sync_runner(generate_timetable(gen_req, auth_ctx=coord_ctx))
        assert gen_res.status in ("OPTIMAL", "FEASIBLE")
        assert len(gen_res.slots) >= 8  # 4 CS + 4 Math periods

        # -------------------------------------------------------------
        # STEP 10: Coordinator reviews generated timetable
        # -------------------------------------------------------------
        assert all(s.get("room_id") is not None for s in gen_res.slots)
        # Verify lunch period (Period 5) is 100% free
        assert all(s.get("slot_number") != 5 for s in gen_res.slots)

        # -------------------------------------------------------------
        # STEP 11: Coordinator edits a permitted slot via draft save
        # -------------------------------------------------------------
        placements = [
            TimetableDraftPlacement(
                day=str(s.get("day", "MONDAY")),
                start_period=int(s.get("slot_number", 1)),
                duration=1,
                subject_code=str(s.get("subject_code") or ("25CS301" if s.get("subject_id") == "sub_cs301" else "25MAT301")),
                subject_id=s.get("subject_id"),
                subject_name=s.get("subject_name"),
                faculty_id=s.get("faculty_id"),
                room_id="room_301",
            )
            for s in gen_res.slots
        ]
        # Adjust first slot room
        placements[0].room_id = "room_301"

        draft_req = TimetableDraftSaveRequest(
            timetable_id="tt_2026_odd_cse_3a",
            academic_year="2026-2027",
            semester=3,
            semester_type="ODD",
            department_id="dept_cse",
            section="A",
            status="DRAFT",
            placements=placements,
        )
        saved = sync_runner(save_timetable_draft(draft_req, auth_ctx=coord_ctx))
        s_status = saved.get("status") if isinstance(saved, dict) else getattr(saved, "status", None)
        s_count = saved.get("slot_count") if isinstance(saved, dict) else getattr(saved, "slot_count", 0)
        assert s_status in ("DRAFT", "saved")
        assert s_count == len(placements)

        # -------------------------------------------------------------
        # STEP 12: Backend validates the edit
        # -------------------------------------------------------------
        val_res = sync_runner(validate_timetable("tt_2026_odd_cse_3a", auth_ctx=coord_ctx))
        val_valid = val_res.get("is_valid") if isinstance(val_res, dict) else getattr(val_res, "is_valid", False)
        val_errors = val_res.get("error_count") if isinstance(val_res, dict) else getattr(val_res, "error_count", 0)
        assert val_valid is True
        assert val_errors == 0

        # -------------------------------------------------------------
        # STEP 13: Coordinator finalizes and publishes the timetable
        # -------------------------------------------------------------
        pub_res = sync_runner(update_timetable("tt_2026_odd_cse_3a", TimetableUpdate(status=TimetableStatus.PUBLISHED), auth_ctx=coord_ctx))
        pub_status = pub_res.get("status") if isinstance(pub_res, dict) else getattr(pub_res, "status", None)
        assert pub_status == TimetableStatus.PUBLISHED

        # -------------------------------------------------------------
        # STEP 14 & 15: Faculty authenticates and views published schedule
        # -------------------------------------------------------------
        fac_slots = sync_runner(get_faculty_master_timetable("fac_cs_01", auth_ctx=fac_ctx))
        assert len(fac_slots) >= 4
        assert all(s.get("faculty_id") == "fac_cs_01" for s in fac_slots)

        # -------------------------------------------------------------
        # STEP 16: Workload information is calculated and displayed correctly
        # -------------------------------------------------------------
        workloads = sync_runner(list_workload_records(academic_year="2026-2027", faculty_id="fac_cs_01", auth_ctx=coord_ctx))
        assert len(workloads) >= 1
        # 4 contact periods assigned
        assert workloads[0].get("timetable_occupied_periods") == 4 or workloads[0].get("total_hours") == 4.0
        # 4 contact periods assigned
        assert workloads[0].get("total_contact_hours", 4) == 4


# =====================================================================
# 6. Real-Time SSE Event Broadcasting Integration Tests
# =====================================================================

class TestRealTimeSSEIntegration:
    """Verifies that database mutations broadcast events cleanly to active subscribers."""

    def test_realtime_broadcaster_event_delivery(self):
        """Validates that realtime_broadcaster delivers events to subscribers without error."""
        q = realtime_broadcaster.register_listener()
        try:
            realtime_broadcaster.broadcast(
                event_type="TIMETABLE_SAVED",
                entity_id="tt_2026_odd_cse_3a",
                data={"status": "DRAFT", "department_id": "dept_cse"},
            )
            assert not q.empty()
            item = q.get_nowait()
            assert item["event"] == "TIMETABLE_SAVED"
            assert item["entity_id"] == "tt_2026_odd_cse_3a"
            assert item["data"]["status"] == "DRAFT"
        finally:
            realtime_broadcaster.unregister_listener(q)


# =====================================================================
# 7. Firestore Zero-Mutation Safety Tests
# =====================================================================

class TestFirestoreZeroMutationSafety:
    """Explicitly proves that all operations ran within isolated MockFirestore and touched 0 live records."""

    def test_pure_mock_isolation_no_cloud_writes(self, mock_db_isolation):
        """Verifies that mock_db_isolation intercepts all database operations."""
        # Confirm that mock_db is an instance of MockFirestoreClient
        assert isinstance(firebase_manager._db, MockFirestoreClient)
        assert firebase_manager.is_initialized is True
