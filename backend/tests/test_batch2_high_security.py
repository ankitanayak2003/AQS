"""
Phase 4, Stage 3 — Batch 2 High Security Remediation Regression Tests.
Covers all 5 High security findings using MockFirestoreClient and mocked Auth/Firebase:
1. Faculty email collision & account takeover protection (update, provision-login, delete).
2. Cross-department workload recalculation isolation (POST /api/v1/workload-records/recalculate).
3. Laboratory mutation permissions (Dean/Admin/Chief/Principal only; HOD/Coord/Faculty denied).
4. Institution-wide Excel import authorization (Admin/Chief/Principal only; Coordinators/HOD/Faculty denied).
5. SSE /stream strict Bearer validation & /broadcast-test admin-only restriction.
"""

from unittest.mock import AsyncMock, MagicMock, patch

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


# =====================================================================
# Finding 1: Faculty email collision & account takeover
# =====================================================================

def test_b2_f1_faculty_email_collision_and_account_takeover_prevented(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("faculty").document("fac_cse_1").set({
        "id": "fac_cse_1", "name": "Fac One", "email": "fac1@sode-edu.in",
        "department_id": "dept_cse", "is_active": True, "has_login_access": True,
        "user_id": "u_fac_1",
    })
    db.collection("faculty").document("fac_cse_2").set({
        "id": "fac_cse_2", "name": "Fac Two", "email": "fac2@sode-edu.in",
        "department_id": "dept_cse", "is_active": True,
    })
    db.collection("faculty").document("fac_cse_3").set({
        "id": "fac_cse_3", "name": "Fac Three", "email": "admin@sode-edu.in",
        "department_id": "dept_cse", "is_active": True,
    })
    db.collection("users").document("u_fac_1").set({
        "id": "u_fac_1", "email": "fac1@sode-edu.in", "display_name": "Fac One",
        "role": "FACULTY", "department_id": "dept_cse", "is_active": True,
    })
    db.collection("users").document("u_admin").set({
        "id": "u_admin", "email": "admin@sode-edu.in", "display_name": "Admin",
        "role": "ADMIN", "department_id": None, "is_active": True,
    })

    coord_cse = AuthContext(uid="dc_cse", email="dc@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    app.dependency_overrides[get_current_user_context] = lambda: coord_cse
    client = TestClient(app)

    try:
        # 1. Updating faculty email to another faculty member's email (case/whitespace variation) -> 409
        r_dup_fac = client.put("/api/v1/faculty/fac_cse_1", json={"email": "  FAC2@SODE-EDU.IN "})
        assert r_dup_fac.status_code == 409
        assert db.collection("faculty").document("fac_cse_1").get().to_dict()["email"] == "fac1@sode-edu.in"

        # 2. Updating faculty email to an unrelated Admin user's email -> 409
        r_dup_usr = client.put("/api/v1/faculty/fac_cse_1", json={"email": "ADMIN@sode-edu.in"})
        assert r_dup_usr.status_code == 409
        assert db.collection("faculty").document("fac_cse_1").get().to_dict()["email"] == "fac1@sode-edu.in"

        # 3. Updating faculty email to a new unique email succeeds & normalizes
        r_ok_upd = client.put("/api/v1/faculty/fac_cse_2", json={"email": "  Fac2.New@SODE-EDU.IN "})
        assert r_ok_upd.status_code == 200
        assert r_ok_upd.json()["email"] == "fac2.new@sode-edu.in"

        # 4. Provisioning login when email belongs to unrelated Admin user -> 409, Admin untouched
        with patch("firebase_admin.auth.get_user_by_email") as mock_get_fb:
            r_prov_hijack = client.post("/api/v1/faculty/fac_cse_3/provision-login", json={"enable_login": True})
            assert r_prov_hijack.status_code == 409
            mock_get_fb.assert_not_called()
        assert db.collection("users").document("u_admin").get().to_dict()["role"] == "ADMIN"
        assert db.collection("users").document("u_admin").get().to_dict()["is_active"] is True

        # 5. Provisioning login for correctly linked faculty succeeds
        with patch("firebase_admin.auth.get_user_by_email", return_value=MagicMock(uid="u_fac_1")), \
             patch("firebase_admin.auth.update_user"):
            r_prov_ok = client.post("/api/v1/faculty/fac_cse_1/provision-login", json={"enable_login": True})
            assert r_prov_ok.status_code == 200
            assert r_prov_ok.json()["uid"] == "u_fac_1"

        # 6. Deleting fac_cse_3 (colliding email with Admin) does NOT disable Admin user
        with patch("firebase_admin.auth.update_user") as mock_upd_fb:
            r_del = client.delete("/api/v1/faculty/fac_cse_3")
            assert r_del.status_code == 204
            mock_upd_fb.assert_not_called()
        assert db.collection("users").document("u_admin").get().to_dict()["is_active"] is True
    finally:
        app.dependency_overrides.clear()


# =====================================================================
# Finding 2: Cross-department workload recalculation
# =====================================================================

def test_b2_f2_workload_recalculation_department_isolation(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("faculty").document("fac_cse_1").set({
        "id": "fac_cse_1", "name": "CSE Fac", "email": "fc@sode-edu.in", "department_id": "dept_cse",
    })
    db.collection("faculty").document("fac_ece_1").set({
        "id": "fac_ece_1", "name": "ECE Fac", "email": "fe@sode-edu.in", "department_id": "dept_ece",
    })
    db.collection("faculty").document("fac_chem_1").set({
        "id": "fac_chem_1", "name": "Chem Fac", "email": "fch@sode-edu.in", "department_id": "dept_chemistry",
    })

    hod_cse = AuthContext(uid="hod_cse", email="hod@sode-edu.in", role=UserRole.HOD, department_id="dept_cse")
    coord_cse = AuthContext(uid="dc_cse", email="dc@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    bs_coord = AuthContext(uid="bsc", email="bsc@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_chemistry")
    admin_ctx = AuthContext(uid="adm", email="adm@sode-edu.in", role=UserRole.ADMIN, department_id=None)
    chief_ctx = AuthContext(uid="cc", email="cc@sode-edu.in", role=UserRole.CHIEF_COORDINATOR, department_id=None)
    client = TestClient(app)

    fake_record = {
        "id": "wl_test", "faculty_id": "fac_cse_1", "department_id": "dept_cse",
        "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD",
        "total_theory_hours": 4.0, "total_lab_hours": 0.0, "total_hours": 4.0,
        "max_allowed_hours": 16, "is_overloaded": False,
    }

    try:
        with patch("app.services.workload_service.workload_service.recalculate_and_persist_faculty_workload", new=AsyncMock(return_value=fake_record)) as mock_recalc:
            # HOD & Dept Coordinator: own dept allowed, cross-dept denied (403, zero recalculation)
            for actor in (hod_cse, coord_cse):
                app.dependency_overrides[get_current_user_context] = lambda a=actor: a
                assert client.post("/api/v1/workload-records/recalculate?faculty_id=fac_cse_1&semester=3").status_code == 200
                calls_before = mock_recalc.await_count
                assert client.post("/api/v1/workload-records/recalculate?faculty_id=fac_ece_1&semester=3").status_code == 403
                assert mock_recalc.await_count == calls_before

            # Basic Science Coordinator: BS faculty allowed, Engineering denied (403)
            app.dependency_overrides[get_current_user_context] = lambda: bs_coord
            assert client.post("/api/v1/workload-records/recalculate?faculty_id=fac_chem_1&semester=1").status_code == 200
            calls_before = mock_recalc.await_count
            assert client.post("/api/v1/workload-records/recalculate?faculty_id=fac_ece_1&semester=3").status_code == 403
            assert mock_recalc.await_count == calls_before

            # ADMIN & CHIEF_COORDINATOR authorized globally; missing faculty -> 404
            for actor in (admin_ctx, chief_ctx):
                app.dependency_overrides[get_current_user_context] = lambda a=actor: a
                assert client.post("/api/v1/workload-records/recalculate?faculty_id=fac_ece_1&semester=3").status_code == 200
                assert client.post("/api/v1/workload-records/recalculate?faculty_id=fac_missing&semester=3").status_code == 404
    finally:
        app.dependency_overrides.clear()


# =====================================================================
# Finding 3: Laboratory mutation permissions
# =====================================================================

def test_b2_f3_labs_crud_dean_and_admin_only(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("labs").document("lab_existing").set({
        "id": "lab_existing", "name": "Existing Lab", "lab_type": "COMPUTER_LAB",
        "capacity": 30, "workstations_count": 30, "department_id": "dept_cse",
    })

    allowed_actors = [
        AuthContext(uid="adm", email="adm@sode-edu.in", role=UserRole.ADMIN, department_id=None),
        AuthContext(uid="cc", email="cc@sode-edu.in", role=UserRole.CHIEF_COORDINATOR, department_id=None),
        AuthContext(uid="dean", email="dean@sode-edu.in", role=UserRole.DEAN, department_id=None),
        AuthContext(uid="prin", email="prin@sode-edu.in", role=UserRole.PRINCIPAL, department_id=None),
    ]
    denied_actors = [
        AuthContext(uid="hod", email="hod@sode-edu.in", role=UserRole.HOD, department_id="dept_cse"),
        AuthContext(uid="dc", email="dc@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse"),
        AuthContext(uid="fac", email="fac@sode-edu.in", role=UserRole.FACULTY, department_id="dept_cse"),
    ]
    client = TestClient(app)

    try:
        # Read access intact
        assert client.get("/api/v1/labs/").status_code == 200
        assert client.get("/api/v1/labs/lab_existing").status_code == 200

        for actor in denied_actors:
            app.dependency_overrides[get_current_user_context] = lambda a=actor: a
            assert client.post("/api/v1/labs/", json={
                "id": "lab_denied", "name": "Denied", "lab_type": "COMPUTER_LAB",
                "capacity": 30, "workstations_count": 30, "department_id": "dept_cse",
            }).status_code == 403
            assert client.put("/api/v1/labs/lab_existing", json={"name": "Hijacked"}).status_code == 403
            assert client.delete("/api/v1/labs/lab_existing").status_code == 403

        for idx, actor in enumerate(allowed_actors):
            app.dependency_overrides[get_current_user_context] = lambda a=actor: a
            lid = f"lab_ok_{idx}"
            assert client.post("/api/v1/labs/", json={
                "id": lid, "name": f"Lab {idx}", "lab_type": "COMPUTER_LAB",
                "capacity": 30, "workstations_count": 30, "department_id": "dept_cse",
            }).status_code == 201
            assert client.put(f"/api/v1/labs/{lid}", json={"capacity": 35}).status_code == 200
            assert client.delete(f"/api/v1/labs/{lid}").status_code == 204
    finally:
        app.dependency_overrides.clear()


# =====================================================================
# Finding 4: Institution-wide Excel import restricted to admin_only
# =====================================================================

def test_b2_f4_excel_import_restricted_to_admin_chief_principal(monkeypatch):
    _setup_db(monkeypatch)
    allowed_actors = [
        AuthContext(uid="adm", email="adm@sode-edu.in", role=UserRole.ADMIN, department_id=None),
        AuthContext(uid="cc", email="cc@sode-edu.in", role=UserRole.CHIEF_COORDINATOR, department_id=None),
        AuthContext(uid="prin", email="prin@sode-edu.in", role=UserRole.PRINCIPAL, department_id=None),
    ]
    denied_actors = [
        AuthContext(uid="hod", email="hod@sode-edu.in", role=UserRole.HOD, department_id="dept_cse"),
        AuthContext(uid="dc", email="dc@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse"),
        AuthContext(uid="bsc", email="bsc@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_chemistry"),
        AuthContext(uid="fac", email="fac@sode-edu.in", role=UserRole.FACULTY, department_id="dept_cse"),
    ]
    client = TestClient(app)

    cat_empty = {"parsed": 0, "created": 0, "updated": 0, "skipped": 0, "errors": 0}
    fake_report = {
        "dry_run": True,
        "faculty": cat_empty,
        "rooms": cat_empty,
        "labs": cat_empty,
        "subjects": cat_empty,
        "total_records": 0,
        "details": [],
    }

    try:
        with patch("app.routers.system.excel_importer.execute_import", new=AsyncMock(return_value=fake_report)) as mock_imp:
            for actor in denied_actors:
                app.dependency_overrides[get_current_user_context] = lambda a=actor: a
                r = client.post("/api/v1/system/import-excel", json={"dry_run": True, "overwrite_existing": False})
                assert r.status_code == 403
            mock_imp.assert_not_called()

            for actor in allowed_actors:
                app.dependency_overrides[get_current_user_context] = lambda a=actor: a
                r = client.post("/api/v1/system/import-excel", json={"dry_run": True, "overwrite_existing": False})
                assert r.status_code == 200
            assert mock_imp.await_count == len(allowed_actors)
    finally:
        app.dependency_overrides.clear()


# =====================================================================
# Finding 5: SSE /stream auth & /broadcast-test admin restriction
# =====================================================================

def test_b2_f5_sse_stream_strict_auth_and_broadcast_admin_only(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("users").document("u_fac_1").set({
        "id": "u_fac_1", "email": "fac1@sode-edu.in", "display_name": "Fac One",
        "role": "FACULTY", "department_id": "dept_cse", "is_active": True,
    })
    client = TestClient(app)

    # 1. Missing, malformed, Basic, empty Bearer, invalid/expired token -> 401
    assert client.get("/api/v1/realtime/stream").status_code == 401
    assert client.get("/api/v1/realtime/stream", headers={"Authorization": "Basic dXNlcjpwYXNz"}).status_code == 401
    assert client.get("/api/v1/realtime/stream", headers={"Authorization": "MalformedToken"}).status_code == 401
    assert client.get("/api/v1/realtime/stream", headers={"Authorization": "Bearer   "}).status_code == 401

    with patch("firebase_admin.auth.verify_id_token", side_effect=ValueError("Expired or invalid token")):
        assert client.get("/api/v1/realtime/stream", headers={"Authorization": "Bearer expired_tok"}).status_code == 401

    # 2. Valid Bearer token connects to SSE stream
    async def _one_event_stream():
        yield 'data: {"event": "CONNECTED"}\n\n'

    with patch("firebase_admin.auth.verify_id_token", return_value={"uid": "u_fac_1"}), \
         patch("app.routers.realtime.realtime_broadcaster.subscribe", side_effect=_one_event_stream):
        with client.stream("GET", "/api/v1/realtime/stream", headers={"Authorization": "Bearer valid_tok"}) as resp:
            assert resp.status_code == 200
            assert "text/event-stream" in resp.headers.get("content-type", "")

    # 3. /broadcast-test restricted to Admin/Chief/Principal; rejects invalid payloads
    allowed_actors = [
        AuthContext(uid="adm", email="adm@sode-edu.in", role=UserRole.ADMIN, department_id=None),
        AuthContext(uid="cc", email="cc@sode-edu.in", role=UserRole.CHIEF_COORDINATOR, department_id=None),
        AuthContext(uid="prin", email="prin@sode-edu.in", role=UserRole.PRINCIPAL, department_id=None),
    ]
    denied_actors = [
        AuthContext(uid="hod", email="hod@sode-edu.in", role=UserRole.HOD, department_id="dept_cse"),
        AuthContext(uid="dc", email="dc@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse"),
        AuthContext(uid="bsc", email="bsc@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_chemistry"),
        AuthContext(uid="fac", email="fac@sode-edu.in", role=UserRole.FACULTY, department_id="dept_cse"),
    ]

    try:
        with patch("app.routers.realtime.realtime_broadcaster.broadcast") as mock_bcast:
            for actor in denied_actors:
                app.dependency_overrides[get_current_user_context] = lambda a=actor: a
                assert client.post("/api/v1/realtime/broadcast-test").status_code == 403
            mock_bcast.assert_not_called()

            app.dependency_overrides[get_current_user_context] = lambda: allowed_actors[0]
            assert client.post("/api/v1/realtime/broadcast-test?event_type=invalid-event!").status_code == 422
            mock_bcast.assert_not_called()

            for actor in allowed_actors:
                app.dependency_overrides[get_current_user_context] = lambda a=actor: a
                assert client.post("/api/v1/realtime/broadcast-test?event_type=TEST_EVENT&entity_id=e_1").status_code == 200
            assert mock_bcast.call_count == len(allowed_actors)
    finally:
        app.dependency_overrides.clear()
