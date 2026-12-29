from unittest.mock import MagicMock, patch
import pytest
from fastapi.testclient import TestClient

from app.core.dependencies import AuthContext, get_current_user_context
from app.core.firebase import firebase_manager
from app.main import app
from app.models.entities import UserRole
from tests.mock_firestore import MockFirestoreClient


@pytest.fixture(autouse=True)
def _isolated_mock_db():
    db = MockFirestoreClient()
    firebase_manager._db = db
    firebase_manager._is_initialized = True
    yield db
    app.dependency_overrides.clear()


def _seed_faculty(db):
    db.collection("faculty").document("fac_cse_1").set({
        "id": "fac_cse_1",
        "name": "Prof. CSE One",
        "email": "cse1@sode-edu.in",
        "department_id": "dept_cse",
        "designation": "Assistant Professor",
        "is_active": True,
    })
    db.collection("faculty").document("fac_aids_1").set({
        "id": "fac_aids_1",
        "name": "Prof. AIDS One",
        "email": "aids1@sode-edu.in",
        "department_id": "dept_aids",
        "designation": "Assistant Professor",
        "is_active": True,
    })


def test_hod_can_add_activate_deactivate_and_delete_own_department_faculty(_isolated_mock_db):
    _seed_faculty(_isolated_mock_db)
    hod_cse = AuthContext(
        uid="hod_cse",
        email="hod_cse@sode-edu.in",
        role=UserRole.HOD,
        department_id="dept_cse",
    )
    app.dependency_overrides[get_current_user_context] = lambda: hod_cse
    client = TestClient(app)

    # 1. Add faculty in own department
    r_add = client.post("/api/v1/faculty/", json={
        "id": "fac_cse_new",
        "name": "Dr. CSE New",
        "email": "csenew@sode-edu.in",
        "department_id": "dept_cse",
        "designation": "Associate Professor",
        "is_active": True,
    })
    assert r_add.status_code == 201
    assert r_add.json()["id"] == "fac_cse_new"

    # 2. Deactivate & Activate faculty in own department
    r_deact = client.put("/api/v1/faculty/fac_cse_new", json={"is_active": False})
    assert r_deact.status_code == 200
    assert r_deact.json()["is_active"] is False

    r_act = client.put("/api/v1/faculty/fac_cse_new", json={"is_active": True})
    assert r_act.status_code == 200
    assert r_act.json()["is_active"] is True

    # 3. Provision login in own department
    with patch("firebase_admin.auth.get_user_by_email", return_value=MagicMock(uid="u_csenew")), \
         patch("firebase_admin.auth.update_user"):
        r_prov = client.post("/api/v1/faculty/fac_cse_new/provision-login", json={"enable_login": True})
        assert r_prov.status_code == 200

    # 4. Delete faculty in own department
    r_del = client.delete("/api/v1/faculty/fac_cse_new")
    assert r_del.status_code == 204


def test_hod_cannot_manage_other_department_faculty(_isolated_mock_db):
    _seed_faculty(_isolated_mock_db)
    hod_cse = AuthContext(
        uid="hod_cse",
        email="hod_cse@sode-edu.in",
        role=UserRole.HOD,
        department_id="dept_cse",
    )
    app.dependency_overrides[get_current_user_context] = lambda: hod_cse
    client = TestClient(app)

    assert client.post("/api/v1/faculty/", json={
        "id": "fac_aids_x",
        "name": "Prof. X",
        "email": "x@sode-edu.in",
        "department_id": "dept_aids",
        "designation": "Professor",
    }).status_code == 403

    assert client.put("/api/v1/faculty/fac_aids_1", json={"is_active": False}).status_code == 403
    assert client.post("/api/v1/faculty/fac_aids_1/provision-login", json={"enable_login": True}).status_code == 403
    assert client.delete("/api/v1/faculty/fac_aids_1").status_code == 403


@pytest.mark.parametrize(
    "role,dept_id",
    [
        (UserRole.DEPARTMENT_COORDINATOR, "dept_cse"),
        (UserRole.BASIC_SCIENCE_COORDINATOR, "dept_chemistry"),
    ],
)
def test_coordinators_cannot_mutate_faculty_but_can_read(_isolated_mock_db, role, dept_id):
    _seed_faculty(_isolated_mock_db)
    coord_ctx = AuthContext(
        uid="coord_test",
        email="coord@sode-edu.in",
        role=role,
        department_id=dept_id,
    )
    app.dependency_overrides[get_current_user_context] = lambda: coord_ctx
    client = TestClient(app)

    # Read remains allowed for subject allocation / timetable views
    assert client.get("/api/v1/faculty/").status_code == 200

    # All faculty management mutations are denied (403)
    assert client.post("/api/v1/faculty/", json={
        "id": "fac_unauth",
        "name": "Unauth",
        "email": "unauth@sode-edu.in",
        "department_id": dept_id,
        "designation": "Professor",
    }).status_code == 403
    assert client.put("/api/v1/faculty/fac_cse_1", json={"is_active": False}).status_code == 403
    assert client.post("/api/v1/faculty/fac_cse_1/provision-login", json={"enable_login": True}).status_code == 403
    assert client.delete("/api/v1/faculty/fac_cse_1").status_code == 403


def test_admin_retains_global_faculty_management(_isolated_mock_db):
    _seed_faculty(_isolated_mock_db)
    admin_ctx = AuthContext(
        uid="admin_1",
        email="admin@sode-edu.in",
        role=UserRole.ADMIN,
        department_id=None,
    )
    app.dependency_overrides[get_current_user_context] = lambda: admin_ctx
    client = TestClient(app)

    assert client.put("/api/v1/faculty/fac_aids_1", json={"is_active": False}).status_code == 200
    assert client.delete("/api/v1/faculty/fac_aids_1").status_code == 204
