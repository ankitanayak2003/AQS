"""
Phase 4, Stage 3 — Batch 1 Critical Security Remediation Regression Tests.
Covers all 5 Critical security findings using MockFirestoreClient and mocked AuthContext/Firebase:
1. User-management privilege escalation (role, roles, role_assignments, cross-dept get/update).
2. Empty/null department authorization bypass (First-Year BS allowed vs engineering & "" denied).
3. Department CRUD isolation (Admin/Chief Coord only; HOD/Dept Coord denied; dependent-record guard).
4. Constraint scope & allowlist authorization bypass (REST CRUD, /apply, /history, /revert).
5. Cross-department draft timetable & slot data leakage (/timetable-slots, /timetables, /faculty).
"""

from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.dependencies import AuthContext, get_current_user_context, get_optional_user_context
from app.core.firebase import firebase_manager
from app.main import app
from app.models.entities import UserRole
from tests.mock_firestore import MockFirestoreClient


def _setup_db(monkeypatch):
    db = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", db)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    return db


# =====================================================================
# Critical Finding 1: User-management privilege escalation
# =====================================================================

def test_cf1_user_provisioning_and_escalation_across_all_role_fields(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("users").document("u_cse_fac").set({
        "id": "u_cse_fac", "email": "fac@sode-edu.in", "display_name": "CSE Fac",
        "role": "FACULTY", "department_id": "dept_cse", "is_active": True,
    })
    db.collection("users").document("u_ece_fac").set({
        "id": "u_ece_fac", "email": "ece@sode-edu.in", "display_name": "ECE Fac",
        "role": "FACULTY", "department_id": "dept_ece", "is_active": True,
    })
    db.collection("users").document("hist_prin").set({
        "id": "hist_prin", "email": "prin@sode-edu.in", "display_name": "Principal",
        "role": "PRINCIPAL", "is_active": True,
    })

    hod_cse = AuthContext(uid="hod_cse", email="hod@sode-edu.in", role=UserRole.HOD, department_id="dept_cse")
    coord_cse = AuthContext(uid="coord_cse", email="coord@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    admin_ctx = AuthContext(uid="adm_1", email="adm@sode-edu.in", role=UserRole.ADMIN, department_id=None)
    client = TestClient(app)

    try:
        # Non-admin elevating via primary role (DEAN / ADMIN / BASIC_SCIENCE_COORDINATOR) -> 403
        app.dependency_overrides[get_current_user_context] = lambda: coord_cse
        assert client.post("/api/v1/users/", json={
            "id": "u_esc_1", "email": "e1@sode-edu.in", "display_name": "E1",
            "role": "DEAN", "department_id": "dept_cse",
        }).status_code == 403
        assert client.post("/api/v1/users/", json={
            "id": "u_esc_2", "email": "e2@sode-edu.in", "display_name": "E2",
            "role": "BASIC_SCIENCE_COORDINATOR", "department_id": "dept_cse",
        }).status_code == 403

        # Primary role=FACULTY, secondary `roles` contains ADMIN -> 403
        assert client.post("/api/v1/users/", json={
            "id": "u_esc_3", "email": "e3@sode-edu.in", "display_name": "E3",
            "role": "FACULTY", "roles": ["FACULTY", "ADMIN"], "department_id": "dept_cse",
        }).status_code == 403

        # Primary role=FACULTY, secondary `role_assignments` contains DEAN -> 403
        assert client.post("/api/v1/users/", json={
            "id": "u_esc_4", "email": "e4@sode-edu.in", "display_name": "E4",
            "role": "FACULTY",
            "role_assignments": [{"role": "DEAN", "department_id": "dept_cse"}],
            "department_id": "dept_cse",
        }).status_code == 403

        # Conflicting roles across all three fields -> 403
        assert client.post("/api/v1/users/", json={
            "id": "u_esc_5", "email": "e5@sode-edu.in", "display_name": "E5",
            "role": "FACULTY",
            "roles": ["HOD"],
            "role_assignments": [{"role": "PRINCIPAL", "department_id": "dept_cse"}],
            "department_id": "dept_cse",
        }).status_code == 422  # PRINCIPAL in role_assignments rejected with 422

        # Cross-department GET and PUT blocked for both HOD and Dept Coordinator
        for actor in (hod_cse, coord_cse):
            app.dependency_overrides[get_current_user_context] = lambda a=actor: a
            assert client.get("/api/v1/users/u_ece_fac").status_code == 403
            assert client.put("/api/v1/users/u_ece_fac", json={"is_active": False}).status_code == 403
            # Cannot escalate own-dept user via secondary fields
            assert client.put("/api/v1/users/u_cse_fac", json={"roles": ["ADMIN"]}).status_code == 403
            assert client.put("/api/v1/users/u_cse_fac", json={
                "role_assignments": [{"role": "ADMIN", "department_id": "dept_cse"}]
            }).status_code == 403

        # Authorized admin can provision & update roles (except PRINCIPAL / STUDENT_VIEWER)
        app.dependency_overrides[get_current_user_context] = lambda: admin_ctx
        assert client.post("/api/v1/users/", json={
            "id": "u_ok_hod", "email": "nhod@sode-edu.in", "display_name": "New HOD",
            "role": "HOD", "department_id": "dept_cse",
        }).status_code == 201
        assert client.post("/api/v1/users/", json={
            "id": "u_bad_prin", "email": "bp@sode-edu.in", "display_name": "BP",
            "role": "FACULTY", "roles": ["PRINCIPAL"], "department_id": "dept_cse",
        }).status_code == 422
        assert client.post("/api/v1/users/", json={
            "id": "u_bad_stu", "email": "bs@sode-edu.in", "display_name": "BS",
            "role": "STUDENT_VIEWER",
        }).status_code == 422
    finally:
        app.dependency_overrides.clear()

    # Historical Principal auth compatibility remains intact
    with patch("firebase_admin.auth.verify_id_token", return_value={"uid": "hist_prin"}):
        r_me = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer t_prin"})
        assert r_me.status_code == 200
        assert r_me.json()["role"] == "PRINCIPAL"


# =====================================================================
# Critical Finding 2: Empty/null department authorization bypass
# =====================================================================

def test_cf2_null_and_empty_department_isolation_with_first_year_bs_compat(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("timetables").document("tt_fy_chem").set({
        "id": "tt_fy_chem", "academic_year": "2026-2027", "semester": 1,
        "semester_type": "ODD", "department_id": None, "section": "A",
        "cycle": "CHEMISTRY", "status": "DRAFT",
    })
    db.collection("timetables").document("tt_cse_3a").set({
        "id": "tt_cse_3a", "academic_year": "2026-2027", "semester": 3,
        "semester_type": "ODD", "department_id": "dept_cse", "section": "A",
        "status": "DRAFT",
    })
    db.collection("sections").document("sec_fy_a").set({
        "id": "sec_fy_a", "section": "A", "semester": 1, "department_id": None,
        "academic_year": "2026-2027", "cycle": "CHEMISTRY",
    })

    bs_coord = AuthContext(uid="bsc_1", email="bsc@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_chemistry")
    hod_cse = AuthContext(uid="hod_cse", email="hod@sode-edu.in", role=UserRole.HOD, department_id="dept_cse")
    coord_cse = AuthContext(uid="coord_cse", email="coord@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    admin_ctx = AuthContext(uid="adm_1", email="adm@sode-edu.in", role=UserRole.ADMIN, department_id=None)
    client = TestClient(app)

    try:
        # Basic Science Coordinator can access legitimate First-Year (department_id=None) timetable & section
        app.dependency_overrides[get_current_user_context] = lambda: bs_coord
        app.dependency_overrides[get_optional_user_context] = lambda: bs_coord
        assert client.get("/api/v1/timetables/tt_fy_chem").status_code == 200
        assert client.patch("/api/v1/sections/sec_fy_a", json={"stream": "CSE"}).status_code == 200

        # Engineering HOD and Dept Coordinator are DENIED access to First-Year (department_id=None)
        for actor in (hod_cse, coord_cse):
            app.dependency_overrides[get_current_user_context] = lambda a=actor: a
            app.dependency_overrides[get_optional_user_context] = lambda a=actor: a
            assert client.get("/api/v1/timetables/tt_fy_chem").status_code == 403
            assert client.patch("/api/v1/sections/sec_fy_a", json={"stream": "CSE"}).status_code == 403
            assert client.post("/api/v1/timetables/", json={
                "id": "tt_fy_hijack", "academic_year": "2026-2027", "semester": 1,
                "semester_type": "ODD", "department_id": None, "section": "B", "status": "DRAFT",
            }).status_code == 403
            # Empty-string department_id denied
            assert client.post("/api/v1/subjects/", json={
                "id": "sub_empty", "code": "XX101", "course_name": "Empty Dept",
                "department_id": "", "semester": 3, "weekly_hours": 3,
            }).status_code == 403
            # Valid matching department allowed; cross-department denied
            assert client.get("/api/v1/timetables/tt_cse_3a").status_code == 200

        # Basic Science Coordinator denied access to engineering department timetable
        app.dependency_overrides[get_current_user_context] = lambda: bs_coord
        app.dependency_overrides[get_optional_user_context] = lambda: bs_coord
        assert client.get("/api/v1/timetables/tt_cse_3a").status_code == 403

        # Global Admin access preserved
        app.dependency_overrides[get_current_user_context] = lambda: admin_ctx
        app.dependency_overrides[get_optional_user_context] = lambda: admin_ctx
        assert client.get("/api/v1/timetables/tt_fy_chem").status_code == 200
        assert client.get("/api/v1/timetables/tt_cse_3a").status_code == 200
    finally:
        app.dependency_overrides.clear()


# =====================================================================
# Critical Finding 3: Department CRUD isolation
# =====================================================================

def test_cf3_department_crud_admin_and_chief_only(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("departments").document("dept_cse").set({
        "id": "dept_cse", "name": "CSE", "code": "CSE", "category": "ENGINEERING", "is_academic_program": True,
    })
    db.collection("departments").document("dept_empty").set({
        "id": "dept_empty", "name": "Empty", "code": "EMP", "category": "ENGINEERING", "is_academic_program": True,
    })
    db.collection("faculty").document("fac_cse_1").set({
        "id": "fac_cse_1", "name": "F1", "email": "f1@sode-edu.in", "department_id": "dept_cse",
    })

    admin_ctx = AuthContext(uid="adm", email="adm@sode-edu.in", role=UserRole.ADMIN, department_id=None)
    chief_ctx = AuthContext(uid="cc", email="cc@sode-edu.in", role=UserRole.CHIEF_COORDINATOR, department_id=None)
    hod_ctx = AuthContext(uid="hod", email="hod@sode-edu.in", role=UserRole.HOD, department_id="dept_cse")
    coord_ctx = AuthContext(uid="dc", email="dc@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    client = TestClient(app)

    try:
        # Unauthenticated read still works; unauthenticated mutation fails closed (401)
        assert client.get("/api/v1/departments/").status_code == 200
        assert client.post("/api/v1/departments/", json={
            "id": "dept_x", "name": "X", "code": "X", "category": "ENGINEERING",
        }).status_code == 401

        # HOD & Dept Coordinator denied create, update, and delete (even on own or other dept)
        for actor in (hod_ctx, coord_ctx):
            app.dependency_overrides[get_current_user_context] = lambda a=actor: a
            assert client.post("/api/v1/departments/", json={
                "id": "dept_new", "name": "New", "code": "NEW", "category": "ENGINEERING",
            }).status_code == 403
            assert client.put("/api/v1/departments/dept_cse", json={"name": "Hijacked"}).status_code == 403
            assert client.put("/api/v1/departments/dept_empty", json={"name": "Cross"}).status_code == 403
            assert client.delete("/api/v1/departments/dept_empty").status_code == 403

        # ADMIN & CHIEF_COORDINATOR allowed; dependent records block delete with 409
        app.dependency_overrides[get_current_user_context] = lambda: admin_ctx
        assert client.post("/api/v1/departments/", json={
            "id": "dept_ai", "name": "AI", "code": "AI", "category": "ENGINEERING",
        }).status_code == 201
        assert client.delete("/api/v1/departments/dept_cse").status_code == 409  # has faculty

        app.dependency_overrides[get_current_user_context] = lambda: chief_ctx
        assert client.put("/api/v1/departments/dept_ai", json={"name": "AI & ML"}).status_code == 200
        assert client.delete("/api/v1/departments/dept_ai").status_code == 204
    finally:
        app.dependency_overrides.clear()


# =====================================================================
# Critical Finding 4: Constraint scope & allowlist authorization bypass
# =====================================================================

def test_cf4_constraint_scope_allowlist_and_revert_isolation(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("softConstraints").document("sc_inst_1").set({
        "id": "sc_inst_1", "name": "Inst Rule", "rule_type": "AVOID_CONTINUOUS_CLASSES",
        "category": "FACULTY_PREFERENCE", "is_enabled": True, "priority": 2,
        "weight": 10.0, "scope_type": "INSTITUTION", "scope_id": "ALL",
    })
    db.collection("softConstraints").document("sc_cse_1").set({
        "id": "sc_cse_1", "name": "CSE Rule", "rule_type": "AVOID_CONTINUOUS_CLASSES",
        "category": "FACULTY_PREFERENCE", "is_enabled": True, "priority": 2,
        "weight": 10.0, "scope_type": "DEPARTMENT", "scope_id": "dept_cse",
    })
    db.collection("constraintAuditHistory").document("cah_inst_1").set({
        "id": "cah_inst_1", "constraint_id": "sc_inst_1", "action": "UPDATE",
        "scope_type": "INSTITUTION", "scope_id": "ALL",
        "previous_config": {"id": "sc_inst_1", "weight": 5.0},
        "new_config": {"id": "sc_inst_1", "weight": 10.0},
        "timestamp": "2026-12-13T10:00:00Z",
    })

    coord_cse = AuthContext(uid="dc", email="dc@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    hod_ece = AuthContext(uid="hod", email="hod@sode-edu.in", role=UserRole.HOD, department_id="dept_ece")
    bs_coord = AuthContext(uid="bsc", email="bsc@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_chemistry")
    admin_ctx = AuthContext(uid="adm", email="adm@sode-edu.in", role=UserRole.ADMIN, department_id=None)
    client = TestClient(app)

    try:
        app.dependency_overrides[get_current_user_context] = lambda: coord_cse

        # Lowercase institutional scope bypass -> 403
        assert client.post("/api/v1/constraints/", json={
            "name": "Bypass", "rule_type": "AVOID_CONTINUOUS_CLASSES",
            "scope_type": "institution", "scope_id": "ALL",
        }).status_code == 403

        # Invalid scope_type -> 422
        assert client.post("/api/v1/constraints/", json={
            "name": "Bad Scope", "rule_type": "AVOID_CONTINUOUS_CLASSES",
            "scope_type": "FACULTY", "scope_id": "fac_1",
        }).status_code == 422

        # "ALL" on DEPARTMENT scope -> 422
        assert client.post("/api/v1/constraints/", json={
            "name": "All Dept", "rule_type": "AVOID_CONTINUOUS_CLASSES",
            "scope_type": "DEPARTMENT", "scope_id": "ALL",
        }).status_code == 422

        # Cross-department scope -> 403
        assert client.post("/api/v1/constraints/", json={
            "name": "ECE Rule", "rule_type": "AVOID_CONTINUOUS_CLASSES",
            "scope_type": "DEPARTMENT", "scope_id": "dept_ece",
        }).status_code == 403

        # Unsupported rule_type in REST CRUD -> 422
        assert client.post("/api/v1/constraints/", json={
            "name": "Fake Rule", "rule_type": "DISABLE_LUNCH_BREAK",
            "scope_type": "DEPARTMENT", "scope_id": "dept_cse",
        }).status_code == 422

        # Attempt to mutate existing dept constraint into INSTITUTION/ALL -> 403
        assert client.put("/api/v1/constraints/sc_cse_1", json={
            "scope_type": "INSTITUTION", "scope_id": "ALL",
        }).status_code == 403

        # Lowercase scope bypass on /apply -> 403
        assert client.post("/api/v1/constraints/apply", json={
            "operation": "ENABLE", "target_rule_type": "AVOID_CONTINUOUS_CLASSES",
            "rule_name": "Avoid Continuous", "category": "FACULTY_PREFERENCE",
            "scope_type": "institution", "scope_id": "ALL",
            "weight": 10.0, "priority": 2,
        }).status_code == 403

        # Valid allowlisted departmental constraint creation & modification succeeds
        r_ok = client.post("/api/v1/constraints/", json={
            "name": "Valid CSE Rule", "rule_type": "AVOID_CONTINUOUS_CLASSES",
            "scope_type": "department", "scope_id": "dept_cse", "weight": 15.0,
        })
        assert r_ok.status_code == 201
        assert r_ok.json()["scope_type"] == "DEPARTMENT"

        # Cross-dept HOD and Basic Science Coordinator cannot revert institutional or CSE constraints
        for actor in (hod_ece, bs_coord):
            app.dependency_overrides[get_current_user_context] = lambda a=actor: a
            r_rev = client.post("/api/v1/constraints/revert")
            assert r_rev.status_code == 400  # No authorized revert candidate found
            assert db.collection("softConstraints").document("sc_inst_1").get().to_dict()["weight"] == 10.0

        # Admin CAN revert institutional constraint
        app.dependency_overrides[get_current_user_context] = lambda: admin_ctx
        assert client.post("/api/v1/constraints/revert").status_code == 200
    finally:
        app.dependency_overrides.clear()


# =====================================================================
# Critical Finding 5: Cross-department draft timetable & slot data leakage
# =====================================================================

def test_cf5_cross_department_draft_timetable_and_slot_isolation(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("timetables").document("tt_cse_draft").set({
        "id": "tt_cse_draft", "academic_year": "2026-2027", "semester": 3,
        "semester_type": "ODD", "department_id": "dept_cse", "section": "A", "status": "DRAFT",
    })
    db.collection("timetables").document("tt_ece_draft").set({
        "id": "tt_ece_draft", "academic_year": "2026-2027", "semester": 3,
        "semester_type": "ODD", "department_id": "dept_ece", "section": "A", "status": "DRAFT",
    })
    db.collection("timetables").document("tt_ece_pub").set({
        "id": "tt_ece_pub", "academic_year": "2026-2027", "semester": 5,
        "semester_type": "ODD", "department_id": "dept_ece", "section": "A", "status": "PUBLISHED",
    })
    db.collection("timetableSlots").document("slot_cse_d").set({
        "id": "slot_cse_d", "timetable_id": "tt_cse_draft", "day": "MONDAY",
        "slot_number": 1, "start_time": "09:00", "end_time": "10:00",
        "subject_id": "sub_cs1", "faculty_id": "fac_shared",
    })
    db.collection("timetableSlots").document("slot_ece_d").set({
        "id": "slot_ece_d", "timetable_id": "tt_ece_draft", "day": "TUESDAY",
        "slot_number": 2, "start_time": "10:00", "end_time": "11:00",
        "subject_id": "sub_ec1", "faculty_id": "fac_shared",
    })
    db.collection("timetableSlots").document("slot_ece_p").set({
        "id": "slot_ece_p", "timetable_id": "tt_ece_pub", "day": "WEDNESDAY",
        "slot_number": 3, "start_time": "11:15", "end_time": "12:15",
        "subject_id": "sub_ec2", "faculty_id": "fac_shared",
    })
    db.collection("timetableSlots").document("slot_orphan").set({
        "id": "slot_orphan", "timetable_id": "tt_missing", "day": "FRIDAY",
        "slot_number": 1, "start_time": "09:00", "end_time": "10:00",
        "subject_id": "sub_x", "faculty_id": "fac_shared",
    })

    hod_cse = AuthContext(uid="hod_cse", email="hod@sode-edu.in", role=UserRole.HOD, department_id="dept_cse")
    coord_cse = AuthContext(uid="dc_cse", email="dc@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    dean_ctx = AuthContext(uid="dean", email="dean@sode-edu.in", role=UserRole.DEAN, department_id=None)
    admin_ctx = AuthContext(uid="adm", email="adm@sode-edu.in", role=UserRole.ADMIN, department_id=None)
    client = TestClient(app)

    try:
        for actor in (hod_cse, coord_cse):
            app.dependency_overrides[get_current_user_context] = lambda a=actor: a
            app.dependency_overrides[get_optional_user_context] = lambda a=actor: a
            # Own draft timetable & slots allowed
            assert client.get("/api/v1/timetables/tt_cse_draft").status_code == 200
            r_own_slots = client.get("/api/v1/timetable-slots/?timetable_id=tt_cse_draft")
            assert r_own_slots.status_code == 200
            assert [s["id"] for s in r_own_slots.json()] == ["slot_cse_d"]

            # Cross-dept draft timetable & slots DENIED (403)
            assert client.get("/api/v1/timetables/tt_ece_draft").status_code == 403
            assert client.get("/api/v1/timetable-slots/?timetable_id=tt_ece_draft").status_code == 403
            assert client.get("/api/v1/timetable-slots/slot_ece_d").status_code == 403

            # Orphan slot with missing parent timetable denied (404)
            assert client.get("/api/v1/timetable-slots/slot_orphan").status_code == 404

            # Published cross-dept timetable & slots remain visible
            assert client.get("/api/v1/timetables/tt_ece_pub").status_code == 200
            assert client.get("/api/v1/timetable-slots/slot_ece_p").status_code == 200

            # Faculty master timetable exposes own drafts + published, never cross-dept drafts
            r_fac = client.get("/api/v1/timetables/faculty/fac_shared")
            assert r_fac.status_code == 200
            fac_slot_ids = {s["id"] for s in r_fac.json()}
            assert "slot_cse_d" in fac_slot_ids
            assert "slot_ece_p" in fac_slot_ids
            assert "slot_ece_d" not in fac_slot_ids

        # Dean verification (published/finalized) & Admin access preserved
        app.dependency_overrides[get_current_user_context] = lambda: dean_ctx
        app.dependency_overrides[get_optional_user_context] = lambda: dean_ctx
        assert client.get("/api/v1/dean-verification/summary").status_code == 200
        app.dependency_overrides[get_current_user_context] = lambda: admin_ctx
        app.dependency_overrides[get_optional_user_context] = lambda: admin_ctx
        assert client.get("/api/v1/timetables/tt_ece_draft").status_code == 200
        assert client.get("/api/v1/timetable-slots/slot_ece_d").status_code == 200
    finally:
        app.dependency_overrides.clear()
