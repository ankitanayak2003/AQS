"""
Phase 4 Stage 2 — Role Provisioning & Historical Compatibility Tests.
Verifies:
1. New PRINCIPAL and STUDENT_VIEWER user provisioning is rejected (422).
2. Role changes to PRINCIPAL or STUDENT_VIEWER via PUT /users/{id} are rejected (422).
3. Supported operational roles can still be provisioned with department RBAC intact.
4. Non-role updates on historical Principal/Student accounts preserve their roles.
5. Historical Principal and Student authentication (/auth/me, /auth/validate-role) remains compatible.
6. Unknown/invalid roles are rejected fail-closed.
"""

from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.dependencies import AuthContext, get_current_user_context
from app.core.firebase import firebase_manager
from app.main import app
from app.models.entities import UserRole
from tests.mock_firestore import MockFirestoreClient


def _setup_db(monkeypatch):
    db = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", db)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    return db


def test_01_new_principal_and_student_provisioning_rejected(monkeypatch):
    _setup_db(monkeypatch)
    admin_ctx = AuthContext(uid="adm_1", email="admin@sode-edu.in", role=UserRole.ADMIN, department_id=None)
    coord_ctx = AuthContext(uid="c_1", email="coord@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    client = TestClient(app)

    try:
        app.dependency_overrides[get_current_user_context] = lambda: admin_ctx
        r_prin = client.post("/api/v1/users/", json={
            "id": "usr_new_prin", "email": "np@sode-edu.in", "display_name": "New Prin", "role": "PRINCIPAL",
        })
        assert r_prin.status_code == 422

        app.dependency_overrides[get_current_user_context] = lambda: coord_ctx
        r_stu = client.post("/api/v1/users/", json={
            "id": "usr_new_stu", "email": "ns@sode-edu.in", "display_name": "New Stu",
            "role": "STUDENT_VIEWER", "department_id": "dept_cse",
        })
        assert r_stu.status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_02_supported_roles_provisionable_with_department_rbac(monkeypatch):
    _setup_db(monkeypatch)
    admin_ctx = AuthContext(uid="adm_1", email="admin@sode-edu.in", role=UserRole.ADMIN, department_id=None)
    coord_ctx = AuthContext(uid="c_1", email="coord@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    client = TestClient(app)

    try:
        app.dependency_overrides[get_current_user_context] = lambda: coord_ctx
        r_fac = client.post("/api/v1/users/", json={
            "id": "usr_fac_ok", "email": "f@sode-edu.in", "display_name": "Fac OK",
            "role": "FACULTY", "department_id": "dept_cse",
        })
        assert r_fac.status_code == 201

        r_cross = client.post("/api/v1/users/", json={
            "id": "usr_fac_cross", "email": "fc@sode-edu.in", "display_name": "Cross",
            "role": "FACULTY", "department_id": "dept_ece",
        })
        assert r_cross.status_code == 403

        app.dependency_overrides[get_current_user_context] = lambda: admin_ctx
        for uid, role in [
            ("u_dean", "DEAN"),
            ("u_hod", "HOD"),
            ("u_dc", "DEPARTMENT_COORDINATOR"),
            ("u_bsc", "BASIC_SCIENCE_COORDINATOR"),
        ]:
            r = client.post("/api/v1/users/", json={
                "id": uid, "email": f"{uid}@sode-edu.in", "display_name": uid,
                "role": role, "department_id": "dept_cse" if role in ("HOD", "DEPARTMENT_COORDINATOR") else None,
            })
            assert r.status_code == 201
    finally:
        app.dependency_overrides.clear()


def test_03_role_change_to_principal_or_student_blocked_historical_preserved(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("users").document("hist_prin").set({
        "id": "hist_prin", "email": "prin@sode-edu.in", "display_name": "Hist Principal",
        "role": "PRINCIPAL", "is_active": True,
    })
    db.collection("users").document("usr_fac").set({
        "id": "usr_fac", "email": "fac@sode-edu.in", "display_name": "Fac",
        "role": "FACULTY", "department_id": "dept_cse", "is_active": True,
    })
    admin_ctx = AuthContext(uid="adm_1", email="admin@sode-edu.in", role=UserRole.ADMIN, department_id=None)
    app.dependency_overrides[get_current_user_context] = lambda: admin_ctx
    client = TestClient(app)

    try:
        assert client.put("/api/v1/users/usr_fac", json={"role": "PRINCIPAL"}).status_code == 422
        assert client.put("/api/v1/users/usr_fac", json={"role": "STUDENT_VIEWER"}).status_code == 422

        # Non-role update on historical Principal succeeds without changing role
        r_upd = client.put("/api/v1/users/hist_prin", json={"display_name": "Hist Principal Updated"})
        assert r_upd.status_code == 200
        assert r_upd.json()["role"] == "PRINCIPAL"
    finally:
        app.dependency_overrides.clear()


def test_04_historical_principal_and_student_auth_preserved_and_unknown_rejected(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("users").document("hist_prin").set({
        "id": "hist_prin", "email": "prin@sode-edu.in", "display_name": "Hist Principal",
        "role": "PRINCIPAL", "is_active": True,
    })
    db.collection("users").document("hist_stu").set({
        "id": "hist_stu", "email": "stu@sode-edu.in", "display_name": "Hist Student",
        "role": "STUDENT_VIEWER", "is_active": True,
    })
    db.collection("users").document("bad_usr").set({
        "id": "bad_usr", "email": "bad@sode-edu.in", "display_name": "Bad",
        "role": "UNKNOWN_ROLE", "is_active": True,
    })
    client = TestClient(app)

    with patch("firebase_admin.auth.verify_id_token", return_value={"uid": "hist_prin"}):
        r_me = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer t_prin"})
        assert r_me.status_code == 200
        assert r_me.json()["role"] == "PRINCIPAL"
        assert r_me.json()["portal_view"] == "principal-dashboard"

    with patch("firebase_admin.auth.verify_id_token", return_value={"uid": "hist_stu"}):
        r_stu = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer t_stu"})
        assert r_stu.status_code == 200
        assert r_stu.json()["role"] == "STUDENT_VIEWER"
        assert r_stu.json()["portal_view"] == "student-dashboard"

    with patch("firebase_admin.auth.verify_id_token", return_value={"uid": "bad_usr"}):
        r_bad = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer t_bad"})
        assert r_bad.status_code == 403


def test_05_operational_roles_and_security_boundaries(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("users").document("fac_1").set({
        "id": "fac_1", "email": "fac1@sode-edu.in", "display_name": "Faculty 1",
        "role": "FACULTY", "department_id": "dept_cse", "is_active": True,
    })
    db.collection("users").document("hod_1").set({
        "id": "hod_1", "email": "hod1@sode-edu.in", "display_name": "HOD 1",
        "role": "HOD", "department_id": "dept_cse", "is_active": True,
    })
    db.collection("users").document("dc_1").set({
        "id": "dc_1", "email": "dc1@sode-edu.in", "display_name": "Dept Coord",
        "role": "DEPARTMENT_COORDINATOR", "department_id": "dept_cse", "is_active": True,
    })
    db.collection("users").document("bsc_1").set({
        "id": "bsc_1", "email": "bsc1@sode-edu.in", "display_name": "BS Coord",
        "role": "BASIC_SCIENCE_COORDINATOR", "department_id": "dept_bs", "is_active": True,
    })
    db.collection("users").document("hist_prin").set({
        "id": "hist_prin", "email": "prin@sode-edu.in", "display_name": "Hist Principal",
        "role": "PRINCIPAL", "is_active": True,
    })
    client = TestClient(app)

    # Faculty: matching selected role succeeds; mismatched or escalated role rejected (403)
    with patch("firebase_admin.auth.verify_id_token", return_value={"uid": "fac_1"}):
        r_ok = client.post(
            "/api/v1/auth/validate-role",
            json={"selected_role": "FACULTY"},
            headers={"Authorization": "Bearer t_fac"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["active_role"] == "FACULTY"
        assert r_ok.json()["portal_view"] == "faculty-dashboard"

        r_mismatch = client.post(
            "/api/v1/auth/validate-role",
            json={"selected_role": "DEAN"},
            headers={"Authorization": "Bearer t_fac"},
        )
        assert r_mismatch.status_code == 403

        r_escalate = client.post(
            "/api/v1/auth/validate-role",
            json={"selected_role": "PRINCIPAL"},
            headers={"Authorization": "Bearer t_fac"},
        )
        assert r_escalate.status_code == 403

    # HOD and Coordinators resolve to their designated portals
    for uid, role, portal in [
        ("hod_1", "HOD", "hod-dashboard"),
        ("dc_1", "DEPARTMENT_COORDINATOR", "dept-coordinator-dashboard"),
        ("bsc_1", "BASIC_SCIENCE_COORDINATOR", "basic-science-dashboard"),
    ]:
        with patch("firebase_admin.auth.verify_id_token", return_value={"uid": uid}):
            r_me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer t_{uid}"})
            assert r_me.status_code == 200
            assert r_me.json()["role"] == role
            assert r_me.json()["portal_view"] == portal

    # Historical Principal cannot impersonate DEAN via X-AQS-Active-Role
    with patch("firebase_admin.auth.verify_id_token", return_value={"uid": "hist_prin"}):
        r_prin_impersonate = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": "Bearer t_prin", "X-AQS-Active-Role": "DEAN"},
        )
        assert r_prin_impersonate.status_code == 403

    # Invalid Firebase token is rejected (401)
    with patch("firebase_admin.auth.verify_id_token", side_effect=ValueError("Invalid token")):
        r_invalid = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer bad-token"})
        assert r_invalid.status_code == 401
